"""Shared JSON payload for external sinks (command, webhook)."""

from __future__ import annotations

from ..formatter import render_bullet
from ..note import Note


def note_payload(note: Note) -> dict:
    ctx = note.context
    return {
        "id": note.id,
        "created_at": note.created_at.isoformat(),
        "text": note.text,
        "context": {
            "app": ctx.app if ctx else "",
            "title": ctx.title if ctx else "",
            "repo": ctx.repo if ctx else "",
            "branch": ctx.branch if ctx else "",
            "file": ctx.file if ctx else "",
            "cwd": ctx.cwd if ctx else "",
            "timestamp": ctx.timestamp if ctx else "",
            "hostname": ctx.hostname if ctx else "",
            "url": ctx.url if ctx else "",
            "selection": ctx.selection if ctx else "",
        },
        "bullet": render_bullet(note),
        "source": "pushnote",
    }
