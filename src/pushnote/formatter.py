"""Render a Note into a markdown bullet."""

from __future__ import annotations

from .context import Context
from .note import Note

SUFFIX_FIELDS = (
    ("repo", "repo"),
    ("branch", "branch"),
    ("file", "file"),
    ("app", "app"),
)


def context_chips(context: Context | None) -> list[str]:
    """Short `label value` chips for preview titles and toasts."""
    if context is None:
        return []
    chips: list[str] = []
    for label, attr in SUFFIX_FIELDS:
        value = getattr(context, attr, "") or ""
        if value:
            chips.append(f"{label} {value}")
    return chips


def render_bullet(note: Note) -> str:
    stamp = note.created_at.strftime("%H:%M")
    text = (note.text or "").strip()
    lines = text.splitlines() or [""]

    out = [f"- {stamp} — {lines[0]}"]
    for line in lines[1:]:
        out.append(f"  {line}")

    chips: list[str] = []
    if note.context is not None:
        for label, attr in SUFFIX_FIELDS:
            value = getattr(note.context, attr, "") or ""
            if value:
                chips.append(f"{label} `{value}`")
    if chips:
        out.append("  `pushnote` · " + " · ".join(chips))

    return "\n".join(out) + "\n"
