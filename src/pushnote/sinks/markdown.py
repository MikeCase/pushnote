"""Markdown daily-note sink: ~/notes/daily/YYYY-MM-DD.md."""

from __future__ import annotations

import os
from pathlib import Path

from ..config import DEFAULT_MARKDOWN_DIR
from ..formatter import render_bullet
from ..note import Note
from .base import Receipt, SinkError
from .registry import register


@register("markdown")
class MarkdownSink:
    name = "markdown"

    def __init__(self, cfg: dict | None = None):
        block = cfg or {}
        directory = block.get("dir", DEFAULT_MARKDOWN_DIR) or DEFAULT_MARKDOWN_DIR
        self.dir = Path(str(directory)).expanduser()

    def _path_for(self, note: Note) -> Path:
        day = note.created_at.strftime("%Y-%m-%d")
        return self.dir / f"{day}.md"

    def add_note(self, note: Note) -> Receipt:
        path = self._path_for(note)
        day = note.created_at.strftime("%Y-%m-%d")
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            new_file = not path.exists()
            with path.open("a", encoding="utf-8") as fh:
                if new_file:
                    fh.write(f"# {day}\n\n")
                fh.write(render_bullet(note))
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            raise SinkError(
                f"markdown sink write failed: {exc}", retryable=True
            ) from exc
        return Receipt(id=note.id, path=str(path))
