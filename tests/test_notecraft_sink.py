import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from pushnote.config import Config
from pushnote.context import Context
from pushnote.note import Note
from pushnote.sinks import (
    NotecraftSink,
    SinkError,
    available_sinks,
    create_sink,
)
from pushnote.sinks import notecraft as notecraft_mod
from pushnote.sinks.notecraft import CliResult, parse_tree, resolve_notecraft_cli

CONFLICT_MSG = (
    "error: This page changed in another window or on disk. "
    "Keep your edits as a copy or reload the newer page.\n"
)


def slugify(title: str) -> str:
    out = []
    for ch in title.lower():
        if ch.isalnum() or ch == "-":
            out.append(ch)
        else:
            out.append("-")
    slug = "".join(out).strip("-")
    return slug or "untitled"


class FakeCli:
    """In-memory stand-in for notecraft-cli matching its real output shapes."""

    def __init__(self):
        self.nodes: list[dict] = []
        self.pages: dict[str, dict] = {}
        self.calls: list[list[str]] = []
        self.notebooks_arg: str | None = None
        self.save_conflicts = 0
        self.conflict_append: str | None = None
        self.fail: dict[str, CliResult] = {}
        self.create_calls: list[str] = []

    # -- helpers -------------------------------------------------------

    def _unique_path(self, parent: str, title: str) -> str:
        base = slugify(title)
        path = f"{parent}/{base}" if parent else base
        existing = {n["path"] for n in self.nodes}
        n = 2
        while path in existing:
            cand = f"{parent}/{base}-{n}" if parent else f"{base}-{n}"
            n += 1
            path = cand
        return path

    def _find(self, path: str) -> dict | None:
        for n in self.nodes:
            if n["path"] == path:
                return n
        return None

    def _tree_text(self) -> str:
        lines = []
        for n in self.nodes:
            indent = "  " * n["depth"]
            if n["kind"] in ("notebook", "page"):
                fmt = "md" if n["fmt"] == "cmgfm" else n["fmt"]
                bracket = f"{n['kind']}, {fmt}"
            else:
                bracket = n["kind"]
            lines.append(f"{indent}{n['title']}  [{bracket}]  {n['path']}")
        return ("\n".join(lines) + "\n") if lines else "no notebooks\n"

    # -- runner --------------------------------------------------------

    def __call__(self, argv: list[str], timeout: float) -> CliResult:
        self.calls.append(list(argv))
        assert argv[0] == "notecraft-cli"
        rest = argv[1:]
        if rest[:1] == ["--notebooks"]:
            self.notebooks_arg = rest[1]
            rest = rest[2:]
        if rest == ["--version"]:
            return CliResult(0, "notecraft-cli 0.0.42\n", "")
        if rest == ["tree"]:
            return CliResult(0, self._tree_text(), "")
        if not rest or rest[0] != "run":
            return CliResult(1, "", "error: unknown command\n")
        if len(rest) < 2:
            return CliResult(1, "", "error: usage: run ID key=value ...\n")
        cmd = rest[1]
        if cmd in self.fail:
            return self.fail[cmd]
        params: dict[str, str] = {}
        for arg in rest[2:]:
            if "=" not in arg:
                return CliResult(1, "", "error: bad argument\n")
            key, value = arg.split("=", 1)
            params[key] = value

        if cmd == "notebook.create":
            self.create_calls.append(cmd)
            title = params.get("name", "Untitled")
            path = self._unique_path("", title)
            fmt = params.get("format", "html")
            self.nodes.append(
                {
                    "depth": 0,
                    "title": title,
                    "kind": "notebook",
                    "fmt": fmt,
                    "path": path,
                }
            )
            return CliResult(0, f"/fake/notebooks/{path}\n", "")

        if cmd == "node.create":
            self.create_calls.append(cmd)
            parent = params.get("parent", "")
            parent_node = self._find(parent)
            if parent_node is None:
                return CliResult(1, "", f"error: not found: {parent}\n")
            kind = params.get("kind", "")
            title = params.get("title") or "Untitled"
            path = self._unique_path(parent, title)
            if kind == "page":
                fmt = params.get(
                    "format", "cmgfm" if parent_node["fmt"] == "cmgfm" else "html"
                )
                self.nodes.append(
                    {
                        "depth": parent_node["depth"] + 1,
                        "title": title,
                        "kind": kind,
                        "fmt": fmt,
                        "path": path,
                    }
                )
                self.pages[path] = {
                    "fmt": fmt,
                    "body": '<p class="page-date">date</p>'
                    if fmt == "html"
                    else "Tuesday, 22 December 2026, 14:00\n",
                }
            else:
                self.nodes.append(
                    {
                        "depth": parent_node["depth"] + 1,
                        "title": title,
                        "kind": kind,
                        "fmt": "",
                        "path": path,
                    }
                )
            return CliResult(0, f"/fake/notebooks/{path}\n", "")

        if cmd == "page.load":
            path = params.get("path", "")
            page = self.pages.get(path)
            node = self._find(path)
            if page is None or node is None:
                return CliResult(1, "", f"error: not found: {path}\n")
            body = page["body"]
            header = f'{page["fmt"]} page "{node["title"]}" ({len(body)} characters)\n'
            return CliResult(0, header + body + "\n", "")

        if cmd == "page.save":
            path = params.get("path", "")
            page = self.pages.get(path)
            if page is None:
                return CliResult(1, "", f"error: not found: {path}\n")
            if self.save_conflicts > 0:
                self.save_conflicts -= 1
                if self.conflict_append is not None:
                    page["body"] += self.conflict_append
                return CliResult(1, "", CONFLICT_MSG)
            if "expected_body" in params and params["expected_body"] != page["body"]:
                return CliResult(1, "", CONFLICT_MSG)
            page["body"] = params["body"]
            return CliResult(0, "2026-12-22T14:32:00Z\n", "")

        return CliResult(1, "", f"error: unknown command: {cmd}\n")


