"""Context snapshot: active window, terminal cwd, git repo/branch, filename.

Each provider is a small callable that receives the working data dict and
returns a partial dict (or None). Provider failures never raise out of the
snapshot builder — they simply contribute nothing.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import subprocess
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger("pushnote.context")

TERMINALS = {
    "konsole",
    "alacritty",
    "kitty",
    "wezterm",
    "xterm",
    "ghostty",
    "xfce4-terminal",
    "gnome-terminal",
    "gnome-terminal-server",
    "tilix",
    "terminator",
    "foot",
    "org.kde.konsole",
}

SHELL_COMMS = {
    "bash",
    "zsh",
    "fish",
    "sh",
    "dash",
    "ksh",
    "tcsh",
    "csh",
    "nu",
    "elvish",
    "xonsh",
}


@dataclass
class Context:
    timestamp: str = ""
    hostname: str = ""
    app: str = ""
    title: str = ""
    repo: str = ""
    branch: str = ""
    file: str = ""
    cwd: str = ""


CONTEXT_FIELDS = tuple(f.name for f in fields(Context))

Provider = Callable[[dict], dict]


# ---------------------------------------------------------------------------
# xprop parsing / window lookup
# ---------------------------------------------------------------------------


def _run(cmd: list[str], timeout: float = 1.0) -> str | None:
    try:
        cp = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if cp.returncode != 0 and not cp.stdout:
        return None
    return cp.stdout


def parse_active_window(output: str) -> str | None:
    """Parse `xprop -root _NET_ACTIVE_WINDOW` output into a window id."""
    if not output:
        return None
    m = re.search(r"window id\s*#\s*(0x[0-9a-fA-F]+)", output)
    if m:
        return m.group(1)
    m = re.search(r"\b(0x[0-9a-fA-F]+)\b", output)
    return m.group(1) if m else None


def _parse_xprop_string(output: str, key: str) -> str | None:
    pattern = rf'^{re.escape(key)}\([^)]*\)\s*=\s*"(.*)"\s*$'
    m = re.search(pattern, output, re.MULTILINE)
    if not m:
        return None
    raw = m.group(1)
    raw = raw.replace('\\"', '"').replace("\\\\", "\\")
    return raw.strip() or None


def parse_window_props(output: str) -> dict:
    """Parse `xprop -id <id> WM_NAME _NET_WM_NAME WM_CLASS _NET_WM_PID`."""
    info: dict = {}
    if not output:
        return info

    title = _parse_xprop_string(output, "_NET_WM_NAME") or _parse_xprop_string(
        output, "WM_NAME"
    )
    if title:
        info["title"] = title

    wm = re.search(r'WM_CLASS\s*\([^)]*\)\s*=\s*"([^"]*)"\s*,\s*"([^"]*)"', output)
    if wm:
        info["instance"] = wm.group(1)
        info["cls"] = wm.group(2)
        info["app"] = wm.group(2) or wm.group(1)
    else:
        single = re.search(r'WM_CLASS\s*\([^)]*\)\s*=\s*"([^"]*)"', output)
        if single:
            info["instance"] = single.group(1)
            info["cls"] = single.group(1)
            info["app"] = single.group(1)

    pid_m = re.search(r"_NET_WM_PID\s*\([^)]*\)\s*=\s*(\d+)", output)
    if pid_m:
        info["pid"] = int(pid_m.group(1))

    return info


def get_active_window_id(timeout: float = 1.0) -> str | None:
    return parse_active_window(
        _run(["xprop", "-root", "_NET_ACTIVE_WINDOW"], timeout) or ""
    )


def get_window_props(win_id: str, timeout: float = 1.0) -> dict:
    out = _run(
        ["xprop", "-id", win_id, "WM_NAME", "_NET_WM_NAME", "WM_CLASS", "_NET_WM_PID"],
        timeout,
    )
    return parse_window_props(out or "")


# ---------------------------------------------------------------------------
# /proc helpers
# ---------------------------------------------------------------------------


def _read_comm(pid: int) -> str:
    try:
        return (
            Path(f"/proc/{pid}/comm")
            .read_text(encoding="utf-8", errors="ignore")
            .strip()
        )
    except OSError:
        return ""


def proc_cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def child_pids(pid: int) -> list[int]:
    kids: list[int] = []
    task_dir = Path(f"/proc/{pid}/task")
    try:
        for task in task_dir.iterdir():
            children = task / "children"
            try:
                for token in children.read_text(encoding="utf-8").split():
                    try:
                        kids.append(int(token))
                    except ValueError:
                        pass
            except OSError:
                pass
    except OSError:
        pass
    if kids:
        return kids
    # Fallback for kernels without /proc/<pid>/task/*/children: scan PPid.
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                status = Path(f"/proc/{entry}/status").read_text(
                    encoding="utf-8", errors="ignore"
                )
            except OSError:
                continue
            m = re.search(r"^PPid:\s+(\d+)", status, re.MULTILINE)
            if m and int(m.group(1)) == pid:
                kids.append(int(entry))
    except OSError:
        pass
    return kids


def find_terminal_shell_pid(terminal_pid: int) -> int | None:
    """Walk descendants of a terminal process and pick a shell (or deepest child)."""
    seen = {terminal_pid}
    queue = [terminal_pid]
    shells: list[int] = []
    last = terminal_pid
    while queue:
        pid = queue.pop(0)
        for kid in child_pids(pid):
            if kid in seen:
                continue
            seen.add(kid)
            queue.append(kid)
            last = kid
            if _read_comm(kid) in SHELL_COMMS:
                shells.append(kid)
    if shells:
        return shells[0]
    return last if last != terminal_pid else None


def is_terminal(wm_class: str | None) -> bool:
    if not wm_class:
        return False
    c = wm_class.strip().lower()
    if c in TERMINALS:
        return True
    return any(
        c.startswith(prefix) for prefix in ("gnome-terminal", "konsole", "wezterm")
    )


# ---------------------------------------------------------------------------
# filename extraction
# ---------------------------------------------------------------------------

_FILENAME_RE = re.compile(
    r"(?<![\w./-])([~\w./-]*[\w-]\.[A-Za-z][A-Za-z0-9]{0,7})(?![\w])"
)
_TITLE_SPLIT_RE = re.compile(r"\s+[-—–]\s+|\s*[|·]\s*")


def extract_filename(title: str) -> str:
    """Best-effort filename extraction from a window title."""
    if not title:
        return ""
    for segment in _TITLE_SPLIT_RE.split(title):
        segment = segment.strip()
        if not segment or "://" in segment:
            continue
        match = _FILENAME_RE.search(segment)
        if not match:
            continue
        candidate = match.group(1).rstrip(".,;:")
        name = os.path.basename(candidate)
        if name and "." in name and not name.startswith("."):
            return name
    return ""


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------


def git_info(cwd: str, timeout: float = 2.0) -> dict:
    out = _run(
        ["git", "-C", cwd, "rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD"],
        timeout=timeout,
    )
    if not out:
        return {}
    lines = out.strip().splitlines()
    info: dict = {}
    if lines and lines[0].strip():
        top = lines[0].strip()
        info["repo"] = os.path.basename(top) or top
        info["_toplevel"] = top
    if len(lines) >= 2 and lines[1].strip():
        branch = lines[1].strip()
        if branch and branch != "HEAD":
            info["branch"] = branch
    return info


# ---------------------------------------------------------------------------
# providers
# ---------------------------------------------------------------------------


def window_provider(data: dict) -> dict:
    win_id = get_active_window_id()
    if not win_id:
        return {}
    props = get_window_props(win_id)
    if not props:
        return {}
    out: dict = {}
    if props.get("title"):
        out["title"] = props["title"]
    cls = props.get("cls", "")
    instance = props.get("instance", "")
    app = props.get("app") or cls or instance
    if app:
        out["app"] = app
    out["_wm_class"] = cls
    out["_wm_instance"] = instance
    if props.get("pid"):
        out["_wm_pid"] = props["pid"]
    return out


def terminal_provider(data: dict) -> dict:
    cls = data.get("_wm_class", "")
    instance = data.get("_wm_instance", "")
    if not (is_terminal(cls) or is_terminal(instance)):
        return {}
    pid = data.get("_wm_pid")
    if not pid:
        return {}
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return {}
    shell_pid = find_terminal_shell_pid(pid_int)
    cwd = proc_cwd(shell_pid) if shell_pid else ""
    if not cwd:
        cwd = proc_cwd(pid_int)
    return {"cwd": cwd} if cwd else {}


def app_provider(data: dict) -> dict:
    """Non-terminal apps: filename from title, cwd from process."""
    cls = data.get("_wm_class", "")
    instance = data.get("_wm_instance", "")
    if is_terminal(cls) or is_terminal(instance):
        return {}
    out: dict = {}
    title = data.get("title", "")
    if title:
        fname = extract_filename(title)
        if fname:
            out["file"] = fname
    pid = data.get("_wm_pid")
    if pid:
        try:
            cwd = proc_cwd(int(pid))
        except (TypeError, ValueError):
            cwd = ""
        if cwd:
            out["cwd"] = cwd
    return out


def git_provider(data: dict) -> dict:
    cwd = data.get("cwd")
    if not cwd:
        return {}
    info = git_info(cwd)
    out = {}
    if info.get("repo"):
        out["repo"] = info["repo"]
    if info.get("branch"):
        out["branch"] = info["branch"]
    return out


DEFAULT_PROVIDERS: tuple[Provider, ...] = (
    window_provider,
    terminal_provider,
    app_provider,
    git_provider,
)


def default_context(now: datetime | None = None) -> Context:
    now = now or datetime.now().astimezone()
    return Context(
        timestamp=now.isoformat(timespec="seconds"),
        hostname=socket.gethostname(),
    )


def take_snapshot(
    providers: list[Provider] | tuple[Provider, ...] | None = None,
    now: datetime | None = None,
) -> Context:
    """Run context providers in order; failures contribute nothing."""
    base = default_context(now)
    data: dict = {name: getattr(base, name) for name in CONTEXT_FIELDS}
    chosen = DEFAULT_PROVIDERS if providers is None else providers
    for provider in chosen:
        try:
            part = provider(data)
        except Exception as exc:  # noqa: BLE001 - providers must never break snapshot
            log.debug("context provider %r failed: %s", provider, exc)
            continue
        if not isinstance(part, dict):
            continue
        for key, value in part.items():
            if value is not None and value != "":
                data[key] = value
    kwargs = {name: data.get(name, "") or "" for name in CONTEXT_FIELDS}
    return Context(**kwargs)
