"""Windows-only CUDA DLL directory registration for CTranslate2/faster-whisper.

The ``nvidia-*-cu12`` wheels ship ``cublas``/``cudnn``/``cuda_nvrtc`` DLLs under
``site-packages/nvidia/<pkg>/bin``. CTranslate2 loads them with ``LoadLibrary``,
which does not search site-packages, so on Windows we register those directories
with ``os.add_dll_directory`` and prepend them to ``PATH``. POSIX is a no-op.
"""

from __future__ import annotations

import logging
import os
import sysconfig
from pathlib import Path

from . import paths

_DLL_SUBDIRS = (
    ("cublas", "bin"),
    ("cudnn", "bin"),
    ("cuda_nvrtc", "bin"),
)

# Kept alive for the life of the process: closing a handle unregisters the dir.
_handles: list = []
_registered: list[str] = []


def _is_windows() -> bool:
    return paths.is_windows() or os.name == "nt"


def _nvidia_roots() -> list[Path]:
    """Candidate ``nvidia`` package directories for the active interpreter."""
    roots: list[Path] = []
    try:
        info = sysconfig.get_paths()
    except Exception:  # noqa: BLE001
        info = {}
    for key in ("purelib", "platlib"):
        base = info.get(key)
        if base:
            root = Path(base) / "nvidia"
            if root not in roots:
                roots.append(root)
    try:
        import ctranslate2

        root = Path(ctranslate2.__file__).resolve().parents[1] / "nvidia"
        if root not in roots:
            roots.append(root)
    except Exception:  # noqa: BLE001
        pass
    return roots


def _auto_dirs() -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()
    for root in _nvidia_roots():
        for parts in _DLL_SUBDIRS:
            candidate = root.joinpath(*parts)
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            try:
                if candidate.is_dir():
                    dirs.append(candidate)
            except OSError:
                continue
    return dirs


def _override_dirs() -> list[Path]:
    raw = os.environ.get("PUSHNOTE_CUDA_DLL_DIRS", "").strip()
    if not raw:
        return []
    dirs: list[Path] = []
    for entry in raw.split(os.pathsep):
        entry = entry.strip()
        if not entry:
            continue
        candidate = Path(entry)
        try:
            if candidate.is_dir():
                dirs.append(candidate)
        except OSError:
            continue
    return dirs


def _prepend_path(entries: list[str], logger: logging.Logger) -> None:
    try:
        current = os.environ.get("PATH", "")
        existing = [p for p in current.split(os.pathsep) if p]
        present = {p.rstrip("\\/").lower() for p in existing}
        fresh = [e for e in entries if e.rstrip("\\/").lower() not in present]
        if not fresh:
            return
        os.environ["PATH"] = os.pathsep.join(fresh + existing)
    except Exception as exc:  # noqa: BLE001
        logger.debug("could not prepend CUDA DLL dirs to PATH: %s", exc)


def register_cuda_dll_dirs(logger: logging.Logger | None = None) -> list[Path]:
    """Register NVIDIA CUDA DLL dirs on Windows; no-op elsewhere.

    Returns the directories registered so far. Safe to call repeatedly and on
    every STT engine (re)build: each dir is registered at most once.
    """
    log = logger or logging.getLogger("pushnote.stt")
    if not _is_windows():
        return []
    try:
        if os.environ.get("PUSHNOTE_CUDA_DLL_DIRS", "").strip():
            dirs = _override_dirs()
        else:
            dirs = _auto_dirs()
    except Exception as exc:  # noqa: BLE001
        log.debug("could not locate CUDA DLL dirs: %s", exc)
        return []
    if not dirs:
        return []

    add_dll_dir = getattr(os, "add_dll_directory", None)
    added: list[str] = []
    for directory in dirs:
        key = str(directory)
        if key in _registered:
            continue
        _registered.append(key)
        added.append(key)
        if add_dll_dir is None:
            log.debug("os.add_dll_directory unavailable; PATH only for %s", key)
            continue
        try:
            _handles.append(add_dll_dir(key))
            log.debug("registered CUDA DLL directory: %s", key)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not register CUDA DLL directory %s: %s", key, exc)

    if added:
        _prepend_path(added, log)
        log.debug("CUDA DLL dirs ready: %s", ", ".join(added))
    return [Path(p) for p in _registered]