def make_note(
    text: str = "hello world",
    day: int = 22,
    minute: int = 32,
    note_id: str | None = None,
    context: Context | None = None,
) -> Note:
    return Note(
        id=note_id or f"id-{day}-{minute}",
        created_at=datetime(2026, 12, day, 14, minute),
        text=text,
        context=context
        if context is not None
        else Context(repo="pushnote", app="Code"),
    )


# ---------------------------------------------------------------------------
# unit tests with a fake CLI
# ---------------------------------------------------------------------------


def test_creates_notebook_section_page_and_appends_markdown(tmp_path):
    fake = FakeCli()
    sink = NotecraftSink(
        {"notebook": "Pushnote", "section": "Daily", "notebooks": str(tmp_path)},
        runner=fake,
    )
    receipt = sink.add_note(make_note())
    assert receipt.id == "id-22-32"
    assert receipt.path == "pushnote/daily/2026-12-22"
    assert fake.notebooks_arg == str(tmp_path)
    assert fake.create_calls == [
        "notebook.create",
        "node.create",
        "node.create",
    ]
    assert fake.pages["pushnote/daily/2026-12-22"]["fmt"] == "cmgfm"
    assert fake.pages["pushnote/daily/2026-12-22"]["body"] == (
        "Tuesday, 22 December 2026, 14:00\n\n"
        "- 14:32 — hello world\n"
        "  `pushnote` · repo `pushnote` · app `Code` "
        "<!-- pushnote:id:id-22-32 -->\n"
    )
    tree = parse_tree(fake._tree_text())
    assert [(n.kind, n.title) for n in tree] == [
        ("notebook", "Pushnote"),
        ("section", "Daily"),
        ("page", "2026-12-22"),
    ]
    # page created with explicit cmgfm format, notebook created empty
    create_cmds = [c for c in fake.calls if "node.create" in c]
    page_create = create_cmds[-1]
    assert "kind=page" in page_create
    assert "title=2026-12-22" in page_create
    assert "format=cmgfm" in page_create
    nb_create = [c for c in fake.calls if "notebook.create" in c][0]
    assert "name=Pushnote" in nb_create
    assert "empty=true" in nb_create


