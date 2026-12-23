"""Windows-backend tests (runnable on Linux by patching paths.is_windows)."""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import sysconfig
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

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
    procutil,
    stt as stt_mod,
)
from pushnote.audio import (
    AudioRecorder,
    PwRecordRecorder,
    SoundDeviceRecorder,
    clean_device_name,
    normalize_device_name,
    refresh_devices,
    resample_to_rate,
    resolve_input_device,
)
from pushnote.config import AudioConfig, Config, PreviewConfig, config_to_dict
from pushnote.config import validate_config_dict, default_keep_dir
from pushnote.context import Context
from pushnote.daemon import Daemon
from pushnote.notifier import Notifier, PreviewResult, resolve_overlay_bin
from pushnote.note import Note
from pushnote.sinks import SinkError
from pushnote.sinks import anchor as anchor_mod
from pushnote.sinks import command as command_mod
from pushnote.sinks import notecraft as notecraft_mod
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


def test_windows_default_anchor_token_file(win, tmp_path):
    appdata = tmp_path / "Roaming"
    win.setenv("APPDATA", str(appdata))

    assert anchor_mod.default_token_file() == "%APPDATA%/pushnote/anchor.token"
    expected = appdata / "pushnote" / "anchor.token"
    assert paths.expand_path(anchor_mod.default_token_file()) == expected
    assert anchor_mod.AnchorSink({}).token_file == expected
    assert anchor_mod.AnchorSink().token_file == expected

    win.setattr(paths, "is_windows", lambda: False)
    assert anchor_mod.default_token_file() == "~/.config/pushnote/anchor.token"


