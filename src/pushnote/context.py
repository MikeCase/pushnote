"""Context snapshot: active window, terminal cwd, git repo/branch, filename.

Each provider is a small callable that receives the working data dict and
returns a partial dict (or None). Provider failures never raise out of the
snapshot builder — they simply contribute nothing.
"""

from __future__ import annotations

import logging
import ntpath
import os
import re
import select
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import paths
from .procutil import no_window_kwargs

log = logging.getLogger("pushnote.context")


def _is_windows() -> bool:
    return paths.is_windows()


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
    "windowsterminal",
    "cmd",
    "powershell",
    "pwsh",
    "conhost",
    "wezterm-gui",
    "mintty",
    "openconsole",
}

WINDOWS_SHELL_NAMES = {
    "cmd",
    "powershell",
    "pwsh",
    "bash",
    "wsl",
    "nu",
    "fish",
    "zsh",
    "sh",
    "git-bash",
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
    url: str = ""
    selection: str = ""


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
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **no_window_kwargs(),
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
# Windows window / process helpers (ctypes + optional psutil, best effort)
# ---------------------------------------------------------------------------


def windows_app_name(exe_path: str | None) -> str:
    """Lowercase executable stem from a Windows image path."""
    raw = str(exe_path or "").strip().strip('"')
    if not raw:
        return ""
    base = ntpath.basename(raw.replace("/", "\\"))
    stem, _ext = ntpath.splitext(base)
    return stem.strip().lower()


def normalize_windows_window(title: str, exe_path: str, pid: int | None = None) -> dict:
    """Turn raw active-window details into provider data."""
    info: dict = {}
    title = str(title or "").strip()
    if title:
        info["title"] = title
    app = windows_app_name(exe_path)
    if app:
        info["app"] = app
    if pid:
        try:
            info["_win_pid"] = int(pid)
        except (TypeError, ValueError):
            pass
    if exe_path:
        info["_win_exe"] = str(exe_path)
    return info


def get_windows_active_window() -> dict:
    """Active foreground window ``{title, exe, pid}`` via Win32 (Windows only)."""
    if not _is_windows():
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        ]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {}
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_value = int(pid.value)
        exe = ""
        if pid_value:
            handle = kernel32.OpenProcess(0x1000, False, pid_value)
            if handle:
                try:
                    buf = ctypes.create_unicode_buffer(32768)
                    size = wintypes.DWORD(len(buf))
                    if kernel32.QueryFullProcessImageNameW(
                        handle, 0, buf, ctypes.byref(size)
                    ):
                        exe = buf.value
                finally:
                    kernel32.CloseHandle(handle)
        return {"title": title, "exe": exe, "pid": pid_value}
    except Exception as exc:  # noqa: BLE001
        log.debug("windows active window probe failed: %s", exc)
        return {}


def _safe_proc_cwd(proc) -> str:
    try:
        cwd = proc.cwd()
    except Exception:  # noqa: BLE001
        return ""
    return str(cwd or "")


def _is_windows_system_dir(path: str) -> bool:
    norm = str(path or "").replace("/", "\\").rstrip("\\").lower()
    if not norm:
        return True
    windir = (
        (os.environ.get("SystemRoot") or "C:\\Windows")
        .replace("/", "\\")
        .rstrip("\\")
        .lower()
    )
    return (
        norm == windir
        or norm == windir + "\\system32"
        or norm.endswith("\\windows\\system32")
        and norm.startswith("c:")
    )


def windows_process_cwd(
    pid: int | None, *, prefer_shell: bool = False, psutil_module=None
) -> str:
    """Best-effort cwd of a Windows process (shell descendant for terminals)."""
    if not pid:
        return ""
    try:
        pid_value = int(pid)
    except (TypeError, ValueError):
        return ""
    if psutil_module is None:
        try:
            import psutil as psutil_module  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            return ""
    try:
        proc = psutil_module.Process(pid_value)
    except Exception:  # noqa: BLE001
        return ""
    if prefer_shell:
        try:
            descendants = list(proc.children(recursive=True))
        except Exception:  # noqa: BLE001
            descendants = []
        for child in descendants:
            try:
                name = str(child.name() or "").lower()
            except Exception:  # noqa: BLE001
                name = ""
            stem = name[:-4] if name.endswith(".exe") else name
            if stem in WINDOWS_SHELL_NAMES:
                cwd = _safe_proc_cwd(child)
                if cwd and not _is_windows_system_dir(cwd):
                    return cwd
        for child in reversed(descendants):
            cwd = _safe_proc_cwd(child)
            if cwd and not _is_windows_system_dir(cwd):
                return cwd
        own = _safe_proc_cwd(proc)
        if own and not _is_windows_system_dir(own):
            return own
        return ""
    return _safe_proc_cwd(proc)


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


