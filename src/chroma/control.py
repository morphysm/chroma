"""Talk to the CHROMA that is already running.

Used by the menu icon: clicking it while CHROMA runs brings the window back
(``show``), and its right-click entries run ``chroma pause|reset|quit``. The
running window listens on a Unix socket in the private runtime directory
(``$XDG_RUNTIME_DIR/chroma``, mode 0700), so only this user can reach it. The
protocol is one command per connection, one line each way: ``pause`` → ``ok``;
``show`` → ``ok <window id>`` (so the caller can ask the window manager to bring
that window forward, see chroma.startup).

The running window only calls its controller for these, the same as its own
buttons; nothing here touches the display. No Qt in this module, so a right-click
entry answers quickly.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path

SOCKET_NAME = "ctl"
COMMANDS = ("ping", "show", "pause", "reset", "quit")
MAX_PATH = 107  # sun_path is 108 bytes on Linux, including the final NUL


def socket_path(journal_dir: Path | str) -> Path:
    return Path(journal_dir) / SOCKET_NAME


def usable(path: Path | str) -> bool:
    """A socket can only be made at a path short enough for the kernel."""
    return len(os.fsencode(str(path))) <= MAX_PATH


def answer(reply: str | None) -> tuple[bool, str]:
    """("ok 123") -> (True, "123"); anything else -> (False, "")."""
    word, _, rest = (reply or "").partition(" ")
    return word == "ok", rest.strip()


def send(path: Path | str, command: str, *, timeout: float = 3.0) -> str | None:
    """Send ``command`` to the running CHROMA. Returns its answer (``"ok"``), or None
    if no CHROMA is listening."""
    if command not in COMMANDS:
        raise ValueError(f"unknown command {command!r}")
    if not usable(path):
        return None
    data = b""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(os.fspath(path))
            s.sendall(command.encode() + b"\n")
            while not data.endswith(b"\n") and len(data) < 256:
                chunk = s.recv(256)
                if not chunk:
                    break
                data += chunk
    except OSError:
        return None
    return data.decode(errors="replace").strip() or None