def test_appends_second_note_and_creates_new_day(tmp_path):
    fake = FakeCli()
    sink = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake)
    sink.add_note(make_note("first", minute=10))
    sink.add_note(make_note("second", minute=11))
    sink.add_note(make_note("next day", day=23, minute=9, note_id="id-23-9"))

    body = fake.pages["pushnote/daily/2026-12-22"]["body"]
    assert body.count("- 14:10 — first") == 1
    assert body.count("- 14:11 — second") == 1
    assert body.index("first") < body.index("second")
    assert body.startswith("Tuesday, 22 December 2026, 14:00\n\n")
    assert "pushnote/daily/2026-12-23" in fake.pages
    assert "- 14:09 — next day" in fake.pages["pushnote/daily/2026-12-23"]["body"]
    # only one notebook + one section create across all three notes
    assert fake.create_calls.count("notebook.create") == 1
    assert fake.create_calls.count("node.create") == 3  # section + 2 pages


def test_reuses_existing_notebook_section_and_page(tmp_path):
    fake = FakeCli()
    fake.nodes = [
        {
            "depth": 0,
            "title": "Pushnote",
            "kind": "notebook",
            "fmt": "html",
            "path": "pushnote",
        },
        {
            "depth": 1,
            "title": "Daily",
            "kind": "section",
            "fmt": "",
            "path": "pushnote/daily",
        },
        {
            "depth": 2,
            "title": "2026-12-22",
            "kind": "page",
            "fmt": "cmgfm",
            "path": "pushnote/daily/2026-12-22",
        },
    ]
    fake.pages = {"pushnote/daily/2026-12-22": {"fmt": "cmgfm", "body": "existing\n"}}
    sink = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake)
    receipt = sink.add_note(make_note())
    assert receipt.path == "pushnote/daily/2026-12-22"
    assert fake.create_calls == []
    assert fake.pages["pushnote/daily/2026-12-22"]["body"].startswith(
        "existing\n\n- 14:32"
    )


def test_html_page_escapes_text_and_merges_into_one_list(tmp_path):
    fake = FakeCli()
    fake.nodes = [
        {
            "depth": 0,
            "title": "Pushnote",
            "kind": "notebook",
            "fmt": "html",
            "path": "pushnote",
        },
        {
            "depth": 1,
            "title": "Daily",
            "kind": "section",
            "fmt": "",
            "path": "pushnote/daily",
        },
        {
            "depth": 2,
            "title": "2026-12-22",
            "kind": "page",
            "fmt": "html",
            "path": "pushnote/daily/2026-12-22",
        },
    ]
    fake.pages = {
        "pushnote/daily/2026-12-22": {
            "fmt": "html",
            "body": '<p class="page-date">Tuesday, 22 December 2026, 20:25</p>',
        }
    }
    sink = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake)
    note = make_note(
        'use <b> & "quotes"\nsecond line',
        context=Context(repo="a&b", app="Code"),
        note_id="n-html-1",
    )
    sink.add_note(note)
    body = fake.pages["pushnote/daily/2026-12-22"]["body"]
    assert body.startswith(
        '<p class="page-date">Tuesday, 22 December 2026, 20:25</p>\n<ul>'
    )
    assert (
        '<li data-pushnote-id="n-html-1">14:32 — '
        "use &lt;b&gt; &amp; &quot;quotes&quot;<br>second line"
        "<br><span>pushnote · repo <code>a&amp;b</code> · app <code>Code</code></span></li>"
    ) in body
    sink.add_note(make_note("second", minute=33, note_id="n-html-2"))
    body2 = fake.pages["pushnote/daily/2026-12-22"]["body"]
    assert body2.count("<ul>") == 1
    assert body2.count("</ul>") == 1
    assert body2.endswith(
        "14:33 — second<br><span>pushnote · repo <code>pushnote</code>"
        " · app <code>Code</code></span></li></ul>"
    )
    assert body2.index("n-html-1") < body2.index("n-html-2")


def test_conflict_reloads_and_retries_once(tmp_path):
    fake = FakeCli()
    sink = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake)
    fake.save_conflicts = 1
    fake.conflict_append = "- 14:31 — other writer\n"
    receipt = sink.add_note(make_note("mine", minute=32))
    assert receipt.path == "pushnote/daily/2026-12-22"
    body = fake.pages["pushnote/daily/2026-12-22"]["body"]
    assert "- 14:31 — other writer" in body
    assert "- 14:32 — mine" in body
    assert body.index("other writer") < body.index("mine")
    saves = [c for c in fake.calls if "page.save" in c]
    loads = [c for c in fake.calls if "page.load" in c]
    assert len(saves) == 2
    assert len(loads) == 2
    # second save used the reloaded body as expected_body
    assert any("expected_body=" in a and "other writer" in a for a in saves[1])


