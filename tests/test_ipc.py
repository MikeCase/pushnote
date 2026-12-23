import json
import threading
import time
from pathlib import Path

import pytest

from pushnote import ipc
from pushnote.audio import Recording
from pushnote.config import AudioConfig, Config, PreviewConfig, STTConfig
from pushnote.context import Context
from pushnote.daemon import Daemon
from pushnote.notifier import PreviewResult
from pushnote.sinks import Receipt, register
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
    def __init__(self, text: str = "fake transcript"):
        self.text = text
        self.prompts: list[str | None] = []
        self.warmed = False

    def warm(self):
        self.warmed = True
        return True

    def transcribe(self, wav_path, prompt=None):
        self.prompts.append(prompt)
        return SttResult(
            text=self.text,
            audio_s=0.5,
            transcribe_s=0.01,
            load_s=0.0,
            device="fake",
            language="en",
            segments=1,
        )


class FakeSink:
    name = "fake"

    def __init__(self):
        self.notes = []

    def add_note(self, note):
        self.notes.append(note)
        return Receipt(id=note.id, path="/tmp/fake-output.md")


@register("other")
class OtherSink:
    name = "other"

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self.notes = []

    def add_note(self, note):
        self.notes.append(note)
        return Receipt(id=note.id, path=f"/tmp/other/{note.id}.md")


class FakeNotifier:
    def __init__(
        self,
        edited: str | None = None,
        should_save: bool = True,
        actions: list[str] | None = None,
        selected_destination: str | None = None,
    ):
        self.popups: list[str] = []
        self.indicators = 0
        self.edits: list[tuple[str, str]] = []
        self.chips: list[list[str] | None] = []
        self.destinations: list[str] = []
        self.destination_options: list[list[tuple[str, str]] | None] = []
        self.default_destinations: list[str | None] = []
        self.edited = edited
        self.should_save = should_save
        self.actions = list(actions) if actions is not None else None
        self.selected_destination = selected_destination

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
        self.edits.append((title, text))
        self.chips.append(chips)
        self.destinations.append(destination)
        self.destination_options.append(destinations)
        self.default_destinations.append(default_destination)

        def result(action: str, edited_text: str) -> PreviewResult:
            return PreviewResult(
                action, edited_text, destination=self.selected_destination
            )

        if self.actions:
            action = self.actions.pop(0)
            if action == "save":
                edited = self.edited if self.edited is not None else text
                return result("save", edited)
            return result(action, "")
        if not self.should_save:
            return result("discard", "")
        edited = self.edited if self.edited is not None else text
        return result("save", edited)


class BlockingNotifier(FakeNotifier):
    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.saw_cancel = threading.Event()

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
        self.edits.append((title, text))
        self.entered.set()
        while cancel_event is not None and not cancel_event.wait(0.01):
            pass
        self.saw_cancel.set()
        return PreviewResult("discard", "")


def make_daemon(
    tmp_path,
    *,
    notifier=None,
    stt_text="fake transcript",
    edited=None,
    cfg=None,
    sink=None,
):
    if cfg is None:
        cfg = Config(
            sink="fake",
            audio=AudioConfig(),
            stt=STTConfig(),
            preview=PreviewConfig(mode="auto", timeout_s=1.0),
        )
        cfg.sinks["fake"] = {
            "type": "fake",
            "label": "Fake",
            "enabled": True,
        }
        if sink is None:
            sink = FakeSink()
    audio = FakeAudio(tmp_path / "fake.wav")
    stt = FakeSTT(stt_text)
    notifier = notifier or FakeNotifier(edited=edited)
    sock = tmp_path / "run" / "pushnote.sock"
    daemon = Daemon(
        cfg,
        audio=audio,
        stt=stt,
        sink=sink,
        notifier=notifier,
        snapshotter=lambda: Context(
            repo="pushnote", branch="main", file="cli.py", app="Code"
        ),
        socket_file=sock,
        runtime_dir=tmp_path / "run",
        state_dir=tmp_path / "state",
    )
    daemon.start_background()
    env = {
        "daemon": daemon,
        "audio": audio,
        "stt": stt,
        "sink": sink,
        "notifier": notifier,
        "sock": sock,
        "state_dir": tmp_path / "state",
    }
    return env


