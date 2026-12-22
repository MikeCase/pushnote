from datetime import datetime
from pathlib import Path

from pushnote.config import Config
from pushnote.context import Context
from pushnote.note import Note
from pushnote.sinks import MarkdownSink, create_sink


def make_note(text: str, day: int, minute: int = 32) -> Note:
    return Note(
        id=f"id-{day}-{minute}",
        created_at=datetime(2026, 12, day, 14, minute),
        text=text,
        context=Context(repo="pushnote"),
    )


def test_creates_dir_and_file_with_heading(tmp_path):
    target = tmp_path / "daily"
    sink = MarkdownSink({"dir": str(target)})
    receipt = sink.add_note(make_note("hello world", 22))
    path = target / "2026-12-22.md"
    assert receipt.id == "id-22-32"
    assert receipt.path == str(path)
    assert path.read_text(encoding="utf-8") == (
        "# 2026-12-22\n\n"
        "- 14:32 — hello world\n"
        "  `pushnote` · repo `pushnote` <!-- pushnote:id:id-22-32 -->\n"
    )


def test_appends_without_repeating_heading(tmp_path):
    sink = MarkdownSink({"dir": str(tmp_path)})
    sink.add_note(make_note("first", 22, 10))
    sink.add_note(make_note("second", 22, 11))
    content = (tmp_path / "2026-12-22.md").read_text(encoding="utf-8")
    assert content.count("# 2026-12-22") == 1
    assert content == (
        "# 2026-12-22\n\n"
        "- 14:10 — first\n"
        "  `pushnote` · repo `pushnote` <!-- pushnote:id:id-22-10 -->\n"
        "- 14:11 — second\n"
        "  `pushnote` · repo `pushnote` <!-- pushnote:id:id-22-11 -->\n"
    )


def test_retry_same_note_id_does_not_duplicate(tmp_path):
    sink = MarkdownSink({"dir": str(tmp_path)})
    first = sink.add_note(make_note("once", 22, 32))
    second = sink.add_note(make_note("once", 22, 32))
    assert first == second
    content = (tmp_path / "2026-12-22.md").read_text(encoding="utf-8")
    assert content.count("- 14:32 — once") == 1
    assert content.count("<!-- pushnote:id:id-22-32 -->") == 1


def test_marker_on_bullet_without_context(tmp_path):
    sink = MarkdownSink({"dir": str(tmp_path)})
    note = Note(
        id="bare-id",
        created_at=datetime(2026, 12, 22, 14, 32),
        text="no context",
        context=Context(),
    )
    sink.add_note(note)
    content = (tmp_path / "2026-12-22.md").read_text(encoding="utf-8")
    assert "- 14:32 — no context <!-- pushnote:id:bare-id -->\n" in content


def test_separate_files_per_day(tmp_path):
    sink = MarkdownSink({"dir": str(tmp_path)})
    sink.add_note(make_note("day one", 22))
    sink.add_note(make_note("day two", 23))
    assert (tmp_path / "2026-12-22.md").is_file()
    assert (tmp_path / "2026-12-23.md").is_file()
    assert "day two" not in (tmp_path / "2026-12-22.md").read_text(encoding="utf-8")


def test_markdown_sink_default_dir():
    sink = MarkdownSink({})
    assert sink.dir == Path("~/notes/daily").expanduser()


def test_factory_creates_markdown_sink(tmp_path):
    cfg = Config(
        sink="markdown",
        sinks={
            "markdown": {
                "type": "markdown",
                "label": "Markdown folder",
                "enabled": True,
                "dir": str(tmp_path / "notes"),
            }
        },
    )
    sink = create_sink(cfg)
    assert isinstance(sink, MarkdownSink)
    assert sink.dir == tmp_path / "notes"


def test_two_markdown_instances_write_to_their_own_dirs(tmp_path):
    cfg = Config(
        sink="md1",
        sinks={
            "md1": {
                "type": "markdown",
                "label": "Work",
                "enabled": True,
                "dir": str(tmp_path / "work"),
            },
            "md2": {
                "type": "markdown",
                "label": "Home",
                "enabled": True,
                "dir": str(tmp_path / "home"),
            },
        },
    )
    a = create_sink(cfg, "md1")
    b = create_sink(cfg, "md2")
    note = make_note("shared", 22, 32)
    a.add_note(note)
    b.add_note(note)
    assert (tmp_path / "work" / "2026-12-22.md").is_file()
    assert (tmp_path / "home" / "2026-12-22.md").is_file()
    assert "shared" in (tmp_path / "work" / "2026-12-22.md").read_text()
    assert "shared" in (tmp_path / "home" / "2026-12-22.md").read_text()
