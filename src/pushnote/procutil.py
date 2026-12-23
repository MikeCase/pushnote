"""Process helpers shared by the overlay launcher, daemon and command sink."""

from __future__ import annotations

import logging
import subprocess

from . import paths

log = logging.getLogger("pushnote.procutil")

# Windows process creation flag; suppress console windows for console-subsystem
# children spawned by a hidden pythonw daemon/tray.
_FALLBACK_CREATE_NO_WINDOW = 0x08000000


def no_window_kwargs() -> dict[str, int]:
    """Popen/run kwargs that hide console windows on Windows (empty elsewhere)."""
    if not paths.is_windows():
        return {}
    flag = getattr(subprocess, "CREATE_NO_WINDOW", _FALLBACK_CREATE_NO_WINDOW)
    if not flag:
        return {}
    return {"creationflags": int(flag)}


def terminate_process_tree(proc) -> None:
    """Kill ``proc`` and, on Windows, its children (best effort; never raises).

    Batch-file wrappers (``.cmd``/``.bat``) start a child interpreter; killing
    only the wrapper would leave the child holding inherited pipes open.
    """
    if proc is None:
        return
    if paths.is_windows():
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                check=False,
                **no_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("taskkill failed for pid %s: %s", proc.pid, exc)
    try:
        proc.kill()
    except OSError:
        pass
