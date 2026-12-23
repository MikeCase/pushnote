"""Audio capture backends: PipeWire ``pw-record`` on POSIX, sounddevice on Windows."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import paths
from .config import AudioConfig
from .procutil import no_window_kwargs

RATE = 16000
BLOCK_BYTES = 3200  # 1600 samples = 0.1s of s16 mono
BLOCK_FRAMES = RATE // 10  # 1600 frames = 0.1s at 16 kHz
# A manual stop always transcribes what was captured, even if it never crossed
# speech_threshold; drop only accidental sub-0.3s taps.
MIN_MANUAL_STOP_S = 0.3

log = logging.getLogger("pushnote.audio")

# Track open PortAudio streams so a device-list refresh (which terminates and
# re-initializes PortAudio) never kills a live recording. Guarded by _stream_lock.
_stream_lock = threading.Lock()
_active_streams = 0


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

        Returns None if cancelled/error, or if no speech was detected. A manual
        stop (``stop_event`` set externally) keeps the capture even below the
        speech threshold, as long as at least ``MIN_MANUAL_STOP_S`` was recorded.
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
                **no_window_kwargs(),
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
            elapsed = time.monotonic() - started
            captured_s = sum(len(chunk) for chunk in chunks) / 2.0 / RATE
            if stop_event.is_set() and captured_s >= MIN_MANUAL_STOP_S:
                self.log.info(
                    "manual stop: keeping %.2fs capture (below speech threshold, "
                    "max_rms=%.0f blocks=%d elapsed=%.2fs)",
                    captured_s,
                    max_rms,
                    blocks,
                    elapsed,
                )
            else:
                self.log.info(
                    "no speech detected (blocks=%d max_rms=%.0f elapsed=%.2fs "
                    "manual_stop=%s captured_s=%.2f rc=%s stderr=%r)",
                    blocks,
                    max_rms,
                    elapsed,
                    stop_event.is_set(),
                    captured_s,
                    proc.returncode,
                    stderr_text[:300],
                )
                return None

        return _finish_recording(
            self.runtime_dir, b"".join(chunks), started=started, log=self.log
        )


def refresh_devices(sd) -> bool:
    """Re-enumerate PortAudio devices so hot-plugged mics become visible.

    sounddevice/PortAudio caches the device list at ``Pa_Initialize``; a
    long-running process (daemon or tray) never sees devices enumerated later.
    ``_terminate()`` + ``_initialize()`` is sounddevice's way to rebuild it.
    Skipped while any stream is active (so a concurrent probe cannot kill a
    live recording). No-op when the hooks are absent; never raises.
    """
    terminate = getattr(sd, "_terminate", None)
    initialize = getattr(sd, "_initialize", None)
    if not (callable(terminate) and callable(initialize)):
        return False
    with _stream_lock:
        if _active_streams > 0:
            log.debug(
                "skipping PortAudio refresh: %d audio stream(s) active",
                _active_streams,
            )
            return False
        try:
            terminate()
            initialize()
        except Exception as exc:  # noqa: BLE001
            log.debug("PortAudio refresh failed: %s", exc)
            return False
    log.debug("PortAudio devices refreshed")
    return True


def _acquire_active_stream() -> None:
    global _active_streams
    with _stream_lock:
        _active_streams += 1


def _release_active_stream() -> None:
    global _active_streams
    with _stream_lock:
        if _active_streams > 0:
            _active_streams -= 1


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


_LEADING_INDEX_RE = re.compile(r"^\d+\s*-\s*")
_HOSTAPI_SUFFIX_RE = re.compile(
    r"\s*(?:[,(]\s*|\s+-\s+|\s+)"
    r"(?:(?:windows\s+)?(?:wasapi|wdm-?ks|directsound|mme|asio))"
    r"\s*[)]?\s*$",
    re.IGNORECASE,
)


def clean_device_name(name: str | None) -> str:
    """Strip hostapi suffixes (``, Windows WASAPI`` etc.) from a device name."""
    raw = str(name or "").strip()
    text = raw
    while text:
        stripped = _HOSTAPI_SUFFIX_RE.sub("", text).strip()
        if stripped == text or not stripped:
            break
        text = stripped
    return text or raw


def normalize_device_name(name: str | None) -> str:
    """Case-folded name for matching (hostapi suffix and leading ``N-`` gone)."""
    text = clean_device_name(name).casefold()
    text = _LEADING_INDEX_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def is_wasapi_hostapi(name: str | None) -> bool:
    return "wasapi" in str(name or "").casefold()


@dataclass(frozen=True)
class InputDevice:
    index: int
    name: str
    label: str
    hostapi: str
    max_input_channels: int
    default_samplerate: float

    @property
    def is_wasapi(self) -> bool:
        return is_wasapi_hostapi(self.hostapi)


def query_hostapis(sd) -> list:
    try:
        return list(sd.query_hostapis())
    except Exception:  # noqa: BLE001
        return []


def query_default_input_name(sd) -> str:
    """Name of sounddevice's default input device (MME on Windows, truncated)."""
    try:
        info = sd.query_devices(kind="input")
    except Exception:  # noqa: BLE001
        return ""
    if isinstance(info, (list, tuple)):
        info = info[0] if info else {}
    return str(_device_field(info, "name", "") or "").strip()


