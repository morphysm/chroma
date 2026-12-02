"""Put CHROMA's eye on the desktop, once (owner request, 2026-12-02).

The package cannot do this when it is installed: installing runs as the system, and
a package must not write into people's home folders. So the installed program does
it the first time each person starts it:

* only as the installed package (``chroma`` from source never touches the desktop);
* only if the desktop folder exists and has no ``chroma.desktop`` yet;
* only once: if the person deletes the icon, it is not put back.

The icon is a copy of the menu entry (same name, icon and right-click entries),
made executable, which is what Nemo (Cinnamon's desktop) treats as a trusted
launcher; it is also marked trusted for file managers that use GIO metadata.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Callable

from chroma.settings import config_dir

APP_ENTRY = Path("/usr/share/applications/chroma.desktop")
NAME = "chroma.desktop"
MARKER = "desktop-icon-done"


def desktop_dir(home: Path, environ: Mapping[str, str]) -> Path | None:
    """The person's desktop folder (XDG user dirs, so a translated name such as
    "Área de Trabalho" works), or None if there is none."""
    config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
    try:
        lines = (config / "user-dirs.dirs").read_text().splitlines()
    except OSError:
        lines = []
    for line in lines:
        line = line.strip()
        if line.startswith("XDG_DESKTOP_DIR="):
            value = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(home))
            path = Path(value)
            if not path.is_absolute() or path.resolve() == home.resolve():
                return None  # "$HOME/" means: no desktop folder
            return path if path.is_dir() else None
    path = home / "Desktop"
    return path if path.is_dir() else None


def _trust(path: Path) -> None:
    subprocess.run(["gio", "set", str(path), "metadata::trusted", "true"],
                   capture_output=True, timeout=2, check=False)


def ensure(
    *,
    entry: Path = APP_ENTRY,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    trust: Callable[[Path], None] = _trust,
) -> str:
    """Returns what happened: created, exists, done-before, no-desktop, no-entry, failed."""
    env = os.environ if environ is None else environ
    home = Path(home) if home is not None else Path.home()
    marker = config_dir(env) / MARKER
    if marker.exists():
        return "done-before"
    if not entry.is_file():
        return "no-entry"
    desk = desktop_dir(home, env)
    if desk is None:
        return "no-desktop"  # not marked: a desktop folder may appear later
    target = desk / NAME
    result = "exists"
    if not target.exists():
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
            with os.fdopen(fd, "wb") as f:
                f.write(entry.read_bytes())
            os.chmod(target, 0o755)  # executable = trusted launcher in Nemo (umask-proof)
        except OSError:
            return "failed"
        try:
            trust(target)
        except (OSError, subprocess.SubprocessError):
            pass
        result = "created"
    try:
        marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        marker.write_text(f"{target}\n")
    except OSError:
        pass
    return result
