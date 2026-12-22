"""Command sink: run a user program with the note JSON on stdin."""

from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess

from ..note import Note
from .base import Receipt, SinkError
from .payload import note_payload
from .registry import register

log = logging.getLogger("pushnote.sinks.command")

DEFAULT_TIMEOUT_S = 15.0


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
            argv = shlex.split(self.command)
        except ValueError as exc:
            raise SinkError(
                f"command sink: invalid command: {exc}", retryable=False
            ) from exc
        if not argv:
            raise SinkError("command sink: command is required", retryable=False)
        argv[0] = os.path.expanduser(argv[0])
        self.argv = argv

    def add_note(self, note: Note) -> Receipt:
        payload = json.dumps(note_payload(note), ensure_ascii=False)
        try:
            cp = subprocess.run(
                self.argv,
                input=payload,
                text=True,
                capture_output=True,
                timeout=self.timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise SinkError(
                f"command sink: timed out after {self.timeout_s:g}s",
                retryable=True,
            ) from exc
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
