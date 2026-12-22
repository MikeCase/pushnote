"""SQLite transactional outbox for note delivery (DESIGN §7, §12).

A note is enqueued before any sink call, so a sink outage or daemon restart
cannot lose it.  Entries are unique on ``(note_id, sink)``; retryable failures
reschedule with exponential backoff, non-retryable failures stay ``failed``
until an explicit retry.

All access goes through one connection guarded by a re-entrant lock; every
write is committed, so a reopen (or a restarted daemon) sees the same state.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .context import CONTEXT_FIELDS, Context
from .note import Note

DEFAULT_BACKOFF_S = (5.0, 15.0, 60.0, 300.0, 900.0, 3600.0)
STATUS_PENDING = "pending"
STATUS_DELIVERED = "delivered"
STATUS_FAILED = "failed"
STATUSES = (STATUS_PENDING, STATUS_DELIVERED, STATUS_FAILED)
MAX_ERROR_CHARS = 500


def serialize_note(note: Note) -> str:
    ctx = note.context if note.context is not None else Context()
    data = {
        "id": note.id,
        "created_at": note.created_at.isoformat(),
        "text": note.text or "",
        "context": {name: getattr(ctx, name, "") or "" for name in CONTEXT_FIELDS},
        "audio_path": getattr(note, "audio_path", None),
    }
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def deserialize_note(payload: str) -> Note:
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid note payload: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("invalid note payload: not an object")
    note_id = data.get("id")
    if not isinstance(note_id, str) or not note_id:
        raise ValueError("invalid note payload: missing id")
    created_raw = data.get("created_at")
    if not isinstance(created_raw, str):
        raise ValueError("invalid note payload: missing created_at")
    try:
        created_at = datetime.fromisoformat(created_raw)
    except ValueError as exc:
        raise ValueError(f"invalid note payload created_at: {created_raw!r}") from exc
    text = data.get("text", "")
    if not isinstance(text, str):
        raise ValueError("invalid note payload: text must be a string")
    ctx_raw = data.get("context") or {}
    if not isinstance(ctx_raw, dict):
        raise ValueError("invalid note payload: context must be an object")
    ctx_values = {name: str(ctx_raw.get(name, "") or "") for name in CONTEXT_FIELDS}
    audio_path = data.get("audio_path")
    if audio_path is not None and not isinstance(audio_path, str):
        raise ValueError("invalid note payload: audio_path must be a string")
    return Note(
        id=note_id,
        created_at=created_at,
        text=text,
        context=Context(**ctx_values),
        audio_path=audio_path,
    )


def _receipt_to_dict(receipt) -> dict | None:
    if receipt is None:
        return None
    if isinstance(receipt, dict):
        return {
            "id": receipt.get("id"),
            "path": receipt.get("path"),
            "url": receipt.get("url"),
        }
    return {
        "id": getattr(receipt, "id", None),
        "path": getattr(receipt, "path", None),
        "url": getattr(receipt, "url", None),
    }


@dataclass(frozen=True)
class OutboxEntry:
    id: int
    note_id: str
    sink: str
    payload: str
    status: str
    attempts: int
    next_attempt_at: float
    created_at: float
    updated_at: float
    last_error: str | None = None
    receipt: dict | None = None

    def note(self) -> Note:
        return deserialize_note(self.payload)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id TEXT NOT NULL,
    sink TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_error TEXT,
    receipt TEXT,
    UNIQUE(note_id, sink)
);
CREATE INDEX IF NOT EXISTS idx_outbox_due
    ON outbox(status, next_attempt_at);
"""