def _hostapi_name(hostapis, dev) -> str:
    if not hostapis:
        return ""
    raw = _device_field(dev, "hostapi", None)
    try:
        index = int(raw)
    except (TypeError, ValueError):
        return ""
    if 0 <= index < len(hostapis):
        return str(_device_field(hostapis[index], "name", "") or "").strip()
    return ""


def _device_samplerate(dev) -> float:
    try:
        rate = float(_device_field(dev, "default_samplerate", 0) or 0)
    except (TypeError, ValueError):
        rate = 0.0
    return rate if rate > 0 else 48000.0


def input_devices(devices, hostapis=None) -> list[InputDevice]:
    """Build ``InputDevice`` records for every device with input channels."""
    out: list[InputDevice] = []
    items = list(devices or [])
    hostapi_list = list(hostapis or [])
    for index, dev in enumerate(items):
        channels = _device_input_channels(dev)
        if channels <= 0:
            continue
        name = _device_name(dev)
        out.append(
            InputDevice(
                index=index,
                name=name,
                label=clean_device_name(name) or f"Input {index}",
                hostapi=_hostapi_name(hostapi_list, dev),
                max_input_channels=channels,
                default_samplerate=_device_samplerate(dev),
            )
        )
    return out


def _name_match_rank(candidate: str, needle: str) -> int:
    cand = normalize_device_name(candidate)
    want = normalize_device_name(needle)
    if not cand or not want:
        return 0
    if cand == want:
        return 3
    # Prefix matches matter: Windows MME truncates names at 31 characters.
    if cand.startswith(want) or want.startswith(cand):
        return 2
    if want in cand or cand in want:
        return 1
    return 0


def best_device_match(devices: list[InputDevice], name: str) -> InputDevice | None:
    best: InputDevice | None = None
    best_rank = 0
    for dev in devices:
        rank = max(_name_match_rank(dev.name, name), _name_match_rank(dev.label, name))
        if rank > best_rank:
            best = dev
            best_rank = rank
            if rank == 3:
                break
    return best


def _wasapi_hostapi_default_index(hostapis) -> int | None:
    for hostapi in hostapis or []:
        if not is_wasapi_hostapi(_device_field(hostapi, "name", "")):
            continue
        raw = _device_field(hostapi, "default_input_device", None)
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        if index >= 0:
            return index
    return None