def test_double_conflict_raises_retryable_sink_error(tmp_path):
    fake = FakeCli()
    fake.save_conflicts = 5
    sink = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert "kept changing" in excinfo.value.message
    assert len([c for c in fake.calls if "page.save" in c]) == 2


def test_retry_same_note_id_is_not_duplicated(tmp_path):
    fake = FakeCli()
    sink = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake)
    sink.add_note(make_note("once", note_id="same-id"))
    sink.add_note(make_note("once", note_id="same-id"))
    body = fake.pages["pushnote/daily/2026-12-22"]["body"]
    assert body.count("- 14:32 — once") == 1
    assert body.count("<!-- pushnote:id:same-id -->") == 1
    assert len([c for c in fake.calls if "page.save" in c]) == 1


def test_factory_and_registry_list_notecraft(tmp_path):
    names = available_sinks()
    assert "markdown" in names
    assert "notecraft" in names
    cfg = Config(
        sink="notecraft",
        sinks={
            "notecraft": {
                "type": "notecraft",
                "label": "Notecraft",
                "enabled": True,
                "notebook": "My Notes",
                "section": "Log",
                "notebooks": str(tmp_path),
            }
        },
    )
    sink = create_sink(cfg)
    assert isinstance(sink, NotecraftSink)
    assert sink.notebook == "My Notes"
    assert sink.section == "Log"
    assert sink.notebooks == tmp_path
    assert sink.page_format == "cmgfm"


def test_render_html_bullet_includes_url_and_selection():
    from pushnote.sinks.notecraft import render_html_bullet

    note = Note(
        id="html-sel",
        created_at=datetime(2026, 12, 22, 14, 32),
        text="note",
        context=Context(
            repo="pushnote",
            url="https://example.com/page",
            selection="a & b\nsecond",
        ),
    )
    item = render_html_bullet(note)
    assert "url <code>https://example.com/page</code>" in item
    assert "<blockquote>a &amp; b<br>second</blockquote>" in item


def test_constructor_defaults_and_home_expansion():
    sink = NotecraftSink({})
    assert sink.notebook == "Pushnote"
    assert sink.section == "Daily"
    assert sink.notebooks is None
    assert sink.page_format == "cmgfm"
    assert sink._argv(["tree"]) == ["notecraft-cli", "tree"]

    sink2 = NotecraftSink({"notebooks": "~/nc-test-dir"})
    assert sink2.notebooks == Path("~/nc-test-dir").expanduser()
    assert sink2._argv(["tree"]) == [
        "notecraft-cli",
        "--notebooks",
        str(Path("~/nc-test-dir").expanduser()),
        "tree",
    ]


def test_page_format_configuration(tmp_path):
    fake = FakeCli()
    sink = NotecraftSink(
        {"notebooks": str(tmp_path), "page_format": "html"}, runner=fake
    )
    sink.add_note(make_note())
    page_create = [c for c in fake.calls if "node.create" in c][-1]
    assert "format=html" in page_create
    body = fake.pages["pushnote/daily/2026-12-22"]["body"]
    assert "<ul><li" in body

    # "" lets the notebook/section default decide; format is omitted on create
    fake2 = FakeCli()
    sink2 = NotecraftSink({"notebooks": str(tmp_path), "page_format": ""}, runner=fake2)
    sink2.add_note(make_note())
    page_create2 = [c for c in fake2.calls if "node.create" in c][-1]
    assert not any(a.startswith("format=") for a in page_create2)
    assert fake2.pages["pushnote/daily/2026-12-22"]["fmt"] == "html"

    with pytest.raises(SinkError) as excinfo:
        NotecraftSink({"page_format": "pdf"})
    assert excinfo.value.retryable is False


def test_existing_page_format_wins_over_config(tmp_path):
    fake = FakeCli()
    fake.nodes = [
        {
            "depth": 0,
            "title": "Pushnote",
            "kind": "notebook",
            "fmt": "html",
            "path": "pushnote",
        },
        {
            "depth": 1,
            "title": "Daily",
            "kind": "section",
            "fmt": "",
            "path": "pushnote/daily",
        },
        {
            "depth": 2,
            "title": "2026-12-22",
            "kind": "page",
            "fmt": "cmgfm",
            "path": "pushnote/daily/2026-12-22",
        },
    ]
    fake.pages = {"pushnote/daily/2026-12-22": {"fmt": "cmgfm", "body": ""}}
    sink = NotecraftSink(
        {"notebooks": str(tmp_path), "page_format": "html"}, runner=fake
    )
    sink.add_note(make_note())
    body = fake.pages["pushnote/daily/2026-12-22"]["body"]
    assert body.startswith("- 14:32 — hello world\n")
    assert "<ul>" not in body


