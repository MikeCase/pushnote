"""Anchor daily-note sink (DESIGN §7.2).

One rolling note per local day titled ``Voice notes — YYYY-MM-DD`` in the
self-hosted Anchor app (Keep-style cards, content stored as a stringified Quill
Delta).  Each capture appends a bullet to that note's content.  Uses the
Anchor REST API with a per-user API token and ``baseVersion`` optimistic
concurrency on PATCH.

A 401 is never retried: Anchor's fail2ban can ban an IP on repeated rejected
tokens, so a single rejected token fails fast and non-retryably.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import paths
from ..formatter import render_bullet
from ..note import Note
from .base import Receipt, SinkError
from .registry import register

log = logging.getLogger("pushnote.sinks.anchor")

DEFAULT_BASE_URL = "http://localhost:3240"
POSIX_DEFAULT_TOKEN_FILE = "~/.config/pushnote/anchor.token"
WINDOWS_DEFAULT_TOKEN_FILE = "%APPDATA%/pushnote/anchor.token"


def default_token_file() -> str:
    """Default anchor token path for this platform."""
    return (
        WINDOWS_DEFAULT_TOKEN_FILE if paths.is_windows() else POSIX_DEFAULT_TOKEN_FILE
    )


DEFAULT_TOKEN_FILE = default_token_file()
DEFAULT_TAG = "voice"
DEFAULT_TIMEOUT_S = 10.0

_TOKEN_ENV = "ANCHOR_API_TOKEN"
_MAX_ATTEMPTS = 3  # initial PATCH + two conflict retries


@dataclass(frozen=True)
class HttpResult:
    status: int
    body: str = ""


class TransportError(Exception):
    """Network/timeout failure before an HTTP status was received."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.message = message
        self.retryable = retryable


Requester = Callable[[str, str, dict[str, str], bytes | None, float], HttpResult]


def _urllib_requester(
    method: str,
    url: str,
    headers: dict[str, str],
    data: bytes | None,
    timeout: float,
) -> HttpResult:
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return HttpResult(resp.status, body)
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return HttpResult(exc.code, body)
    except (TimeoutError, socket.timeout) as exc:
        raise TransportError(
            f"request timed out after {timeout:g}s", retryable=True
        ) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise TransportError(
                f"request timed out after {timeout:g}s", retryable=True
            ) from exc
        raise TransportError(f"network error: {reason}", retryable=True) from exc
    except OSError as exc:
        raise TransportError(
            f"network error: {exc.strerror or exc}", retryable=True
        ) from exc


# ---------------------------------------------------------------------------
# Quill Delta helpers
# ---------------------------------------------------------------------------


