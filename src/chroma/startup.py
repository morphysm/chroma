"""Short-lived ``chroma`` commands talking to the desktop (window manager).

1. End the "starting…" busy cursor. When CHROMA is started from its icon, the desktop
   shows a busy cursor until the new program shows a window (freedesktop startup
   notification); Qt ends it when the window appears. ``chroma pause|reset|quit``, and
   a second start that only brings the running window back, open no window, so the
   cursor would spin until the desktop gives up (about 15 s on Cinnamon). They send
   the standard "remove" message instead.

2. Bring the running window back. A second start (clicking the eye on the desktop)
   asks the running CHROMA to show itself, but the window manager may treat that as
   a program grabbing attention and only flash its panel icon (focus-stealing
   prevention). The second start was launched by the click, so it asks the window
   manager directly, as a direct user action (EWMH ``_NET_ACTIVE_WINDOW``, source 2,
   the way panels and ``wmctrl -a`` do), with the click's time when the launcher
   gave it.

Both are X11 client messages to the root window, nothing else: no gamma, no display
state. Best effort: any failure is ignored.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
from collections.abc import MutableMapping
from typing import Callable

CHUNK = 20  # bytes of text per X client message (format 8)
CLIENT_MESSAGE = 33
PROPERTY_CHANGE_MASK = 1 << 22
SUBSTRUCTURE_NOTIFY_MASK = 1 << 19
SUBSTRUCTURE_REDIRECT_MASK = 1 << 20
SOURCE_DIRECT_USER_ACTION = 2  # EWMH source indication for pagers / user actions


def quote(value: str) -> str:
    if any(c in value for c in ' "\\'):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def messages(startup_id: str) -> list[bytes]:
    """The "remove" message cut into client-message chunks (NUL-terminated, padded)."""
    data = f"remove: ID={quote(startup_id)}".encode() + b"\0"
    return [data[i:i + CHUNK].ljust(CHUNK, b"\0") for i in range(0, len(data), CHUNK)]


class _Data(ctypes.Union):
    _fields_ = [("b", ctypes.c_char * CHUNK), ("l", ctypes.c_long * 5)]


class _ClientMessage(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", _Data),
    ]


class _Event(ctypes.Union):
    _fields_ = [("xclient", _ClientMessage), ("pad", ctypes.c_long * 24)]


def _xlib():
    name = ctypes.util.find_library("X11")
    if not name:
        return None
    x = ctypes.CDLL(name)
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x.XInternAtom.restype = ctypes.c_ulong
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XCreateSimpleWindow.restype = ctypes.c_ulong
    x.XCreateSimpleWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                                      ctypes.c_ulong, ctypes.c_ulong]
    x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long,
                             ctypes.POINTER(_Event)]
    x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    x.XDestroyWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    return x


def _send_x11(chunks: list[bytes]) -> None:
    x = _xlib()
    dpy = x.XOpenDisplay(None) if x else None
    if not dpy:
        return
    try:
        root = x.XDefaultRootWindow(dpy)
        begin = x.XInternAtom(dpy, b"_NET_STARTUP_INFO_BEGIN", 0)
        more = x.XInternAtom(dpy, b"_NET_STARTUP_INFO", 0)
        sender = x.XCreateSimpleWindow(dpy, root, -100, -100, 1, 1, 0, 0, 0)
        for i, chunk in enumerate(chunks):
            ev = _Event()
            ev.xclient.type = CLIENT_MESSAGE
            ev.xclient.window = sender
            ev.xclient.message_type = begin if i == 0 else more
            ev.xclient.format = 8
            ev.xclient.data.b = chunk
            x.XSendEvent(dpy, root, 0, PROPERTY_CHANGE_MASK, ctypes.byref(ev))
        x.XSync(dpy, 0)
        x.XDestroyWindow(dpy, sender)
        x.XSync(dpy, 0)
    finally:
        x.XCloseDisplay(dpy)


def click_time(startup_id: str) -> int:
    """The X time of the click that launched us, from a ``…_TIME<n>`` startup id."""
    m = re.search(r"_TIME(\d+)$", startup_id)
    return int(m.group(1)) & 0xFFFFFFFF if m else 0


def _send_activate(window_id: int, timestamp: int) -> None:
    x = _xlib()
    dpy = x.XOpenDisplay(None) if x else None
    if not dpy:
        return
    try:
        root = x.XDefaultRootWindow(dpy)
        ev = _Event()
        ev.xclient.type = CLIENT_MESSAGE
        ev.xclient.window = window_id
        ev.xclient.message_type = x.XInternAtom(dpy, b"_NET_ACTIVE_WINDOW", 0)
        ev.xclient.format = 32
        ev.xclient.data.l[0] = SOURCE_DIRECT_USER_ACTION
        ev.xclient.data.l[1] = timestamp
        ev.xclient.data.l[2] = 0
        x.XSendEvent(dpy, root, 0, SUBSTRUCTURE_REDIRECT_MASK | SUBSTRUCTURE_NOTIFY_MASK, ctypes.byref(ev))
        x.XSync(dpy, 0)
    finally:
        x.XCloseDisplay(dpy)


def activate(
    window_id: int,
    environ: MutableMapping[str, str] | None = None,
    send: Callable[[int, int], None] = _send_activate,
) -> bool:
    """Ask the window manager to bring ``window_id`` back and focus it. Returns True if
    the request was sent."""
    env = os.environ if environ is None else environ
    if window_id <= 0 or not env.get("DISPLAY"):
        return False
    try:
        send(window_id, click_time(env.get("DESKTOP_STARTUP_ID", "")))
    except Exception:  # noqa: BLE001 — cosmetic; the window was asked to show itself anyway
        return False
    return True


def complete(
    environ: MutableMapping[str, str] | None = None,
    send: Callable[[list[bytes]], None] = _send_x11,
) -> bool:
    """If this process was started with a startup id, tell the desktop it is done.
    Returns True if a message was sent."""
    env = os.environ if environ is None else environ
    startup_id = env.pop("DESKTOP_STARTUP_ID", "")
    if not startup_id or not env.get("DISPLAY"):
        return False
    try:
        send(messages(startup_id))
    except Exception:  # noqa: BLE001 — cosmetic; never let it break a command
        return False
    return True
