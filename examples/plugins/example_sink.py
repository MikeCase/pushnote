"""Example Pushnote sink plugin.

Copy this file into ``~/.config/pushnote/plugins/`` (or point
``PUSHNOTE_PLUGINS_DIR`` at a folder) and restart the daemon. It registers a
``file_append`` sink type that appends each note's rendered bullet to a file.

A plugin imports ``register``, ``Receipt`` and ``SinkError`` from
``pushnote.sinks``, declares its fields, and implements ``add_note(note)``.
Return a ``Receipt`` on success or raise ``SinkError(message,
retryable=True/False)`` on failure.
"""

from __future__ import annotations

from pathlib import Path

from pushnote.sinks import Receipt, SinkError, register


@register(
    "file_append",
    label="Append to file",
    description="Append every note bullet to a plain text file.",
    fields=[
        {
            "key": "path",
            "label": "File",
            "type": "text",
            "default": "~/pushnote-notes.txt",
            "required": True,
            "hint": "The file is created if it does not exist.",
        },
        {
            "key": "prefix",
            "label": "Line prefix",
            "type": "text",
            "default": "",
            "required": False,
        },
    ],
)
class FileAppendSink:
    name = "file_append"

    def __init__(self, path: str = "~/pushnote-notes.txt", prefix: str = "", **kw):
        self.path = Path(str(path)).expanduser()
        self.prefix = str(prefix or "")

    def add_note(self, note) -> Receipt:
        from pushnote.formatter import render_bullet

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                bullet = render_bullet(note).rstrip("\n")
                fh.write(self.prefix + bullet + "\n")
        except OSError as exc:
            raise SinkError(
                f"file_append: write failed: {exc}", retryable=True
            ) from exc
        return Receipt(id=note.id, path=str(self.path))