def parse_delta(content: str | None) -> list[dict]:
    if content is None or not str(content).strip():
        return []
    try:
        data = json.loads(content)
    except (TypeError, ValueError) as exc:
        raise SinkError(
            "Anchor: note content is not valid JSON", retryable=False
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
        raise SinkError("Anchor: note content is not a Quill Delta", retryable=False)
    ops: list[dict] = []
    for op in data["ops"]:
        if not isinstance(op, dict):
            raise SinkError("Anchor: invalid Quill Delta op", retryable=False)
        ops.append(dict(op))
    return ops


def delta_text(ops: list[dict]) -> str:
    parts: list[str] = []
    for op in ops:
        insert = op.get("insert")
        if isinstance(insert, str):
            parts.append(insert)
    return "".join(parts)


def append_bullet_to_delta(ops: list[dict], bullet: str) -> list[dict]:
    """Return new ops with the bullet (no trailing newline) appended."""
    text = delta_text(ops)
    bullet = bullet.rstrip("\n")
    if text == "":
        addition = bullet + "\n"
    elif text.endswith("\n\n"):
        addition = bullet + "\n"
    elif text.endswith("\n"):
        addition = "\n" + bullet + "\n"
    else:
        addition = "\n\n" + bullet + "\n"
    return list(ops) + [{"insert": addition}]


def dump_delta(ops: list[dict]) -> str:
    return json.dumps({"ops": ops}, ensure_ascii=False, separators=(",", ":"))


def _error_detail(res: HttpResult) -> str:
    detail = f"HTTP {res.status}"
    try:
        data = json.loads(res.body)
    except (TypeError, ValueError):
        return detail
    if isinstance(data, dict):
        message = data.get("message")
        if isinstance(message, list):
            message = "; ".join(str(part) for part in message)
        if message:
            text = str(message).strip()
            if len(text) > 200:
                text = text[:200] + "…"
            if text:
                return f"{detail}: {text}"
    return detail


@register(
    "anchor",
    label="Anchor",
    description="A self-hosted Anchor server: one rolling daily note tagged voice.",
    fields=[
        {
            "key": "base_url",
            "label": "Server URL",
            "type": "text",
            "default": "http://localhost:3240",
            "required": True,
        },
        {
            "key": "token_file",
            "label": "Token file",
            "type": "text",
            "default": default_token_file(),
            "required": True,
        },
        {
            "key": "tag",
            "label": "Tag",
            "type": "text",
            "default": "voice",
            "required": True,
        },
        {
            "key": "timeout_s",
            "label": "Timeout (s)",
            "type": "number",
            "default": 10,
            "required": False,
        },
    ],
)
class AnchorSink:
    name = "anchor"

    def __init__(
        self,
        base_url: str | dict | None = None,
        token_file: str | None = None,
        tag: str = DEFAULT_TAG,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        *,
        requester: Requester | None = None,
        token: str | None = None,
    ):
        if isinstance(base_url, dict):
            block = base_url
            base_url = block.get("base_url", DEFAULT_BASE_URL)
            token_file = block.get("token_file", default_token_file())
            tag = block.get("tag", DEFAULT_TAG)
            timeout_s = block.get("timeout_s", DEFAULT_TIMEOUT_S)
        raw_base = str(base_url or DEFAULT_BASE_URL)
        self.base_url = raw_base.rstrip("/")
        raw_token_file = str(token_file or default_token_file())
        self.token_file = paths.expand_path(raw_token_file)
        if tag is None:
            self.tag = DEFAULT_TAG
        else:
            self.tag = str(tag).strip()
        raw_timeout = timeout_s
        try:
            self.timeout_s = float(raw_timeout)
        except (TypeError, ValueError) as exc:
            raise SinkError(
                f"Anchor: invalid timeout_s {raw_timeout!r}", retryable=False
            ) from exc
        if self.timeout_s <= 0:
            raise SinkError(
                f"Anchor: invalid timeout_s {raw_timeout!r}", retryable=False
            )
        self._requester = requester or _urllib_requester
        self._token = token

    # ------------------------------------------------------------------
    # HTTP plumbing
    # ------------------------------------------------------------------

    def _token_value(self) -> str:
        if self._token is not None:
            return self._token
        env = os.environ.get(_TOKEN_ENV, "").strip()
        if env:
            self._token = env
            return env
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError as exc:
            raise SinkError(
                f"Anchor: token file not found: {self.token_file}",
                retryable=False,
            ) from exc
        except OSError as exc:
            raise SinkError(
                f"Anchor: cannot read token file {self.token_file}: "
                f"{exc.strerror or exc}",
                retryable=False,
            ) from exc
        if not token:
            raise SinkError(
                f"Anchor: token file is empty: {self.token_file}",
                retryable=False,
            )
        self._token = token
        return token

    def _request(
        self, method: str, path: str, body: dict | list | None = None
    ) -> HttpResult:
        headers: dict[str, str] = {"Accept": "application/json"}
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        headers["Authorization"] = f"Bearer {self._token_value()}"
        try:
            res = self._requester(
                method, self.base_url + path, headers, data, self.timeout_s
            )
        except TransportError as exc:
            raise SinkError(f"Anchor: {exc.message}", retryable=exc.retryable) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise SinkError(
                f"Anchor: request timed out after {self.timeout_s:g}s",
                retryable=True,
            ) from exc
        except OSError as exc:
            raise SinkError(
                f"Anchor: network error: {exc.strerror or exc}", retryable=True
            ) from exc
        if res.status == 401:
            # Never retry: repeated 401s can trigger Anchor's fail2ban.
            raise SinkError("Anchor: token rejected", retryable=False)
        return res

    def _check(self, res: HttpResult, what: str) -> None:
        if 200 <= res.status < 300:
            return
        detail = _error_detail(res)
        retryable = res.status in (408, 429) or res.status >= 500
        raise SinkError(f"Anchor: {what} failed ({detail})", retryable=retryable)

    def _json(self, res: HttpResult, what: str):
        self._check(res, what)
        if not res.body:
            return None
        try:
            return json.loads(res.body)
        except (TypeError, ValueError) as exc:
            raise SinkError(
                f"Anchor: invalid JSON response from {what}", retryable=True
            ) from exc

    def _note_url(self, note_id: str) -> str:
        return f"{self.base_url}/notes/{note_id}"

    def _receipt(self, note_id: str) -> Receipt:
        return Receipt(id=note_id, url=self._note_url(note_id))

    # ------------------------------------------------------------------
    # tags and daily note lookup
    # ------------------------------------------------------------------

    def _ensure_tag(self) -> str | None:
        if not self.tag:
            return None
        res = self._request("GET", "/api/tags")
        tags = self._json(res, "list tags")
        if not isinstance(tags, list):
            raise SinkError("Anchor: unexpected tag list response", retryable=True)
        found = self._find_tag_id(tags)
        if found:
            return found

        create = self._request("POST", "/api/tags", body={"name": self.tag})
        if create.status == 409:
            # Created concurrently; re-list and use it.
            res = self._request("GET", "/api/tags")
            tags = self._json(res, "list tags")
            found = self._find_tag_id(tags) if isinstance(tags, list) else None
            if found:
                return found
            raise SinkError(
                f"Anchor: tag {self.tag!r} exists but could not be found",
                retryable=False,
            )
        data = self._json(create, "create tag")
        tag_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(tag_id, str) or not tag_id:
            raise SinkError("Anchor: unexpected tag response", retryable=True)
        log.info("created anchor tag %r", self.tag)
        return tag_id

    def _find_tag_id(self, tags: list) -> str | None:
        for tag in tags:
            if (
                isinstance(tag, dict)
                and tag.get("name") == self.tag
                and not tag.get("isDeleted")
                and isinstance(tag.get("id"), str)
            ):
                return tag["id"]
        return None

    def _find_or_create_note(self, day: str, title: str, tag_id: str | None) -> str:
        query = urllib.parse.quote(title, safe="")
        res = self._request("GET", f"/api/notes?search={query}&limit=50")
        notes = self._json(res, "list notes")
        if isinstance(notes, list):
            for item in notes:
                if (
                    isinstance(item, dict)
                    and item.get("title") == title
                    and item.get("permission") == "owner"
                    and isinstance(item.get("id"), str)
                ):
                    return item["id"]

        day_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pushnote:daily:{day}"))
        payload: dict = {
            "id": day_id,
            "title": title,
            "content": dump_delta([]),
            "tagIds": [tag_id] if tag_id else [],
        }
        create = self._request("POST", "/api/notes", body=payload)
        if create.status == 404:
            # The deterministic id belongs to a permanently deleted note;
            # create with a fresh id (later lookups find it by title).
            payload = dict(payload, id=str(uuid.uuid4()))
            create = self._request("POST", "/api/notes", body=payload)
        data = self._json(create, "create note")
        note_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(note_id, str) or not note_id:
            raise SinkError("Anchor: unexpected note response", retryable=True)
        log.info("created anchor daily note %s", note_id)
        return note_id

    # ------------------------------------------------------------------
    # add_note
    # ------------------------------------------------------------------

    def add_note(self, note: Note) -> Receipt:
        day = note.created_at.strftime("%Y-%m-%d")
        title = f"Voice notes — {day}"
        bullet = render_bullet(note).rstrip("\n")

        tag_id = self._ensure_tag()
        note_id = self._find_or_create_note(day, title, tag_id)

        last_error: SinkError | None = None
        for attempt in range(_MAX_ATTEMPTS):
            res = self._request("GET", f"/api/notes/{note_id}")
            data = self._json(res, "load note")
            if not isinstance(data, dict):
                raise SinkError("Anchor: unexpected note response", retryable=True)
            version = data.get("version")
            if not isinstance(version, int) or isinstance(version, bool):
                raise SinkError("Anchor: note response missing version", retryable=True)
            ops = parse_delta(data.get("content"))
            if bullet in delta_text(ops):
                log.info(
                    "note already present on anchor note %s; skipping duplicate",
                    note_id,
                )
                return self._receipt(note_id)

            new_ops = append_bullet_to_delta(ops, bullet)
            patch = self._request(
                "PATCH",
                f"/api/notes/{note_id}",
                body={"content": dump_delta(new_ops), "baseVersion": version},
            )
            if patch.status == 409:
                if attempt < _MAX_ATTEMPTS - 1:
                    log.info(
                        "anchor note %s version conflict; reloading and retrying",
                        note_id,
                    )
                    continue
                last_error = SinkError(
                    f"Anchor: note {note_id} kept changing during save",
                    retryable=True,
                )
                break
            self._check(patch, "update note")
            log.info(
                "appended note to anchor note %s (%d chars content)",
                note_id,
                len(new_ops),
            )
            return self._receipt(note_id)

        raise last_error or SinkError(
            "Anchor: update note did not complete", retryable=True
        )
