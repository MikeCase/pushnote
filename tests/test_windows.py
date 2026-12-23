"""Windows-backend tests (runnable on Linux by patching paths.is_windows)."""

from __future__ import annotations

import logging
import socket
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from pushnote import (
    config as config_mod,
    context as context_mod,
    focus,
    ipc,
    notifier as notifier_mod,
    paths,
    probe,
)
from pushnote.audio import (
    AudioRecorder,
    PwRecordRecorder,
    SoundDeviceRecorder,
    resolve_input_device,
)
from pushnote.config import AudioConfig, Config, PreviewConfig, config_to_dict
from pushnote.config import validate_config_dict, default_keep_dir
from pushnote.context import Context
from pushnote.daemon import Daemon
from pushnote.notifier import Notifier, PreviewResult, resolve_overlay_bin
from pushnote.sinks import SinkError
from pushnote.sinks import command as command_mod
from pushnote.sinks.command import CommandSink


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(paths, "is_windows", lambda: True)
    return monkeypatch


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


# ---------------------------------------------------------------------------
# paths / config defaults
# ---------------------------------------------------------------------------


def test_windows_default_paths(win, tmp_path):
    appdata = tmp_path / "Roaming"
    local = tmp_path / "Local"
    win.setenv("APPDATA", str(appdata))
    win.setenv("LOCALAPPDATA", str(local))
    win.setenv("HOME", str(tmp_path / "home"))
    for name in (
        "PUSHNOTE_CONFIG",
        "PUSHNOTE_RUNTIME_DIR",
        "PUSHNOTE_STATE_DIR",
        "PUSHNOTE_PLUGINS_DIR",
        "XDG_CONFIG_HOME",
        "XDG_RUNTIME_DIR",
        "XDG_STATE_HOME",
    ):
        win.delenv(name, raising=False)

    assert paths.config_path() == appdata / "pushnote" / "config.toml"
    assert paths.plugins_dir() == appdata / "pushnote" / "plugins"
    assert paths.runtime_base() == local / "pushnote" / "run"
    assert paths.socket_path() == local / "pushnote" / "run" / "pushnote.sock"
    assert paths.recording_dir() == local / "pushnote" / "run" / "pushnote"
    assert paths.state_dir() == local / "pushnote" / "state"


def test_windows_paths_fallback_without_appdata(win, tmp_path):
    home = tmp_path / "home"
    win.setenv("HOME", str(home))
    for name in (
        "APPDATA",
        "LOCALAPPDATA",
        "PUSHNOTE_CONFIG",
        "PUSHNOTE_RUNTIME_DIR",
        "PUSHNOTE_STATE_DIR",
        "PUSHNOTE_PLUGINS_DIR",
    ):
        win.delenv(name, raising=False)

    assert (
        paths.config_path() == home / "AppData" / "Roaming" / "pushnote" / "config.toml"
    )
    assert paths.plugins_dir() == home / "AppData" / "Roaming" / "pushnote" / "plugins"
    assert paths.runtime_base() == home / "AppData" / "Local" / "pushnote" / "run"
    assert paths.state_dir() == home / "AppData" / "Local" / "pushnote" / "state"


def test_windows_env_overrides(win, tmp_path):
    win.setenv("APPDATA", str(tmp_path / "Roaming"))
    win.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    win.setenv("PUSHNOTE_CONFIG", "%LOCALAPPDATA%/pushnote/custom.toml")
    win.setenv("PUSHNOTE_PLUGINS_DIR", str(tmp_path / "plugins"))
    win.setenv("PUSHNOTE_RUNTIME_DIR", str(tmp_path / "run"))
    win.setenv("PUSHNOTE_STATE_DIR", str(tmp_path / "state"))

    assert paths.config_path() == tmp_path / "Local" / "pushnote" / "custom.toml"
    assert paths.plugins_dir() == tmp_path / "plugins"
    assert paths.runtime_base() == tmp_path / "run"
    assert paths.recording_dir() == tmp_path / "run" / "pushnote"
    assert paths.state_dir() == tmp_path / "state"


def test_expand_path_percent_vars_and_tilde(win, tmp_path):
    local = tmp_path / "Local"
    home = tmp_path / "home"
    win.setenv("LOCALAPPDATA", str(local))
    win.setenv("HOME", str(home))

    assert (
        paths.expand_path("%LOCALAPPDATA%/pushnote/audio")
        == local / "pushnote" / "audio"
    )
    assert paths.expand_path("~/kept") == home / "kept"
    assert paths.expand_path(str(tmp_path / "abs")) == tmp_path / "abs"
    # Unknown variables are left intact.
    assert "%PUSHNOTE_MISSING%" in str(paths.expand_path("%PUSHNOTE_MISSING%/x"))


