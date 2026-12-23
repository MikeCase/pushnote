"""Markdown daily-note sink: ~/notes/daily/YYYY-MM-DD.md."""

from __future__ import annotations

import os
from pathlib import Path

from .. import paths
from ..config import DEFAULT_MARKDOWN_DIR
from ..formatter import render_bullet
from ..note import Note
from .base import Receipt, SinkError
from .registry import register


def _marker(note_id: str) -> str:
    return f"<!-- pushnote:id:{note_id} -->"


@register(
    "markdown",
    label="Markdown / Obsidian folder",
    description=(
        "Daily Markdown files in a folder — point it at an Obsidian vault/"
        "daily-notes folder or any folder."
    ),
    fields=[
        {
            "key": "dir",
            "label": "Folder",
            "type": "text",
            "default": "~/notes/daily",
            "required": True,
            "hint": "Point at an Obsidian daily-notes folder or any folder.",
        }
    ],
)
class MarkdownSink:
    name = "markdown"

    def __init__(self, dir: str | dict | None = None, **kwargs):
        block = dir if isinstance(dir, dict) else (kwargs.get("cfg") or {})
        if isinstance(dir, dict):
            directory = block.get("dir", DEFAULT_MARKDOWN_DIR)
        elif dir is not None:
            directory = dir
        else:
            directory = block.get("dir", DEFAULT_MARKDOWN_DIR)
        self.dir = paths.expand_path(str(directory or DEFAULT_MARKDOWN_DIR))

    def _path_for(self, note: Note) -> Path:
        day = note.created_at.strftime("%Y-%m-%d")
        return self.dir / f"{day}.md"

    def add_note(self, note: Note) -> Receipt:
        path = self._path_for(note)
        day = note.created_at.strftime("%Y-%m-%d")
        marker = _marker(note.id)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            if path.exists():
                existing = path.read_text(encoding="utf-8")
                if marker in existing:
                    return Receipt(id=note.id, path=str(path))
            new_file = not path.exists()
            bullet = render_bullet(note).rstrip("\n")
            with path.open("a", encoding="utf-8") as fh:
                if new_file:
                    fh.write(f"# {day}\n\n")
                fh.write(f"{bullet} {marker}\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            raise SinkError(
                f"markdown sink write failed: {exc}", retryable=True
            ) from exc
        return Receipt(id=note.id, path=str(path))
