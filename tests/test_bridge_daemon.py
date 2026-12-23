import http.client
import json
import logging
import socket
import threading
import time
from pathlib import Path

import pytest

from pushnote import ipc
from pushnote.audio import Recording
from pushnote.bridge import BrowserBridge
from pushnote.config import Config, OutboxConfig, PreviewConfig, STTConfig
from pushnote.context import Context
from pushnote.daemon import Daemon
from pushnote.formatter import render_bullet
from pushnote.notifier import PreviewResult
from pushnote.stt import SttResult


class FakeAudio:
    def __init__(self, path: Path):
        self.path = path
        self.started = threading.Event()

    def record(self, stop_event, cancel_event=None):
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
            text="bridge note",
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
        self.chips = []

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
        self.chips.append(chips)
        return PreviewResult("save", text)


class FakeSink:
    name = "skip"

    def __init__(self):
        self.notes = []

    def add_note(self, note):
        from pushnote.sinks import Receipt

        self.notes.append(note)
        return Receipt(id=note.id, path=f"/tmp/{note.id}.md")


def make_daemon(tmp_path, *, bridge, snapshotter=None):
    cfg = Config(
        sink="skip",
        stt=STTConfig(),
        preview=PreviewConfig(mode="auto", timeout_s=1.0),
        outbox=OutboxConfig(poll_seconds=60.0, backoff_s=[300.0]),
    )
    cfg.sinks["skip"] = {"type": "skip", "label": "Skip", "enabled": True}
    audio = FakeAudio(tmp_path / "fake.wav")
    sink = FakeSink()
    notifier = FakeNotifier()
    sock = tmp_path / "run" / "pushnote.sock"
    daemon = Daemon(
        cfg,
        audio=audio,
        stt=FakeSTT(),
        sink=sink,
        notifier=notifier,
        snapshotter=snapshotter,
        socket_file=sock,
        runtime_dir=tmp_path / "run",
        state_dir=tmp_path / "state",
        debounce_s=0.01,
        bridge=bridge,
    )
    daemon.start_background()
    return {
        "daemon": daemon,
        "audio": audio,
        "sink": sink,
        "notifier": notifier,
        "sock": sock,
        "state_dir": tmp_path / "state",
        "bridge": bridge,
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


def post_tab(port, url, title=""):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
    try:
        body = json.dumps({"url": url, "title": title}).encode()
        conn.request(
            "POST",
            "/tab",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Pushnote-Bridge": "1",
            },
        )
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


def capture(sock, audio):
    assert call(sock, "toggle")["action"] == "start"
    assert audio.started.wait(1.0)
    time.sleep(0.03)
    assert call(sock, "toggle")["action"] == "stop"
    assert wait_for(lambda: call(sock, "status")["last"] is not None)


def test_daemon_snapshot_gets_browser_url_and_selection(tmp_path, monkeypatch):
    import pushnote.context as context_mod

    monkeypatch.setattr(context_mod, "_is_windows", lambda: False)
    monkeypatch.setattr(context_mod, "get_active_window_id", lambda: "0x1")
    monkeypatch.setattr(
        context_mod,
        "get_window_props",
        lambda win_id: {
            "title": "Example - Brave",
            "cls": "brave-browser",
            "instance": "brave-browser",
            "app": "brave-browser",
        },
    )
    monkeypatch.setattr(
        context_mod,
        "read_primary_selection",
        lambda timeout=0.3: "selected text\nline two",
    )
    bridge = BrowserBridge(port=0)
    e = make_daemon(tmp_path, bridge=bridge)
    try:
        assert wait_for(lambda: bridge.port > 0 and bridge._server is not None)
        assert post_tab(bridge.port, "https://example.com/page", "Example") == 204
        capture(e["sock"], e["audio"])

        note = e["sink"].notes[0]
        assert note.context.url == "https://example.com/page"
        assert note.context.selection == "selected text\nline two"
        assert note.context.app == "brave-browser"

        chips = e["notifier"].chips[0]
        assert "url example.com/page" in chips
        assert "selection “selected text line two”" in chips

        bullet = render_bullet(note)
        assert "url `https://example.com/page`" in bullet
        assert "  > selected text\n  > line two\n" in bullet

        last = call(e["sock"], "last")["note"]
        assert last["context"]["url"] == "https://example.com/page"
        assert last["context"]["selection"] == "selected text\nline two"
        saved = json.loads((e["state_dir"] / "last.json").read_text(encoding="utf-8"))
        assert saved["context"]["url"] == "https://example.com/page"
        assert saved["context"]["selection"] == "selected text\nline two"
    finally:
        e["daemon"].stop()
        assert bridge._server is None


def test_daemon_non_browser_ignores_bridge_url(tmp_path, monkeypatch):
    import pushnote.context as context_mod

    monkeypatch.setattr(context_mod, "_is_windows", lambda: False)
    monkeypatch.setattr(context_mod, "get_active_window_id", lambda: "0x1")
    monkeypatch.setattr(
        context_mod,
        "get_window_props",
        lambda win_id: {
            "title": "cli.py - pushnote - Code",
            "cls": "Code",
            "instance": "code",
            "app": "Code",
        },
    )
    monkeypatch.setattr(
        context_mod, "read_primary_selection", lambda timeout=0.3: "sel"
    )
    bridge = BrowserBridge(port=0)
    bridge.update("https://old.example/page", "old")
    e = make_daemon(tmp_path, bridge=bridge)
    try:
        capture(e["sock"], e["audio"])
        note = e["sink"].notes[0]
        assert note.context.url == ""
        assert note.context.selection == "sel"
        assert "url " not in " ".join(e["notifier"].chips[0])
    finally:
        e["daemon"].stop()


def test_daemon_continues_when_bridge_port_is_occupied(tmp_path, caplog):
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    bridge = BrowserBridge(port=port)
    try:
        with caplog.at_level(logging.WARNING):
            e = make_daemon(
                tmp_path,
                bridge=bridge,
                snapshotter=lambda: Context(),
            )
        try:
            assert any("bridge disabled" in rec.getMessage() for rec in caplog.records)
            status = call(e["sock"], "status")
            assert status["ok"] is True
            assert status["state"] == "idle"
        finally:
            e["daemon"].stop()
    finally:
        holder.close()