def test_default_keep_dir_is_platform_specific(win, monkeypatch):
    assert default_keep_dir() == "%LOCALAPPDATA%/pushnote/audio"
    assert AudioConfig().keep_dir == "%LOCALAPPDATA%/pushnote/audio"
    cfg = Config()
    assert config_to_dict(cfg)["audio"]["keep_dir"] == "%LOCALAPPDATA%/pushnote/audio"
    validated = validate_config_dict(config_to_dict(cfg))
    assert validated.audio.keep_dir == "%LOCALAPPDATA%/pushnote/audio"

    # Existing configs without audio.keep_dir pick up the new default.
    win.setattr(paths, "is_windows", lambda: False)
    assert default_keep_dir() == "~/.local/share/pushnote/audio"
    assert AudioConfig().keep_dir == "~/.local/share/pushnote/audio"


def test_existing_config_without_keep_dir_gets_windows_default(win, tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[audio]\nsource = "mic"\n', encoding="utf-8")
    cfg = config_mod.load_config(cfg_path)
    assert cfg.audio.keep_dir == "%LOCALAPPDATA%/pushnote/audio"


# ---------------------------------------------------------------------------
# IPC TCP transport
# ---------------------------------------------------------------------------


def test_ipc_port_default_and_env(win, monkeypatch):
    monkeypatch.delenv("PUSHNOTE_IPC_PORT", raising=False)
    assert paths.DEFAULT_IPC_PORT == 3946
    assert paths.ipc_port() == 3946
    monkeypatch.setenv("PUSHNOTE_IPC_PORT", "4567")
    assert paths.ipc_port() == 4567
    assert paths.ipc_port({"PUSHNOTE_IPC_PORT": "1234"}) == 1234
    assert paths.ipc_port({"PUSHNOTE_IPC_PORT": "nope"}) == 3946
    assert paths.ipc_port({"PUSHNOTE_IPC_PORT": "70000"}) == 3946
    assert paths.ipc_port({"PUSHNOTE_IPC_PORT": "0"}) == 3946
    assert paths.ipc_port({}) == 3946


def test_describe_endpoint_posix_and_windows(win, monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "is_windows", lambda: False)
    sock = tmp_path / "run" / "pushnote.sock"
    assert ipc.describe_endpoint(socket_file=sock) == str(sock)

    monkeypatch.setattr(paths, "is_windows", lambda: True)
    assert ipc.describe_endpoint(port=4567) == "tcp 127.0.0.1:4567"
    monkeypatch.setenv("PUSHNOTE_IPC_PORT", "4568")
    assert ipc.describe_endpoint() == "tcp 127.0.0.1:4568"


class FakeStt:
    def warm(self):
        return True


class FakeNotifier:
    def popup(self, *args, **kwargs):
        pass

    def recording_indicator(self):
        pass

    def edit(self, *args, **kwargs):
        return PreviewResult("save", "")


def _make_tcp_daemon(tmp_path, *, port=None):
    cfg = Config(path=tmp_path / "config.toml")
    return Daemon(
        cfg,
        audio=object(),
        stt=FakeStt(),
        notifier=FakeNotifier(),
        snapshotter=lambda: Context(repo="pushnote"),
        ipc_port=port,
        runtime_dir=tmp_path / "run",
        state_dir=tmp_path / "state",
    )


def test_tcp_daemon_roundtrip_and_endpoint(win, tmp_path):
    port = _free_port()
    daemon = _make_tcp_daemon(tmp_path, port=port)
    daemon.start_background()
    try:
        assert daemon.endpoint == f"tcp 127.0.0.1:{port}"
        assert ipc.request("ping", port=port, timeout=2.0) == {"ok": True, "pong": True}
        status = ipc.request("status", port=port, timeout=2.0)
        assert status["ok"] is True
        assert status["state"] == "idle"
        # socket_file is ignored on Windows; the transport is TCP.
        assert (
            ipc.request("ping", socket_file=tmp_path / "ignored.sock", port=port)[
                "pong"
            ]
            is True
        )
    finally:
        daemon.stop()
    assert not (tmp_path / "run" / "pushnote.sock").exists()


def test_tcp_daemon_uses_env_port(win, tmp_path, monkeypatch):
    port = _free_port()
    monkeypatch.setenv("PUSHNOTE_IPC_PORT", str(port))
    daemon = _make_tcp_daemon(tmp_path)
    assert daemon.ipc_port == port
    daemon.start_background()
    try:
        assert ipc.request("status", timeout=2.0)["ok"] is True
    finally:
        daemon.stop()


def test_tcp_bind_conflict_is_clear(win, tmp_path):
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    daemon = _make_tcp_daemon(tmp_path, port=port)
    try:
        with pytest.raises(OSError) as excinfo:
            daemon.bind()
        message = str(excinfo.value)
        assert f"cannot listen on tcp 127.0.0.1:{port}" in message
        assert "PUSHNOTE_IPC_PORT" in message
    finally:
        daemon.stop()
        holder.close()


def test_tcp_client_reports_daemon_not_running(win):
    port = _free_port()
    with pytest.raises(ipc.IpcError) as excinfo:
        ipc.request("status", port=port, timeout=0.5)
    message = str(excinfo.value)
    assert "daemon not running" in message
    assert f"tcp 127.0.0.1:{port}" in message


# ---------------------------------------------------------------------------
# audio: device selection + sounddevice recorder
# ---------------------------------------------------------------------------


DEVICES = [
    {"name": "Speakers", "max_input_channels": 0, "max_output_channels": 2},
    {"name": "Microphone (USB)", "max_input_channels": 1, "max_output_channels": 0},
    {"name": "Stereo Mix", "max_input_channels": 2, "max_output_channels": 0},
]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("", (None, None)),
        ("1", (1, None)),
        ("2", (2, None)),
        ("usb", (1, None)),
        ("MICROPHONE", (1, None)),
        ("stereo", (2, None)),
        ("Stereo Mix", (2, None)),
    ],
)
def test_resolve_input_device_success(source, expected):
    assert resolve_input_device(DEVICES, source) == expected


