import logging
import sys
import threading
import time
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
from pushnote.notifier import PreviewResult
from pushnote.outbox import Outbox, deserialize_note
from pushnote.sinks import Receipt
from pushnote.stt import SttResult


class FakeAudio:
    def __init__(self, path: Path, payload: bytes = b"RIFF-fake-audio-data"):
        self.path = path
        self.payload = payload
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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(self.payload)
        return Recording(path=self.path, duration_s=0.5, peak=500, rms=100.0)


class FakeSTT:
    def warm(self):
        return True

    def transcribe(self, wav_path, prompt=None):
        return SttResult(
            text="kept audio note",
            audio_s=0.5,
            transcribe_s=0.01,
            load_s=0.0,
            device="fake",
            language="en",
            segments=1,
        )


class FakeNotifier:
    def __init__(self):
        self.popups = []

    def popup(self, message, seconds=5, title="pushnote"):
        self.popups.append(message)

    def recording_indicator(self, hotkey: str = ""):
        pass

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
        return PreviewResult("save", text)


class FakeSink:
    name = "skip"

    def __init__(self):
        self.notes = []

    def add_note(self, note):
        self.notes.append(note)
        return Receipt(id=note.id, path=f"/tmp/{note.id}.md")


def make_daemon(tmp_path, *, keep_audio: bool, keep_dir: str):
    cfg = Config(
        sink="skip",
        audio=AudioConfig(keep_audio=keep_audio, keep_dir=keep_dir),
        stt=STTConfig(),
        preview=PreviewConfig(mode="auto", timeout_s=1.0),
        outbox=OutboxConfig(poll_seconds=60.0, backoff_s=[300.0]),
    )
    cfg.sinks["skip"] = {"type": "skip", "label": "Skip", "enabled": True}
    runtime = tmp_path / "run"
    wav = runtime / "pushnote" / "fake.wav"
    audio = FakeAudio(wav)
    sink = FakeSink()
    notifier = FakeNotifier()
    sock = runtime / "pushnote.sock"
    daemon = Daemon(
        cfg,
        audio=audio,
        stt=FakeSTT(),
        sink=sink,
        notifier=notifier,
        snapshotter=lambda: Context(repo="pushnote"),
        socket_file=sock,
        runtime_dir=runtime,
        state_dir=tmp_path / "state",
        debounce_s=0.01,
    )
    daemon.start_background()
    return {
        "daemon": daemon,
        "audio": audio,
        "wav": wav,
        "sink": sink,
        "notifier": notifier,
        "sock": sock,
        "state_dir": tmp_path / "state",
    }


def call(sock, cmd, **kwargs):
    return ipc.request(cmd, socket_file=sock, timeout=2.0, **kwargs)


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def capture(sock, audio):
    assert call(sock, "toggle")["action"] == "start"
    assert audio.started.wait(1.0)
    time.sleep(0.03)
    assert call(sock, "toggle")["action"] == "stop"
    assert wait_for(lambda: call(sock, "status")["last"] is not None)


def test_keep_audio_true_moves_to_keep_dir_and_records_audio_path(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    keep_dir = home / "kept-audio"
    e = make_daemon(tmp_path, keep_audio=True, keep_dir="~/kept-audio")
    try:
        sock = e["sock"]
        capture(sock, e["audio"])
        note = e["sink"].notes[0]
        stem = f"{note.created_at.strftime('%Y-%m-%d_%H%M%S')}_{note.id[:8]}"
        kept = keep_dir / f"{stem}.wav"

        assert kept.is_file()
        assert kept.read_bytes() == b"RIFF-fake-audio-data"
        assert not e["wav"].exists()
        if sys.platform != "win32":
            assert (keep_dir.stat().st_mode & 0o777) == 0o700
            assert (kept.stat().st_mode & 0o777) == 0o600
        assert kept.name.startswith(note.created_at.strftime("%Y-%m-%d_%H%M%S") + "_")
        assert kept.name.endswith(".wav")

        last = call(sock, "last")["note"]
        assert last["audio_path"] == str(kept)
        saved = __import__("json").loads(
            (e["state_dir"] / "last.json").read_text(encoding="utf-8")
        )
        assert saved["audio_path"] == str(kept)
        entries = e["daemon"].outbox.list()
        assert len(entries) == 1
        assert entries[0].status == "delivered"
        queued = deserialize_note(entries[0].payload)
        assert queued.audio_path == str(kept)
    finally:
        e["daemon"].stop()


def test_keep_audio_false_deletes_runtime_file_and_null_audio_path(tmp_path):
    keep_dir = tmp_path / "not-used"
    e = make_daemon(tmp_path, keep_audio=False, keep_dir=str(keep_dir))
    try:
        sock = e["sock"]
        capture(sock, e["audio"])
        assert not e["wav"].exists()
        assert not keep_dir.exists()
        last = call(sock, "last")["note"]
        assert "audio_path" in last
        assert last["audio_path"] is None
        entries = e["daemon"].outbox.list()
        assert deserialize_note(entries[0].payload).audio_path is None
    finally:
        e["daemon"].stop()


def test_keep_audio_move_failure_falls_back_to_runtime_file(tmp_path, caplog):
    blocked = tmp_path / "blocked"
    blocked.write_text("i am a file, not a directory", encoding="utf-8")
    e = make_daemon(tmp_path, keep_audio=True, keep_dir=str(blocked))
    try:
        sock = e["sock"]
        with caplog.at_level(logging.WARNING):
            capture(sock, e["audio"])
        assert e["wav"].is_file()
        assert e["wav"].read_bytes() == b"RIFF-fake-audio-data"
        last = call(sock, "last")["note"]
        assert last["audio_path"] == str(e["wav"])
        assert any(
            "could not move recording" in rec.getMessage() for rec in caplog.records
        )
    finally:
        e["daemon"].stop()


def test_keep_audio_collision_uses_suffix(tmp_path, monkeypatch):
    # Two notes with same id prefix/time would collide; simulate via direct helper.
    e = make_daemon(tmp_path, keep_audio=True, keep_dir=str(tmp_path / "kept"))
    daemon = e["daemon"]
    try:
        from datetime import datetime

        from pushnote.note import Note

        note = Note(
            id="abcdef1234567890",
            created_at=datetime(2026, 12, 22, 14, 32, 5),
            text="x",
            context=Context(),
        )
        src1 = tmp_path / "one.wav"
        src2 = tmp_path / "two.wav"
        src1.write_bytes(b"one")
        src2.write_bytes(b"two")
        first = daemon._keep_recording(src1, note)
        second = daemon._keep_recording(src2, note)
        assert first is not None and second is not None
        assert Path(first).name == "2026-12-22_143205_abcdef12.wav"
        assert Path(second).name == "2026-12-22_143205_abcdef12-2.wav"
        assert Path(first).read_bytes() == b"one"
        assert Path(second).read_bytes() == b"two"
    finally:
        daemon.stop()
