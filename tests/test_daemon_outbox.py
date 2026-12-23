import time
import threading
from datetime import datetime
from pathlib import Path

import pytest

from pushnote import ipc
from pushnote.audio import Recording
from pushnote.config import (
    AudioConfig,
    Config,
    OutboxConfig,
    PreviewConfig,
    STTConfig,
)
from pushnote.context import Context
from pushnote.daemon import Daemon
from pushnote.note import Note
from pushnote.notifier import PreviewResult
from pushnote.outbox import Outbox
from pushnote.sinks import Receipt, SinkError
from pushnote.stt import SttResult


class FakeAudio:
    def __init__(self, path: Path):
        self.path = path
        self.calls = 0
        self.started = threading.Event()

    def record(self, stop_event, cancel_event=None):
        self.calls += 1
        self.started.set()
        while not stop_event.wait(0.01):
            if cancel_event is not None and cancel_event.is_set():
                return None
        if cancel_event is not None and cancel_event.is_set():
            return None
        return Recording(path=self.path, duration_s=0.5, peak=500, rms=100.0)


class FakeSTT:
    def warm(self):
        return True

    def transcribe(self, wav_path, prompt=None):
        return SttResult(
            text="fake transcript",
            audio_s=0.5,
            transcribe_s=0.01,
            load_s=0.0,
            device="fake",
            language="en",
            segments=1,
        )


class FakeNotifier:
    def __init__(self):
        self.popups: list[str] = []
        self.indicators = 0
        self.edits = 0

    def popup(self, message, seconds=5, title="pushnote"):
        self.popups.append(message)

    def recording_indicator(self, hotkey: str = ""):
        self.indicators += 1

    def edit(
        self,
        title,
        text,
        prompt="",
        cancel_event=None,
        chips=None,
        destination="",
        destinations=None,
        default_destination=None,
    ):
        self.edits += 1
        return PreviewResult("save", text)


class ScriptedSink:
    """Sink returning queued outcomes (Receipt/str 'ok' or exception)."""

    name = "fake"

    def __init__(self, outcomes=None, default="ok"):
        self.outcomes = list(outcomes or [])
        self.default = default
        self.notes: list[Note] = []
        self.calls = 0
        self.started = threading.Event()
        self.release: threading.Event | None = None

    def add_note(self, note: Note) -> Receipt:
        self.calls += 1
        self.started.set()
        if self.release is not None:
            self.release.wait(2.0)
        outcome = self.outcomes.pop(0) if self.outcomes else self.default
        if isinstance(outcome, BaseException):
            raise outcome
        self.notes.append(note)
        if isinstance(outcome, Receipt):
            return outcome
        return Receipt(id=note.id, path=f"/tmp/{note.id}.md")


def make_daemon(
    tmp_path,
    *,
    sink=None,
    sink_name="fake",
    outbox_cfg=None,
    notifier=None,
    start=True,
    debounce_s=0.01,
):
    cfg = Config(
        sink=sink_name,
        audio=AudioConfig(),
        stt=STTConfig(),
        preview=PreviewConfig(mode="auto", timeout_s=1.0),
        outbox=outbox_cfg or OutboxConfig(poll_seconds=60.0, backoff_s=[300.0, 600.0]),
    )
    cfg.sinks[sink_name] = {
        "type": sink_name,
        "label": sink_name.replace("_", " ").title(),
        "enabled": True,
    }
    audio = FakeAudio(tmp_path / "fake.wav")
    stt = FakeSTT()
    notifier = notifier or FakeNotifier()
    sock = tmp_path / "run" / "pushnote.sock"
    kwargs = {
        "audio": audio,
        "stt": stt,
        "notifier": notifier,
        "snapshotter": lambda: Context(repo="pushnote", app="Code"),
        "socket_file": sock,
        "runtime_dir": tmp_path / "run",
        "state_dir": tmp_path / "state",
        "debounce_s": debounce_s,
    }
    if sink is not None:
        kwargs["sink"] = sink
    daemon = Daemon(cfg, **kwargs)
    if start:
        daemon.start_background()
    return {
        "daemon": daemon,
        "audio": audio,
        "sink": sink,
        "notifier": notifier,
        "sock": sock,
        "state_dir": tmp_path / "state",
    }


def call(sock, cmd, **kwargs):
    return ipc.request(cmd, socket_file=sock, timeout=2.0, **kwargs)