def test_resolve_input_device_errors():
    device, error = resolve_input_device(DEVICES, "0")
    assert device is None and "not an input device" in error
    device, error = resolve_input_device(DEVICES, "9")
    assert device is None and "out of range" in error
    device, error = resolve_input_device(DEVICES, "nope")
    assert device is None and "not found" in error and "Microphone (USB)" in error
    assert resolve_input_device([], "") == (None, "no input device found")
    output_only = [DEVICES[0]]
    assert resolve_input_device(output_only, "") == (None, "no input device found")
    assert resolve_input_device(output_only, "1")[1] == "no input device found"


class FakeStream:
    def __init__(self, chunks, *, sleep=0.01, read_error=None):
        self.chunks = list(chunks)
        self.sleep = sleep
        self.read_error = read_error
        self.started = False
        self.stopped = False
        self.closed = False
        self.reads = 0

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True

    def read(self, frames):
        self.reads += 1
        if self.read_error is not None:
            raise self.read_error
        if self.sleep:
            time.sleep(self.sleep)
        if self.chunks:
            data = self.chunks.pop(0)
        else:
            data = np.zeros((frames, 1), dtype=np.int16)
        return data, False


class FakeSD:
    PortAudioError = RuntimeError

    def __init__(
        self,
        devices=None,
        chunks=None,
        *,
        open_error=None,
        query_error=None,
        read_error=None,
        sleep=0.01,
        default_input=None,
        default_error=None,
    ):
        self.devices = DEVICES if devices is None else devices
        self.chunks = chunks or []
        self.open_error = open_error
        self.query_error = query_error
        self.read_error = read_error
        self.sleep = sleep
        self.default_input = default_input or {"name": "Default Mic"}
        self.default_error = default_error
        self.opened: list[dict] = []
        self.streams: list[FakeStream] = []

    def query_devices(self, kind=None):
        if kind == "input":
            if self.default_error is not None:
                raise self.default_error
            return self.default_input
        if self.query_error is not None:
            raise self.query_error
        return self.devices

    def InputStream(self, **kwargs):
        if self.open_error is not None:
            raise self.open_error
        self.opened.append(kwargs)
        stream = FakeStream(self.chunks, sleep=self.sleep, read_error=self.read_error)
        self.streams.append(stream)
        return stream


def _loud(n=3):
    return [np.full((1600, 1), 2000, dtype=np.int16) for _ in range(n)]


def _cfg(**overrides):
    values = dict(
        source="",
        speech_threshold=350,
        silence_hold_ms=30,
        max_seconds=1.0,
        keep_audio=False,
        startup_skip_s=0.0,
    )
    values.update(overrides)
    return AudioConfig(**values)


