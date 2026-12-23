"""Desktop notifications and preview (Rune overlay, kdialog fallback)."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import focus, paths
from .config import PreviewConfig
from .context import Context
from .formatter import context_chips
from .procutil import no_window_kwargs, terminate_process_tree

log = logging.getLogger("pushnote.notifier")

# Daemon-side backstop timeout beyond the overlay's own idle timeout.
BACKSTOP_GRACE_S = 10.0
# Used when timeout_s <= 0 (overlay auto-save disabled).
BACKSTOP_DISABLED_S = 3600.0

_DESTINATION_LABELS = {
    "markdown": "Markdown",
    "notecraft": "Notecraft",
    "anchor": "Anchor",
}


def preview_title(context: Context | None) -> str:
    chips = context_chips(context)
    if not chips:
        return "pushnote"
    return "pushnote — " + " · ".join(chips)


def destination_label(sink: str | None) -> str:
    """Friendly sink label for the overlay (``markdown`` -> ``Markdown``)."""
    name = (sink or "").strip()
    if not name:
        return ""
    known = _DESTINATION_LABELS.get(name.lower())
    if known:
        return known
    return name.replace("_", " ").replace("-", " ").title()


def _is_executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def repo_root() -> Path:
    """Repo root derived from the installed package location."""
    return Path(__file__).resolve().parents[2]


def resolve_overlay_bin(overlay_bin: str = "") -> str | None:
    """Find the Rune overlay binary.

    Explicit ``overlay_bin`` / ``PUSHNOTE_OVERLAY_BIN`` win outright (missing
    file -> None, no fall-through). Otherwise search install locations
    (``~/.local/bin`` on POSIX, ``%LOCALAPPDATA%\\Programs\\pushnote\\bin`` on
    Windows), then the repo release build, then PATH.
    """
    explicit = (overlay_bin or os.environ.get("PUSHNOTE_OVERLAY_BIN") or "").strip()
    if explicit:
        path = paths.expand_path(explicit)
        return str(path) if _is_executable(path) else None

    if paths.is_windows():
        candidates = [
            paths.localappdata_dir()
            / "Programs"
            / "pushnote"
            / "bin"
            / "pushnote-overlay.exe",
            repo_root() / "overlay" / "target" / "release" / "pushnote-overlay.exe",
        ]
        for candidate in candidates:
            if _is_executable(candidate):
                return str(candidate)
        found = shutil.which("pushnote-overlay.exe") or shutil.which("pushnote-overlay")
        return found or None

    candidates = [
        paths.home_dir() / ".local" / "bin" / "pushnote-overlay",
        repo_root() / "overlay" / "target" / "release" / "pushnote-overlay",
    ]
    for candidate in candidates:
        if _is_executable(candidate):
            return str(candidate)

    found = shutil.which("pushnote-overlay")
    return found or None


@dataclass
class PreviewResult:
    """Outcome of a preview: ``action`` is save, discard, or rerecord.

    ``destination`` is the selected sink id reported by the overlay picker,
    or ``None`` when no picker was shown / nothing was reported.
    """

    action: str = "save"
    text: str = ""
    destination: str | None = None

    @property
    def should_save(self) -> bool:
        return self.action == "save"


def _parse_destination(obj: dict) -> str | None:
    value = obj.get("destination")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def parse_overlay_output(output: str) -> PreviewResult | None:
    """Parse the overlay's single JSON line; None if malformed."""
    lines = [line for line in (output or "").splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    try:
        obj = json.loads(lines[0])
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    action = obj.get("action")
    destination = _parse_destination(obj)
    if action == "discard":
        return PreviewResult("discard", "", destination)
    if action == "rerecord":
        return PreviewResult("rerecord", "", destination)
    if action == "save":
        text = obj.get("text", "")
        if not isinstance(text, str):
            return None
        if not text.strip():
            return PreviewResult("discard", "", destination)
        return PreviewResult("save", text, destination)
    return None


class Notifier:
    def __init__(self, cfg: PreviewConfig):
        self.mode = (cfg.mode or "auto").strip().lower()
        self.timeout_s = float(cfg.timeout_s)
        self.overlay_bin = resolve_overlay_bin(cfg.overlay_bin)
        if paths.is_windows():
            # No POSIX toast/preview tools on Windows: notifications log-only,
            # preview falls back to save-as-is.
            self.kdialog = None
            self.notify_send = None
            self.gdbus = None
        else:
            self.kdialog = shutil.which("kdialog")
            self.notify_send = shutil.which("notify-send")
            self.gdbus = shutil.which("gdbus")

    def popup(self, message: str, seconds: int = 5, title: str = "pushnote") -> None:
        """Fire-and-forget toast: gdbus Notify, else kdialog, else notify-send."""
        try:
            if self.gdbus:
                subprocess.Popen(
                    [
                        self.gdbus,
                        "call",
                        "--session",
                        "--dest",
                        "org.freedesktop.Notifications",
                        "--object-path",
                        "/org/freedesktop/Notifications",
                        "--method",
                        "org.freedesktop.Notifications.Notify",
                        "pushnote",
                        "0",
                        "",
                        title,
                        message,
                        "[]",
                        "{}",
                        str(int(seconds * 1000)),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    **no_window_kwargs(),
                )
            elif self.kdialog:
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
                    **no_window_kwargs(),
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
                    **no_window_kwargs(),
                )
            elif paths.is_windows():
                log.debug(
                    "desktop notifications not implemented on Windows: %s", message
                )
        except OSError as exc:
            log.debug("notification failed: %s", exc)

    def recording_indicator(self, hotkey: str = "") -> None:
        shortcut = (hotkey or "").strip()
        message = (
            f"● pushnote recording — press {shortcut} to stop"
            if shortcut
            else "● pushnote recording"
        )
        self.popup(message, seconds=8)

    # ------------------------------------------------------------------
    # preview dispatch
    # ------------------------------------------------------------------

    def edit(
        self,
        title: str,
        text: str,
        prompt: str = "Edit note, Enter to save, Esc to discard",
        cancel_event: threading.Event | None = None,
        chips: list[str] | None = None,
        destination: str = "",
        destinations: list[tuple[str, str]] | None = None,
        default_destination: str | None = None,
    ) -> PreviewResult:
        """Show the preview and return a PreviewResult(action, text, destination).

        ``destinations`` is the picker's ``(id, label)`` list; ``destination``
        remains the old static label used when no picker is supplied.

        mode "overlay": overlay, else kdialog, else save as-is.
        mode "auto": overlay if found, else kdialog, else save as-is.
        mode "kdialog": kdialog, else save as-is.
        mode "none": save as-is (no preview).
        """
        mode = self.mode
        if mode == "none":
            return PreviewResult("save", text)

        if mode == "kdialog":
            if not self.kdialog:
                log.warning("kdialog not found; saving transcript without preview")
                self.popup(
                    "pushnote: kdialog missing — saved transcript as-is", seconds=6
                )
                return PreviewResult("save", text)
            return self._edit_kdialog(title, text, prompt, cancel_event)

        if self.overlay_bin:
            return self._edit_overlay(
                title,
                text,
                prompt,
                cancel_event,
                chips or [],
                destination,
                destinations or [],
                default_destination,
            )

        if mode == "overlay":
            log.info("overlay binary not found; falling back to kdialog")
        if self.kdialog:
            return self._edit_kdialog(title, text, prompt, cancel_event)

        log.warning("no preview backend available; saving transcript as-is")
        if mode != "auto":
            self.popup(
                "pushnote: preview unavailable — saved transcript as-is", seconds=6
            )
        return PreviewResult("save", text)

    # ------------------------------------------------------------------
    # kdialog (fallback) path
    # ------------------------------------------------------------------

    def _edit_kdialog(
        self,
        title: str,
        text: str,
        prompt: str,
        cancel_event: threading.Event | None,
    ) -> PreviewResult:
        try:
            proc = subprocess.Popen(
                [self.kdialog, "--title", title, "--inputbox", prompt, text],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                **no_window_kwargs(),
            )
        except OSError as exc:
            log.warning("failed to launch kdialog: %s; saving as-is", exc)
            self.popup(
                "pushnote: preview unavailable — saved transcript as-is", seconds=6
            )
            return PreviewResult("save", text)

        deadline = time.monotonic() + self.timeout_s if self.timeout_s > 0 else None
        timed_out = False
        cancelled = False
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                terminate_process_tree(proc)
                proc.wait()
                break
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                terminate_process_tree(proc)
                proc.wait()
                break
            time.sleep(0.05)

        if timed_out:
            log.info("preview timed out after %.0fs; saving as-is", self.timeout_s)
            return PreviewResult("save", text)
        if cancelled:
            log.info("preview cancelled")
            return PreviewResult("discard", "")
        out = proc.stdout.read() if proc.stdout is not None else ""
        if proc.returncode == 0:
            edited = out.strip()
            if edited:
                return PreviewResult("save", edited)
            log.info("preview returned empty text (rc=0); discarding")
            return PreviewResult("discard", "")
        log.info("preview discarded (rc=%s)", proc.returncode)
        return PreviewResult("discard", "")

    # ------------------------------------------------------------------
    # Rune overlay path
    # ------------------------------------------------------------------

    def _overlay_payload(
        self,
        text: str,
        chips: list[str],
        destination: str,
        destinations: list[tuple[str, str]] | None = None,
        default_destination: str | None = None,
    ) -> dict:
        timeout = self.timeout_s
        timeout_value: int | float = (
            int(timeout) if float(timeout).is_integer() else timeout
        )
        payload: dict = {
            "text": text,
            "chips": list(chips),
            "timeout_s": timeout_value,
        }
        options = [
            (str(sink_id), str(label))
            for sink_id, label in (destinations or [])
            if str(sink_id)
        ]
        if options:
            ids = [sink_id for sink_id, _ in options]
            chosen = default_destination if default_destination in ids else ids[0]
            payload["destinations"] = [
                {"id": sink_id, "label": label or sink_id} for sink_id, label in options
            ]
            payload["destination"] = chosen
        else:
            payload["destination"] = destination
        return payload

    def _overlay_fallback(
        self,
        title: str,
        text: str,
        prompt: str,
        cancel_event: threading.Event | None,
    ) -> PreviewResult:
        if self.kdialog:
            log.info("falling back to kdialog preview")
            return self._edit_kdialog(title, text, prompt, cancel_event)
        log.warning("preview fallback unavailable; saving transcript as-is")
        return PreviewResult("save", text)

    def _edit_overlay(
        self,
        title: str,
        text: str,
        prompt: str,
        cancel_event: threading.Event | None,
        chips: list[str],
        destination: str,
        destinations: list[tuple[str, str]] | None = None,
        default_destination: str | None = None,
    ) -> PreviewResult:
        payload = self._overlay_payload(
            text, chips, destination, destinations, default_destination
        )
        focus_win = focus.capture_active_window()
        try:
            try:
                proc = subprocess.Popen(
                    [self.overlay_bin],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    **no_window_kwargs(),
                )
            except OSError as exc:
                log.warning(
                    "failed to launch overlay %s: %s; falling back",
                    self.overlay_bin,
                    exc,
                )
                return self._overlay_fallback(title, text, prompt, cancel_event)

            try:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(payload))
                proc.stdin.close()
                proc.stdin = None
            except (OSError, ValueError) as exc:
                log.debug("overlay stdin write failed: %s", exc)

            backstop_s = (
                self.timeout_s + BACKSTOP_GRACE_S
                if self.timeout_s > 0
                else BACKSTOP_DISABLED_S
            )
            deadline = time.monotonic() + backstop_s
            cancelled = False
            backstop = False
            while True:
                rc = proc.poll()
                if rc is not None:
                    break
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    terminate_process_tree(proc)
                    break
                if time.monotonic() >= deadline:
                    backstop = True
                    log.warning(
                        "overlay backstop timeout after %.0fs; killing and saving as-is",
                        backstop_s,
                    )
                    terminate_process_tree(proc)
                    break
                time.sleep(0.05)

            try:
                out, err = proc.communicate(timeout=2.0)
            except subprocess.TimeoutExpired:
                terminate_process_tree(proc)
                try:
                    out, err = proc.communicate(timeout=2.0)
                except subprocess.TimeoutExpired:
                    out, err = "", ""
        finally:
            focus.restore_focus(focus_win)

        if cancelled:
            log.info("overlay preview cancelled")
            return PreviewResult("discard", "")
        if backstop:
            return PreviewResult("save", text)

        rc = proc.returncode
        result = parse_overlay_output(out) if rc == 0 else None
        if rc == 0 and result is not None:
            return result

        detail = (err or "").strip().splitlines()
        log.warning(
            "overlay preview failed (rc=%s) output=%r stderr=%r; falling back",
            rc,
            (out or "").strip()[:200],
            detail[0][:200] if detail else "",
        )
        return self._overlay_fallback(title, text, prompt, cancel_event)