def test_existing_config_without_keep_dir_gets_windows_default(win, tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[audio]\nsource = "mic"\n', encoding="utf-8")
    cfg = config_mod.load_config(cfg_path)
    assert cfg.audio.keep_dir == "%LOCALAPPDATA%/pushnote/audio"


def test_windows_preview_modes_meta_and_validation(win, tmp_path):
    assert config_mod.available_preview_modes() == ["overlay", "auto", "none"]

    daemon = _make_tcp_daemon(tmp_path)
    meta = daemon._handle_config_get()["meta"]
    assert meta["preview_modes"] == ["overlay", "auto", "none"]

    payload = config_to_dict(Config())
    for mode in ("overlay", "auto", "none"):
        payload["preview"]["mode"] = mode
        assert validate_config_dict(payload).preview.mode == mode

    payload["preview"]["mode"] = "kdialog"
    with pytest.raises(config_mod.ConfigError) as excinfo:
        validate_config_dict(payload)
    message = str(excinfo.value)
    assert "preview.mode" in message
    assert "overlay, auto, none" in message


def test_posix_preview_modes_include_kdialog(monkeypatch):
    monkeypatch.setattr(paths, "is_windows", lambda: False)
    assert config_mod.available_preview_modes() == [
        "overlay",
        "auto",
        "kdialog",
        "none",
    ]
    payload = config_to_dict(Config())
    payload["preview"]["mode"] = "kdialog"
    assert validate_config_dict(payload).preview.mode == "kdialog"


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

    def recording_indicator(self, hotkey: str = ""):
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

HOSTAPIS = [
    {"name": "MME"},
    {"name": "Windows DirectSound"},
    {"name": "Windows WASAPI"},
    {"name": "Windows WDM-KS"},
]

# Mirrors the Windows 11 test box: MME truncates names at 31 chars and the
# default endpoint is MME (index 1); WASAPI exposes the same physical mic
# untruncated at 48 kHz stereo (index 6).
WINDOWS_HOSTAPIS = [
    {"name": "MME", "default_input_device": 1},
    {"name": "Windows DirectSound", "default_input_device": 4},
    {"name": "Windows WASAPI", "default_input_device": 6},
    {"name": "Windows WDM-KS", "default_input_device": 7},
]
WINDOWS_DEVICES = [
    {
        "name": "Microsoft Sound Mapper - Input",
        "hostapi": 0,
        "max_input_channels": 2,
        "max_output_channels": 0,
        "default_samplerate": 44100.0,
    },
    {
        "name": "Microphone (2- Arctis Nova 3X W",
        "hostapi": 0,
        "max_input_channels": 1,
        "max_output_channels": 0,
        "default_samplerate": 44100.0,
    },
    {
        "name": "Speakers (Realtek)",
        "hostapi": 0,
        "max_input_channels": 0,
        "max_output_channels": 2,
        "default_samplerate": 44100.0,
    },
    {
        "name": "Primary Sound Capture Driver",
        "hostapi": 1,
        "max_input_channels": 2,
        "max_output_channels": 0,
        "default_samplerate": 44100.0,
    },
    {
        "name": "Microphone (2- Arctis Nova 3X Wireless)",
        "hostapi": 1,
        "max_input_channels": 1,
        "max_output_channels": 0,
        "default_samplerate": 44100.0,
    },
    {
        "name": "Microphone (Steam Streaming Microphone)",
        "hostapi": 2,
        "max_input_channels": 1,
        "max_output_channels": 0,
        "default_samplerate": 44100.0,
    },
    {
        "name": "Microphone (2- Arctis Nova 3X Wireless)",
        "hostapi": 2,
        "max_input_channels": 2,
        "max_output_channels": 0,
        "default_samplerate": 48000.0,
    },
    {
        "name": "Microphone (Realtek HD Audio Mic input)",
        "hostapi": 3,
        "max_input_channels": 2,
        "max_output_channels": 0,
        "default_samplerate": 44100.0,
    },
]
# query_devices(kind="input") on Windows returns the MME endpoint (truncated).
WINDOWS_DEFAULT_INPUT = {"name": "Microphone (2- Arctis Nova 3X W", "index": 1}


def test_clean_and_normalize_device_names():
    assert clean_device_name("Microphone (USB), Windows WASAPI") == "Microphone (USB)"
    assert clean_device_name("Microphone (USB) (Windows WASAPI)") == "Microphone (USB)"
    assert clean_device_name("Microphone (USB) - WASAPI") == "Microphone (USB)"
    assert clean_device_name("Microphone (USB)") == "Microphone (USB)"
    assert clean_device_name("") == ""
    assert (
        normalize_device_name("2- Microphone (USB), Windows WASAPI")
        == "microphone (usb)"
    )
    assert normalize_device_name("  Microphone   (USB) ") == "microphone (usb)"


def test_resolve_input_device_default_prefers_wasapi_match():
    device, error = resolve_input_device(
        WINDOWS_DEVICES,
        "",
        hostapis=WINDOWS_HOSTAPIS,
        default_name=WINDOWS_DEFAULT_INPUT["name"],
    )
    assert error is None
    assert device is not None
    assert device.index == 6
    assert device.is_wasapi
    assert device.hostapi == "Windows WASAPI"
    assert device.label == "Microphone (2- Arctis Nova 3X Wireless)"
    assert device.default_samplerate == 48000.0
    assert device.max_input_channels == 2


def test_resolve_input_device_default_without_name_uses_wasapi_hostapi_default():
    device, error = resolve_input_device(WINDOWS_DEVICES, "", hostapis=WINDOWS_HOSTAPIS)
    assert error is None and device.index == 6
    # No hostapi default hint -> first WASAPI input.
    hostapis = [{"name": "Windows WASAPI"}, {"name": "MME"}]
    device, error = resolve_input_device(
        [
            {
                "name": "MME Mic",
                "hostapi": 1,
                "max_input_channels": 1,
                "default_samplerate": 44100,
            },
            {
                "name": "WASAPI One",
                "hostapi": 0,
                "max_input_channels": 1,
                "default_samplerate": 48000,
            },
            {
                "name": "WASAPI Two",
                "hostapi": 0,
                "max_input_channels": 2,
                "default_samplerate": 48000,
            },
        ],
        "",
        hostapis=hostapis,
    )
    assert error is None and device.index == 1 and device.label == "WASAPI One"


@pytest.mark.parametrize(
    ("source", "index", "is_wasapi"),
    [
        ("Arctis", 6, True),
        ("arctis nova", 6, True),
        ("Microphone (2- Arctis Nova 3X Wireless)", 6, True),
        ("2- Microphone (2- Arctis Nova 3X Wireless)", 6, True),
        ("Steam", 5, True),
        ("Realtek", 7, False),
        ("6", 6, True),
        # A non-WASAPI index/name matching a WASAPI twin is upgraded.
        ("1", 6, True),
        ("4", 6, True),
        # Non-WASAPI devices without a WASAPI twin stay selectable.
        ("3", 3, False),
        ("7", 7, False),
    ],
)
def test_resolve_input_device_source_selection(source, index, is_wasapi):
    device, error = resolve_input_device(
        WINDOWS_DEVICES, source, hostapis=WINDOWS_HOSTAPIS
    )
    assert error is None
    assert device is not None
    assert device.index == index
    assert device.is_wasapi is is_wasapi


def test_resolve_input_device_errors():
    device, error = resolve_input_device(
        WINDOWS_DEVICES, "2", hostapis=WINDOWS_HOSTAPIS
    )
    assert device is None and "not an input device" in error
    device, error = resolve_input_device(
        WINDOWS_DEVICES, "99", hostapis=WINDOWS_HOSTAPIS
    )
    assert device is None and "out of range" in error
    device, error = resolve_input_device(
        WINDOWS_DEVICES, "no-such-mic", hostapis=WINDOWS_HOSTAPIS
    )
    assert device is None and "not found" in error
    assert "Arctis Nova 3X" in error and "[WASAPI]" in error
    assert resolve_input_device([], "") == (None, "no input device found")
    output_only = [WINDOWS_DEVICES[2]]
    assert resolve_input_device(output_only, "") == (None, "no input device found")
    assert resolve_input_device(output_only, "0")[1] == "no input device found"


def test_resolve_input_device_simple_no_hostapi():
    device, error = resolve_input_device(DEVICES, "usb")
    assert error is None and device.index == 1 and device.label == "Microphone (USB)"
    device, error = resolve_input_device(DEVICES, "Stereo Mix")
    assert error is None and device.index == 2
    device, error = resolve_input_device(DEVICES, "")
    assert error is None and device.index == 1
    device, error = resolve_input_device(DEVICES, "0")
    assert device is None and "not an input device" in error
    device, error = resolve_input_device(DEVICES, "9")
    assert device is None and "out of range" in error


def test_resample_to_rate():
    # 48k -> 16k: 4800 samples (0.1s) become exactly 1600.
    arr = np.full(4800, 1000, dtype=np.int16)
    out = resample_to_rate(arr, 48000, 16000)
    assert out.dtype == np.int16
    assert out.size == 1600
    assert int(out.max()) == 1000
    # 44.1k -> 16k: 4410 samples (0.1s) -> 1600 samples.
    out44 = resample_to_rate(np.full(4410, -500, dtype=np.int16), 44100, 16000)
    assert out44.size == 1600
    assert int(out44.min()) == -500
    # Already 16k: unchanged.
    same = np.array([1, -2, 3], dtype=np.int16)
    assert np.array_equal(resample_to_rate(same, 16000, 16000), same)
    assert resample_to_rate(np.array([], dtype=np.int16), 48000).size == 0


class FakeStream:
    def __init__(
        self, chunks, *, sleep=0.01, read_error=None, channels=1, read_hook=None
    ):
        self.chunks = list(chunks)
        self.sleep = sleep
        self.read_error = read_error
        self.channels = channels
        self.read_hook = read_hook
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
            data = np.zeros((frames, self.channels), dtype=np.int16)
        if self.read_hook is not None:
            self.read_hook()
        return data, False


class FakeSD:
    PortAudioError = RuntimeError

    def __init__(
        self,
        devices=None,
        chunks=None,
        *,
        hostapis=None,
        open_error=None,
        query_error=None,
        read_error=None,
        sleep=0.01,
        default_input=None,
        default_error=None,
        read_hook=None,
    ):
        self.devices = WINDOWS_DEVICES if devices is None else devices
        self.hostapis = WINDOWS_HOSTAPIS if hostapis is None else hostapis
        self.chunks = chunks or []
        self.open_error = open_error
        self.query_error = query_error
        self.read_error = read_error
        self.sleep = sleep
        self.default_input = (
            WINDOWS_DEFAULT_INPUT if default_input is None else default_input
        )
        self.default_error = default_error
        self.read_hook = read_hook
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

    def query_hostapis(self):
        return self.hostapis

    def InputStream(self, **kwargs):
        if self.open_error is not None:
            raise self.open_error
        self.opened.append(kwargs)
        stream = FakeStream(
            self.chunks,
            sleep=self.sleep,
            read_error=self.read_error,
            channels=kwargs.get("channels", 1),
            read_hook=self.read_hook,
        )
        self.streams.append(stream)
        return stream


# The stale-port list a long-running Windows process sees when PortAudio
# enumerated devices before a wireless headset was switched on: the Steam
# WASAPI mic (index 5) is present, the Arctis WASAPI input (index 6) is not.
STALE_WINDOWS_DEVICES = [
    *WINDOWS_DEVICES[:6],
    {
        "name": "Speakers (unused)",
        "hostapi": 0,
        "max_input_channels": 0,
        "max_output_channels": 2,
        "default_samplerate": 48000.0,
    },
    WINDOWS_DEVICES[7],
]
STALE_WINDOWS_HOSTAPIS = [
    {**h, "default_input_device": 5} if h["name"] == "Windows WASAPI" else dict(h)
    for h in WINDOWS_HOSTAPIS
]
STALE_WINDOWS_DEFAULT_INPUT = {
    "name": "Microphone (Steam Streaming Microphone)",
    "index": 2,
}


class RefreshableSD(FakeSD):
    """FakeSD with a stale device list that only updates on _initialize()."""

    def __init__(
        self,
        *,
        fresh_devices=None,
        fresh_hostapis=None,
        fresh_default=None,
        fail=None,
        **kwargs,
    ):
        kwargs.setdefault("devices", STALE_WINDOWS_DEVICES)
        kwargs.setdefault("hostapis", STALE_WINDOWS_HOSTAPIS)
        kwargs.setdefault("default_input", STALE_WINDOWS_DEFAULT_INPUT)
        super().__init__(**kwargs)
        self._fresh = (
            WINDOWS_DEVICES if fresh_devices is None else fresh_devices,
            WINDOWS_HOSTAPIS if fresh_hostapis is None else fresh_hostapis,
            WINDOWS_DEFAULT_INPUT if fresh_default is None else fresh_default,
        )
        self.fail = fail
        self.terminate_calls = 0
        self.initialize_calls = 0
        self.events: list[str] = []

    def _terminate(self):
        self.events.append("terminate")
        self.terminate_calls += 1
        if self.fail == "terminate":
            raise RuntimeError("PortAudio terminate failed")

    def _initialize(self):
        self.events.append("initialize")
        self.initialize_calls += 1
        if self.fail == "initialize":
            raise RuntimeError("PortAudio initialize failed")
        self.devices, self.hostapis, self.default_input = self._fresh

    def query_devices(self, kind=None):
        self.events.append("query-input" if kind == "input" else "query-devices")
        return super().query_devices(kind)


def _loud(n=3, *, frames=4800, channels=2, value=2000):
    return [np.full((frames, channels), value, dtype=np.int16) for _ in range(n)]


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


def _stop_after(reads):
    stop = threading.Event()
    count = {"n": 0}

    def hook():
        count["n"] += 1
        if count["n"] >= reads:
            stop.set()

    return stop, hook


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


def test_sounddevice_record_speech_writes_wav(tmp_path, caplog):
    sd = FakeSD(chunks=_loud(3))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.INFO):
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
    # Default input resolves to the WASAPI Arctis endpoint (index 6):
    # native 48 kHz stereo, not 16 kHz mono on MME index 1.
    assert sd.opened == [
        {
            "samplerate": 48000,
            "channels": 2,
            "dtype": "int16",
            "blocksize": 4800,
            "device": 6,
        }
    ]
    stream = sd.streams[0]
    assert stream.started and stream.stopped and stream.closed
    messages = [r.getMessage() for r in caplog.records]
    assert any("audio input device=6" in m and "Windows WASAPI" in m for m in messages)
    assert any("rate=48000 channels=2" in m for m in messages)
    assert any("auto-stopped" in m for m in messages)
    assert any("capture device=" in m and "native_rate=48000" in m for m in messages)