def windows_window_provider(data: dict) -> dict:
    raw = get_windows_active_window()
    if not isinstance(raw, dict) or not raw:
        return {}
    return normalize_windows_window(
        raw.get("title", ""), raw.get("exe", ""), raw.get("pid")
    )


def windows_terminal_provider(data: dict) -> dict:
    app = str(data.get("app") or "").lower()
    if not is_terminal(app):
        return {}
    cwd = windows_process_cwd(data.get("_win_pid"), prefer_shell=True)
    return {"cwd": cwd} if cwd else {}


def windows_app_provider(data: dict) -> dict:
    app = str(data.get("app") or "").lower()
    if is_terminal(app):
        return {}
    title = str(data.get("title") or "")
    if not title:
        return {}
    fname = extract_filename(title)
    return {"file": fname} if fname else {}


def window_provider(data: dict) -> dict:
    if _is_windows():
        return windows_window_provider(data)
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
    if _is_windows():
        return windows_terminal_provider(data)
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
    if _is_windows():
        return windows_app_provider(data)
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


# ---------------------------------------------------------------------------
# selected text (X11 PRIMARY selection)
# ---------------------------------------------------------------------------

MAX_SELECTION_CHARS = 1000
SELECTION_TIMEOUT_S = 0.3

BROWSER_TOKENS = (
    "brave",
    "brave-browser",
    "chromium",
    "chrome",
    "google-chrome",
    "firefox",
    "firefox-esr",
    "firefox-developer",
    "librewolf",
    "waterfox",
    "zen",
    "vivaldi",
    "opera",
    "microsoft-edge",
    "msedge",
)
_TITLE_BROWSER_MARKERS = (
    "- brave",
    "- mozilla firefox",
    "- firefox",
    "- chromium",
    "- google chrome",
    "- microsoft edge",
    "- vivaldi",
    "- opera",
    "- librewolf",
    "- waterfox",
    "- zen",
)