def test_audio_recorder_selects_platform_backend(win, tmp_path, monkeypatch):
    rec = AudioRecorder(AudioConfig(), tmp_path)
    assert isinstance(rec.backend, SoundDeviceRecorder)
    assert (
        "--target=fake" in AudioRecorder(AudioConfig(source="fake"), tmp_path).command()
    )

    monkeypatch.setattr(paths, "is_windows", lambda: False)
    rec2 = AudioRecorder(AudioConfig(), tmp_path)
    assert isinstance(rec2.backend, PwRecordRecorder)


def test_audio_recorder_accepts_injected_backend(tmp_path):
    marker = object()

    class Backend:
        def record(self, stop_event, cancel_event=None):
            return marker

    rec = AudioRecorder(AudioConfig(), tmp_path, backend=Backend())
    assert rec.record(threading.Event()) is marker


def test_sounddevice_record_speech_writes_wav(tmp_path):
    sd = FakeSD(chunks=_loud(3))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    result = rec.record(threading.Event(), threading.Event())

    assert result is not None
    assert result.path.is_file()
    assert result.peak == 2000
    assert result.duration_s >= 0.3
    with wave.open(str(result.path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16000
        assert wav.getnframes() == round(result.duration_s * 16000)
    assert sd.opened == [
        {
            "samplerate": 16000,
            "channels": 1,
            "dtype": "int16",
            "blocksize": 1600,
            "device": None,
        }
    ]
    stream = sd.streams[0]
    assert stream.started and stream.stopped and stream.closed


@pytest.mark.parametrize(("source", "device_index"), [("2", 2), ("usb", 1)])
def test_sounddevice_record_uses_configured_source(tmp_path, source, device_index):
    sd = FakeSD(chunks=_loud(2))
    rec = SoundDeviceRecorder(_cfg(source=source), tmp_path / "run", sd=sd)
    result = rec.record(threading.Event(), threading.Event())
    assert result is not None
    assert sd.opened[0]["device"] == device_index


def test_sounddevice_record_unknown_source_logs_and_skips_stream(tmp_path, caplog):
    sd = FakeSD(chunks=_loud(2))
    rec = SoundDeviceRecorder(_cfg(source="no-such-mic"), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.WARNING):
        assert rec.record(threading.Event()) is None
    assert sd.opened == []
    assert any("no-such-mic" in r.getMessage() for r in caplog.records)
    assert not (tmp_path / "run").exists()


def test_sounddevice_record_no_input_devices_logs(tmp_path, caplog):
    sd = FakeSD(devices=[DEVICES[0]], chunks=_loud(2))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.WARNING):
        assert rec.record(threading.Event()) is None
    assert any("no input device found" in r.getMessage() for r in caplog.records)
    assert sd.opened == []


def test_sounddevice_record_open_error_returns_none(tmp_path, caplog):
    sd = FakeSD(open_error=RuntimeError("PortAudioError: device busy"))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.WARNING):
        assert rec.record(threading.Event()) is None
    assert any(
        "failed to open audio input device" in r.getMessage() for r in caplog.records
    )


def test_sounddevice_record_query_error_returns_none(tmp_path, caplog):
    sd = FakeSD(query_error=RuntimeError("PortAudio exploded"))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.WARNING):
        assert rec.record(threading.Event()) is None
    assert any("could not query audio" in r.getMessage() for r in caplog.records)


def test_sounddevice_record_import_failure_returns_none(tmp_path, caplog, monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run")
    with caplog.at_level(logging.WARNING):
        assert rec.record(threading.Event()) is None
    assert any("sounddevice is unavailable" in r.getMessage() for r in caplog.records)


def test_sounddevice_record_silence_returns_none(tmp_path, caplog):
    sd = FakeSD(chunks=[], sleep=0.005)
    rec = SoundDeviceRecorder(
        _cfg(max_seconds=0.05, silence_hold_ms=1000), tmp_path / "run", sd=sd
    )
    with caplog.at_level(logging.INFO):
        assert rec.record(threading.Event()) is None
    assert any("no speech detected" in r.getMessage() for r in caplog.records)
    assert not (tmp_path / "run").exists()
    stream = sd.streams[0]
    assert stream.stopped and stream.closed


def test_sounddevice_record_cancel_stops_and_returns_none(tmp_path):
    sd = FakeSD(chunks=_loud(100), sleep=0.01)
    rec = SoundDeviceRecorder(
        _cfg(max_seconds=5.0, silence_hold_ms=10_000), tmp_path / "run", sd=sd
    )
    cancel = threading.Event()
    timer = threading.Timer(0.03, cancel.set)
    timer.start()
    started = time.monotonic()
    try:
        assert rec.record(threading.Event(), cancel) is None
    finally:
        timer.cancel()
    assert time.monotonic() - started < 1.5
    assert sd.streams[0].stopped and sd.streams[0].closed
    assert not (tmp_path / "run").exists()


def test_sounddevice_record_stop_event_returns_none(tmp_path):
    sd = FakeSD(chunks=_loud(5))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    stop = threading.Event()
    stop.set()
    assert rec.record(stop) is None
    assert sd.opened
    assert sd.streams[0].reads == 0
    assert sd.streams[0].closed


def test_sounddevice_record_max_seconds(tmp_path, caplog):
    sd = FakeSD(chunks=_loud(200), sleep=0.005)
    rec = SoundDeviceRecorder(
        _cfg(max_seconds=0.05, silence_hold_ms=10_000), tmp_path / "run", sd=sd
    )
    with caplog.at_level(logging.INFO):
        result = rec.record(threading.Event())
    assert result is not None
    assert any("max_seconds" in r.getMessage() for r in caplog.records)


def test_sounddevice_record_read_error_returns_none(tmp_path, caplog):
    sd = FakeSD(chunks=_loud(2), read_error=RuntimeError("stream overflow"))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.WARNING):
        assert rec.record(threading.Event()) is None
    assert any("audio input read failed" in r.getMessage() for r in caplog.records)