def test_sounddevice_stereo_downmix_uses_channel_mean(tmp_path):
    stereo = np.empty((4800, 2), dtype=np.int16)
    stereo[:, 0] = 1000
    stereo[:, 1] = 3000
    stop, hook = _stop_after(2)
    sd = FakeSD(chunks=[stereo.copy(), stereo.copy()], read_hook=hook)
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    result = rec.record(stop)
    assert result is not None
    assert result.peak == 2000


def test_sounddevice_48k_stereo_resamples_to_16k_mono(tmp_path):
    sr = 48000
    frames = 4800
    t = np.arange(frames) / sr
    tone = (np.sin(2 * np.pi * 1000 * t) * 5000).astype(np.int16)
    stereo = np.stack([tone, tone], axis=1)
    stop, hook = _stop_after(4)
    sd = FakeSD(chunks=[stereo.copy() for _ in range(4)], read_hook=hook)
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    result = rec.record(stop)
    assert result is not None
    assert result.path.is_file()
    assert result.duration_s == pytest.approx(0.4, abs=0.02)
    with wave.open(str(result.path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getframerate() == 16000
        assert wav.getnframes() == 6400
        raw = wav.readframes(wav.getnframes())
    samples = np.frombuffer(raw, dtype="<i2")
    assert samples.size == 6400
    assert 4500 <= int(np.abs(samples).max()) <= 5200
    spectrum = np.abs(np.fft.rfft(samples.astype(np.float32)))
    freqs = np.fft.rfftfreq(samples.size, 1 / 16000)
    peak_freq = float(freqs[int(np.argmax(spectrum))])
    assert abs(peak_freq - 1000.0) <= 15.0


def test_sounddevice_44k_mono_native_rate_resample(tmp_path):
    sr = 44100
    frames = 4410
    t = np.arange(frames) / sr
    tone = (np.sin(2 * np.pi * 440 * t) * 4000).astype(np.int16).reshape(-1, 1)
    devices = [
        {
            "name": "USB Mic",
            "hostapi": 0,
            "max_input_channels": 1,
            "max_output_channels": 0,
            "default_samplerate": 44100.0,
        }
    ]
    hostapis = [{"name": "MME"}]
    default_input = {"name": "USB Mic"}
    stop, hook = _stop_after(3)
    sd = FakeSD(
        devices=devices,
        hostapis=hostapis,
        default_input=default_input,
        chunks=[tone.copy() for _ in range(3)],
        read_hook=hook,
    )
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    result = rec.record(stop)
    assert result is not None
    # Only a non-WASAPI device exists: still use it, at its native rate.
    assert sd.opened == [
        {
            "samplerate": 44100,
            "channels": 1,
            "dtype": "int16",
            "blocksize": 4410,
            "device": 0,
        }
    ]
    assert result.duration_s == pytest.approx(0.3, abs=0.02)
    with wave.open(str(result.path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getframerate() == 16000
        assert wav.getnframes() == 4800
        samples = np.frombuffer(wav.readframes(4800), dtype="<i2")
    assert 3600 <= int(np.abs(samples).max()) <= 4200
    spectrum = np.abs(np.fft.rfft(samples.astype(np.float32)))
    freqs = np.fft.rfftfreq(samples.size, 1 / 16000)
    peak_freq = float(freqs[int(np.argmax(spectrum))])
    assert abs(peak_freq - 440.0) <= 10.0


@pytest.mark.parametrize(
    ("source", "device", "samplerate", "channels", "blocksize"),
    [
        ("6", 6, 48000, 2, 4800),
        ("Arctis", 6, 48000, 2, 4800),
        ("Steam", 5, 44100, 1, 4410),
        # Explicit legacy MME/DS index (e.g. source="1") upgrades to WASAPI 6.
        ("1", 6, 48000, 2, 4800),
        ("4", 6, 48000, 2, 4800),
        # Non-WASAPI with no WASAPI twin keeps its native format.
        ("3", 3, 44100, 2, 4410),
        ("7", 7, 44100, 2, 4410),
    ],
)
def test_sounddevice_record_uses_configured_source(
    tmp_path, source, device, samplerate, channels, blocksize
):
    sd = FakeSD(chunks=_loud(2))
    rec = SoundDeviceRecorder(_cfg(source=source), tmp_path / "run", sd=sd)
    result = rec.record(threading.Event(), threading.Event())
    assert result is not None
    opened = sd.opened[0]
    assert opened["device"] == device
    assert opened["samplerate"] == samplerate
    assert opened["channels"] == channels
    assert opened["blocksize"] == blocksize


def test_sounddevice_record_unknown_source_logs_and_skips_stream(tmp_path, caplog):
    sd = FakeSD(chunks=_loud(2))
    rec = SoundDeviceRecorder(_cfg(source="no-such-mic"), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.WARNING):
        assert rec.record(threading.Event()) is None
    assert sd.opened == []
    assert any("no-such-mic" in r.getMessage() for r in caplog.records)
    assert not (tmp_path / "run").exists()


def test_sounddevice_record_no_input_devices_logs(tmp_path, caplog):
    sd = FakeSD(devices=[WINDOWS_DEVICES[2]], chunks=_loud(2))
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


def test_sounddevice_record_below_threshold_is_silence(tmp_path):
    quiet = _loud(30, value=300)
    sd = FakeSD(chunks=quiet, sleep=0.005)
    rec = SoundDeviceRecorder(
        _cfg(max_seconds=0.06, silence_hold_ms=10_000), tmp_path / "run", sd=sd
    )
    assert rec.record(threading.Event()) is None
    assert not (tmp_path / "run").exists()


def test_sounddevice_manual_stop_below_threshold_keeps_wav(tmp_path, caplog):
    quiet = _loud(5, value=100)
    stop, hook = _stop_after(4)
    sd = FakeSD(chunks=quiet, sleep=0.0, read_hook=hook)
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    with caplog.at_level(logging.INFO):
        result = rec.record(stop, threading.Event())

    assert result is not None
    assert result.path.is_file()
    assert result.path.stat().st_size > 44
    assert result.duration_s == pytest.approx(0.4, abs=0.02)
    assert result.peak == 100
    with wave.open(str(result.path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16000
        assert wav.getnframes() == round(result.duration_s * 16000)
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "manual stop: keeping 0.40s capture" in m
        and "below speech threshold" in m
        and "max_rms=100" in m
        for m in messages
    )
    stream = sd.streams[0]
    assert stream.stopped and stream.closed


def test_sounddevice_short_manual_stop_returns_none(tmp_path, caplog):
    quiet = _loud(3, value=100)
    stop, hook = _stop_after(2)
    sd = FakeSD(chunks=quiet, sleep=0.0, read_hook=hook)
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    with caplog.at_level(logging.INFO):
        assert rec.record(stop) is None
    assert not (tmp_path / "run").exists()
    assert any("no speech detected" in r.getMessage() for r in caplog.records)


def test_sounddevice_cancel_takes_precedence_over_manual_stop(tmp_path):
    quiet = _loud(5, value=100)
    stop = threading.Event()
    cancel = threading.Event()
    count = {"n": 0}

    def hook():
        count["n"] += 1
        if count["n"] >= 3:
            stop.set()
            cancel.set()

    sd = FakeSD(chunks=quiet, sleep=0.0, read_hook=hook)
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    assert rec.record(stop, cancel) is None
    assert not (tmp_path / "run").exists()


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
    stop, hook = _stop_after(2)
    sd = FakeSD(chunks=[bytearray(loud_bytes), loud_bytes], read_hook=hook)
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    result = rec.record(stop)
    assert result is not None
    assert result.peak == 2000


def test_sounddevice_accepts_plain_1d_ndarray(tmp_path):
    loud = np.full(4800, 2000, dtype=np.int16)
    stop, hook = _stop_after(2)
    sd = FakeSD(chunks=[loud.copy(), loud.copy()], read_hook=hook)
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    result = rec.record(stop)
    assert result is not None
    assert result.peak == 2000


def test_refresh_devices_noop_without_hooks():
    assert refresh_devices(FakeSD()) is False
    assert refresh_devices(object()) is False


def test_sounddevice_record_refreshes_devices_before_query(tmp_path, caplog):
    sd = RefreshableSD(chunks=_loud(2))
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    with caplog.at_level(logging.INFO):
        result = rec.record(threading.Event(), threading.Event())

    assert result is not None
    assert sd.terminate_calls == 1
    assert sd.initialize_calls == 1
    # Refresh happens before any device query.
    assert sd.events[:3] == ["terminate", "initialize", "query-devices"]
    # Stale list only had the Steam WASAPI mic; after the refresh the default
    # resolves to the Arctis WASAPI endpoint (index 6), not Steam (index 5).
    assert sd.opened == [
        {
            "samplerate": 48000,
            "channels": 2,
            "dtype": "int16",
            "blocksize": 4800,
            "device": 6,
        }
    ]
    messages = [r.getMessage() for r in caplog.records]
    assert any("audio input device=6" in m for m in messages)


def test_sounddevice_record_refresh_error_is_swallowed(tmp_path):
    sd = RefreshableSD(chunks=_loud(2), fail="initialize")
    rec = SoundDeviceRecorder(_cfg(), tmp_path / "run", sd=sd)
    result = rec.record(threading.Event(), threading.Event())
    # Refresh failure is debug-logged, never raised; stale list still usable.
    assert result is not None
    assert (sd.terminate_calls, sd.initialize_calls) == (1, 1)
    assert sd.opened[0]["device"] == 5


def test_refresh_devices_skipped_while_stream_active(win, tmp_path, monkeypatch):
    gate = threading.Event()
    streaming = threading.Event()

    def hook():
        if not streaming.is_set():
            streaming.set()
            gate.wait(timeout=5.0)

    sd = RefreshableSD(chunks=_loud(4), sleep=0.0, read_hook=hook)
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    rec = SoundDeviceRecorder(
        _cfg(silence_hold_ms=10_000, max_seconds=5.0), tmp_path / "run", sd=sd
    )
    stop = threading.Event()
    thread = threading.Thread(target=lambda: rec.record(stop))
    thread.start()
    try:
        assert streaming.wait(timeout=5.0)
        # One refresh at the start of the recording, before the stream opened.
        assert (sd.terminate_calls, sd.initialize_calls) == (1, 1)
        # A probe during the live stream must not terminate PortAudio.
        assert probe.list_audio_sources("") == [
            {"id": "5", "label": "Microphone (Steam Streaming Microphone)"},
            {"id": "6", "label": "Microphone (2- Arctis Nova 3X Wireless)"},
        ]
        assert refresh_devices(sd) is False
        assert (sd.terminate_calls, sd.initialize_calls) == (1, 1)
    finally:
        gate.set()
        stop.set()
        thread.join(timeout=5.0)
    assert not thread.is_alive()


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


def test_parse_sounddevice_devices_prefers_wasapi_and_cleans_labels():
    sources = probe.parse_sounddevice_devices(
        WINDOWS_DEVICES, hostapis=WINDOWS_HOSTAPIS
    )
    assert sources == [
        {"id": "5", "label": "Microphone (Steam Streaming Microphone)"},
        {"id": "6", "label": "Microphone (2- Arctis Nova 3X Wireless)"},
    ]
    # Hostapi suffixes are stripped from labels; duplicates deduped by name.
    hostapis = [{"name": "Windows WASAPI"}]
    devices = [
        {
            "name": "Microphone (USB), Windows WASAPI",
            "hostapi": 0,
            "max_input_channels": 1,
            "default_samplerate": 48000.0,
        },
        {
            "name": "Microphone (USB), Windows WASAPI",
            "hostapi": 0,
            "max_input_channels": 1,
            "default_samplerate": 48000.0,
        },
        {
            "name": "Microphone (Other) (Windows WASAPI)",
            "hostapi": 0,
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
    ]
    assert probe.parse_sounddevice_devices(devices, hostapis=hostapis) == [
        {"id": "0", "label": "Microphone (USB)"},
        {"id": "2", "label": "Microphone (Other)"},
    ]


def test_parse_sounddevice_devices_configured_source_handling():
    listed = probe.parse_sounddevice_devices(
        WINDOWS_DEVICES, "6", hostapis=WINDOWS_HOSTAPIS
    )
    assert [s["id"] for s in listed].count("6") == 1
    # Configured clean/native name already listed -> no duplicate entry.
    by_name = probe.parse_sounddevice_devices(
        WINDOWS_DEVICES,
        "Microphone (2- Arctis Nova 3X Wireless)",
        hostapis=WINDOWS_HOSTAPIS,
    )
    assert [s["id"] for s in by_name] == ["5", "6"]
    # Configured non-WASAPI index 4 is appended (label disambiguated).
    extra = probe.parse_sounddevice_devices(
        WINDOWS_DEVICES, "4", hostapis=WINDOWS_HOSTAPIS
    )
    assert extra[-2:] == [
        {"id": "6", "label": "Microphone (2- Arctis Nova 3X Wireless)"},
        {"id": "4", "label": "Microphone (2- Arctis Nova 3X Wireless) (#4)"},
    ]
    # Unknown custom source is kept visible.
    custom = probe.parse_sounddevice_devices(
        WINDOWS_DEVICES, "custom-source", hostapis=WINDOWS_HOSTAPIS
    )
    assert custom[-1] == {"id": "custom-source", "label": "custom-source"}


def test_list_audio_sources_windows_uses_sounddevice(win, monkeypatch):
    sd = FakeSD()
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    assert probe.list_audio_sources("") == [
        {"id": "5", "label": "Microphone (Steam Streaming Microphone)"},
        {"id": "6", "label": "Microphone (2- Arctis Nova 3X Wireless)"},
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


def test_list_audio_sources_windows_refreshes_stale_devices(win, monkeypatch):
    sd = RefreshableSD()
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    assert probe.list_audio_sources("") == [
        {"id": "5", "label": "Microphone (Steam Streaming Microphone)"},
        {"id": "6", "label": "Microphone (2- Arctis Nova 3X Wireless)"},
    ]
    assert (sd.terminate_calls, sd.initialize_calls) == (1, 1)


def test_list_audio_sources_windows_refresh_error_is_swallowed(win, monkeypatch):
    sd = RefreshableSD(fail="initialize")
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    assert probe.list_audio_sources("") == [
        {"id": "5", "label": "Microphone (Steam Streaming Microphone)"}
    ]
    assert (sd.terminate_calls, sd.initialize_calls) == (1, 1)


def test_default_input_name_windows_resolves_wasapi_device(win, monkeypatch):
    sd = FakeSD()
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    assert probe.default_input_name() == "Microphone (2- Arctis Nova 3X Wireless)"

    # Default query failure still falls back to the WASAPI default endpoint.
    sd2 = FakeSD(default_error=RuntimeError("no default"))
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd2)
    assert probe.default_input_name() == "Microphone (2- Arctis Nova 3X Wireless)"

    # No devices at all -> empty, never raises.
    sd3 = FakeSD(devices=[])
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd3)
    assert probe.default_input_name() == ""


def test_default_input_name_windows_refreshes_stale_devices(win, monkeypatch):
    sd = RefreshableSD()
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd)
    assert probe.default_input_name() == "Microphone (2- Arctis Nova 3X Wireless)"
    assert (sd.terminate_calls, sd.initialize_calls) == (1, 1)

    sd2 = RefreshableSD(fail="initialize")
    monkeypatch.setattr(probe, "_sounddevice_module", lambda: sd2)
    assert probe.default_input_name() == "Microphone (Steam Streaming Microphone)"
    assert (sd2.terminate_calls, sd2.initialize_calls) == (1, 1)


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

    calls = []

    def fake_windows_reader(pid=None):
        calls.append(pid)
        return ""

    monkeypatch.setattr(context_mod, "_read_primary_xlib", boom)
    monkeypatch.setattr(context_mod, "_read_primary_xsel", boom)
    monkeypatch.setattr(context_mod, "_windows_read_selection", fake_windows_reader)
    assert context_mod.read_primary_selection() == ""
    assert context_mod.selection_provider({"app": "code"}) == {}
    assert context_mod.selection_provider({"app": "pushnote-overlay"}) == {}
    assert context_mod.selection_provider({"app": "code", "_win_pid": 77}) == {}
    assert calls == [None, None, 77]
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

    if sys.platform != "win32":
        # Simulated win32 on Linux: CREATE_NO_WINDOW is not valid for real
        # subprocess.run here, so drop the flag for this live-git test.
        monkeypatch.setattr(context_mod, "no_window_kwargs", lambda: {})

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
    looked_up: list[str] = []
    monkeypatch.setattr(
        notifier_mod.shutil, "which", lambda name: looked_up.append(name) or None
    )
    monkeypatch.setattr(notifier_mod, "repo_root", lambda: tmp_path / "repo")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    n = Notifier(PreviewConfig(mode="auto", timeout_s=1.0))
    assert n.overlay_bin is None
    assert n.gdbus is None and n.kdialog is None and n.notify_send is None
    # POSIX toast tools are never looked up on Windows.
    assert not {"kdialog", "notify-send", "gdbus"} & set(looked_up)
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


# ---------------------------------------------------------------------------
# hidden-subprocess flags (pythonw daemon must not flash console windows)
# ---------------------------------------------------------------------------


def _expected_no_window_flag() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))


def test_no_window_kwargs_platform(monkeypatch):
    monkeypatch.setattr(paths, "is_windows", lambda: True)
    assert procutil.no_window_kwargs() == {"creationflags": _expected_no_window_flag()}
    monkeypatch.setattr(paths, "is_windows", lambda: False)
    assert procutil.no_window_kwargs() == {}


def test_terminate_process_tree_taskkill_gets_no_window(win, monkeypatch):
    calls = []

    class FakeProc:
        pid = 4321
        killed = False

        def kill(self):
            self.killed = True

    proc_obj = FakeProc()

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(procutil.subprocess, "run", fake_run)
    procutil.terminate_process_tree(proc_obj)
    assert calls[0][0] == ["taskkill", "/T", "/F", "/PID", "4321"]
    assert calls[0][1]["creationflags"] == _expected_no_window_flag()
    assert proc_obj.killed


def test_context_run_gets_no_window_on_windows(win, monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="main\n")

    monkeypatch.setattr(context_mod.subprocess, "run", fake_run)
    assert (
        context_mod._run(["git", "-C", ".", "rev-parse", "--abbrev-ref", "HEAD"])
        == "main\n"
    )
    assert captured["cmd"][:3] == ["git", "-C", "."]
    assert captured["kwargs"]["creationflags"] == _expected_no_window_flag()


def test_context_run_has_no_creationflags_on_posix(monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="ok\n")

    monkeypatch.setattr(paths, "is_windows", lambda: False)
    monkeypatch.setattr(context_mod.subprocess, "run", fake_run)
    assert context_mod._run(["git", "status"]) == "ok\n"
    assert "creationflags" not in captured["kwargs"]


def test_command_sink_popen_gets_no_window(win, monkeypatch):
    captured = {}

    class FakePopen:
        def __init__(self, argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            self.returncode = 0

        def communicate(self, input=None, timeout=None):  # noqa: A002
            return "", ""

    monkeypatch.setattr(command_mod.subprocess, "Popen", FakePopen)
    sink = CommandSink(command="my-tool")
    receipt = sink.add_note(
        Note(
            id="n1",
            created_at=datetime(2026, 12, 22, 14, 32),
            text="x",
            context=Context(),
        )
    )
    assert receipt.id == "n1"
    assert captured["kwargs"]["creationflags"] == _expected_no_window_flag()


def test_notecraft_runner_gets_no_window(win, monkeypatch):
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(notecraft_mod, "resolve_notecraft_cli", lambda: None)
    monkeypatch.setattr(notecraft_mod.subprocess, "run", fake_run)
    result = notecraft_mod._subprocess_runner(["notecraft-cli", "tree"], 2.0)
    assert result.returncode == 0
    assert captured["argv"] == ["notecraft-cli", "tree"]
    assert captured["kwargs"]["creationflags"] == _expected_no_window_flag()
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"


def test_notifier_popup_popen_gets_no_window(win, monkeypatch):
    captured = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            captured.append((argv, kwargs))

    monkeypatch.setattr(notifier_mod.subprocess, "Popen", FakePopen)
    n = Notifier(PreviewConfig(mode="auto"))
    n.gdbus = "/usr/bin/gdbus"
    n.kdialog = "/usr/bin/kdialog"
    n.notify_send = "/usr/bin/notify-send"
    n.popup("hello", seconds=2)
    assert captured[0][0][0] == "/usr/bin/gdbus"
    assert captured[0][1]["creationflags"] == _expected_no_window_flag()


def test_resolve_input_device_logs_reasons(caplog):
    with caplog.at_level(logging.INFO):
        resolve_input_device(
            WINDOWS_DEVICES,
            "",
            hostapis=WINDOWS_HOSTAPIS,
            default_name=WINDOWS_DEFAULT_INPUT["name"],
        )
        resolve_input_device(
            WINDOWS_DEVICES,
            "",
            hostapis=WINDOWS_HOSTAPIS,
            default_name="Some Unmatched Default Mic",
        )
        resolve_input_device(WINDOWS_DEVICES, "1", hostapis=WINDOWS_HOSTAPIS)
        resolve_input_device(WINDOWS_DEVICES, "3", hostapis=WINDOWS_HOSTAPIS)
    messages = [r.getMessage() for r in caplog.records]
    assert any("matched default input name" in m and "WASAPI" in m for m in messages)
    assert any("via WASAPI hostapi default endpoint" in m for m in messages)
    assert any("same device preferred over non-WASAPI" in m for m in messages)
    assert any("non-WASAPI device 3" in m and "no WASAPI match" in m for m in messages)


# ---------------------------------------------------------------------------
# CUDA DLL directories (Windows faster-whisper GPU)
# ---------------------------------------------------------------------------


@pytest.fixture
def cuda_state(monkeypatch):
    from pushnote import cuda_dll

    monkeypatch.setattr(cuda_dll, "_handles", [])
    monkeypatch.setattr(cuda_dll, "_registered", [])
    monkeypatch.delenv("PUSHNOTE_CUDA_DLL_DIRS", raising=False)
    return cuda_dll


def _fake_nvidia_tree(root, names=("cublas", "cudnn", "cuda_nvrtc")):
    dirs = []
    for name in names:
        bin_dir = root / name / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / f"{name}.dll").write_bytes(b"dll")
        dirs.append(bin_dir)
    return dirs


def test_cuda_dll_registers_existing_dirs_on_windows(
    win, cuda_state, tmp_path, monkeypatch
):
    cuda_dll = cuda_state
    root = tmp_path / "site-packages" / "nvidia"
    expected = _fake_nvidia_tree(root, names=("cublas", "cudnn"))  # no nvrtc
    monkeypatch.setattr(cuda_dll, "_nvidia_roots", lambda: [root])

    calls = []
    handles = []

    def add_dll_directory(path):
        calls.append(path)
        handle = object()
        handles.append(handle)
        return handle

    monkeypatch.setattr(
        cuda_dll.os, "add_dll_directory", add_dll_directory, raising=False
    )
    monkeypatch.setenv("PATH", "/usr/bin")

    result = cuda_dll.register_cuda_dll_dirs()

    assert result == expected
    assert calls == [str(d) for d in expected]
    assert cuda_dll._handles == handles and len(handles) == 2
    path_parts = os.environ["PATH"].split(os.pathsep)
    assert path_parts[:2] == [str(d) for d in expected]
    assert path_parts[-1] == "/usr/bin"

    # Repeated calls are idempotent: no duplicate DLL registrations or PATH entries.
    again = cuda_dll.register_cuda_dll_dirs()
    assert again == expected
    assert calls == [str(d) for d in expected]
    assert os.environ["PATH"].split(os.pathsep)[:2] == [str(d) for d in expected]
    assert os.environ["PATH"].count(str(expected[0])) == 1


def test_cuda_dll_posix_is_noop(monkeypatch, cuda_state, tmp_path):
    cuda_dll = cuda_state
    monkeypatch.setattr(paths, "is_windows", lambda: False)
    monkeypatch.setattr(cuda_dll.os, "name", "posix")
    root = tmp_path / "nvidia"
    _fake_nvidia_tree(root)
    monkeypatch.setattr(cuda_dll, "_nvidia_roots", lambda: [root])

    def boom(path):
        raise AssertionError("add_dll_directory must not run on POSIX")

    monkeypatch.setattr(cuda_dll.os, "add_dll_directory", boom, raising=False)
    monkeypatch.setenv("PATH", "/usr/bin")

    assert cuda_dll.register_cuda_dll_dirs() == []
    assert cuda_dll._handles == []
    assert os.environ["PATH"] == "/usr/bin"


def test_cuda_dll_missing_dirs_are_safe(win, cuda_state, tmp_path, monkeypatch):
    cuda_dll = cuda_state
    root = tmp_path / "nvidia"
    root.mkdir()
    monkeypatch.setattr(cuda_dll, "_nvidia_roots", lambda: [root, tmp_path / "nope"])
    monkeypatch.setattr(
        cuda_dll.os,
        "add_dll_directory",
        lambda p: (_ for _ in ()).throw(AssertionError("nothing to register")),
        raising=False,
    )
    monkeypatch.setenv("PATH", "/usr/bin")

    assert cuda_dll.register_cuda_dll_dirs() == []
    assert os.environ["PATH"] == "/usr/bin"


def test_cuda_dll_env_override(win, cuda_state, tmp_path, monkeypatch):
    cuda_dll = cuda_state
    explicit = tmp_path / "custom" / "bin"
    explicit.mkdir(parents=True)
    default_root = tmp_path / "site-packages" / "nvidia"
    _fake_nvidia_tree(default_root)
    monkeypatch.setattr(cuda_dll, "_nvidia_roots", lambda: [default_root])
    monkeypatch.setenv(
        "PUSHNOTE_CUDA_DLL_DIRS",
        os.pathsep.join([str(explicit), str(tmp_path / "missing")]),
    )
    calls = []
    monkeypatch.setattr(
        cuda_dll.os,
        "add_dll_directory",
        lambda p: calls.append(p) or object(),
        raising=False,
    )
    monkeypatch.setenv("PATH", "/usr/bin")

    result = cuda_dll.register_cuda_dll_dirs()

    assert result == [explicit]
    assert calls == [str(explicit)]
    assert os.environ["PATH"].split(os.pathsep)[:2] == [str(explicit), "/usr/bin"]


def test_cuda_dll_add_dll_directory_failure_is_graceful(
    win, cuda_state, tmp_path, monkeypatch, caplog
):
    cuda_dll = cuda_state
    root = tmp_path / "nvidia"
    expected = _fake_nvidia_tree(root)
    monkeypatch.setattr(cuda_dll, "_nvidia_roots", lambda: [root])
    monkeypatch.setattr(
        cuda_dll.os,
        "add_dll_directory",
        lambda p: (_ for _ in ()).throw(OSError("access denied")),
        raising=False,
    )
    monkeypatch.setenv("PATH", "/usr/bin")

    with caplog.at_level(logging.WARNING):
        result = cuda_dll.register_cuda_dll_dirs()

    assert result == expected
    assert cuda_dll._handles == []
    assert any(
        "could not register CUDA DLL directory" in r.getMessage()
        for r in caplog.records
    )
    # PATH is still prepended as a fallback.
    assert os.environ["PATH"].split(os.pathsep)[:3] == [str(d) for d in expected]


def test_cuda_dll_nvidia_roots_from_site_packages(cuda_state, tmp_path, monkeypatch):
    cuda_dll = cuda_state
    site = tmp_path / "site-packages"
    site.mkdir()
    monkeypatch.setattr(
        sysconfig, "get_paths", lambda: {"purelib": str(site), "platlib": str(site)}
    )
    monkeypatch.setitem(
        sys.modules,
        "ctranslate2",
        SimpleNamespace(__file__=str(site / "ctranslate2" / "__init__.py")),
    )

    roots = cuda_dll._nvidia_roots()

    assert roots == [site / "nvidia"]


def test_stt_load_registers_cuda_dll_dirs_for_gpu_only(win, monkeypatch):
    from pushnote.config import STTConfig
    from pushnote.stt import SttEngine

    events = []

    def fake_register(logger=None):
        events.append("register")
        return []

    class FakeWhisperModel:
        def __init__(self, model, device, compute_type):
            events.append(("load", model, device, compute_type))

    fake_mod = SimpleNamespace(WhisperModel=FakeWhisperModel)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_mod)
    monkeypatch.setattr(stt_mod, "register_cuda_dll_dirs", fake_register)

    engine = SttEngine(
        STTConfig(model="large-v3-turbo", device="cuda", compute_type="float16")
    )
    engine._load("cuda", "float16")
    assert events == ["register", ("load", "large-v3-turbo", "cuda", "float16")]

    events.clear()
    engine._load("cpu", "int8")
    assert events == [("load", "large-v3-turbo", "cpu", "int8")]

    # A fresh engine (config reload / stt_restarted) re-runs DLL registration.
    events.clear()
    SttEngine(STTConfig(device="auto", compute_type="float16"))._load("auto", "float16")
    assert events[0] == "register"