def _read_primary_xlib(timeout: float = SELECTION_TIMEOUT_S) -> str:
    from Xlib import X, display as xdisplay  # noqa: PLC0415

    d = None
    win = None
    try:
        d = xdisplay.Display()
        screen = d.screen()
        win = screen.root.create_window(
            0,
            0,
            1,
            1,
            0,
            screen.root_depth,
            X.InputOutput,
            X.CopyFromParent,
            background_pixel=screen.white_pixel,
            event_mask=X.PropertyChangeMask,
        )
        prop = d.intern_atom("PUSHNOTE_SELECTION")
        incr = d.intern_atom("INCR")
        primary = d.intern_atom("PRIMARY")
        deadline = time.monotonic() + max(0.05, timeout)
        for target_name in (
            "UTF8_STRING",
            "text/plain;charset=utf-8",
            "text/plain",
            "STRING",
            "TEXT",
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            target = d.intern_atom(target_name)
            win.convert_selection(primary, target, prop, X.CurrentTime)
            d.flush()
            target_deadline = time.monotonic() + remaining
            while time.monotonic() < target_deadline:
                got_event = False
                while d.pending_events():
                    got_event = True
                    ev = d.next_event()
                    if ev.type != X.SelectionNotify:
                        continue
                    if getattr(ev, "requestor", None) != win:
                        continue
                    if ev.property == X.NONE:
                        break
                    props = win.get_full_property(prop, X.AnyPropertyType)
                    if props is None:
                        break
                    if props.property_type == incr:
                        return ""
                    raw = props.value
                    if isinstance(raw, bytes):
                        data = raw
                    else:
                        try:
                            data = bytes(raw)
                        except Exception:  # noqa: BLE001
                            data = str(raw).encode("utf-8", "replace")
                    try:
                        return data.decode("utf-8")
                    except UnicodeDecodeError:
                        return data.decode("latin-1", "replace")
                if got_event:
                    # A SelectionNotify with no property means this target is
                    # unsupported; try the next target.
                    break
                remaining_wait = target_deadline - time.monotonic()
                if remaining_wait <= 0:
                    break
                try:
                    ready, _, _ = select.select(
                        [d.fileno()], [], [], min(0.03, remaining_wait)
                    )
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
        return ""
    finally:
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass
        if d is not None:
            try:
                d.close()
            except Exception:  # noqa: BLE001
                pass


def _read_primary_xsel(timeout_ms: int = 300) -> str:
    xsel = shutil.which("xsel")
    if not xsel:
        return ""
    try:
        cp = subprocess.run(
            [xsel, "-p", "-o", "-t", str(timeout_ms)],
            capture_output=True,
            timeout=1.0,
            check=False,
            **no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if cp.returncode != 0:
        return ""
    return cp.stdout.decode("utf-8", "replace")


_MAX_CLIPBOARD_SELECTION_CHARS = 4000
_MODIFIER_VKS = (
    0x11,  # VK_CONTROL
    0x12,  # VK_MENU (Alt)
    0x10,  # VK_SHIFT
    0x5B,  # VK_LWIN
    0x5C,  # VK_RWIN
)
_VK_C = 0x43
_KEYEVENTF_KEYUP = 0x0002
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_MODIFIER_WAIT_S = 0.18
_COPY_WAIT_S = 0.2
_CLIPBOARD_POLL_S = 0.01


def _decode_clipboard_text(raw: bytes) -> str:
    """Decode CF_UNICODETEXT bytes (UTF-16LE, NUL-terminated) into a str."""
    if not raw:
        return ""
    if len(raw) % 2:
        raw = raw[:-1]
    return raw.decode("utf-16-le", "replace").rstrip("\x00")


def _encode_clipboard_text(text: str) -> bytes:
    """Encode a str for CF_UNICODETEXT (UTF-16LE plus trailing NUL)."""
    return str(text or "").encode("utf-16-le") + b"\x00\x00"


def _wait_modifiers_released(
    key_down: Callable[[int], bool],
    *,
    timeout: float = _MODIFIER_WAIT_S,
    interval: float = _CLIPBOARD_POLL_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Wait until Ctrl/Alt/Shift/Win are up; False if still held at deadline."""
    deadline = clock() + max(0.0, timeout)
    while True:
        try:
            held = any(bool(key_down(vk)) for vk in _MODIFIER_VKS)
        except Exception:  # noqa: BLE001
            return False
        if not held:
            return True
        if clock() >= deadline:
            return False
        sleep(interval)


def _capture_selection_via_copy(
    *,
    key_down: Callable[[int], bool],
    clipboard_text: Callable[[], str],
    sequence: Callable[[], int],
    send_copy: Callable[[], None],
    set_clipboard_text: Callable[[str], None],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    modifier_wait: float = _MODIFIER_WAIT_S,
    copy_wait: float = _COPY_WAIT_S,
    poll_interval: float = _CLIPBOARD_POLL_S,
) -> str:
    """Copy the focused app's selection with Ctrl+C and restore prior clipboard text.

    Refuses to inject keys while the hotkey modifiers are still held, waits for
    the clipboard sequence number to change (no change means nothing was
    copied, e.g. no selection), reads the copied Unicode text, and restores a
    previous Unicode-text clipboard. When the clipboard held no text before,
    the copied selection is left in place (non-text formats such as images
    cannot be restored by this method). Never raises; returns "" on failure.
    """
    try:
        if not _wait_modifiers_released(
            key_down,
            timeout=modifier_wait,
            interval=poll_interval,
            clock=clock,
            sleep=sleep,
        ):
            return ""
        try:
            original = clipboard_text() or ""
        except Exception:  # noqa: BLE001
            original = ""
        try:
            before = sequence()
        except Exception:  # noqa: BLE001
            return ""
        try:
            send_copy()
        except Exception:  # noqa: BLE001
            return ""
        deadline = clock() + max(0.0, copy_wait)
        while True:
            try:
                current = sequence()
            except Exception:  # noqa: BLE001
                return ""
            if current != before:
                break
            if clock() >= deadline:
                return ""
            sleep(poll_interval)
        try:
            copied = clipboard_text() or ""
        except Exception:  # noqa: BLE001
            copied = ""
        if original:
            try:
                set_clipboard_text(original)
            except Exception:  # noqa: BLE001
                pass
        if len(copied) > _MAX_CLIPBOARD_SELECTION_CHARS:
            copied = copied[:_MAX_CLIPBOARD_SELECTION_CHARS]
        return copied
    except Exception:  # noqa: BLE001
        return ""


def _is_own_window_pid(fg_pid, current_pid, active_pid=None) -> bool:
    """True when the foreground/snapshot pid belongs to the current process."""
    try:
        own = int(current_pid or 0)
    except (TypeError, ValueError):
        return False
    if own <= 0:
        return False
    for candidate in (fg_pid, active_pid):
        try:
            if candidate is not None and int(candidate) == own:
                return True
        except (TypeError, ValueError):
            continue
    return False


class _Win32SelectionBackend:
    """Thin ctypes wrapper for clipboard/Ctrl+C selection capture."""

    def __init__(self, ctypes_mod, wintypes, user32, kernel32):
        self._ctypes = ctypes_mod
        self._wintypes = wintypes
        self._user32 = user32
        self._kernel32 = kernel32
        self._configure()

    def _configure(self) -> None:
        ct = self._ctypes
        wt = self._wintypes
        u = self._user32
        k = self._kernel32
        handle = getattr(wt, "HGLOBAL", wt.HANDLE)
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.GetAsyncKeyState.argtypes = [ct.c_int]
        u.GetAsyncKeyState.restype = ct.c_short
        u.OpenClipboard.argtypes = [wt.HWND]
        u.OpenClipboard.restype = wt.BOOL
        u.CloseClipboard.argtypes = []
        u.CloseClipboard.restype = wt.BOOL
        u.EmptyClipboard.argtypes = []
        u.EmptyClipboard.restype = wt.BOOL
        u.GetClipboardData.argtypes = [wt.UINT]
        u.GetClipboardData.restype = wt.HANDLE
        u.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
        u.SetClipboardData.restype = wt.HANDLE
        u.IsClipboardFormatAvailable.argtypes = [wt.UINT]
        u.IsClipboardFormatAvailable.restype = wt.BOOL
        u.GetClipboardSequenceNumber.argtypes = []
        u.GetClipboardSequenceNumber.restype = wt.DWORD
        k.GetCurrentProcessId.argtypes = []
        k.GetCurrentProcessId.restype = wt.DWORD
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.OpenProcess.restype = wt.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [
            wt.HANDLE,
            wt.DWORD,
            wt.LPWSTR,
            ct.POINTER(wt.DWORD),
        ]
        k.QueryFullProcessImageNameW.restype = wt.BOOL
        k.CloseHandle.argtypes = [wt.HANDLE]
        k.CloseHandle.restype = wt.BOOL
        k.GlobalAlloc.argtypes = [wt.UINT, ct.c_size_t]
        k.GlobalAlloc.restype = handle
        k.GlobalLock.argtypes = [handle]
        k.GlobalLock.restype = ct.c_void_p
        k.GlobalUnlock.argtypes = [handle]
        k.GlobalUnlock.restype = wt.BOOL
        k.GlobalSize.argtypes = [handle]
        k.GlobalSize.restype = ct.c_size_t
        k.GlobalFree.argtypes = [handle]
        k.GlobalFree.restype = handle
        self._define_inputs()

    def _define_inputs(self) -> None:
        ct = self._ctypes
        wt = self._wintypes
        ULONG_PTR = ct.c_size_t

        class KEYBDINPUT(ct.Structure):
            _fields_ = [
                ("wVk", wt.WORD),
                ("wScan", wt.WORD),
                ("dwFlags", wt.DWORD),
                ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class MOUSEINPUT(ct.Structure):
            _fields_ = [
                ("dx", wt.LONG),
                ("dy", wt.LONG),
                ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD),
                ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class INPUTUNION(ct.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ct.Structure):
            _fields_ = [("type", wt.DWORD), ("u", INPUTUNION)]

        self._KEYBDINPUT = KEYBDINPUT
        self._INPUT = INPUT
        self._user32.SendInput.argtypes = [wt.UINT, ct.POINTER(INPUT), ct.c_int]
        self._user32.SendInput.restype = wt.UINT

    def key_down(self, vk: int) -> bool:
        try:
            state = int(self._user32.GetAsyncKeyState(int(vk)))
        except Exception:  # noqa: BLE001
            return True
        return bool(state & 0x8000)

    def clipboard_sequence(self) -> int:
        return int(self._user32.GetClipboardSequenceNumber() or 0)

    def _open_clipboard(self) -> bool:
        for attempt in range(5):
            if self._user32.OpenClipboard(None):
                return True
            if attempt < 4:
                time.sleep(_CLIPBOARD_POLL_S)
        return False

    def read_clipboard_text(self) -> str:
        if not self._open_clipboard():
            return ""
        try:
            if not self._user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                return ""
            handle = self._user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = self._kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                size = int(self._kernel32.GlobalSize(handle) or 0)
                if size <= 0:
                    return ""
                raw = self._ctypes.string_at(ptr, size)
            finally:
                self._kernel32.GlobalUnlock(handle)
            return _decode_clipboard_text(raw)
        finally:
            self._user32.CloseClipboard()

    def write_clipboard_text(self, text: str) -> bool:
        raw = _encode_clipboard_text(text)
        ct = self._ctypes
        k = self._kernel32
        u = self._user32
        if not self._open_clipboard():
            return False
        try:
            if not u.EmptyClipboard():
                return False
            hglobal = k.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
            if not hglobal:
                return False
            ptr = k.GlobalLock(hglobal)
            if not ptr:
                k.GlobalFree(hglobal)
                return False
            try:
                ct.memmove(ptr, raw, len(raw))
            finally:
                k.GlobalUnlock(hglobal)
            if not u.SetClipboardData(_CF_UNICODETEXT, hglobal):
                k.GlobalFree(hglobal)
                return False
            return True
        finally:
            u.CloseClipboard()

    def send_copy(self) -> None:
        ct = self._ctypes
        INPUT = self._INPUT
        KEYBDINPUT = self._KEYBDINPUT
        events = (INPUT * 4)()
        steps = (
            (0x11, 0),  # VK_CONTROL down
            (_VK_C, 0),  # C down
            (_VK_C, _KEYEVENTF_KEYUP),  # C up
            (0x11, _KEYEVENTF_KEYUP),  # VK_CONTROL up
        )
        for index, (vk, flags) in enumerate(steps):
            events[index].type = 1  # INPUT_KEYBOARD
            events[index].u.ki = KEYBDINPUT(
                wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0
            )
        sent = int(self._user32.SendInput(4, events, ct.sizeof(INPUT)) or 0)
        if sent != 4:
            raise OSError("SendInput did not inject Ctrl+C")

    def _process_image(self, pid: int) -> str:
        handle = self._kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            buf = self._ctypes.create_unicode_buffer(32768)
            size = self._wintypes.DWORD(len(buf))
            if self._kernel32.QueryFullProcessImageNameW(
                handle, 0, buf, self._ctypes.byref(size)
            ):
                return buf.value
            return ""
        finally:
            self._kernel32.CloseHandle(handle)

    def foreground_is_own(self, active_pid=None) -> bool:
        """True when the foreground window belongs to Pushnote itself."""
        try:
            ct = self._ctypes
            wt = self._wintypes
            hwnd = self._user32.GetForegroundWindow()
            fg_pid = 0
            if hwnd:
                pid = wt.DWORD(0)
                self._user32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
                fg_pid = int(pid.value)
            current = int(self._kernel32.GetCurrentProcessId() or 0)
            if _is_own_window_pid(fg_pid, current, active_pid):
                return True
            if fg_pid:
                exe = self._process_image(fg_pid)
                name = ntpath.basename(exe.replace("/", "\\")).lower()
                if "pushnote" in name:
                    return True
            return False
        except Exception:  # noqa: BLE001
            return True


def _win32_selection_backend():
    """Build the Win32 selection backend, or None when ctypes/WinDLL is absent."""
    try:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        if not hasattr(ctypes, "WinDLL"):
            return None
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        return _Win32SelectionBackend(ctypes, wintypes, user32, kernel32)
    except Exception as exc:  # noqa: BLE001
        log.debug("windows selection backend unavailable: %s", type(exc).__name__)
        return None


def _windows_read_selection(pid: int | None = None) -> str:
    """Capture the focused app's selected text on Windows via a brief Ctrl+C.

    Windows has no PRIMARY selection, so the focused app is asked to copy its
    selection into the clipboard, which is then read and restored. Skips when
    Pushnote's own process/window is focused. Never raises; returns "" when
    unavailable or when nothing was copied.
    """
    if not _is_windows():
        return ""
    try:
        backend = _win32_selection_backend()
        if backend is None:
            return ""
        try:
            if backend.foreground_is_own(pid):
                return ""
        except Exception:  # noqa: BLE001
            return ""
        return _capture_selection_via_copy(
            key_down=backend.key_down,
            clipboard_text=backend.read_clipboard_text,
            sequence=backend.clipboard_sequence,
            send_copy=backend.send_copy,
            set_clipboard_text=backend.write_clipboard_text,
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("windows selection capture failed: %s", type(exc).__name__)
        return ""


def read_primary_selection(
    timeout: float = SELECTION_TIMEOUT_S, pid: int | None = None
) -> str:
    """Read the selected text; empty string if unavailable."""
    if _is_windows():
        try:
            return _windows_read_selection(pid)
        except Exception:  # noqa: BLE001
            return ""
    try:
        import Xlib  # noqa: F401, PLC0415
    except Exception:  # noqa: BLE001
        return _read_primary_xsel(int(timeout * 1000))
    try:
        text = _read_primary_xlib(timeout)
    except Exception:  # noqa: BLE001
        text = ""
    if text:
        return text
    try:
        return _read_primary_xsel(int(timeout * 1000))
    except Exception:  # noqa: BLE001
        return ""


def _is_pushnote_window(data: dict) -> bool:
    for key in ("app", "_wm_class", "_wm_instance"):
        value = str(data.get(key) or "").lower()
        if "pushnote" in value:
            return True
    return False


def selection_provider(data: dict) -> dict:
    try:
        if _is_pushnote_window(data):
            return {}
        kwargs = {}
        if _is_windows() and data.get("_win_pid"):
            kwargs["pid"] = data.get("_win_pid")
        text = read_primary_selection(**kwargs)
        if not isinstance(text, str):
            return {}
        text = text.strip()
        if not text:
            return {}
        if len(text) > MAX_SELECTION_CHARS:
            text = text[:MAX_SELECTION_CHARS] + "…"
        return {"selection": text}
    except Exception as exc:  # noqa: BLE001
        log.debug("selection provider failed: %s", type(exc).__name__)
        return {}


def is_browser_window(data: dict) -> bool:
    for key in ("app", "_wm_class", "_wm_instance"):
        value = str(data.get(key) or "").lower()
        if not value:
            continue
        norm = re.sub(r"[\s_]+", "-", value)
        for token in BROWSER_TOKENS:
            if re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", norm):
                return True
    title = str(data.get("title") or "").lower()
    title_norm = re.sub(r"[\u2013\u2014]", "-", title)
    if title_norm and any(marker in title_norm for marker in _TITLE_BROWSER_MARKERS):
        return True
    return False


def browser_url_provider(bridge, max_age_s: float = 86400.0) -> Provider:
    def provider(data: dict) -> dict:
        try:
            if not is_browser_window(data):
                return {}
            if bridge is None:
                return {}
            latest = bridge.latest()
            if not isinstance(latest, dict):
                return {}
            url = str(latest.get("url") or "").strip()
            if not url:
                return {}
            ts = latest.get("ts")
            if isinstance(ts, (int, float)) and (time.time() - float(ts)) > max_age_s:
                return {}
            return {"url": url}
        except Exception as exc:  # noqa: BLE001
            log.debug("browser url provider failed: %s", type(exc).__name__)
            return {}

    return provider


DEFAULT_PROVIDERS: tuple[Provider, ...] = (
    window_provider,
    terminal_provider,
    app_provider,
    git_provider,
    selection_provider,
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
