"""Process helpers shared by the overlay launcher and command sink."""

from __future__ import annotations

import logging
import subprocess

from . import paths

log = logging.getLogger("pushnote.procutil")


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
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("taskkill failed for pid %s: %s", proc.pid, exc)
    try:
        proc.kill()
    except OSError:
        pass
