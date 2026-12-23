"""Notecraft daily-note sink (DESIGN §6, §7.1).

Drives ``notecraft-cli``, which operates on the notebooks folder on disk (the
NoteCraft app can be open or closed).  Finds or creates the configured
notebook and section, then finds or creates today's ``YYYY-MM-DD`` page and
appends the rendered bullet to its body through ``page.load``/``page.save``
with ``expected_body`` optimistic concurrency.
"""

from __future__ import annotations

import html
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import paths
from ..formatter import SUFFIX_FIELDS, render_bullet
from ..note import Note
from ..procutil import no_window_kwargs
from .base import Receipt, SinkError
from .registry import register

log = logging.getLogger("pushnote.sinks.notecraft")

DEFAULT_NOTEBOOK = "Pushnote"
DEFAULT_SECTION = "Daily"
DEFAULT_PAGE_FORMAT = "cmgfm"
DEFAULT_TIMEOUT_S = 15.0

_CLI = "notecraft-cli"
_CLI_EXE = "notecraft-cli.exe"
_CONFLICT_MARKERS = ("changed in another window", "changed since loading")


def _default_cli_paths() -> list[Path]:
    """Default NoteCraft CLI locations on Windows (empty elsewhere)."""
    if not paths.is_windows():
        return []
    candidates: list[Path] = []
    for var in ("ProgramFiles", "ProgramFiles(x86)"):
        raw = os.environ.get(var, "").strip()
        if raw:
            candidates.append(Path(raw) / "NoteCraft" / _CLI_EXE)
    local = paths.localappdata_dir()
    candidates.append(local / "Programs" / "NoteCraft" / _CLI_EXE)
    candidates.append(local / "NoteCraft" / _CLI_EXE)
    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def resolve_notecraft_cli() -> str | None:
    """Locate ``notecraft-cli`` on PATH, then in NoteCraft's Windows install dirs.

    Resolved at call time (not cached) so installing NoteCraft later works
    without restarting the daemon.
    """
    found = shutil.which(_CLI)
    if found is None:
        found = shutil.which(_CLI_EXE)
    if found is not None:
        return found
    for candidate in _default_cli_paths():
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


@dataclass(frozen=True)
class CliResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[[list[str], float], CliResult]


def _subprocess_runner(argv: list[str], timeout: float) -> CliResult:
    command = list(argv)
    if command and command[0] == _CLI:
        resolved = resolve_notecraft_cli()
        if resolved:
            command[0] = resolved
    cp = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        **no_window_kwargs(),
    )
    return CliResult(cp.returncode, cp.stdout, cp.stderr)