def test_sounddevice_accepts_bytes_and_plain_ndarray(tmp_path):
    loud_bytes = np.full(1600 * 2, 2000, dtype="<i2").tobytes()
    sd = FakeSD(chunks=[bytearray(loud_bytes), loud_bytes])
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=0.05), tmp_path / "run", sd=sd
    )
    result = rec.record(threading.Event())
    assert result is not None
    assert result.peak == 2000


# ---------------------------------------------------------------------------
# probe: sounddevice device discovery
# ---------------------------------------------------------------------------


def test_parse_sounddevice_devices():
    sources = probe.parse_sounddevice_devices(DEVICES)
    assert sources == [
        {"id": "1", "label": "Microphone (USB)"},
        {"id": "2", "label": "Stereo Mix"},
    ]
    with_cfg = probe.parse_sounddevice_devices(DEVICES, "custom-source")
    assert with_cfg[-1] == {"id": "custom-source", "label": "custom-source"}
    existing = probe.parse_sounddevice_devices(DEVICES, "1")
    assert [s["id"] for s in existing].count("1") == 1
    assert probe.parse_sounddevice_devices([], "cfg") == [{"id": "cfg", "label": "cfg"}]
    assert probe.parse_sounddevice_devices([{"max_input_channels": 1}], "") == [
        {"id": "0", "label": "Input 0"}
    ]


def test_list_audio_sources_windows_uses_sounddevice(win, monkeypatch):
    sd = FakeSD()
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    assert probe.list_audio_sources("") == [
        {"id": "1", "label": "Microphone (USB)"},
        {"id": "2", "label": "Stereo Mix"},
    ]
    assert probe.list_audio_sources("custom")[-1]["id"] == "custom"
    monkeypatch.setattr(
        probe,
        "_sounddevice_module",
        lambda: (_ for _ in ()).throw(RuntimeError("no sd")),
    )
    assert probe.list_audio_sources("configured") == [
        {"id": "configured", "label": "configured"}
    ]


def test_default_input_name_windows(win, monkeypatch):
    sd = FakeSD(default_input={"name": " USB Mic "})
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    assert probe.default_input_name() == "USB Mic"

    sd2 = FakeSD(default_error=RuntimeError("no default"))
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd2)
    assert probe.default_input_name() == ""


# ---------------------------------------------------------------------------
# context: Windows window/terminal/browser helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exe", "expected"),
    [
        (
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            "brave",
        ),
        (r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", "msedge"),
        (r"C:\Windows\System32\WindowsTerminal.exe", "windowsterminal"),
        ("cmd.exe", "cmd"),
        ("C:/Tools/Code.exe", "code"),
        ("C:/x/notepad", "notepad"),
        ("", ""),
        (None, ""),
    ],
)
def test_windows_app_name(exe, expected):
    assert context_mod.windows_app_name(exe) == expected


def test_normalize_windows_window():
    info = context_mod.normalize_windows_window(
        " cli.py - pushnote - Visual Studio Code ",
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        4321,
    )
    assert info == {
        "title": "cli.py - pushnote - Visual Studio Code",
        "app": "code",
        "_win_pid": 4321,
        "_win_exe": r"C:\Program Files\Microsoft VS Code\Code.exe",
    }
    assert context_mod.normalize_windows_window("", "", None) == {}
    assert context_mod.normalize_windows_window("t", "", "bad") == {"title": "t"}


