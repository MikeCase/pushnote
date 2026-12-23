"""Audio capture backends: PipeWire ``pw-record`` on POSIX, sounddevice on Windows."""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import paths
from .config import AudioConfig

RATE = 16000
BLOCK_BYTES = 3200  # 1600 samples = 0.1s of s16 mono
BLOCK_FRAMES = RATE // 10  # 1600 frames = 0.1s at 16 kHz


@dataclass
class Recording:
    path: Path
    duration_s: float
    peak: int = 0
    rms: float = 0.0


def _rms_int16(block: bytes) -> float:
    if len(block) % 2:
        block = block[:-1]
    if not block:
        return 0.0
    samples = np.frombuffer(block, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples)))


def write_wav(runtime_dir: Path, data: bytes) -> Path:
    runtime_dir = Path(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(runtime_dir, 0o700)
    except OSError:
        pass
    path = runtime_dir / f"recording-{int(time.time() * 1000)}.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(data)
    return path


def _finish_recording(
    runtime_dir: Path, data: bytes, *, started: float, log: logging.Logger
) -> Recording | None:
    if len(data) % 2:
        data = data[:-1]
    if not data:
        return None
    path = write_wav(runtime_dir, data)
    samples = np.frombuffer(data, dtype=np.int16)
    duration_s = len(samples) / RATE
    peak = int(np.abs(samples).max()) if samples.size else 0
    rms = (
        float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
        if samples.size
        else 0.0
    )
    log.info(
        "captured audio_s=%.2f wall_s=%.2f peak=%d rms=%.0f",
        duration_s,
        time.monotonic() - started,
        peak,
        rms,
    )
    return Recording(path=path, duration_s=duration_s, peak=peak, rms=rms)


class PwRecordRecorder:
    """PipeWire capture via ``pw-record`` (Linux/POSIX)."""

    def __init__(
        self, cfg: AudioConfig, runtime_dir: Path, logger: logging.Logger | None = None
    ):
        self.cfg = cfg
        self.runtime_dir = Path(runtime_dir)
        self.log = logger or logging.getLogger("pushnote.audio")

    def command(self) -> list[str]:
        cmd = ["pw-record"]
        if self.cfg.source:
            cmd.append(f"--target={self.cfg.source}")
        cmd += [
            "--rate",
            str(RATE),
            "--channels",
            "1",
            "--format",
            "s16",
            "--latency",
            "50ms",
            "--media-category",
            "Capture",
            "--media-role",
            "Production",
            "-",
        ]
        return cmd

    def record(
        self,
        stop_event: threading.Event,
        cancel_event: threading.Event | None = None,
    ) -> Recording | None:
        """Record until stop_event, silence hold, or max_seconds.

        Returns None if no speech was detected (or cancelled/error).
        """
        started = time.monotonic()
        skip_until = started + max(0.0, self.cfg.startup_skip_s)
        threshold = self.cfg.speech_threshold
        hold_s = max(0.0, self.cfg.silence_hold_ms / 1000.0)
        max_s = max(0.1, float(self.cfg.max_seconds))

        chunks: list[bytes] = []
        speech = False
        last_loud = 0.0
        blocks = 0
        max_rms = 0.0
        stderr_text = ""

        try:
            proc = subprocess.Popen(
                self.command(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            self.log.warning("failed to launch pw-record: %s", exc)
            return None

        try:
            assert proc.stdout is not None
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    break
                if stop_event.is_set():
                    break
                now = time.monotonic()
                if now - started >= max_s:
                    self.log.info("capture hit max_seconds=%s", self.cfg.max_seconds)
                    break
                block = proc.stdout.read(BLOCK_BYTES)
                if not block:
                    break
                now = time.monotonic()
                if now < skip_until:
                    # Ignore the pw-record startup click entirely.
                    continue
                chunks.append(block)
                blocks += 1
                rms = _rms_int16(block)
                if rms > max_rms:
                    max_rms = rms
                if rms > threshold:
                    speech = True
                    last_loud = now
                if speech and last_loud and (now - last_loud) >= hold_s:
                    self.log.info("capture auto-stopped after %.2fs silence", hold_s)
                    break
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if proc.stderr is not None:
                try:
                    stderr_text = proc.stderr.read().decode("utf-8", "replace").strip()
                except OSError:
                    stderr_text = ""

        if cancel_event is not None and cancel_event.is_set():
            return None
        if not speech:
            self.log.info(
                "no speech detected (blocks=%d max_rms=%.0f elapsed=%.2fs rc=%s stderr=%r)",
                blocks,
                max_rms,
                time.monotonic() - started,
                proc.returncode,
                stderr_text[:300],
            )
            return None

        return _finish_recording(
            self.runtime_dir, b"".join(chunks), started=started, log=self.log
        )


def _device_field(dev, key: str, default=None):
    if hasattr(dev, "get"):
        try:
            return dev.get(key, default)
        except Exception:  # noqa: BLE001
            pass
    return getattr(dev, key, default)


def _device_name(dev) -> str:
    return str(_device_field(dev, "name", "") or "").strip()


def _device_input_channels(dev) -> int:
    try:
        return int(_device_field(dev, "max_input_channels", 0) or 0)
    except (TypeError, ValueError):
        return 0


def resolve_input_device(devices, source: str) -> tuple[int | None, str | None]:
    """Resolve ``audio.source`` (index or name substring) to a device index.

    Returns ``(device_index, error)``. An empty source returns ``(None, None)``
    meaning the system default input. ``device_index`` is ``None`` for the
    default device. Errors are human-readable log messages.
    """
    source = (source or "").strip()
    items = list(devices or [])
    inputs = [i for i, dev in enumerate(items) if _device_input_channels(dev) > 0]
    if not inputs:
        return None, "no input device found"
    if not source:
        return None, None
    if source.isdigit():
        idx = int(source)
        if idx < 0 or idx >= len(items):
            return None, f"audio source {source!r} is out of range"
        if idx not in inputs:
            return None, f"audio source {source!r} is not an input device"
        return idx, None
    needle = source.casefold()
    for idx in inputs:
        if _device_name(items[idx]).casefold() == needle:
            return idx, None
    for idx in inputs:
        if needle in _device_name(items[idx]).casefold():
            return idx, None
    available = ", ".join(f"{i}: {_device_name(items[i])}" for i in inputs)
    return None, f"audio source {source!r} not found (available inputs: {available})"


class SoundDeviceRecorder:
    """Windows capture via sounddevice/PortAudio (WASAPI)."""

    def __init__(
        self,
        cfg: AudioConfig,
        runtime_dir: Path,
        logger: logging.Logger | None = None,
        sd=None,
    ):
        self.cfg = cfg
        self.runtime_dir = Path(runtime_dir)
        self.log = logger or logging.getLogger("pushnote.audio")
        self._sd = sd

    def _module(self):
        if self._sd is not None:
            return self._sd
        import sounddevice  # noqa: PLC0415

        return sounddevice

    def record(
        self,
        stop_event: threading.Event,
        cancel_event: threading.Event | None = None,
    ) -> Recording | None:
        started = time.monotonic()
        skip_until = started + max(0.0, self.cfg.startup_skip_s)
        threshold = self.cfg.speech_threshold
        hold_s = max(0.0, self.cfg.silence_hold_ms / 1000.0)
        max_s = max(0.1, float(self.cfg.max_seconds))

        try:
            sd = self._module()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("sounddevice is unavailable: %s", exc)
            return None

        try:
            devices = list(sd.query_devices())
        except Exception as exc:  # noqa: BLE001
            self.log.warning("could not query audio input devices: %s", exc)
            return None

        device, error = resolve_input_device(devices, self.cfg.source)
        if error:
            self.log.warning("%s", error)
            return None

        chunks: list[bytes] = []
        speech = False
        last_loud = 0.0
        blocks = 0
        max_rms = 0.0
        stream = None
        try:
            try:
                stream = sd.InputStream(
                    samplerate=RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=BLOCK_FRAMES,
                    device=device,
                )
                stream.start()
            except Exception as exc:  # noqa: BLE001 - PortAudioError & friends
                self.log.warning(
                    "failed to open audio input device %r: %s",
                    self.cfg.source or device,
                    exc,
                )
                return None

            while True:
                if cancel_event is not None and cancel_event.is_set():
                    break
                if stop_event.is_set():
                    break
                now = time.monotonic()
                if now - started >= max_s:
                    self.log.info("capture hit max_seconds=%s", self.cfg.max_seconds)
                    break
                try:
                    result = stream.read(BLOCK_FRAMES)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("audio input read failed: %s", exc)
                    break
                data = result[0] if isinstance(result, tuple) else result
                if isinstance(data, (bytes, bytearray)):
                    block = bytes(data)
                else:
                    try:
                        block = (
                            np.asarray(data)
                            .astype(np.int16, copy=False)
                            .reshape(-1)
                            .tobytes()
                        )
                    except Exception as exc:  # noqa: BLE001
                        self.log.warning(
                            "audio input read produced invalid data: %s", exc
                        )
                        break
                if not block:
                    break
                now = time.monotonic()
                if now < skip_until:
                    # Harmless on WASAPI; keeps pw-record's config semantics.
                    continue
                chunks.append(block)
                blocks += 1
                block_even = block[:-1] if len(block) % 2 else block
                rms = _rms_int16(block_even)
                if rms > max_rms:
                    max_rms = rms
                if rms > threshold:
                    speech = True
                    last_loud = now
                if speech and last_loud and (now - last_loud) >= hold_s:
                    self.log.info("capture auto-stopped after %.2fs silence", hold_s)
                    break
        finally:
            if stream is not None:
                try:
                    stream.stop()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass

        if cancel_event is not None and cancel_event.is_set():
            return None
        if not speech:
            self.log.info(
                "no speech detected (blocks=%d max_rms=%.0f elapsed=%.2fs source=%r)",
                blocks,
                max_rms,
                time.monotonic() - started,
                self.cfg.source,
            )
            return None

        return _finish_recording(
            self.runtime_dir, b"".join(chunks), started=started, log=self.log
        )


class AudioRecorder:
    """Facade that picks the platform capture backend (or an injected one)."""

    def __init__(
        self,
        cfg: AudioConfig,
        runtime_dir: Path,
        logger: logging.Logger | None = None,
        backend=None,
    ):
        self.cfg = cfg
        self.runtime_dir = Path(runtime_dir)
        self.log = logger or logging.getLogger("pushnote.audio")
        if backend is None:
            if paths.is_windows():
                backend = SoundDeviceRecorder(cfg, self.runtime_dir, self.log)
            else:
                backend = PwRecordRecorder(cfg, self.runtime_dir, self.log)
        self.backend = backend

    def command(self) -> list[str]:
        return PwRecordRecorder(self.cfg, self.runtime_dir, self.log).command()

    def record(
        self,
        stop_event: threading.Event,
        cancel_event: threading.Event | None = None,
    ) -> Recording | None:
        return self.backend.record(stop_event, cancel_event)
