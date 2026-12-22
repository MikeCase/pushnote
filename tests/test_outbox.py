import json
import threading
from datetime import datetime, timezone

import pytest

from pushnote.context import Context
from pushnote.note import Note
from pushnote.outbox import (
    DEFAULT_BACKOFF_S,
    Outbox,
    deserialize_note,
    serialize_note,
)
from pushnote.sinks import Receipt


def make_note(note_id="n-1", text="hello", day=22, minute=32) -> Note:
    return Note(
        id=note_id,
        created_at=datetime(2026, 12, day, 14, minute, tzinfo=timezone.utc),
        text=text,
        context=Context(
            timestamp="t",
            hostname="the dev desktop",
            app="Code",
            title="cli.py — pushnote",
            repo="pushnote",
            branch="main",
            file="cli.py",
            cwd="/home/user/pushnote",
        ),
    )


def test_enqueue_is_idempotent_per_note_and_sink(tmp_path):
    with Outbox(tmp_path / "outbox.db") as ob:
        n = make_note()
        first = ob.enqueue(n, "markdown", now=100.0)
        second = ob.enqueue(n, "markdown", now=200.0)
        other_sink = ob.enqueue(n, "anchor", now=200.0)
        assert isinstance(first, int)
        assert second == first
        assert other_sink != first
        entries = ob.list()
        assert len(entries) == 2
        entry = ob.get(first)
        assert entry is not None
        assert entry.status == "pending"
        assert entry.attempts == 0
        assert entry.created_at == 100.0
        assert entry.next_attempt_at == 100.0
        assert entry.last_error is None
        assert entry.receipt is None


def test_payload_roundtrip_preserves_note_and_context():
    note = make_note(text='line 1\nline "2" — café')
    payload = serialize_note(note)
    restored = deserialize_note(payload)
    assert restored == note
    assert restored.context.repo == "pushnote"
    assert restored.created_at == note.created_at
    assert restored.created_at.tzinfo is not None
    assert restored.audio_path is None


def test_payload_audio_path_roundtrip_and_old_rows_without_key():
    note = make_note()
    note.audio_path = "/tmp/kept/recording.wav"
    payload = serialize_note(note)
    assert json.loads(payload)["audio_path"] == "/tmp/kept/recording.wav"
    assert deserialize_note(payload).audio_path == "/tmp/kept/recording.wav"

    old_payload = json.dumps(
        {
            "id": "old-1",
            "created_at": "2026-12-22T14:32:00+00:00",
            "text": "old row",
            "context": {"repo": "pushnote"},
        }
    )
    restored = deserialize_note(old_payload)
    assert restored.id == "old-1"
    assert restored.audio_path is None
    assert restored.context.url == ""
    assert restored.context.selection == ""


def test_payload_url_and_selection_roundtrip():
    note = make_note()
    note.context.url = "https://example.com/page"
    note.context.selection = "hello\nworld"
    restored = deserialize_note(serialize_note(note))
    assert restored.context.url == "https://example.com/page"
    assert restored.context.selection == "hello\nworld"
    data = json.loads(serialize_note(note))
    assert data["context"]["url"] == "https://example.com/page"
    assert data["context"]["selection"] == "hello\nworld"


def test_deserialize_rejects_bad_payloads():
    with pytest.raises(ValueError):
        deserialize_note("not json")
    with pytest.raises(ValueError):
        deserialize_note("[]")
    with pytest.raises(ValueError):
        deserialize_note('{"id":"x"}')
    with pytest.raises(ValueError):
        deserialize_note('{"id":"x","created_at":"not-a-date"}')
    with pytest.raises(ValueError):
        deserialize_note('{"id":"x","created_at":"2026-12-22T14:32:00","text":3}')


