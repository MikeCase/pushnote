"""Filesystem locations for pushnote.

POSIX follows the XDG base directory spec with env overrides for tests.
Windows uses ``%APPDATA%`` for config/plugins and ``%LOCALAPPDATA%`` for
runtime/state (overridable with the same env vars).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

DEFAULT_IPC_HOST = "127.0.0.1"
DEFAULT_IPC_PORT = 3946

_PERCENT_VAR_RE = re.compile(r"%([^%]+)%")


def is_windows() -> bool:
    return sys.platform == "win32"


def home_dir() -> Path:
    """Home directory; honours ``HOME`` even on Windows (tests/MSYS shells)."""
    raw = os.environ.get("HOME")
    if raw:
        return Path(raw)
    return Path.home()


def _expand_vars(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return os.environ.get(name, match.group(0))

    text = _PERCENT_VAR_RE.sub(_replace, text)
    return os.path.expandvars(text)


def expand_path(value: str | os.PathLike[str]) -> Path:
    """Expand ``~``, ``%VAR%`` and ``$VAR`` in a configured path."""
    text = _expand_vars(os.fspath(value))
    if text == "~":
        return home_dir()
    if text.startswith(("~/", "~\\")):
        return home_dir() / text[2:]
    return Path(os.path.expanduser(text))


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    if value:
        return expand_path(value)
    return None


def appdata_dir() -> Path:
    raw = os.environ.get("APPDATA")
    if raw and raw.strip():
        return Path(raw).expanduser()
    return home_dir() / "AppData" / "Roaming"


def localappdata_dir() -> Path:
    raw = os.environ.get("LOCALAPPDATA")
    if raw and raw.strip():
        return Path(raw).expanduser()
    return home_dir() / "AppData" / "Local"


def config_path() -> Path:
    override = _env_path("PUSHNOTE_CONFIG")
    if override is not None:
        return override
    if is_windows():
        return appdata_dir() / "pushnote" / "config.toml"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else home_dir() / ".config"
    return base / "pushnote" / "config.toml"


def runtime_base() -> Path:
    override = _env_path("PUSHNOTE_RUNTIME_DIR")
    if override is not None:
        return override
    if is_windows():
        return localappdata_dir() / "pushnote" / "run"
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg).expanduser()
    return Path("/tmp") / f"pushnote-{os.getuid()}"


def socket_path() -> Path:
    """POSIX unix socket path (unused on Windows, which uses TCP loopback)."""
    return runtime_base() / "pushnote.sock"


def recording_dir() -> Path:
    return runtime_base() / "pushnote"


def state_dir() -> Path:
    override = _env_path("PUSHNOTE_STATE_DIR")
    if override is not None:
        return override
    if is_windows():
        return localappdata_dir() / "pushnote" / "state"
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else home_dir() / ".local" / "state"
    return base / "pushnote"


def plugins_dir() -> Path:
    override = _env_path("PUSHNOTE_PLUGINS_DIR")
    if override is not None:
        return override
    if is_windows():
        return appdata_dir() / "pushnote" / "plugins"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else home_dir() / ".config"
    return base / "pushnote" / "plugins"


def ipc_port(environ: dict[str, str] | None = None) -> int:
    """TCP loopback port for Windows IPC (``PUSHNOTE_IPC_PORT`` override)."""
    env = os.environ if environ is None else environ
    raw = str(env.get("PUSHNOTE_IPC_PORT", "") or "").strip()
    if raw:
        try:
            port = int(raw)
        except ValueError:
            return DEFAULT_IPC_PORT
        if 0 < port < 65536:
            return port
    return DEFAULT_IPC_PORT
