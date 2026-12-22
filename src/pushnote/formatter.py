"""Render a Note into a markdown bullet."""

from __future__ import annotations

from .context import Context
from .note import Note

SUFFIX_FIELDS = (
    ("repo", "repo"),
    ("branch", "branch"),
    ("file", "file"),
    ("app", "app"),
    ("url", "url"),
)

CHIP_LIMIT = 48


def _elide(text: str, limit: int = CHIP_LIMIT) -> str:
    if len(text) <= limit:
        return text
    keep = limit - 1
    head = (keep + 1) // 2
    tail = keep - head
    if tail <= 0:
        return text[:keep] + "…"
    return text[:head] + "…" + text[-tail:]


def compact_url(url: str, limit: int = CHIP_LIMIT) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    low = text.lower()
    if low.startswith("https://"):
        text = text[8:]
    elif low.startswith("http://"):
        text = text[7:]
    if text.lower().startswith("www."):
        text = text[4:]
    text = text.rstrip("/")
    return _elide(text, limit)


def compact_selection(selection: str, limit: int = CHIP_LIMIT) -> str:
    text = " ".join((selection or "").split())
    if not text:
        return ""
    return _elide(text, limit)


def context_chips(context: Context | None) -> list[str]:
    """Short `label value` chips for preview titles and toasts."""
    if context is None:
        return []
    chips: list[str] = []
    for label, attr in SUFFIX_FIELDS:
        value = getattr(context, attr, "") or ""
        if not value:
            continue
        if attr == "url":
            value = compact_url(value)
            if not value:
                continue
        chips.append(f"{label} {value}")
    selection = compact_selection(getattr(context, "selection", "") or "")
    if selection:
        chips.append(f"selection “{selection}”")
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

    if note.context is not None:
        selection = (note.context.selection or "").strip()
        if selection:
            for line in selection.splitlines():
                out.append(f"  > {line}" if line else "  >")

    return "\n".join(out) + "\n"