def test_missing_cli_is_non_retryable():
    def runner(argv, timeout):
        raise FileNotFoundError(argv[0])

    sink = NotecraftSink({"notebooks": "/tmp/x"}, runner=runner)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert "not found" in excinfo.value.message


def test_timeout_is_retryable():
    def runner(argv, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    sink = NotecraftSink({"notebooks": "/tmp/x"}, runner=runner)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert "timed out" in excinfo.value.message


def test_cli_errors_classified(tmp_path):
    fake = FakeCli()
    fake.fail = {"page.save": CliResult(1, "", "error: This page is read only\n")}
    sink = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert "read only" in excinfo.value.message

    fake2 = FakeCli()
    fake2.fail = {"page.load": CliResult(1, "", "error: not found: x\n")}
    sink2 = NotecraftSink({"notebooks": str(tmp_path)}, runner=fake2)
    with pytest.raises(SinkError) as excinfo2:
        sink2.add_note(make_note())
    assert excinfo2.value.retryable is True
    assert "not found" in excinfo2.value.message


def test_lazy_when_cli_missing(tmp_path):
    cfg = Config(
        sink="notecraft",
        sinks={
            "notecraft": {
                "type": "notecraft",
                "label": "Notecraft",
                "enabled": True,
                "notebook": "Pushnote",
                "section": "Daily",
                "notebooks": "",
                "page_format": "cmgfm",
            }
        },
    )
    sink = create_sink(cfg)
    assert isinstance(sink, NotecraftSink)


# ---------------------------------------------------------------------------
# CLI resolution
# ---------------------------------------------------------------------------


def test_resolve_cli_uses_path(monkeypatch):
    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: False)
    monkeypatch.setattr(
        notecraft_mod.shutil,
        "which",
        lambda name: "/usr/bin/notecraft-cli" if name == "notecraft-cli" else None,
    )
    assert resolve_notecraft_cli() == "/usr/bin/notecraft-cli"


def test_resolve_cli_tries_exe_on_path(monkeypatch):
    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: True)
    monkeypatch.setattr(
        notecraft_mod.shutil,
        "which",
        lambda name: (
            r"C:\Tools\notecraft-cli.exe" if name == "notecraft-cli.exe" else None
        ),
    )
    assert resolve_notecraft_cli() == r"C:\Tools\notecraft-cli.exe"


def test_resolve_cli_windows_default_install_dir(monkeypatch):
    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: True)
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\me\AppData\Local")
    monkeypatch.setattr(notecraft_mod.shutil, "which", lambda name: None)
    expected = Path(r"C:\Program Files") / "NoteCraft" / "notecraft-cli.exe"
    monkeypatch.setattr(
        Path, "is_file", lambda self: str(self) == str(expected), raising=True
    )
    assert resolve_notecraft_cli() == str(expected)


def test_resolve_cli_windows_program_files_x86_and_localappdata(monkeypatch):
    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: True)
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.setenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\me\AppData\Local")
    monkeypatch.setattr(notecraft_mod.shutil, "which", lambda name: None)
    expected = Path(r"C:\Program Files (x86)") / "NoteCraft" / "notecraft-cli.exe"
    monkeypatch.setattr(
        Path, "is_file", lambda self: str(self) == str(expected), raising=True
    )
    assert resolve_notecraft_cli() == str(expected)

    # Nothing in Program Files(x86) -> falls back to LOCALAPPDATA\Programs.
    expected_local = (
        Path(r"C:\Users\me\AppData\Local")
        / "Programs"
        / "NoteCraft"
        / "notecraft-cli.exe"
    )
    monkeypatch.setattr(
        Path, "is_file", lambda self: str(self) == str(expected_local), raising=True
    )
    assert resolve_notecraft_cli() == str(expected_local)