def test_due_filters_by_time_status_and_limit(tmp_path):
    with Outbox(tmp_path / "outbox.db") as ob:
        a = ob.enqueue(make_note("a"), "markdown", now=100.0)
        b = ob.enqueue(make_note("b"), "markdown", now=100.0)
        c = ob.enqueue(make_note("c"), "markdown", now=500.0)
        assert [e.id for e in ob.due(now=99.0)] == []
        due = ob.due(now=100.0)
        assert [e.id for e in due] == [a, b]
        assert [e.id for e in ob.due(now=100.0, limit=1)] == [a]
        assert [e.id for e in ob.due(now=500.0)] == [a, b, c]
        ob.mark_delivered(a, Receipt(id="a", path="/tmp/a.md"), now=110.0)
        assert [e.id for e in ob.due(now=600.0)] == [b, c]


def test_backoff_schedule_and_retryable_transitions(tmp_path):
    with Outbox(tmp_path / "outbox.db") as ob:
        eid = ob.enqueue(make_note(), "markdown", now=1000.0)
        for attempt in range(1, 8):
            now = 2000.0 + attempt
            ob.mark_retryable(eid, f"boom {attempt}", now=now)
            entry = ob.get(eid)
            assert entry.status == "pending"
            assert entry.attempts == attempt
            assert entry.last_error == f"boom {attempt}"
            delay = DEFAULT_BACKOFF_S[min(attempt - 1, len(DEFAULT_BACKOFF_S) - 1)]
            assert entry.next_attempt_at == pytest.approx(now + delay)
            # Not due a moment before, due at the scheduled time.
            assert ob.due(now=entry.next_attempt_at - 0.001) == []
            assert [e.id for e in ob.due(now=entry.next_attempt_at)] == [eid]


def test_custom_backoff_schedule(tmp_path):
    with Outbox(tmp_path / "outbox.db", backoff_s=[1, 5]) as ob:
        eid = ob.enqueue(make_note(), "s", now=10.0)
        ob.mark_retryable(eid, "e1", now=10.0)
        assert ob.get(eid).next_attempt_at == 11.0
        ob.mark_retryable(eid, "e2", now=20.0)
        assert ob.get(eid).next_attempt_at == 25.0
        ob.mark_retryable(eid, "e3", now=30.0)
        assert ob.get(eid).next_attempt_at == 35.0


def test_mark_delivered_and_failed(tmp_path):
    with Outbox(tmp_path / "outbox.db") as ob:
        d = ob.enqueue(make_note("d"), "markdown", now=1.0)
        f = ob.enqueue(make_note("f"), "anchor", now=1.0)
        ob.mark_retryable(d, "temp", now=2.0)
        ob.mark_delivered(d, Receipt(id="r-1", path="/tmp/x.md", url=None), now=3.0)
        delivered = ob.get(d)
        assert delivered.status == "delivered"
        assert delivered.attempts == 1  # attempts counts failures
        assert delivered.last_error is None
        assert delivered.receipt == {
            "id": "r-1",
            "path": "/tmp/x.md",
            "url": None,
        }
        assert delivered.updated_at == 3.0

        ob.mark_failed(f, "Anchor: token rejected", now=4.0)
        failed = ob.get(f)
        assert failed.status == "failed"
        assert failed.attempts == 1
        assert failed.last_error == "Anchor: token rejected"
        assert ob.due(now=1_000_000.0) == []
        assert ob.counts() == {"pending": 0, "delivered": 1, "failed": 1}
        assert [e.id for e in ob.list(status="failed")] == [f]
        assert [e.id for e in ob.list(status="delivered")] == [d]
        assert len(ob.list()) == 2