def wait_for(predicate, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def trigger_capture(sock, audio):
    first = call(sock, "toggle")
    assert first["ok"] and first["action"] == "start"
    assert audio.started.wait(1.0)
    time.sleep(0.03)
    second = call(sock, "toggle")
    assert second["ok"] and second["action"] == "stop"


def test_retryable_failure_queues_then_retry_delivers(tmp_path):
    sink = ScriptedSink(outcomes=[SinkError("sink down", retryable=True), "ok"])
    notifier = FakeNotifier()
    e = make_daemon(tmp_path, sink=sink, notifier=notifier)
    try:
        sock = e["sock"]
        trigger_capture(sock, e["audio"])

        # First delivery fails retryably: pending, attempts=1, queued toast.
        assert wait_for(lambda: any("queued" in p for p in notifier.popups))
        status = call(sock, "status")
        assert status["state"] == "idle"
        assert status["last"] is None
        assert status["outbox"]["pending"] == 1
        assert status["outbox"]["delivered"] == 0
        entry = e["daemon"].outbox.list()[0]
        assert entry.status == "pending"
        assert entry.attempts == 1
        assert entry.last_error == "sink down"
        assert entry.next_attempt_at > time.time() + 250
        assert sink.notes == []
        assert notifier.popups[-1] == "pushnote: queued — fake unreachable, will retry"

        # Advance past the 300s backoff and process due entries directly.
        delivered = e["daemon"].process_outbox_once(now=time.time() + 301)
        assert delivered == 1
        assert len(sink.notes) == 1
        assert sink.notes[0].text == "fake transcript"
        entry = e["daemon"].outbox.get(entry.id)
        assert entry.status == "delivered"
        assert entry.receipt["path"] == f"/tmp/{sink.notes[0].id}.md"

        status = call(sock, "status")
        assert status["outbox"] == {"pending": 0, "delivered": 1, "failed": 0}
        assert status["last"]["text"] == "fake transcript"
        assert status["last"]["sink"] == "fake"
        assert any("saved →" in p and "(retried)" in p for p in notifier.popups)
    finally:
        e["daemon"].stop()


def test_non_retryable_failure_stays_failed_and_retry_ipc_requeues(tmp_path):
    token_err = SinkError("Anchor: token rejected", retryable=False)
    sink = ScriptedSink(default=token_err)
    notifier = FakeNotifier()
    e = make_daemon(tmp_path, sink=sink, notifier=notifier)
    try:
        sock = e["sock"]
        trigger_capture(sock, e["audio"])

        assert wait_for(lambda: e["daemon"].outbox.counts()["failed"] == 1)
        status = call(sock, "status")
        assert status["outbox"] == {"pending": 0, "delivered": 0, "failed": 1}
        assert status["last"] is None
        entry = e["daemon"].outbox.list()[0]
        assert entry.status == "failed"
        assert entry.attempts == 1
        assert entry.last_error == "Anchor: token rejected"
        assert sink.calls == 1
        assert any("save failed — Anchor: token rejected" in p for p in notifier.popups)

        # Failed entries are not picked up by the automatic due sweep.
        assert e["daemon"].process_outbox_once(now=time.time() + 1_000_000) == 0
        assert sink.calls == 1

        resp = call(sock, "retry")
        assert resp["ok"] and resp["requeued"] == 1
        # Worker wakes and retries once; fails non-retryably again.
        assert wait_for(lambda: sink.calls == 2)
        assert wait_for(
            lambda: (
                e["daemon"].outbox.list()[0].attempts == 2
                and e["daemon"].outbox.counts()["failed"] == 1
            )
        )
        # Explicit id retry also works.
        resp2 = call(sock, "retry", id=entry.id)
        assert resp2["ok"] and resp2["requeued"] == 1
        assert wait_for(lambda: sink.calls == 3)
        assert wait_for(lambda: e["daemon"].outbox.list()[0].attempts == 3)
    finally:
        e["daemon"].stop()


def test_retry_ipc_wakes_worker_for_pending_entry(tmp_path):
    sink = ScriptedSink(outcomes=[SinkError("down", retryable=True), "ok"])
    notifier = FakeNotifier()
    e = make_daemon(tmp_path, sink=sink, notifier=notifier)
    try:
        sock = e["sock"]
        trigger_capture(sock, e["audio"])
        assert wait_for(
            lambda: (
                len(e["daemon"].outbox.list()) == 1
                and e["daemon"].outbox.list()[0].attempts == 1
            )
        )
        entry = e["daemon"].outbox.list()[0]
        assert entry.status == "pending"
        assert entry.attempts == 1

        resp = call(sock, "retry")
        assert resp["ok"] and resp["requeued"] == 1
        # Worker wake delivers immediately without waiting for the 300s backoff.
        assert wait_for(lambda: call(sock, "status")["last"] is not None)
        assert sink.calls == 2
        assert len(sink.notes) == 1
        status = call(sock, "status")
        assert status["outbox"] == {"pending": 0, "delivered": 1, "failed": 0}
        assert any("saved →" in p and "(retried)" in p for p in notifier.popups)
    finally:
        e["daemon"].stop()


def test_pending_entry_from_previous_run_is_delivered_on_startup(tmp_path):
    state_dir = tmp_path / "state"
    note = Note(
        id="persisted-1",
        created_at=datetime(2026, 12, 22, 14, 32),
        text="from previous run",
        context=Context(repo="pushnote"),
    )
    with Outbox(state_dir / "outbox.db") as ob:
        ob.enqueue(note, "fake", now=time.time() - 10)

    sink = ScriptedSink()
    notifier = FakeNotifier()
    e = make_daemon(tmp_path, sink=sink, notifier=notifier)
    try:
        sock = e["sock"]
        assert wait_for(lambda: len(sink.notes) == 1)
        assert sink.notes[0].id == "persisted-1"
        assert sink.notes[0].text == "from previous run"
        assert wait_for(lambda: e["daemon"].outbox.counts()["delivered"] == 1)
        status = call(sock, "status")
        assert status["last"]["text"] == "from previous run"
        assert status["outbox"] == {"pending": 0, "delivered": 1, "failed": 0}
    finally:
        e["daemon"].stop()


def test_unexpected_exception_is_retried(tmp_path):
    sink = ScriptedSink(outcomes=[RuntimeError("boom"), "ok"])
    e = make_daemon(tmp_path, sink=sink, start=False)
    daemon = e["daemon"]
    try:
        note = Note(
            id="generic-1",
            created_at=datetime(2026, 12, 22, 14, 32),
            text="generic failure",
            context=Context(),
        )
        eid = daemon.outbox.enqueue(note, "fake", now=100.0)

        assert daemon.process_outbox_once(now=100.0) == 0
        entry = daemon.outbox.get(eid)
        assert entry.status == "pending"
        assert entry.attempts == 1
        assert "RuntimeError: boom" in entry.last_error
        assert entry.next_attempt_at == 400.0  # 100 + 300 backoff
        assert sink.notes == []

        assert daemon.process_outbox_once(now=400.0) == 1
        assert daemon.outbox.get(eid).status == "delivered"
        assert len(sink.notes) == 1
        assert daemon._last["text"] == "generic failure"
        assert any("saved →" in p and "(retried)" in p for p in e["notifier"].popups)
    finally:
        daemon.stop()


def test_bad_sink_config_fails_non_retryable(tmp_path):
    e = make_daemon(tmp_path, sink=None, sink_name="definitely-unknown", start=False)
    daemon = e["daemon"]
    try:
        note = Note(
            id="bad-sink-1",
            created_at=datetime(2026, 12, 22, 14, 32),
            text="x",
            context=Context(),
        )
        eid = daemon.outbox.enqueue(note, "definitely-unknown", now=100.0)
        assert daemon.process_outbox_once(now=100.0) == 0
        entry = daemon.outbox.get(eid)
        assert entry.status == "failed"
        assert entry.attempts == 1
        assert "unknown sink" in entry.last_error
        assert any("save failed" in p for p in e["notifier"].popups)
    finally:
        daemon.stop()


def test_slow_sink_does_not_block_status_or_state(tmp_path):
    sink = ScriptedSink()
    sink.release = threading.Event()
    e = make_daemon(tmp_path, sink=sink)
    try:
        sock = e["sock"]
        trigger_capture(sock, e["audio"])
        assert sink.started.wait(2.0)
        # Delivery is blocked inside the sink, but IPC/status still answers and
        # the daemon is already idle with the note safely in the outbox.
        status = call(sock, "status")
        assert status["state"] == "idle"
        assert status["outbox"]["pending"] == 1
        assert status["last"] is None
        sink.release.set()
        assert wait_for(lambda: call(sock, "status")["last"] is not None)
        status = call(sock, "status")
        assert status["outbox"] == {"pending": 0, "delivered": 1, "failed": 0}
        assert len(sink.notes) == 1
    finally:
        if sink.release is not None:
            sink.release.set()
        e["daemon"].stop()
