"""Command sink: run a user program with the note JSON on stdin."""

from __future__ import annotations

import json
import logging
import shlex
import subprocess

from .. import paths
from ..note import Note
from ..procutil import no_window_kwargs, terminate_process_tree
from .base import Receipt, SinkError
from .payload import note_payload
from .registry import register

log = logging.getLogger("pushnote.sinks.command")

DEFAULT_TIMEOUT_S = 15.0


def _has_unclosed_quote(text: str) -> bool:
    count = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] == '"':
            i += 2
            continue
        if ch == '"':
            count += 1
        i += 1
    return count % 2 == 1


def _split_windows_fallback(command: str) -> list[str]:
    tokens = shlex.split(command, posix=False)
    return [
        tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] == '"' else tok
        for tok in tokens
    ]


def _split_windows_command(command: str) -> list[str]:
    if _has_unclosed_quote(command):
        raise ValueError("No closing quotation")
    try:
        import ctypes
        from ctypes import wintypes

        shell32 = ctypes.windll.shell32
        shell32.CommandLineToArgvW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_int),
        ]
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
        kernel32 = ctypes.windll.kernel32
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        argc = ctypes.c_int(0)
        argv = shell32.CommandLineToArgvW(command, ctypes.byref(argc))
        if not argv:
            raise OSError("CommandLineToArgvW failed")
        try:
            return [argv[i] for i in range(argc.value)]
        finally:
            kernel32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))
    except Exception:  # noqa: BLE001 - non-Windows tests or API failure
        return _split_windows_fallback(command)


def split_command(command: str) -> list[str]:
    """Split a configured command line into argv (platform-specific quoting)."""
    if paths.is_windows():
        return _split_windows_command(command)
    return shlex.split(command)


@register(
    "command",
    label="Command",
    description="Run your own program with the note JSON on stdin.",
    fields=[
        {
            "key": "command",
            "label": "Command",
            "type": "text",
            "default": "",
            "required": True,
            "hint": "Executable and arguments, e.g. ~/bin/add-to-my-notes",
        },
        {
            "key": "timeout_s",
            "label": "Timeout (s)",
            "type": "number",
            "default": 15,
            "required": False,
        },
    ],
)
class CommandSink:
    name = "command"

    def __init__(
        self, command: str = "", timeout_s: float = DEFAULT_TIMEOUT_S, **kwargs
    ):
        if isinstance(command, dict):
            block = command
            command = block.get("command", "")
            timeout_s = block.get("timeout_s", DEFAULT_TIMEOUT_S)
        self.command = str(command or "").strip()
        try:
            self.timeout_s = float(timeout_s)
        except (TypeError, ValueError) as exc:
            raise SinkError(
                f"command sink: invalid timeout_s {timeout_s!r}", retryable=False
            ) from exc
        if self.timeout_s <= 0:
            raise SinkError(
                f"command sink: invalid timeout_s {timeout_s!r}", retryable=False
            )
        if not self.command:
            raise SinkError("command sink: command is required", retryable=False)
        try:
            argv = split_command(self.command)
        except ValueError as exc:
            raise SinkError(
                f"command sink: invalid command: {exc}", retryable=False
            ) from exc
        if not argv:
            raise SinkError("command sink: command is required", retryable=False)
        argv[0] = str(paths.expand_path(argv[0]))
        self.argv = argv

    def add_note(self, note: Note) -> Receipt:
        payload = json.dumps(note_payload(note), ensure_ascii=False)
        try:
            proc = subprocess.Popen(
                self.argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                **no_window_kwargs(),
            )
        except FileNotFoundError as exc:
            raise SinkError(
                f"command sink: executable not found: {self.argv[0]}",
                retryable=False,
            ) from exc
        except OSError as exc:
            raise SinkError(
                f"command sink: could not run {self.argv[0]}: {exc.strerror or exc}",
                retryable=False,
            ) from exc
        try:
            stdout, stderr = proc.communicate(payload, timeout=self.timeout_s)
        except subprocess.TimeoutExpired as exc:
            terminate_process_tree(proc)
            try:
                proc.communicate(timeout=2.0)
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
            raise SinkError(
                f"command sink: timed out after {self.timeout_s:g}s",
                retryable=True,
            ) from exc
        cp = subprocess.CompletedProcess(self.argv, proc.returncode, stdout, stderr)
        if cp.returncode != 0:
            log.warning(
                "command sink failed rc=%d stderr_len=%d",
                cp.returncode,
                len(cp.stderr or ""),
            )
            raise SinkError(
                f"command sink: exited with status {cp.returncode}",
                retryable=True,
            )
        return Receipt(id=note.id)