def test_resolve_cli_prefers_path_over_default_dirs(monkeypatch):
    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: True)
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\me\AppData\Local")
    monkeypatch.setattr(
        notecraft_mod.shutil,
        "which",
        lambda name: r"C:\Tools\notecraft-cli.exe" if name == "notecraft-cli" else None,
    )
    monkeypatch.setattr(Path, "is_file", lambda self: True, raising=True)
    assert resolve_notecraft_cli() == r"C:\Tools\notecraft-cli.exe"


def test_resolve_cli_posix_only_checks_path(monkeypatch):
    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: False)
    monkeypatch.setenv("ProgramFiles", "/opt/NoteCraft")
    monkeypatch.setenv("LOCALAPPDATA", "/opt/local")
    monkeypatch.setattr(notecraft_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(Path, "is_file", lambda self: True, raising=True)
    assert resolve_notecraft_cli() is None


def test_resolve_cli_missing_returns_none(monkeypatch):
    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: False)
    monkeypatch.setattr(notecraft_mod.shutil, "which", lambda name: None)
    assert resolve_notecraft_cli() is None


def test_subprocess_runner_uses_resolved_cli(monkeypatch):
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")

    monkeypatch.setattr(
        notecraft_mod,
        "resolve_notecraft_cli",
        lambda: r"C:\NoteCraft\notecraft-cli.exe",
    )
    monkeypatch.setattr(
        notecraft_mod, "no_window_kwargs", lambda: {"creationflags": 0x08000000}
    )
    monkeypatch.setattr(notecraft_mod.subprocess, "run", fake_run)
    result = notecraft_mod._subprocess_runner(
        ["notecraft-cli", "--notebooks", "/tmp/x", "tree"], 5.0
    )
    assert result == CliResult(0, "ok\n", "")
    assert captured["argv"] == [
        r"C:\NoteCraft\notecraft-cli.exe",
        "--notebooks",
        "/tmp/x",
        "tree",
    ]
    assert captured["kwargs"]["timeout"] == 5.0
    assert captured["kwargs"]["creationflags"] == 0x08000000
    assert captured["kwargs"]["capture_output"] is True
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["check"] is False


def test_subprocess_runner_keeps_logical_cli_when_unresolved(monkeypatch):
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(notecraft_mod, "resolve_notecraft_cli", lambda: None)
    monkeypatch.setattr(notecraft_mod, "no_window_kwargs", lambda: {})
    monkeypatch.setattr(notecraft_mod.subprocess, "run", fake_run)
    notecraft_mod._subprocess_runner(["notecraft-cli", "tree"], 2.0)
    assert captured["argv"] == ["notecraft-cli", "tree"]


def test_subprocess_runner_leaves_other_programs_alone(monkeypatch):
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, "", "")

    def fail_resolver():
        raise AssertionError("resolver should not be called")

    monkeypatch.setattr(notecraft_mod, "resolve_notecraft_cli", fail_resolver)
    monkeypatch.setattr(notecraft_mod, "no_window_kwargs", lambda: {})
    monkeypatch.setattr(notecraft_mod.subprocess, "run", fake_run)
    notecraft_mod._subprocess_runner(["/usr/bin/other", "arg"], 2.0)
    assert captured["argv"] == ["/usr/bin/other", "arg"]


def test_missing_cli_windows_message_mentions_install_dirs(monkeypatch):
    def runner(argv, timeout):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(notecraft_mod.paths, "is_windows", lambda: True)
    sink = NotecraftSink({"notebooks": "/tmp/x"}, runner=runner)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert "notecraft-cli not found" in excinfo.value.message
    assert "default NoteCraft install folders" in excinfo.value.message


# ---------------------------------------------------------------------------
# integration with the real notecraft-cli (temp notebooks folder only)
# ---------------------------------------------------------------------------


needs_notecraft = pytest.mark.skipif(
    shutil.which("notecraft-cli") is None,
    reason="notecraft-cli not installed",
)


