from datetime import datetime

from pushnote.context import Context
from pushnote.formatter import render_bullet
from pushnote.note import Note

DT = datetime(2026, 12, 22, 14, 32, 5)


def make_note(text: str, ctx: Context | None = None) -> Note:
    return Note(id="fixed-id", created_at=DT, text=text, context=ctx or Context())


def test_bullet_with_context():
    ctx = Context(
        repo="acme/service", branch="fix/backoff", file="client.py", app="Code"
    )
    out = render_bullet(make_note("Check the reconnect backoff.", ctx))
    assert out == (
        "- 14:32 — Check the reconnect backoff.\n"
        "  `pushnote` · repo `acme/service` · branch `fix/backoff` · "
        "file `client.py` · app `Code`\n"
    )


def test_bullet_without_context():
    out = render_bullet(make_note("Just a thought."))
    assert out == "- 14:32 — Just a thought.\n"


def test_bullet_with_partial_context():
    out = render_bullet(make_note("Partial.", Context(repo="pushnote", app="Konsole")))
    assert out == "- 14:32 — Partial.\n  `pushnote` · repo `pushnote` · app `Konsole`\n"


def test_bullet_multiline_indents_continuations():
    out = render_bullet(
        make_note("first line\nsecond line\n\nfourth", Context(repo="x"))
    )
    assert out == (
        "- 14:32 — first line\n  second line\n  \n  fourth\n  `pushnote` · repo `x`\n"
    )