def test_windows_window_provider_uses_active_window(win, monkeypatch):
    monkeypatch.setattr(
        context_mod,
        "get_windows_active_window",
        lambda: {
            "title": "cli.py - pushnote - Visual Studio Code",
            "exe": r"C:\Program Files\Microsoft VS Code\Code.exe",
            "pid": 4321,
        },
    )
    out = context_mod.window_provider({})
    assert out["app"] == "code"
    assert out["title"] == "cli.py - pushnote - Visual Studio Code"
    assert out["_win_pid"] == 4321

    monkeypatch.setattr(context_mod, "get_windows_active_window", lambda: {})
    assert context_mod.window_provider({}) == {}


def test_windows_app_provider_extracts_filename(win):
    assert context_mod.app_provider(
        {"app": "code", "title": "client.py - pushnote - Visual Studio Code"}
    ) == {"file": "client.py"}
    assert context_mod.app_provider(
        {"app": "notepad", "title": "notes.txt - Notepad"}
    ) == {"file": "notes.txt"}
    assert context_mod.app_provider({"app": "notepad", "title": "Notepad"}) == {}
    assert context_mod.app_provider({"app": "windowsterminal", "title": "x.py"}) == {}
    assert context_mod.app_provider({"app": "cmd", "title": "cmd.exe"}) == {}


def test_windows_terminal_provider(win, monkeypatch):
    calls = []
    monkeypatch.setattr(
        context_mod,
        "windows_process_cwd",
        lambda pid, prefer_shell=False: (
            calls.append((pid, prefer_shell)) or r"C:\Users\me\repo"
        ),
    )
    assert context_mod.terminal_provider(
        {"app": "windowsterminal", "_win_pid": 77}
    ) == {"cwd": r"C:\Users\me\repo"}
    assert calls == [(77, True)]
    assert context_mod.terminal_provider({"app": "code", "_win_pid": 77}) == {}
    monkeypatch.setattr(
        context_mod, "windows_process_cwd", lambda pid, prefer_shell=False: ""
    )
    assert context_mod.terminal_provider({"app": "cmd", "_win_pid": 77}) == {}


class _FakeProc:
    def __init__(self, name, cwd="", children=None, id=123):
        self._name = name
        self._cwd = cwd
        self._children = children or []
        self.pid = id

    def name(self):
        return self._name

    def cwd(self):
        if isinstance(self._cwd, Exception):
            raise self._cwd
        return self._cwd

    def children(self, recursive=False):
        return list(self._children)


class _FakePsutil:
    def __init__(self, proc):
        self._proc = proc

    def Process(self, pid):
        if pid != self._proc.pid:
            raise RuntimeError(f"no such process {pid}")
        return self._proc


def test_windows_process_cwd_prefers_shell_descendant():
    shell = _FakeProc("pwsh.exe", r"C:\Users\me\repo", id=3)
    conhost = _FakeProc("conhost.exe", r"C:\Windows\System32", id=2)
    terminal = _FakeProc(
        "WindowsTerminal.exe", r"C:\Program Files\WindowsApps", [conhost, shell], id=1
    )
    assert (
        context_mod.windows_process_cwd(
            1, prefer_shell=True, psutil_module=_FakePsutil(terminal)
        )
        == r"C:\Users\me\repo"
    )


def test_windows_process_cwd_fallbacks():
    ping = _FakeProc("PING.EXE", r"C:\repo", id=2)
    cmd = _FakeProc("cmd.exe", r"C:\other", [ping], id=1)
    assert (
        context_mod.windows_process_cwd(
            1, prefer_shell=True, psutil_module=_FakePsutil(cmd)
        )
        == r"C:\repo"
    )
    # No descendants: cmd's own cwd is used, but system dirs are ignored.
    solo = _FakeProc("cmd.exe", r"C:\repo", id=5)
    assert (
        context_mod.windows_process_cwd(
            5, prefer_shell=True, psutil_module=_FakePsutil(solo)
        )
        == r"C:\repo"
    )
    system = _FakeProc("WindowsTerminal.exe", r"C:\Windows\System32", id=6)
    assert (
        context_mod.windows_process_cwd(
            6, prefer_shell=True, psutil_module=_FakePsutil(system)
        )
        == ""
    )
    # Non-shell / non-terminal: own cwd.
    assert (
        context_mod.windows_process_cwd(
            6, prefer_shell=False, psutil_module=_FakePsutil(system)
        )
        == r"C:\Windows\System32"
    )
    # Process cwd errors are swallowed.
    broken = _FakeProc("code.exe", PermissionError("denied"), id=7)
    assert context_mod.windows_process_cwd(7, psutil_module=_FakePsutil(broken)) == ""
    assert context_mod.windows_process_cwd(999, psutil_module=_FakePsutil(broken)) == ""
    assert context_mod.windows_process_cwd(0) == ""
    assert context_mod.windows_process_cwd("bad") == ""