@dataclass(frozen=True)
class _Node:
    depth: int
    title: str
    kind: str
    format: str
    path: str

    @property
    def parent(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""


_TREE_LINE = re.compile(
    r"^(?P<indent> *)(?P<title>.+?)  \[(?P<meta>[^\]]+)\]  (?P<path>\S+)$"
)


def parse_tree(text: str) -> list[_Node]:
    """Parse ``notecraft-cli tree`` output (indented title/kind/path lines)."""
    nodes: list[_Node] = []
    for line in text.splitlines():
        match = _TREE_LINE.match(line)
        if not match:
            continue
        meta = [part.strip() for part in match.group("meta").split(",")]
        kind = meta[0]
        fmt = meta[1] if len(meta) > 1 else ""
        nodes.append(
            _Node(
                depth=len(match.group("indent")) // 2,
                title=match.group("title"),
                kind=kind,
                format=fmt,
                path=match.group("path"),
            )
        )
    return nodes


def _md_marker(note_id: str) -> str:
    return f"<!-- pushnote:id:{note_id} -->"


def render_html_bullet(note: Note) -> str:
    """Render the same time/text/metadata bullet as markdown, as one ``<li>``."""
    stamp = note.created_at.strftime("%H:%M")
    text = (note.text or "").strip()
    lines = text.splitlines() or [""]
    body = "<br>".join(html.escape(line) for line in lines)

    chips: list[str] = []
    if note.context is not None:
        for label, attr in SUFFIX_FIELDS:
            value = getattr(note.context, attr, "") or ""
            if value:
                chips.append(f"{label} <code>{html.escape(value)}</code>")
    meta = ""
    if chips:
        meta = "<br><span>pushnote · " + " · ".join(chips) + "</span>"
    selection = (note.context.selection or "").strip() if note.context else ""
    if selection:
        quote = "<br>".join(html.escape(line) for line in selection.splitlines())
        meta = f"{meta}<br><blockquote>{quote}</blockquote>"

    escaped_id = html.escape(note.id, quote=True)
    return (
        f'<li data-pushnote-id="{escaped_id}">{html.escape(stamp)} — {body}{meta}</li>'
    )


def append_markdown(body: str, note: Note) -> str:
    bullet = render_bullet(note).rstrip("\n")
    bullet = f"{bullet} {_md_marker(note.id)}"
    existing = body.rstrip("\n")
    if existing:
        return f"{existing}\n\n{bullet}\n"
    return f"{bullet}\n"


def append_html(body: str, note: Note) -> str:
    item = render_html_bullet(note)
    stripped = body.rstrip("\n")
    if stripped.endswith("</ul>"):
        return stripped[: -len("</ul>")] + item + "</ul>"
    if stripped:
        return f"{stripped}\n<ul>{item}</ul>"
    return f"<ul>{item}</ul>"


def _already_written(fmt: str, body: str, note_id: str) -> bool:
    if fmt == "html":
        escaped_id = html.escape(note_id, quote=True)
        return f'data-pushnote-id="{escaped_id}"' in body
    return _md_marker(note_id) in body


def _is_conflict(res: CliResult) -> bool:
    text = f"{res.stderr}\n{res.stdout}".lower()
    return any(marker in text for marker in _CONFLICT_MARKERS)


@register(
    "notecraft",
    label="Notecraft",
    description="A NoteCraft notebook with a Daily section and one page per day.",
    fields=[
        {
            "key": "notebook",
            "label": "Notebook",
            "type": "text",
            "default": "Pushnote",
            "required": True,
        },
        {
            "key": "section",
            "label": "Section",
            "type": "text",
            "default": "Daily",
            "required": True,
        },
        {
            "key": "notebooks",
            "label": "Notebooks folder (optional)",
            "type": "text",
            "default": "",
            "required": False,
            "hint": "Empty = NoteCraft's default notebooks folder",
        },
        {
            "key": "page_format",
            "label": "Page format",
            "type": "choice",
            "default": "cmgfm",
            "required": False,
            "options": [
                {"value": "cmgfm", "label": "Markdown (cmgfm)"},
                {"value": "html", "label": "HTML"},
                {"value": "", "label": "Notebook default"},
            ],
        },
    ],
)
class NotecraftSink:
    name = "notecraft"

    def __init__(
        self,
        notebook: str | dict | None = DEFAULT_NOTEBOOK,
        section: str = DEFAULT_SECTION,
        notebooks: str = "",
        page_format: str = DEFAULT_PAGE_FORMAT,
        *,
        runner: Runner | None = None,
        timeout: float = DEFAULT_TIMEOUT_S,
    ):
        if isinstance(notebook, dict):
            block = notebook
            notebook = block.get("notebook", DEFAULT_NOTEBOOK)
            section = block.get("section", DEFAULT_SECTION)
            notebooks = block.get("notebooks", "")
            page_format = block.get("page_format", DEFAULT_PAGE_FORMAT)
        self.notebook = str(notebook or DEFAULT_NOTEBOOK)
        self.section = str(section or DEFAULT_SECTION)
        raw_notebooks = str(notebooks or "").strip()
        self.notebooks: Path | None = (
            paths.expand_path(raw_notebooks) if raw_notebooks else None
        )
        fmt = (
            str(page_format if page_format is not None else DEFAULT_PAGE_FORMAT)
            .strip()
            .lower()
        )
        if fmt == "md":
            fmt = "cmgfm"
        if fmt not in ("", "cmgfm", "html"):
            raise SinkError(
                f"notecraft: invalid page_format {fmt!r} "
                '(use "cmgfm", "html", or "" for the notebook default)',
                retryable=False,
            )
        self.page_format = fmt
        self.timeout = timeout
        self._runner = runner or _subprocess_runner

    # ------------------------------------------------------------------
    # CLI plumbing
    # ------------------------------------------------------------------

    def _argv(self, args: list[str]) -> list[str]:
        argv = [_CLI]
        if self.notebooks is not None:
            argv += ["--notebooks", str(self.notebooks)]
        return argv + list(args)

    def _call(self, args: list[str]) -> CliResult:
        try:
            return self._runner(self._argv(args), self.timeout)
        except FileNotFoundError as exc:
            hint = (
                " (looked on PATH and default NoteCraft install folders)"
                if paths.is_windows()
                else ""
            )
            raise SinkError(
                f"notecraft: {_CLI} not found{hint}", retryable=False
            ) from exc
        except PermissionError as exc:
            raise SinkError(
                f"notecraft: cannot run {_CLI}: {exc.strerror or exc}",
                retryable=False,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise SinkError(
                f"notecraft: {_CLI} timed out after {self.timeout:g}s",
                retryable=True,
            ) from exc
        except OSError as exc:
            raise SinkError(
                f"notecraft: could not run {_CLI}: {exc}", retryable=True
            ) from exc

    def _failure(self, res: CliResult, what: str) -> SinkError:
        raw = (res.stderr or res.stdout or "").strip()
        detail = raw.splitlines()[-1] if raw else f"exit code {res.returncode}"
        lower = detail.lower()
        fatal = any(
            marker in lower
            for marker in (
                "read only",
                "read-only",
                "permission denied",
                "missing parameter",
            )
        )
        return SinkError(f"notecraft: {what} failed: {detail}", retryable=not fatal)

    def _run_ok(self, args: list[str], what: str) -> CliResult:
        res = self._call(args)
        if res.returncode != 0:
            raise self._failure(res, what)
        return res

    # ------------------------------------------------------------------
    # tree lookup / creation
    # ------------------------------------------------------------------

    def _tree(self) -> list[_Node]:
        res = self._run_ok(["tree"], "tree")
        return parse_tree(res.stdout)

    def _find_notebook(self, nodes: list[_Node]) -> _Node | None:
        for node in nodes:
            if node.kind == "notebook" and node.title == self.notebook:
                return node
        return None

    def _find_section(self, nodes: list[_Node], notebook: _Node) -> _Node | None:
        for node in nodes:
            if (
                node.kind == "section"
                and node.title == self.section
                and node.parent == notebook.path
            ):
                return node
        return None

    def _find_page(self, nodes: list[_Node], section: _Node, day: str) -> _Node | None:
        for node in nodes:
            if (
                node.kind == "page"
                and node.title == day
                and node.parent == section.path
            ):
                return node
        return None

    def _ensure_page(self, day: str) -> _Node:
        nodes = self._tree()
        notebook = self._find_notebook(nodes)
        if notebook is None:
            self._run_ok(
                [
                    "run",
                    "notebook.create",
                    f"name={self.notebook}",
                    "empty=true",
                ],
                "notebook.create",
            )
            nodes = self._tree()
            notebook = self._find_notebook(nodes)
            if notebook is None:
                raise SinkError(
                    f"notecraft: notebook {self.notebook!r} missing after create",
                    retryable=True,
                )

        section = self._find_section(nodes, notebook)
        if section is None:
            self._run_ok(
                [
                    "run",
                    "node.create",
                    f"parent={notebook.path}",
                    "kind=section",
                    f"title={self.section}",
                ],
                "node.create (section)",
            )
            nodes = self._tree()
            section = self._find_section(nodes, notebook)
            if section is None:
                raise SinkError(
                    f"notecraft: section {self.section!r} missing after create",
                    retryable=True,
                )

        page = self._find_page(nodes, section, day)
        if page is None:
            args = [
                "run",
                "node.create",
                f"parent={section.path}",
                "kind=page",
                f"title={day}",
            ]
            if self.page_format:
                args.append(f"format={self.page_format}")
            self._run_ok(args, "node.create (page)")
            nodes = self._tree()
            page = self._find_page(nodes, section, day)
            if page is None:
                raise SinkError(
                    f"notecraft: page {day!r} missing after create",
                    retryable=True,
                )
        return page

    # ------------------------------------------------------------------
    # page read / write
    # ------------------------------------------------------------------

    def _load_page(self, path: str) -> tuple[str, str]:
        res = self._run_ok(["run", "page.load", f"path={path}"], "page.load")
        header, _, rest = res.stdout.partition("\n")
        match = re.match(r"^(?P<fmt>[A-Za-z0-9_-]+) page\b", header)
        if not match:
            raise SinkError(
                f"notecraft: unexpected page.load output for {path}",
                retryable=True,
            )
        fmt = match.group("fmt").lower()
        if fmt == "md":
            fmt = "cmgfm"
        # page.load prints the editable body followed by one newline.
        body = rest[:-1] if rest.endswith("\n") else rest
        return fmt, body

    def _save_page(self, path: str, body: str, expected_body: str) -> CliResult:
        return self._call(
            [
                "run",
                "page.save",
                f"path={path}",
                f"body={body}",
                f"expected_body={expected_body}",
            ]
        )

    def add_note(self, note: Note) -> Receipt:
        day = note.created_at.strftime("%Y-%m-%d")
        page = self._ensure_page(day)

        last_error: SinkError | None = None
        for attempt in range(2):
            fmt, old_body = self._load_page(page.path)
            if fmt not in ("cmgfm", "html"):
                raise SinkError(
                    f"notecraft: unsupported page format {fmt!r} on {page.path}",
                    retryable=False,
                )
            if _already_written(fmt, old_body, note.id):
                log.info("note already present on notecraft page %s", page.path)
                return Receipt(id=note.id, path=page.path)

            if fmt == "html":
                new_body = append_html(old_body, note)
            else:
                new_body = append_markdown(old_body, note)

            res = self._save_page(page.path, new_body, old_body)
            if res.returncode == 0:
                log.info(
                    "appended note to notecraft page %s (%s, %d chars)",
                    page.path,
                    fmt,
                    len(new_body),
                )
                return Receipt(id=note.id, path=page.path)

            if _is_conflict(res):
                if attempt == 0:
                    log.info(
                        "notecraft page %s changed during save; reloading and retrying",
                        page.path,
                    )
                    continue
                last_error = SinkError(
                    f"notecraft: page {page.path} kept changing during save",
                    retryable=True,
                )
                break
            raise self._failure(res, "page.save")

        raise last_error or SinkError(
            "notecraft: page.save did not complete", retryable=True
        )