def resolve_input_device(
    devices,
    source: str,
    *,
    hostapis=None,
    default_name: str = "",
) -> tuple[InputDevice | None, str | None]:
    """Resolve ``audio.source`` to an input device.

    ``source`` may be empty (system default), a device index, or a device
    name/substring. On Windows the WASAPI hostapi is preferred (16 kHz capture
    through MME/DirectSound is silent on some drivers), with native-rate
    fallback for non-WASAPI devices. Returns ``(InputDevice, None)`` or
    ``(None, error_message)``.
    """
    source = (source or "").strip()
    items = list(devices or [])
    hostapi_list = list(hostapis or [])
    infos = input_devices(items, hostapi_list)
    if not infos:
        return None, "no input device found"
    wasapi = [dev for dev in infos if dev.is_wasapi]

    if not source:
        if wasapi:
            if default_name:
                match = best_device_match(wasapi, default_name)
                if match is not None:
                    log.info(
                        "audio source default -> WASAPI device %d %r (%s) "
                        "matched default input name %r",
                        match.index,
                        match.label,
                        match.hostapi,
                        default_name,
                    )
                    return match, None
            default_idx = _wasapi_hostapi_default_index(hostapi_list)
            if default_idx is not None:
                for dev in wasapi:
                    if dev.index == default_idx:
                        log.info(
                            "audio source default -> WASAPI device %d %r (%s) "
                            "via WASAPI hostapi default endpoint "
                            "(default name %r not matched)",
                            dev.index,
                            dev.label,
                            dev.hostapi,
                            default_name,
                        )
                        return dev, None
            log.info(
                "audio source default -> first WASAPI device %d %r (%s)",
                wasapi[0].index,
                wasapi[0].label,
                wasapi[0].hostapi,
            )
            return wasapi[0], None
        if default_name:
            match = best_device_match(infos, default_name)
            if match is not None:
                log.info(
                    "no WASAPI input available; audio source default -> "
                    "non-WASAPI device %d %r (%s) matched default name %r",
                    match.index,
                    match.label,
                    match.hostapi or "unknown hostapi",
                    default_name,
                )
                return match, None
        log.info(
            "no WASAPI input available; audio source default -> first input "
            "device %d %r (%s)",
            infos[0].index,
            infos[0].label,
            infos[0].hostapi or "unknown hostapi",
        )
        return infos[0], None

    if source.isdigit():
        index = int(source)
        if index < 0 or index >= len(items):
            return None, f"audio source {source!r} is out of range"
        chosen = next((dev for dev in infos if dev.index == index), None)
        if chosen is None:
            return None, f"audio source {source!r} is not an input device"
        if not chosen.is_wasapi and wasapi:
            twin = best_device_match(wasapi, chosen.label)
            if twin is not None:
                log.info(
                    "audio source index %r (%r, %s) -> WASAPI device %d %r "
                    "(same device preferred over non-WASAPI)",
                    source,
                    chosen.label,
                    chosen.hostapi or "unknown hostapi",
                    twin.index,
                    twin.label,
                )
                return twin, None
            log.info(
                "audio source index %r -> non-WASAPI device %d %r (%s) "
                "(no WASAPI match)",
                source,
                chosen.index,
                chosen.label,
                chosen.hostapi or "unknown hostapi",
            )
        return chosen, None

    for pool in (wasapi, infos):
        match = best_device_match(pool, source)
        if match is not None:
            log.info(
                "audio source %r -> %sdevice %d %r (%s)",
                source,
                "WASAPI " if match.is_wasapi else "non-WASAPI ",
                match.index,
                match.label,
                match.hostapi or "unknown hostapi",
            )
            return match, None
    available = ", ".join(
        f"{dev.index}: {dev.label}" + (" [WASAPI]" if dev.is_wasapi else "")
        for dev in infos
    )
    return None, f"audio source {source!r} not found (available inputs: {available})"


def resample_to_rate(
    samples: np.ndarray, source_rate: float, target_rate: int = RATE
) -> np.ndarray:
    """Linear-interpolation resample of mono int16 samples to ``target_rate``."""
    arr = np.asarray(samples, dtype=np.int16).reshape(-1)
    if arr.size == 0:
        return arr
    try:
        rate = float(source_rate)
    except (TypeError, ValueError):
        rate = float(target_rate)
    if rate <= 0 or abs(rate - target_rate) < 1e-6:
        return arr.astype(np.int16, copy=False)
    n_out = max(1, int(round(arr.size * target_rate / rate)))
    if arr.size == 1:
        return np.full(n_out, arr[0], dtype=np.int16)
    x_old = np.arange(arr.size, dtype=np.float64)
    x_new = np.arange(n_out, dtype=np.float64) * (rate / target_rate)
    x_new = np.minimum(x_new, arr.size - 1)
    resampled = np.interp(x_new, x_old, arr.astype(np.float32))
    return np.clip(np.round(resampled), -32768, 32767).astype(np.int16)