def _cli(notebooks: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["notecraft-cli", "--notebooks", str(notebooks), *args],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


@needs_notecraft
def test_integration_real_cli_markdown_pages(tmp_path):
    notebooks = tmp_path / "notebooks"
    sink = NotecraftSink(
        {"notebook": "Pushnote", "section": "Daily", "notebooks": str(notebooks)}
    )

    n1 = Note(
        id="int-1",
        created_at=datetime(2026, 12, 22, 14, 32),
        text='Check "backoff" & retry\nsecond line',
        context=Context(repo="pushnote", branch="main", file="client.py", app="Code"),
    )
    n2 = Note(
        id="int-2",
        created_at=datetime(2026, 12, 22, 14, 40),
        text="second note",
        context=Context(),
    )
    r1 = sink.add_note(n1)
    r2 = sink.add_note(n2)
    assert r1.path == "pushnote/daily/2026-12-22"
    assert r2.path == "pushnote/daily/2026-12-22"

    tree = _cli(notebooks, "tree")
    assert tree.returncode == 0, tree.stderr
    assert "Pushnote  [notebook, html]  pushnote" in tree.stdout
    assert "Daily  [section]  pushnote/daily" in tree.stdout
    assert "2026-12-22  [page, md]  pushnote/daily/2026-12-22" in tree.stdout

    loaded = _cli(notebooks, "run", "page.load", "path=pushnote/daily/2026-12-22")
    assert loaded.returncode == 0, loaded.stderr
    header, _, body = loaded.stdout.partition("\n")
    assert header.startswith('cmgfm page "2026-12-22"')
    assert (
        '- 14:32 — Check "backoff" & retry\n'
        "  second line\n"
        "  `pushnote` · repo `pushnote` · branch `main` · file `client.py` · app `Code`"
    ) in body
    assert "- 14:40 — second note" in body

    # A different day creates its own page.
    n3 = Note(
        id="int-3",
        created_at=datetime(2026, 12, 23, 9, 5),
        text="next day",
        context=Context(),
    )
    r3 = sink.add_note(n3)
    assert r3.path == "pushnote/daily/2026-12-23"
    tree2 = _cli(notebooks, "tree")
    assert "2026-12-23  [page, md]  pushnote/daily/2026-12-23" in tree2.stdout

    # Retrying the same note id does not duplicate the bullet.
    r4 = sink.add_note(n1)
    assert r4.path == r1.path
    again = _cli(notebooks, "run", "page.load", "path=pushnote/daily/2026-12-22")
    assert again.returncode == 0
    body_again = again.stdout.partition("\n")[2]
    assert body_again.count("14:32 — Check") == 1

    check = _cli(notebooks, "run", "notebook.check", "path=pushnote")
    assert check.returncode == 0, check.stderr


@needs_notecraft
def test_integration_real_cli_html_page(tmp_path):
    notebooks = tmp_path / "notebooks"
    sink = NotecraftSink(
        {
            "notebook": "Pushnote",
            "section": "Daily",
            "notebooks": str(notebooks),
            "page_format": "html",
        }
    )
    note = Note(
        id="html-1",
        created_at=datetime(2026, 12, 24, 8, 15),
        text='<html> & "quotes"',
        context=Context(repo="pushnote"),
    )
    receipt = sink.add_note(note)
    assert receipt.path == "pushnote/daily/2026-12-24"
    sink.add_note(
        Note(
            id="html-2",
            created_at=datetime(2026, 12, 24, 8, 16),
            text="second",
            context=Context(),
        )
    )
    tree = _cli(notebooks, "tree")
    assert "2026-12-24  [page, html]  pushnote/daily/2026-12-24" in tree.stdout
    loaded = _cli(notebooks, "run", "page.load", "path=pushnote/daily/2026-12-24")
    assert loaded.returncode == 0, loaded.stderr
    body = loaded.stdout.partition("\n")[2]
    assert "&lt;html&gt; &amp; &quot;quotes&quot;" in body
    assert body.count("<ul>") == 1
    assert body.count("<li ") == 2
    assert "08:15" in body and "08:16" in body


def test_subprocess_runner_passes_utf8_encoding(monkeypatch):
    captured = {}

    class CP:
        returncode = 0
        stdout = "14:00 — ok · …\n"
        stderr = ""

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return CP()

    monkeypatch.setattr(notecraft_mod, "resolve_notecraft_cli", lambda: None)
    monkeypatch.setattr(notecraft_mod.subprocess, "run", fake_run)
    result = notecraft_mod._subprocess_runner(["notecraft-cli", "tree"], 2.0)
    assert result.returncode == 0
    assert result.stdout == "14:00 — ok · …\n"
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
