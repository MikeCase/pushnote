"""Speech-to-text: warm faster-whisper model, CPU fallback, prompt bias."""

from __future__ import annotations

import logging
import threading
import time
import tomllib
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import STTConfig
from .context import Context
from .cuda_dll import register_cuda_dll_dirs

RATE = 16000


class SttError(Exception):
    """Raised when transcription cannot be completed."""


@dataclass
class SttResult:
    text: str
    audio_s: float = 0.0
    transcribe_s: float = 0.0
    load_s: float = 0.0
    device: str = ""
    language: str = "en"
    segments: int = 0


def decode_wav(path: Path, target_rate: int = RATE) -> np.ndarray:
    """Decode mono s16 WAV with stdlib wave + numpy; DC-remove and peak-normalize."""
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        sampwidth = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.getnframes()
        raw = wav.readframes(frames)
    if channels != 1 or sampwidth != 2:
        raise ValueError(
            f"expected mono s16 WAV, got channels={channels} sampwidth={sampwidth}"
        )
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if rate != target_rate and data.size > 1:
        n_target = max(1, int(round(data.size * target_rate / rate)))
        x_old = np.linspace(0.0, 1.0, num=data.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=n_target, endpoint=False)
        data = np.interp(x_new, x_old, data).astype(np.float32)

    if data.size == 0:
        return data.astype(np.float32)
    data = data - float(data.mean())
    peak = float(np.abs(data).max())
    if peak > 0:
        data = data / peak * 0.9  # headset mic is quiet; normalize before STT
    return data.astype(np.float32)


def load_terms(cwd: str | None) -> list[str]:
    """Read `terms = [...]` from the nearest `.pushnote.toml` up the tree."""
    if not cwd:
        return []
    try:
        start = Path(cwd)
    except (TypeError, ValueError):
        return []
    if not start.is_dir():
        return []
    for directory in (start, *start.parents):
        candidate = directory / ".pushnote.toml"
        try:
            if candidate.is_file():
                raw = tomllib.loads(candidate.read_text(encoding="utf-8"))
                terms = raw.get("terms")
                if isinstance(terms, list):
                    return [str(t).strip() for t in terms if str(t).strip()]
                return []
        except (OSError, tomllib.TOMLDecodeError):
            return []
        if (directory / ".git").exists():
            break
    return []


def build_initial_prompt(
    context: Context | None,
    terms: list[str] | None = None,
    max_words: int = 200,
) -> str | None:
    """Assemble a short prompt from context + per-repo glossary (≤ ~200 words)."""
    parts: list[str] = []
    if context is not None:
        labels: list[str] = []
        if context.repo:
            labels.append(f"repo {context.repo}")
        if context.branch:
            labels.append(f"branch {context.branch}")
        if context.file:
            labels.append(f"file {context.file}")
        if labels:
            parts.append("Context: " + ", ".join(labels) + ".")

    glossary = (
        list(terms)
        if terms is not None
        else load_terms(context.cwd if context else None)
    )
    if glossary:
        parts.append("Terms: " + ", ".join(glossary) + ".")

    prompt = " ".join(parts).strip()
    if not prompt:
        return None
    words = prompt.split()
    if len(words) > max_words:
        prompt = " ".join(words[:max_words])
    return prompt


class SttEngine:
    def __init__(self, cfg: STTConfig, logger: logging.Logger | None = None):
        self.cfg = cfg
        self.log = logger or logging.getLogger("pushnote.stt")
        self._model = None
        self._device = cfg.device
        self._compute_type = cfg.compute_type
        self._load_s = 0.0
        self._lock = threading.Lock()

    def _load(self, device: str, compute_type: str):
        if str(device).strip().lower() != "cpu":
            try:
                register_cuda_dll_dirs(self.log)
            except Exception as exc:  # noqa: BLE001
                self.log.debug("CUDA DLL directory setup failed: %s", exc)
        from faster_whisper import WhisperModel

        t0 = time.monotonic()
        model = WhisperModel(self.cfg.model, device=device, compute_type=compute_type)
        elapsed = time.monotonic() - t0
        self.log.info(
            "loaded model=%s device=%s compute_type=%s load_s=%.2f",
            self.cfg.model,
            device,
            compute_type,
            elapsed,
        )
        return model, elapsed

    def _ensure_model(self) -> bool:
        if self._model is not None:
            return True
        try:
            model, elapsed = self._load(self._device, self._compute_type)
        except Exception as exc:  # noqa: BLE001
            if self._device != "cpu":
                self.log.warning(
                    "STT load failed on %s (%s); falling back to cpu/int8",
                    self._device,
                    exc,
                )
                try:
                    model, elapsed = self._load("cpu", "int8")
                    self._device = "cpu"
                    self._compute_type = "int8"
                except Exception as exc2:  # noqa: BLE001
                    self.log.error("STT cpu load failed: %s", exc2)
                    return False
            else:
                self.log.error("STT load failed: %s", exc)
                return False
        self._model = model
        self._load_s = elapsed
        return True

    def warm(self) -> bool:
        """Load the model once at daemon startup; failure is non-fatal."""
        with self._lock:
            return self._ensure_model()

    def _run(self, model, audio: np.ndarray, prompt: str | None):
        segments, info = model.transcribe(
            audio,
            language=self.cfg.language,
            beam_size=5,
            vad_filter=True,
            initial_prompt=prompt,
        )
        seg_list = list(segments)
        return seg_list, info

    def transcribe(self, wav_path: Path, prompt: str | None = None) -> SttResult:
        with self._lock:
            audio = decode_wav(Path(wav_path))
            audio_s = len(audio) / float(RATE)
            if not self._ensure_model():
                raise SttError("STT model unavailable")

            t0 = time.monotonic()
            try:
                segments, info = self._run(self._model, audio, prompt)
            except Exception as exc:  # noqa: BLE001
                if self._device != "cpu":
                    self.log.warning(
                        "STT transcribe failed on %s (%s); retrying on cpu/int8",
                        self._device,
                        exc,
                    )
                    try:
                        model, elapsed = self._load("cpu", "int8")
                        self._model = model
                        self._device = "cpu"
                        self._compute_type = "int8"
                        self._load_s = elapsed
                        t0 = time.monotonic()
                        segments, info = self._run(self._model, audio, prompt)
                    except Exception as exc2:  # noqa: BLE001
                        raise SttError(f"STT failed: {exc2}") from exc2
                else:
                    raise SttError(f"STT failed: {exc}") from exc

            elapsed = time.monotonic() - t0
            text = " ".join(
                s.text.strip() for s in segments if getattr(s, "text", "")
            ).strip()
            duration = getattr(info, "duration", None) or audio_s
            self.log.info(
                "transcribed audio_s=%.2f transcribe_s=%.2f rtf=%.2f device=%s model=%s segments=%d",
                audio_s,
                elapsed,
                elapsed / max(float(duration), 1e-6),
                self._device,
                self.cfg.model,
                len(segments),
            )
            return SttResult(
                text=text,
                audio_s=audio_s,
                transcribe_s=elapsed,
                load_s=self._load_s,
                device=self._device,
                language=self.cfg.language,
                segments=len(segments),
            )