@pytest.mark.parametrize(
    "data",
    [
        {"app": "msedge"},
        {"app": "brave"},
        {"app": "brave-browser"},
        {"app": "chrome"},
        {"app": "firefox"},
        {"app": "librewolf"},
        {"app": "opera"},
        {"app": "vivaldi"},
        {"title": "Example - Brave"},
        {"title": "Example - Google Chrome"},
        {"title": "Example - Microsoft Edge"},
        {"title": "Example - Mozilla Firefox"},
    ],
)
def test_browser_window_matching_windows_names(data):
    assert context_mod.is_browser_window(data), data


@pytest.mark.parametrize(
    "data",
    [
        {"app": "code", "title": "cli.py - Visual Studio Code"},
        {"app": "windowsterminal", "title": "pwsh"},
        {"app": "explorer"},
        {"app": "notepad", "title": "notes.txt - Notepad"},
        {"app": "pushnote-overlay", "title": "pushnote"},
        {"app": "", "title": ""},
    ],
)
def test_non_browser_windows_windows(data):
    assert not context_mod.is_browser_window(data), data


def test_windows_selection_is_safe_noop(win, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("X11 selection path must not run on Windows")

    monkeypatch.setattr(context_mod, "_read_primary_xlib", boom)
    monkeypatch.setattr(context_mod, "_read_primary_xsel", boom)
    assert context_mod.read_primary_selection() == ""
    assert context_mod.selection_provider({"app": "code"}) == {}
    assert context_mod.selection_provider({"app": "pushnote-overlay"}) == {}
    # Still registered as a default provider.
    assert context_mod.selection_provider in context_mod.DEFAULT_PROVIDERS


def test_windows_take_snapshot_chain(win, monkeypatch):
    monkeypatch.setattr(
        context_mod,
        "get_windows_active_window",
        lambda: {
            "title": "repo - app.py - Visual Studio Code",
            "exe": r"C:\Apps\Code.exe",
            "pid": 500,
        },
    )
    monkeypatch.setattr(
        context_mod, "windows_process_cwd", lambda pid, prefer_shell=False: ""
    )
    ctx = context_mod.take_snapshot()
    assert ctx.app == "code"
    assert ctx.title == "repo - app.py - Visual Studio Code"
    assert ctx.file == "app.py"
    assert ctx.selection == ""
    assert ctx.url == ""
    assert ctx.hostname


def test_windows_snapshot_terminal_git_context(win, monkeypatch, tmp_path):
    import subprocess

    repo = tmp_path / "myrepo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "work"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "init",
        ],
        cwd=repo,
        check=True,
    )
    monkeypatch.setattr(
        context_mod,
        "get_windows_active_window",
        lambda: {
            "title": "pwsh",
            "exe": r"C:\Windows\System32\WindowsTerminal.exe",
            "pid": 10,
        },
    )
    monkeypatch.setattr(
        context_mod,
        "windows_process_cwd",
        lambda pid, prefer_shell=False: str(repo),
    )
    ctx = context_mod.take_snapshot()
    assert ctx.app == "windowsterminal"
    assert ctx.cwd == str(repo)
    assert ctx.repo == "myrepo"
    assert ctx.branch == "work"


# ---------------------------------------------------------------------------
# focus: Windows capture/restore via user32
# ---------------------------------------------------------------------------


def test_parse_window_handle():
    assert focus.parse_window_handle("0x1a2b") == 0x1A2B
    assert focus.parse_window_handle("123") == 0x123
    assert focus.parse_window_handle(0x123) == 0x123
    assert focus.parse_window_handle("0x0") is None
    assert focus.parse_window_handle(0) is None
    assert focus.parse_window_handle(-5) is None
    assert focus.parse_window_handle("") is None
    assert focus.parse_window_handle("not-hex") is None
    assert focus.parse_window_handle(None) is None
    assert focus.parse_window_handle(True) is None


class FakeUser32:
    def __init__(self, hwnd=0x1234, restore=True):
        self.hwnd = hwnd
        self.restore = restore
        self.calls = []

    def GetForegroundWindow(self):
        return self.hwnd

    def ShowWindow(self, hwnd, cmd):
        self.calls.append(("show", hwnd, cmd))
        return 1

    def SetForegroundWindow(self, hwnd):
        self.calls.append(("set", hwnd))
        return 1 if self.restore else 0


