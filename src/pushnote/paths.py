"""Filesystem locations for pushnote (XDG with env overrides for tests)."""

from __future__ import annotations

import os
from pathlib import Path


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    if value:
        return Path(value).expanduser()
    return None


def config_path() -> Path:
    override = _env_path("PUSHNOTE_CONFIG")
    if override is not None:
        return override
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "pushnote" / "config.toml"


def runtime_base() -> Path:
    override = _env_path("PUSHNOTE_RUNTIME_DIR")
    if override is not None:
        return override
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg).expanduser()
    return Path("/tmp") / f"pushnote-{os.getuid()}"


def socket_path() -> Path:
    return runtime_base() / "pushnote.sock"


def recording_dir() -> Path:
    return runtime_base() / "pushnote"


def state_dir() -> Path:
    override = _env_path("PUSHNOTE_STATE_DIR")
    if override is not None:
        return override
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "pushnote"


def plugins_dir() -> Path:
    override = _env_path("PUSHNOTE_PLUGINS_DIR")
    if override is not None:
        return override
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "pushnote" / "plugins"
