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


def test_bullet_with_url_and_multiline_selection():
    ctx = Context(
        repo="pushnote",
        app="Brave",
        url="https://example.com/page",
        selection="hello world\nsecond line",
    )
    out = render_bullet(make_note("note text", ctx))
    assert out == (
        "- 14:32 — note text\n"
        "  `pushnote` · repo `pushnote` · app `Brave` · "
        "url `https://example.com/page`\n"
        "  > hello world\n"
        "  > second line\n"
    )


def test_bullet_selection_without_url_or_suffix():
    ctx = Context(selection="quoted line\n\nthird")
    out = render_bullet(make_note("note", ctx))
    assert out == ("- 14:32 — note\n  > quoted line\n  >\n  > third\n")


def test_bullet_url_without_selection():
    ctx = Context(url="https://example.com/a/")
    out = render_bullet(make_note("note", ctx))
    assert out == ("- 14:32 — note\n  `pushnote` · url `https://example.com/a/`\n")


def test_bullet_blank_selection_renders_nothing_extra():
    ctx = Context(repo="x", selection="   \n\t ")
    out = render_bullet(make_note("note", ctx))
    assert out == "- 14:32 — note\n  `pushnote` · repo `x`\n"
    assert ">" not in out


def test_context_chips_compact_url_and_selection():
    from pushnote.formatter import compact_selection, compact_url, context_chips

    assert compact_url("https://www.example.com/a/b/") == "example.com/a/b"
    assert compact_url("http://example.com/") == "example.com"
    assert compact_url("") == ""
    long_url = "https://www.example.com/some/really/long/path/to/page/with?q=1"
    compact = compact_url(long_url)
    assert len(compact) == 48
    assert compact.startswith("example.com/")
    assert "…" in compact
    assert compact_url("https://example.com/a/b/") == "example.com/a/b"

    assert compact_selection("  hello\n\tworld  ") == "hello world"
    long_sel = compact_selection("word " * 20)
    assert len(long_sel) == 48
    assert "…" in long_sel

    ctx = Context(
        repo="pushnote",
        branch="main",
        file="cli.py",
        app="Brave",
        url="https://www.example.com/some/really/long/path/to/page/with/extra?q=1",
        selection="hello\n   world",
    )
    chips = context_chips(ctx)
    assert len(chips) == 6
    assert chips[:4] == [
        "repo pushnote",
        "branch main",
        "file cli.py",
        "app Brave",
    ]
    assert chips[4].startswith("url example.com/some/")
    assert "…" in chips[4]
    assert chips[5] == "selection “hello world”"

    long_ctx = Context(selection="word " * 20)
    sel_chip = context_chips(long_ctx)[0]
    assert sel_chip.startswith("selection “")
    assert sel_chip.endswith("”")
    assert "…" in sel_chip
    assert context_chips(Context(url="  ", selection="  ")) == []