def test_windows_focus_capture_restore(win, monkeypatch):
    fake = FakeUser32(hwnd=0x1234)
    monkeypatch.setattr(focus, "_windows_user32", lambda: fake)

    captured = focus.capture_active_window()
    assert captured == "0x1234"
    assert focus.restore_focus(captured) is True
    assert fake.calls == [("show", 0x1234, 9), ("set", 0x1234)]

    assert focus.restore_focus("not-hex") is False
    assert focus.restore_focus(None) is False
    assert focus.activate_window("0x0") is False


def test_windows_focus_failures_are_swallowed(win, monkeypatch):
    assert focus.capture_active_window() is None  # hwnd == 0

    failing = FakeUser32(hwnd=0x1234, restore=False)
    monkeypatch.setattr(focus, "_windows_user32", lambda: failing)
    assert focus.restore_focus("0x1234") is False

    def boom():
        raise OSError("no user32")

    monkeypatch.setattr(focus, "_windows_user32", boom)
    assert focus.capture_active_window() is None
    assert focus.restore_focus("0x1234") is False


# ---------------------------------------------------------------------------
# notifier: Windows overlay binary resolution / no-op popup
# ---------------------------------------------------------------------------


def test_windows_resolve_overlay_bin_search_order(win, tmp_path, monkeypatch):
    local = tmp_path / "Local"
    win.setenv("LOCALAPPDATA", str(local))
    win.delenv("PUSHNOTE_OVERLAY_BIN", raising=False)
    monkeypatch.setattr(notifier_mod, "repo_root", lambda: tmp_path / "repo")
    monkeypatch.setattr(notifier_mod.shutil, "which", lambda name: None)

    installed = local / "Programs" / "pushnote" / "bin" / "pushnote-overlay.exe"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"exe")
    installed.chmod(0o755)
    assert resolve_overlay_bin("") == str(installed)

    installed.unlink()
    rel = tmp_path / "repo" / "overlay" / "target" / "release" / "pushnote-overlay.exe"
    rel.parent.mkdir(parents=True)
    rel.write_bytes(b"exe")
    rel.chmod(0o755)
    assert resolve_overlay_bin("") == str(rel)

    rel.unlink()
    monkeypatch.setattr(
        notifier_mod.shutil,
        "which",
        lambda name: (
            r"C:\Tools\pushnote-overlay.exe" if name == "pushnote-overlay.exe" else None
        ),
    )
    assert resolve_overlay_bin("") == r"C:\Tools\pushnote-overlay.exe"
    monkeypatch.setattr(notifier_mod.shutil, "which", lambda name: None)
    assert resolve_overlay_bin("") is None

    # Explicit/env override wins and does not fall through.
    win.setenv("PUSHNOTE_OVERLAY_BIN", str(tmp_path / "missing.exe"))
    assert resolve_overlay_bin("") is None
    win.setenv("PUSHNOTE_OVERLAY_BIN", str(rel))
    rel.write_bytes(b"exe")
    rel.chmod(0o755)
    assert resolve_overlay_bin("") == str(rel)


def test_windows_notifier_popup_is_safe_noop(win, monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(notifier_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(notifier_mod, "repo_root", lambda: tmp_path / "repo")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    n = Notifier(PreviewConfig(mode="auto", timeout_s=1.0))
    assert n.overlay_bin is None
    assert n.gdbus is None and n.kdialog is None and n.notify_send is None
    with caplog.at_level(logging.DEBUG):
        n.popup("hello", seconds=2)
    assert n.edit("t", "raw") == PreviewResult("save", "raw")
    assert Notifier(PreviewConfig(mode="kdialog")).edit("t", "raw") == PreviewResult(
        "save", "raw"
    )


# ---------------------------------------------------------------------------
# command sink: Windows command-line splitting
# ---------------------------------------------------------------------------


def test_split_windows_command_fallback():
    assert command_mod._split_windows_fallback(
        r'"C:\Program Files\tool.exe" "second arg" plain'
    ) == [r"C:\Program Files\tool.exe", "second arg", "plain"]
    assert command_mod._has_unclosed_quote('echo "unclosed') is True
    assert command_mod._has_unclosed_quote('echo "closed"') is False


def test_command_sink_windows_splitting(win):
    sink = CommandSink(command=r'"C:\Program Files\tool.exe" "second arg"')
    assert sink.argv == [r"C:\Program Files\tool.exe", "second arg"]
    with pytest.raises(SinkError) as excinfo:
        CommandSink(command='echo "unclosed')
    assert excinfo.value.retryable is False
