"""Best-effort X11 focus capture/restore for the overlay preview.

The Rune overlay takes keyboard focus when it appears and does not give it
back. Before spawning it we remember the active window (EWMH
``_NET_ACTIVE_WINDOW`` via xprop) and after it exits we ask the window manager
to re-activate that window with a ``_NET_ACTIVE_WINDOW`` ClientMessage sent to
the root window over Xlib (via ctypes — no extra Python dependency).

Everything here swallows its errors and logs at debug: focus restoration is a
nicety, never a reason to lose a note.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import re
import subprocess

log = logging.getLogger("pushnote.focus")

_CLIENT_MESSAGE = 33
_SUBSTRUCTURE_REDIRECT_MASK = 1 << 20  # 0x100000
_SUBSTRUCTURE_NOTIFY_MASK = 1 << 19  # 0x080000
_SEND_EVENT_MASK = _SUBSTRUCTURE_REDIRECT_MASK | _SUBSTRUCTURE_NOTIFY_MASK


def parse_active_window(output: str) -> str | None:
    """Parse `xprop -root _NET_ACTIVE_WINDOW` output into a window id."""
    if not output:
        return None
    m = re.search(r"window id\s*#\s*(0x[0-9a-fA-F]+)", output)
    if m:
        return m.group(1)
    m = re.search(r"\b(0x[0-9a-fA-F]+)\b", output)
    return m.group(1) if m else None


def capture_active_window(timeout: float = 1.0) -> str | None:
    """Return the active X11 window id as a hex string, or None."""
    try:
        cp = subprocess.run(
            ["xprop", "-root", "_NET_ACTIVE_WINDOW"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("xprop active window failed: %s", exc)
        return None
    if cp.returncode != 0 and not cp.stdout:
        return None
    return parse_active_window(cp.stdout or "")


class _ClientMessageData(ctypes.Union):
    _fields_ = [
        ("b", ctypes.c_char * 20),
        ("s", ctypes.c_short * 10),
        ("l", ctypes.c_long * 5),
    ]


class _XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", _ClientMessageData),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xclient", _XClientMessageEvent),
        ("pad", ctypes.c_long * 24),
    ]


def _load_x11():
    name = ctypes.util.find_library("X11") or "libX11.so.6"
    lib = ctypes.CDLL(name)

    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XOpenDisplay.restype = ctypes.c_void_p

    lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    lib.XDefaultRootWindow.restype = ctypes.c_ulong

    lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.XInternAtom.restype = ctypes.c_ulong

    lib.XSendEvent.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_long,
        ctypes.POINTER(_XEvent),
    ]
    lib.XSendEvent.restype = ctypes.c_int

    lib.XFlush.argtypes = [ctypes.c_void_p]
    lib.XFlush.restype = ctypes.c_int

    lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    lib.XCloseDisplay.restype = ctypes.c_int
    return lib


def activate_window(win_id: str | None) -> bool:
    """Ask the window manager to activate ``win_id`` (hex string)."""
    if not win_id:
        return False
    try:
        xid = int(win_id, 16)
    except (TypeError, ValueError):
        log.debug("invalid window id %r", win_id)
        return False
    if xid <= 0:
        return False
    try:
        x11 = _load_x11()
    except OSError as exc:
        log.debug("could not load libX11: %s", exc)
        return False
    dpy = None
    try:
        dpy = x11.XOpenDisplay(None)
        if not dpy:
            log.debug("XOpenDisplay failed (no DISPLAY?)")
            return False
        root = x11.XDefaultRootWindow(dpy)
        atom = x11.XInternAtom(dpy, b"_NET_ACTIVE_WINDOW", 0)
        if not atom:
            log.debug("_NET_ACTIVE_WINDOW atom unavailable")
            return False
        ev = _XEvent()
        ev.xclient.type = _CLIENT_MESSAGE
        ev.xclient.serial = 0
        ev.xclient.send_event = 1
        ev.xclient.display = dpy
        ev.xclient.window = xid
        ev.xclient.message_type = atom
        ev.xclient.format = 32
        ev.xclient.data.l[0] = 2  # source indication: pager / other
        ev.xclient.data.l[1] = 0  # CurrentTime
        lib = x11
        sent = lib.XSendEvent(
            dpy,
            root,
            0,
            _SEND_EVENT_MASK,
            ctypes.byref(ev),
        )
        lib.XFlush(dpy)
        log.debug("focus restore sent=%s window=0x%x", bool(sent), xid)
        return bool(sent)
    except Exception as exc:  # noqa: BLE001 - focus is best-effort
        log.debug("activate_window failed: %s", exc)
        return False
    finally:
        if dpy:
            try:
                x11.XCloseDisplay(dpy)
            except Exception:  # noqa: BLE001
                pass


def restore_focus(win_id: str | None) -> bool:
    """Best-effort restore; never raises."""
    try:
        return activate_window(win_id)
    except Exception as exc:  # noqa: BLE001
        log.debug("restore_focus failed: %s", exc)
        return False