def wait_for(predicate, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def env(tmp_path):
    e = make_daemon(tmp_path)
    try:
        yield e
    finally:
        e["daemon"].stop()


def call(sock, cmd, **kwargs):
    return ipc.request(cmd, socket_file=sock, timeout=2.0, **kwargs)


def test_ipc_round_trip_toggle_transcribe_save_last(env):
    sock = env["sock"]

    status = call(sock, "status")
    assert status["ok"] and status["state"] == "idle"
    assert status["last"] is None

    sinks = call(sock, "sinks")
    assert sinks["ok"] and sinks["configured"] == "fake"
    assert "markdown" in sinks["available"]

    first = call(sock, "toggle")
    assert first["ok"] and first["action"] == "start" and first["state"] == "recording"
    assert env["notifier"].indicators == 1
    assert env["audio"].started.wait(1.0)

    time.sleep(0.35)  # past the 300ms toggle debounce
    second = call(sock, "toggle")
    assert second["ok"] and second["action"] == "stop"

    assert wait_for(lambda: call(sock, "status")["last"] is not None)
    status = call(sock, "status")
    assert status["state"] == "idle"
    assert len(env["sink"].notes) == 1

    note = env["sink"].notes[0]
    assert note.text == "fake transcript"
    assert note.context.repo == "pushnote"
    assert note.context.branch == "main"
    assert note.context.file == "cli.py"
    assert note.context.app == "Code"

    # preview was called with transcript + context-chip title
    assert env["notifier"].edits == [
        (
            "pushnote — repo pushnote · branch main · file cli.py · app Code",
            "fake transcript",
        )
    ]
    assert env["notifier"].chips == [
        ["repo pushnote", "branch main", "file cli.py", "app Code"]
    ]
    assert env["notifier"].destinations == ["Fake"]
    options = env["notifier"].destination_options[0]
    assert options is not None
    assert options[0] == ("fake", "Fake")
    assert ("markdown", "Markdown folder") in options
    assert env["notifier"].default_destinations[0] == "fake"

    last = call(sock, "last")
    assert last["ok"]
    assert last["note"]["text"] == "fake transcript"
    assert last["note"]["where"]["path"] == "/tmp/fake-output.md"
    assert last["note"]["context"]["repo"] == "pushnote"

    saved = json.loads((env["state_dir"] / "last.json").read_text(encoding="utf-8"))
    assert saved["text"] == "fake transcript"
    assert saved["sink"] == "fake"


def test_ipc_routes_note_to_chosen_destination(tmp_path):
    notifier = FakeNotifier(selected_destination="other")
    cfg = Config(
        sink="markdown",
        sinks={
            "markdown": {
                "type": "markdown",
                "label": "Markdown folder",
                "enabled": True,
                "dir": str(tmp_path / "daily"),
            },
            "other": {"type": "other", "label": "Other", "enabled": True},
        },
        audio=AudioConfig(),
        stt=STTConfig(),
        preview=PreviewConfig(mode="auto", timeout_s=1.0),
    )
    e = make_daemon(tmp_path, notifier=notifier, cfg=cfg)
    try:
        sock = e["sock"]
        assert call(sock, "toggle")["action"] == "start"
        assert e["audio"].started.wait(1.0)
        time.sleep(0.35)
        assert call(sock, "toggle")["action"] == "stop"
        assert wait_for(lambda: call(sock, "status")["last"] is not None)

        status = call(sock, "status")
        assert status["last"]["sink"] == "other"
        assert status["outbox"] == {"pending": 0, "delivered": 1, "failed": 0}
        last = call(sock, "last")
        assert last["note"]["sink"] == "other"
        assert last["note"]["where"]["path"].startswith("/tmp/other/")
        saved = json.loads((e["state_dir"] / "last.json").read_text(encoding="utf-8"))
        assert saved["sink"] == "other"

        entries = e["daemon"].outbox.list()
        assert len(entries) == 1
        assert entries[0].sink == "other"
        assert entries[0].status == "delivered"
        other = e["daemon"].router.get("other")
        assert isinstance(other, OtherSink)
        assert len(other.notes) == 1
        assert other.notes[0].text == "fake transcript"
        assert not (tmp_path / "daily").exists()

        options = notifier.destination_options[0]
        assert options == [("markdown", "Markdown folder"), ("other", "Other")]
        assert notifier.default_destinations[0] == "markdown"
    finally:
        e["daemon"].stop()


def test_ipc_invalid_or_missing_destination_falls_back_to_configured(tmp_path):
    for index, selected in enumerate(("not-a-sink", None)):
        notifier = FakeNotifier(selected_destination=selected)
        case = tmp_path / f"case-{index}"
        e = make_daemon(case, notifier=notifier)
        try:
            sock = e["sock"]
            assert call(sock, "toggle")["action"] == "start"
            assert e["audio"].started.wait(1.0)
            time.sleep(0.35)
            assert call(sock, "toggle")["action"] == "stop"
            assert wait_for(lambda: call(sock, "status")["last"] is not None)
            assert len(e["sink"].notes) == 1
            entries = e["daemon"].outbox.list()
            assert len(entries) == 1
            assert entries[0].sink == "fake"
            assert entries[0].status == "delivered"
            assert call(sock, "last")["note"]["sink"] == "fake"
        finally:
            e["daemon"].stop()


def test_ipc_preview_edit_is_saved(tmp_path):
    e = make_daemon(tmp_path, edited="edited text")
    try:
        sock = e["sock"]
        assert call(sock, "toggle")["action"] == "start"
        assert e["audio"].started.wait(1.0)
        time.sleep(0.35)
        assert call(sock, "toggle")["action"] == "stop"
        assert wait_for(lambda: call(sock, "status")["last"] is not None)
        assert e["sink"].notes[0].text == "edited text"
    finally:
        e["daemon"].stop()


def test_ipc_preview_rerecord_restarts_recording(tmp_path):
    notifier = FakeNotifier(actions=["rerecord", "save"], edited="second pass")
    e = make_daemon(tmp_path, notifier=notifier)
    try:
        sock = e["sock"]
        assert call(sock, "toggle")["action"] == "start"
        assert e["audio"].started.wait(1.0)
        time.sleep(0.35)
        assert call(sock, "toggle")["action"] == "stop"

        # rerecord automatically starts a fresh attempt (bypasses debounce)
        assert wait_for(
            lambda: (
                e["audio"].calls == 2 and call(sock, "status")["state"] == "recording"
            )
        )
        assert notifier.indicators == 2
        assert len(notifier.edits) == 1

        time.sleep(0.35)
        assert call(sock, "toggle")["action"] == "stop"
        assert wait_for(lambda: call(sock, "status")["last"] is not None)
        time.sleep(0.1)

        status = call(sock, "status")
        assert status["state"] == "idle"
        assert len(e["sink"].notes) == 1
        assert e["sink"].notes[0].text == "second pass"
        assert len(notifier.edits) == 2
    finally:
        e["daemon"].stop()


def test_ipc_preview_discard_saves_nothing(tmp_path):
    notifier = FakeNotifier(should_save=False)
    e = make_daemon(tmp_path, notifier=notifier)
    try:
        sock = e["sock"]
        assert call(sock, "toggle")["action"] == "start"
        assert e["audio"].started.wait(1.0)
        time.sleep(0.35)
        assert call(sock, "toggle")["action"] == "stop"
        assert wait_for(
            lambda: call(sock, "status")["state"] == "idle" and bool(notifier.edits)
        )
        time.sleep(0.1)
        assert e["sink"].notes == []
        assert call(sock, "last")["note"] is None
        assert call(sock, "status")["state"] == "idle"
    finally:
        e["daemon"].stop()


def test_ipc_toggle_debounce(env):
    sock = env["sock"]
    first = call(sock, "toggle")
    assert first["action"] == "start"
    second = call(sock, "toggle")
    assert second["ok"] and second["action"] == "ignored"
    assert second["state"] == "recording"


def test_ipc_cancel_while_recording(env):
    sock = env["sock"]
    assert call(sock, "toggle")["action"] == "start"
    assert env["audio"].started.wait(1.0)
    resp = call(sock, "cancel")
    assert resp["ok"] and resp["cancelled"] is True and resp["state"] == "idle"
    time.sleep(0.1)
    assert env["sink"].notes == []
    assert call(sock, "status")["state"] == "idle"
    assert call(sock, "last")["note"] is None


def test_ipc_toggle_cancels_during_reviewing(tmp_path):
    notifier = BlockingNotifier()
    e = make_daemon(tmp_path, notifier=notifier)
    try:
        sock = e["sock"]
        assert call(sock, "toggle")["action"] == "start"
        assert e["audio"].started.wait(1.0)
        time.sleep(0.35)
        assert call(sock, "toggle")["action"] == "stop"
        assert notifier.entered.wait(2.0)
        assert call(sock, "status")["state"] == "reviewing"
        time.sleep(0.35)  # past debounce from the stop toggle
        resp = call(sock, "toggle")
        assert resp["ok"] and resp["action"] == "cancel" and resp["state"] == "idle"
        assert notifier.saw_cancel.wait(2.0)
        time.sleep(0.1)
        assert e["sink"].notes == []
        assert call(sock, "last")["note"] is None
    finally:
        e["daemon"].stop()


def test_ipc_rejects_bad_request(env):
    resp = call(env["sock"], "bogus-command")
    assert resp["ok"] is False
    assert "unknown command" in resp["error"]


def test_ipc_client_errors_when_no_daemon(tmp_path):
    with pytest.raises(ipc.IpcError):
        ipc.request("status", socket_file=tmp_path / "missing.sock", timeout=0.5)