def test_retry_now_all_and_single(tmp_path):
    with Outbox(tmp_path / "outbox.db") as ob:
        p = ob.enqueue(make_note("p"), "s", now=1.0)
        ob.mark_retryable(p, "down", now=1.0)  # due at 6.0
        f = ob.enqueue(make_note("f"), "s", now=1.0)
        ob.mark_failed(f, "fatal", now=1.0)
        done = ob.enqueue(make_note("done"), "s", now=1.0)
        ob.mark_delivered(done, Receipt(id="done"), now=1.0)

        assert ob.due(now=2.0) == []
        count = ob.retry_now(now=100.0)
        assert count == 2
        due = ob.due(now=100.0)
        assert [e.id for e in due] == [p, f]
        assert all(e.status == "pending" for e in due)
        # attempts are kept across manual retry
        assert ob.get(p).attempts == 1
        assert ob.get(f).attempts == 1
        assert ob.get(done).status == "delivered"

        # Failed again -> retry a single id
        ob.mark_failed(f, "fatal again", now=101.0)
        assert ob.retry_now(f, now=200.0) == 1
        assert ob.get(f).status == "pending"
        assert ob.get(f).next_attempt_at == 200.0
        assert ob.retry_now(done, now=200.0) == 0
        assert ob.retry_now(999999, now=200.0) == 0
        assert ob.get(done).status == "delivered"


def test_counts_and_get_missing(tmp_path):
    with Outbox(tmp_path / "outbox.db") as ob:
        assert ob.counts() == {"pending": 0, "delivered": 0, "failed": 0}
        assert ob.get(123) is None
        a = ob.enqueue(make_note("a"), "s", now=1.0)
        b = ob.enqueue(make_note("b"), "s", now=1.0)
        c = ob.enqueue(make_note("c"), "s", now=1.0)
        ob.mark_delivered(a, {"id": "a"}, now=2.0)
        ob.mark_failed(b, "bad", now=2.0)
        assert ob.get(a).receipt == {"id": "a", "path": None, "url": None}
        assert ob.counts() == {"pending": 1, "delivered": 1, "failed": 1}
        assert ob.get(c).status == "pending"


def test_persistence_across_reopen(tmp_path):
    db = tmp_path / "state" / "outbox.db"
    note = make_note(note_id="note-persist", text="persisted")
    ob = Outbox(db, backoff_s=(30,))
    eid = ob.enqueue(note, "markdown", now=100.0)
    ob.mark_retryable(eid, "sink down", now=100.0)  # due 130
    ob.close()

    with Outbox(db, backoff_s=(30,)) as reopened:
        entry = reopened.get(eid)
        assert entry is not None
        assert entry.note() == note
        assert entry.status == "pending"
        assert entry.attempts == 1
        assert entry.next_attempt_at == 130.0
        assert entry.last_error == "sink down"
        assert reopened.due(now=129.0) == []
        assert [e.id for e in reopened.due(now=130.0)] == [eid]
        reopened.mark_delivered(eid, Receipt(id="r", path="/tmp/daily.md"), now=131.0)

    with Outbox(db) as again:
        entry = again.get(eid)
        assert entry.status == "delivered"
        assert entry.receipt == {"id": "r", "path": "/tmp/daily.md", "url": None}
        assert entry.note().text == "persisted"


def test_closed_outbox_raises(tmp_path):
    ob = Outbox(tmp_path / "outbox.db")
    ob.close()
    ob.close()  # idempotent
    with pytest.raises(RuntimeError):
        ob.counts()


def test_thread_safe_concurrent_enqueue(tmp_path):
    with Outbox(tmp_path / "outbox.db") as ob:
        errors: list[Exception] = []

        def worker(tid: int) -> None:
            try:
                for i in range(10):
                    ob.enqueue(make_note(f"t{tid}-{i}"), "markdown")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        assert errors == []
        assert len(ob.list()) == 80
        assert ob.counts()["pending"] == 80
        # Concurrent duplicate enqueue of the same note stays one row.
        dups: list[int] = []

        def dup_worker() -> None:
            try:
                dups.append(ob.enqueue(make_note("same-note"), "markdown"))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        dup_threads = [threading.Thread(target=dup_worker) for _ in range(8)]
        for t in dup_threads:
            t.start()
        for t in dup_threads:
            t.join(timeout=5.0)
        assert len(set(dups)) == 1
        assert len([e for e in ob.list() if e.note_id == "same-note"]) == 1
