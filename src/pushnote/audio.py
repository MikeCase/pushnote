"""Audio capture from PipeWire via pw-record (verified in M0 spike)."""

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

from .config import AudioConfig

RATE = 16000
BLOCK_BYTES = 3200  # 1600 samples = 0.1s of s16 mono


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


class AudioRecorder:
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

        data = b"".join(chunks)
        if len(data) % 2:
            data = data[:-1]
        if not data:
            return None

        path = self._write_wav(data)
        samples = np.frombuffer(data, dtype=np.int16)
        duration_s = len(samples) / RATE
        peak = int(np.abs(samples).max()) if samples.size else 0
        rms = (
            float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
            if samples.size
            else 0.0
        )
        self.log.info(
            "captured audio_s=%.2f wall_s=%.2f peak=%d rms=%.0f",
            duration_s,
            time.monotonic() - started,
            peak,
            rms,
        )
        return Recording(path=path, duration_s=duration_s, peak=peak, rms=rms)

    def _write_wav(self, data: bytes) -> Path:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.runtime_dir, 0o700)
        except OSError:
            pass
        path = self.runtime_dir / f"recording-{int(time.time() * 1000)}.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(RATE)
            wav.writeframes(data)
        return path
