"""Desktop notifications and kdialog preview (headless fallback)."""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time

from .config import PreviewConfig
from .context import Context
from .formatter import context_chips

log = logging.getLogger("pushnote.notifier")


def preview_title(context: Context | None) -> str:
    chips = context_chips(context)
    if not chips:
        return "pushnote"
    return "pushnote — " + " · ".join(chips)


class Notifier:
    def __init__(self, cfg: PreviewConfig):
        self.mode = cfg.mode
        self.timeout_s = float(cfg.timeout_s)
        self.kdialog = shutil.which("kdialog")
        self.notify_send = shutil.which("notify-send")

    def popup(self, message: str, seconds: int = 5, title: str = "pushnote") -> None:
        """Fire-and-forget toast via kdialog --passivepopup, else notify-send."""
        try:
            if self.kdialog:
                subprocess.Popen(
                    [
                        self.kdialog,
                        "--title",
                        title,
                        "--passivepopup",
                        message,
                        str(int(seconds)),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            elif self.notify_send:
                subprocess.Popen(
                    [
                        self.notify_send,
                        "-t",
                        str(int(seconds * 1000)),
                        "-a",
                        "pushnote",
                        title,
                        message,
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        except OSError as exc:
            log.debug("notification failed: %s", exc)

    def recording_indicator(self) -> None:
        self.popup("● pushnote recording — press Meta+Alt+N to stop", seconds=8)

    def edit(
        self,
        title: str,
        text: str,
        prompt: str = "Edit note, Enter to save, Esc to discard",
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, bool]:
        """Open the preview inputbox. Returns (text, should_save).

        - mode "auto" (or kdialog missing): save text as-is.
        - timeout: save text as-is.
        - Esc / non-zero exit: discard.
        - cancel_event: kill the dialog and discard.
        """
        if self.mode != "kdialog" or not self.kdialog:
            if self.mode == "kdialog" and not self.kdialog:
                log.warning("kdialog not found; saving transcript without preview")
                self.popup(
                    "pushnote: kdialog missing — saved transcript as-is", seconds=6
                )
            return text, True

        try:
            proc = subprocess.Popen(
                [self.kdialog, "--title", title, "--inputbox", prompt, text],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except OSError as exc:
            log.warning("failed to launch kdialog: %s; saving as-is", exc)
            self.popup(
                "pushnote: preview unavailable — saved transcript as-is", seconds=6
            )
            return text, True

        deadline = time.monotonic() + self.timeout_s if self.timeout_s > 0 else None
        timed_out = False
        cancelled = False
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                proc.kill()
                proc.wait()
                break
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                proc.kill()
                proc.wait()
                break
            time.sleep(0.05)

        if timed_out:
            log.info("preview timed out after %.0fs; saving as-is", self.timeout_s)
            return text, True
        if cancelled:
            return text, False
        out = proc.stdout.read() if proc.stdout is not None else ""
        if proc.returncode == 0:
            edited = out.strip()
            if edited:
                return edited, True
            log.info("preview returned empty text (rc=0); discarding")
            return text, False
        log.info("preview discarded (rc=%s)", proc.returncode)
        return text, False