class Outbox:
    def __init__(
        self,
        db_path: Path | str,
        *,
        backoff_s: Iterable[float] | None = None,
    ):
        self.db_path = Path(db_path).expanduser()
        raw_delays = DEFAULT_BACKOFF_S if backoff_s is None else backoff_s
        try:
            delays = tuple(float(value) for value in raw_delays)
        except (TypeError, ValueError) as exc:
            raise ValueError("backoff_s must be numbers in seconds") from exc
        if not delays or any(value < 0 for value in delays):
            raise ValueError(
                "backoff_s must be a non-empty sequence of non-negative seconds"
            )
        self.backoff_s = delays

        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=5.0)
        conn.row_factory = sqlite3.Row
        self._conn: sqlite3.Connection | None = conn
        with self._lock:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executescript(_SCHEMA)
            conn.commit()

    def set_backoff(self, backoff_s: Iterable[float]) -> None:
        """Replace the retry schedule for failures recorded from now on."""
        try:
            delays = tuple(float(value) for value in backoff_s)
        except (TypeError, ValueError) as exc:
            raise ValueError("backoff_s must be numbers in seconds") from exc
        if not delays or any(value < 0 for value in delays):
            raise ValueError(
                "backoff_s must be a non-empty sequence of non-negative seconds"
            )
        with self._lock:
            self.backoff_s = delays

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def __enter__(self) -> "Outbox":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("outbox is closed")
        return self._conn

    # ------------------------------------------------------------------
    # writes
    # ------------------------------------------------------------------

    def enqueue(self, note: Note, sink: str, *, now: float | None = None) -> int:
        """Insert a pending entry; idempotent on ``(note.id, sink)``."""
        ts = time.time() if now is None else float(now)
        sink_name = str(sink)
        payload = serialize_note(note)
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO outbox
                        (note_id, sink, payload, status, attempts,
                         next_attempt_at, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 0, ?, ?, ?)
                    """,
                    (
                        note.id,
                        sink_name,
                        payload,
                        STATUS_PENDING,
                        ts,
                        ts,
                        ts,
                    ),
                )
            row = conn.execute(
                "SELECT id FROM outbox WHERE note_id = ? AND sink = ?",
                (note.id, sink_name),
            ).fetchone()
            if row is None:
                raise RuntimeError("outbox enqueue failed")
            return int(row["id"])

    def mark_delivered(
        self, entry_id: int, receipt=None, *, now: float | None = None
    ) -> None:
        ts = time.time() if now is None else float(now)
        receipt_json = None
        if receipt is not None:
            receipt_json = json.dumps(_receipt_to_dict(receipt), ensure_ascii=False)
        with self._lock:
            conn = self._db()
            with conn:
                conn.execute(
                    """
                    UPDATE outbox
                       SET status = ?, receipt = ?, last_error = NULL,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (STATUS_DELIVERED, receipt_json, ts, int(entry_id)),
                )

    def mark_retryable(
        self, entry_id: int, error: str, *, now: float | None = None
    ) -> None:
        ts = time.time() if now is None else float(now)
        message = str(error or "")[:MAX_ERROR_CHARS]
        with self._lock:
            conn = self._db()
            with conn:
                row = conn.execute(
                    "SELECT attempts FROM outbox WHERE id = ?", (int(entry_id),)
                ).fetchone()
                if row is None:
                    return
                attempts = int(row["attempts"]) + 1
                index = min(attempts - 1, len(self.backoff_s) - 1)
                next_at = ts + self.backoff_s[index]
                conn.execute(
                    """
                    UPDATE outbox
                       SET status = ?, attempts = ?, next_attempt_at = ?,
                           last_error = ?, updated_at = ?
                     WHERE id = ?
                    """,
                    (
                        STATUS_PENDING,
                        attempts,
                        next_at,
                        message,
                        ts,
                        int(entry_id),
                    ),
                )

    def mark_failed(
        self, entry_id: int, error: str, *, now: float | None = None
    ) -> None:
        ts = time.time() if now is None else float(now)
        message = str(error or "")[:MAX_ERROR_CHARS]
        with self._lock:
            conn = self._db()
            with conn:
                row = conn.execute(
                    "SELECT attempts FROM outbox WHERE id = ?", (int(entry_id),)
                ).fetchone()
                if row is None:
                    return
                conn.execute(
                    """
                    UPDATE outbox
                       SET status = ?, attempts = ?, last_error = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (
                        STATUS_FAILED,
                        int(row["attempts"]) + 1,
                        message,
                        ts,
                        int(entry_id),
                    ),
                )

    def retry_now(
        self, entry_id: int | None = None, *, now: float | None = None
    ) -> int:
        """Make pending/failed entries due now; returns rows updated."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            conn = self._db()
            with conn:
                if entry_id is not None:
                    cur = conn.execute(
                        """
                        UPDATE outbox
                           SET status = ?, next_attempt_at = ?, updated_at = ?
                         WHERE id = ? AND status IN (?, ?)
                        """,
                        (
                            STATUS_PENDING,
                            ts,
                            ts,
                            int(entry_id),
                            STATUS_PENDING,
                            STATUS_FAILED,
                        ),
                    )
                else:
                    cur = conn.execute(
                        """
                        UPDATE outbox
                           SET status = ?, next_attempt_at = ?, updated_at = ?
                         WHERE status IN (?, ?)
                        """,
                        (STATUS_PENDING, ts, ts, STATUS_PENDING, STATUS_FAILED),
                    )
                return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------

    @staticmethod
    def _entry(row: sqlite3.Row) -> OutboxEntry:
        receipt = None
        raw_receipt = row["receipt"]
        if raw_receipt:
            try:
                parsed = json.loads(raw_receipt)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                receipt = parsed
        return OutboxEntry(
            id=int(row["id"]),
            note_id=str(row["note_id"]),
            sink=str(row["sink"]),
            payload=str(row["payload"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
            next_attempt_at=float(row["next_attempt_at"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            last_error=row["last_error"],
            receipt=receipt,
        )

    def due(self, now: float | None = None, limit: int = 10) -> list[OutboxEntry]:
        ts = time.time() if now is None else float(now)
        safe_limit = max(1, int(limit))
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                """
                SELECT * FROM outbox
                 WHERE status = ? AND next_attempt_at <= ?
                 ORDER BY next_attempt_at ASC, id ASC
                 LIMIT ?
                """,
                (STATUS_PENDING, ts, safe_limit),
            ).fetchall()
        return [self._entry(row) for row in rows]

    def get(self, entry_id: int) -> OutboxEntry | None:
        with self._lock:
            conn = self._db()
            row = conn.execute(
                "SELECT * FROM outbox WHERE id = ?", (int(entry_id),)
            ).fetchone()
        return self._entry(row) if row is not None else None

    def list(self, status: str | None = None) -> list[OutboxEntry]:
        with self._lock:
            conn = self._db()
            if status is None:
                rows = conn.execute("SELECT * FROM outbox ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM outbox WHERE status = ? ORDER BY id ASC",
                    (str(status),),
                ).fetchall()
        return [self._entry(row) for row in rows]

    def counts(self) -> dict[str, int]:
        result = {status: 0 for status in STATUSES}
        with self._lock:
            conn = self._db()
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM outbox GROUP BY status"
            ).fetchall()
        for row in rows:
            result[str(row["status"])] = int(row["n"])
        return result
