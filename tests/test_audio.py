import io
import logging
import threading
import wave

import numpy as np
import pytest

from pushnote import audio as audio_mod
from pushnote.audio import AudioRecorder, PwRecordRecorder
from pushnote.config import AudioConfig


def test_command_without_source_omits_target(tmp_path):
    rec = AudioRecorder(AudioConfig(source=""), tmp_path)
    cmd = rec.command()
    assert cmd[0] == "pw-record"
    assert not any(arg.startswith("--target") for arg in cmd)
    assert cmd[-1] == "-"
    for flag in ("--rate", "--channels", "--format", "--latency"):
        assert flag in cmd
    assert cmd[cmd.index("--rate") + 1] == "16000"
    assert cmd[cmd.index("--channels") + 1] == "1"
    assert cmd[cmd.index("--format") + 1] == "s16"
    assert cmd[cmd.index("--latency") + 1] == "50ms"
    assert "Capture" in cmd and "Production" in cmd


def test_command_with_source_includes_target(tmp_path):
    rec = AudioRecorder(AudioConfig(source="my-source"), tmp_path)
    cmd = rec.command()
    assert "--target=my-source" in cmd


# ---------------------------------------------------------------------------
# PwRecordRecorder.record via a fake pw-record process
# ---------------------------------------------------------------------------


class FakePwOut:
    def __init__(self, chunks, *, read_hook=None, sleep=0.0):
        self.chunks = list(chunks)
        self.read_hook = read_hook
        self.sleep = sleep
        self.reads = 0

    def read(self, n):
        self.reads += 1
        if self.sleep:
            import time

            time.sleep(self.sleep)
        data = self.chunks.pop(0) if self.chunks else b""
        if self.read_hook is not None:
            self.read_hook()
        return data


class FakePwProc:
    def __init__(self, chunks, *, stderr=b"", read_hook=None, sleep=0.0):
        self.stdout = FakePwOut(chunks, read_hook=read_hook, sleep=sleep)
        self.stderr = io.BytesIO(stderr)
        self.returncode = 0
        self.terminated = False
        self.killed = False
        self.waited = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        self.waited = True
        return self.returncode

    def kill(self):
        self.killed = True


def _patch_popen(monkeypatch, proc):
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return proc

    monkeypatch.setattr(audio_mod.subprocess, "Popen", fake_popen)
    return calls


def _cfg(**overrides):
    values = dict(
        source="",
        speech_threshold=350,
        silence_hold_ms=10_000,
        max_seconds=5.0,
        keep_audio=False,
        startup_skip_s=0.0,
    )
    values.update(overrides)
    return AudioConfig(**values)


def _quiet_blocks(n=5, value=100):
    return [np.full(1600, value, dtype="<i2").tobytes() for _ in range(n)]


def _stop_after(reads):
    stop = threading.Event()
    count = {"n": 0}

    def hook():
        count["n"] += 1
        if count["n"] >= reads:
            stop.set()

    return stop, hook


def test_pwrecord_manual_stop_below_threshold_keeps_recording(
    monkeypatch, tmp_path, caplog
):
    stop, hook = _stop_after(4)
    proc = FakePwProc(_quiet_blocks(5), read_hook=hook)
    _patch_popen(monkeypatch, proc)
    rec = PwRecordRecorder(
        _cfg(), tmp_path / "run", logger=logging.getLogger("pushnote.audio")
    )
    with caplog.at_level(logging.INFO):
        result = rec.record(stop, threading.Event())

    assert result is not None
    assert result.path.is_file()
    assert result.path.stat().st_size > 44
    assert result.duration_s == pytest.approx(0.4, abs=0.01)
    assert result.peak == 100
    with wave.open(str(result.path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16000
        assert wav.getnframes() == round(result.duration_s * 16000)
    assert proc.terminated and proc.waited
    assert proc.stdout.reads == 4
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "manual stop: keeping 0.40s capture" in m
        and "below speech threshold" in m
        and "max_rms=100" in m
        for m in messages
    )


def test_pwrecord_preset_stop_returns_none(monkeypatch, tmp_path, caplog):
    proc = FakePwProc(_quiet_blocks(5))
    _patch_popen(monkeypatch, proc)
    rec = PwRecordRecorder(_cfg(), tmp_path / "run")
    stop = threading.Event()
    stop.set()
    with caplog.at_level(logging.INFO):
        assert rec.record(stop) is None
    assert proc.stdout.reads == 0
    assert not (tmp_path / "run").exists()
    assert any("no speech detected" in r.getMessage() for r in caplog.records)


def test_pwrecord_short_manual_stop_returns_none(monkeypatch, tmp_path, caplog):
    stop, hook = _stop_after(2)
    proc = FakePwProc(_quiet_blocks(3), read_hook=hook)
    _patch_popen(monkeypatch, proc)
    rec = PwRecordRecorder(_cfg(), tmp_path / "run")
    with caplog.at_level(logging.INFO):
        assert rec.record(stop) is None
    assert not (tmp_path / "run").exists()
    assert any("no speech detected" in r.getMessage() for r in caplog.records)


def test_pwrecord_cancel_returns_none(monkeypatch, tmp_path):
    stop = threading.Event()
    cancel = threading.Event()
    count = {"n": 0}

    def hook():
        count["n"] += 1
        if count["n"] >= 3:
            stop.set()
            cancel.set()

    proc = FakePwProc(_quiet_blocks(5), read_hook=hook)
    _patch_popen(monkeypatch, proc)
    rec = PwRecordRecorder(_cfg(), tmp_path / "run")
    assert rec.record(stop, cancel) is None
    assert not (tmp_path / "run").exists()


def test_pwrecord_quiet_max_seconds_still_discards(monkeypatch, tmp_path, caplog):
    proc = FakePwProc(_quiet_blocks(100), sleep=0.01)
    _patch_popen(monkeypatch, proc)
    rec = PwRecordRecorder(_cfg(max_seconds=0.05), tmp_path / "run")
    with caplog.at_level(logging.INFO):
        assert rec.record(threading.Event()) is None
    assert not (tmp_path / "run").exists()
    messages = [r.getMessage() for r in caplog.records]
    assert any("max_seconds" in m for m in messages)
    assert any("no speech detected" in m for m in messages)
