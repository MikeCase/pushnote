"""Stub audio/STT for daemon smoke tests (`pushnote daemon --stub`)."""

from __future__ import annotations

import math
import os
import struct
import time
import wave
from pathlib import Path

from .audio import RATE, Recording
from .stt import SttResult


class StubAudio:
    def __init__(self, runtime_dir: Path):
        self.runtime_dir = Path(runtime_dir)

    def record(self, stop_event, cancel_event=None) -> Recording | None:
        while not stop_event.wait(0.02):
            if cancel_event is not None and cancel_event.is_set():
                return None
        if cancel_event is not None and cancel_event.is_set():
            return None
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.runtime_dir, 0o700)
        except OSError:
            pass
        path = self.runtime_dir / f"recording-stub-{int(time.time() * 1000)}.wav"
        frames = int(RATE * 0.5)
        data = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / RATE)))
            for i in range(frames)
        )
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(RATE)
            wav.writeframes(data)
        return Recording(path=path, duration_s=0.5, peak=8000, rms=5657.0)


class StubSTT:
    def warm(self) -> bool:
        return True

    def transcribe(self, wav_path: Path, prompt: str | None = None) -> SttResult:
        return SttResult(
            text="stub transcript",
            audio_s=0.5,
            transcribe_s=0.0,
            load_s=0.0,
            device="stub",
            language="en",
            segments=1,
        )


class StubNotifier:
    """Headless notifier for smoke tests: logs instead of spawning dialogs."""

    def __init__(self, logger=None):
        import logging

        self.log = logger or logging.getLogger("pushnote.stub")
        self.popups: list[str] = []

    def popup(self, message: str, seconds: int = 5, title: str = "pushnote") -> None:
        self.popups.append(message)
        self.log.info("popup: %s", message)

    def recording_indicator(self, hotkey: str = "") -> None:
        shortcut = (hotkey or "").strip()
        message = (
            f"● pushnote recording — press {shortcut} to stop"
            if shortcut
            else "● pushnote recording"
        )
        self.popup(message, seconds=8)

    def edit(
        self,
        title: str,
        text: str,
        prompt: str = "",
        cancel_event=None,
        chips=None,
        destination: str = "",
        destinations: list[tuple[str, str]] | None = None,
        default_destination: str | None = None,
    ):
        from .notifier import PreviewResult

        self.log.info(
            "preview title=%r text_len=%d chips=%s destination=%r "
            "destinations=%s default=%r",
            title,
            len(text),
            chips or [],
            destination,
            [sink_id for sink_id, _ in (destinations or [])],
            default_destination,
        )
        return PreviewResult(
            "save",
            text,
            destination=default_destination if default_destination else None,
        )