def _block_to_mono_int16(data, channels: int = 1) -> np.ndarray:
    """Convert one sounddevice block to mono int16 (mean across channels)."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        raw = bytes(data)
        if len(raw) % 2:
            raw = raw[:-1]
        arr = np.frombuffer(raw, dtype="<i2").astype(np.int16)
        if channels > 1 and arr.size and arr.size % channels == 0:
            mono = arr.reshape(-1, channels).astype(np.float32).mean(axis=1)
            return np.clip(np.round(mono), -32768, 32767).astype(np.int16)
        return arr
    arr = np.asarray(data)
    if arr.size == 0:
        return np.empty(0, dtype=np.int16)
    if arr.ndim > 1:
        if arr.shape[1] == 1:
            arr = arr[:, 0]
        else:
            arr = arr.astype(np.float32).mean(axis=1)
    else:
        arr = arr.reshape(-1)
    if arr.dtype != np.int16:
        if np.issubdtype(arr.dtype, np.floating):
            arr = np.round(arr)
        arr = np.clip(arr, -32768, 32767).astype(np.int16)
    return arr.astype(np.int16, copy=False)


def _rms_int16_samples(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    values = samples.astype(np.float32)
    return float(np.sqrt(np.mean(values * values)))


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

        # Re-enumerate PortAudio so a mic hot-plugged after the process started
        # (e.g. a wireless headset turned on later) is visible and can be
        # resolved as the default input. Skipped if a stream is active.
        refresh_devices(sd)
        try:
            devices = list(sd.query_devices())
        except Exception as exc:  # noqa: BLE001
            self.log.warning("could not query audio input devices: %s", exc)
            return None
        hostapis = query_hostapis(sd)
        default_name = (
            query_default_input_name(sd) if not self.cfg.source.strip() else ""
        )

        chosen, error = resolve_input_device(
            devices,
            self.cfg.source,
            hostapis=hostapis,
            default_name=default_name,
        )
        if error or chosen is None:
            self.log.warning("%s", error or "no input device found")
            return None

        native_sr = max(1, int(round(chosen.default_samplerate)))
        channels = max(1, min(2, chosen.max_input_channels))
        block_frames = max(1, int(round(native_sr * 0.1)))
        self.log.info(
            "audio input device=%d name=%r hostapi=%r rate=%d channels=%d",
            chosen.index,
            chosen.label,
            chosen.hostapi,
            native_sr,
            channels,
        )

        mono_chunks: list[np.ndarray] = []
        speech = False
        last_loud = 0.0
        blocks = 0
        max_rms = 0.0
        stream = None
        _acquire_active_stream()
        try:
            try:
                stream = sd.InputStream(
                    samplerate=native_sr,
                    channels=channels,
                    dtype="int16",
                    blocksize=block_frames,
                    device=chosen.index,
                )
                stream.start()
            except Exception as exc:  # noqa: BLE001 - PortAudioError & friends
                self.log.warning(
                    "failed to open audio input device %d %r (%s, %d Hz, %dch): %s",
                    chosen.index,
                    chosen.label,
                    chosen.hostapi or "unknown hostapi",
                    native_sr,
                    channels,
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
                    result = stream.read(block_frames)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("audio input read failed: %s", exc)
                    break
                data = result[0] if isinstance(result, tuple) else result
                try:
                    mono = _block_to_mono_int16(data, channels)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("audio input read produced invalid data: %s", exc)
                    break
                if mono.size == 0:
                    break
                now = time.monotonic()
                if now < skip_until:
                    # Ignore start-up artifacts (same config semantics as pw-record).
                    continue
                mono_chunks.append(mono)
                blocks += 1
                rms = _rms_int16_samples(mono)
                if rms > max_rms:
                    max_rms = rms
                if rms > threshold:
                    speech = True
                    last_loud = now
                if speech and last_loud and (now - last_loud) >= hold_s:
                    self.log.info("capture auto-stopped after %.2fs silence", hold_s)
                    break
        finally:
            try:
                if stream is not None:
                    try:
                        stream.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass
            finally:
                _release_active_stream()

        if cancel_event is not None and cancel_event.is_set():
            return None
        if not speech:
            elapsed = time.monotonic() - started
            captured_s = sum(int(chunk.size) for chunk in mono_chunks) / float(
                native_sr
            )
            if stop_event.is_set() and captured_s >= MIN_MANUAL_STOP_S:
                self.log.info(
                    "manual stop: keeping %.2fs capture (below speech threshold, "
                    "max_rms=%.0f blocks=%d elapsed=%.2fs device=%r hostapi=%r)",
                    captured_s,
                    max_rms,
                    blocks,
                    elapsed,
                    chosen.label,
                    chosen.hostapi,
                )
            else:
                self.log.info(
                    "no speech detected (blocks=%d max_rms=%.0f elapsed=%.2fs "
                    "manual_stop=%s captured_s=%.2f device=%r hostapi=%r source=%r)",
                    blocks,
                    max_rms,
                    elapsed,
                    stop_event.is_set(),
                    captured_s,
                    chosen.label,
                    chosen.hostapi,
                    self.cfg.source,
                )
                return None

        native = np.concatenate(mono_chunks)
        resampled = resample_to_rate(native, native_sr, RATE)
        self.log.info(
            "capture device=%r hostapi=%r native_rate=%d channels=%d "
            "native_samples=%d out_samples=%d",
            chosen.label,
            chosen.hostapi,
            native_sr,
            channels,
            int(native.size),
            int(resampled.size),
        )
        data = resampled.astype("<i2", copy=False).tobytes()
        return _finish_recording(self.runtime_dir, data, started=started, log=self.log)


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
