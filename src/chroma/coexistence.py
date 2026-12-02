"""Other programs that change the screen colours (SDD §5 coexistence).

Read-only detection, used only to name a likely cause in CHROMA's messages:

* running processes: Redshift, Gammastep, f.lux (``/proc/<pid>/comm``);
* the desktop's Night Light switch (Cinnamon, GNOME), read with ``gsettings get``.

CHROMA never stops, disables or reconfigures another program. Running two gamma
controllers at once makes them overwrite each other; CHROMA's answer is to suspend
itself (``session.py``) and say why.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

# /proc/<pid>/comm is cut to 15 characters
PROCESSES = {
    "redshift": "Redshift",
    "redshift-gtk": "Redshift",
    "gammastep": "Gammastep",
    "gammastep-indic": "Gammastep",
    "xflux": "f.lux",
}

NIGHT_LIGHT_SCHEMAS = (
    ("org.cinnamon.settings-daemon.plugins.color", "Night Light"),
    ("org.gnome.settings-daemon.plugins.color", "Night Light"),
)

Runner = Callable[[list[str]], str]


def running_tools(proc: Path = Path("/proc")) -> list[str]:
    """Names of colour programs that are running now."""
    found: set[str] = set()
    try:
        entries = list(proc.iterdir())
    except OSError:
        return []
    for d in entries:
        if not d.name.isdigit():
            continue
        try:
            comm = (d / "comm").read_text().strip()
        except OSError:
            continue
        if comm in PROCESSES:
            found.add(PROCESSES[comm])
    return sorted(found)


def _gsettings(args: list[str]) -> str:
    res = subprocess.run(
        ["gsettings", *args], capture_output=True, text=True, timeout=1.5, check=True
    )
    return res.stdout.strip()


def night_light_on(run: Runner = _gsettings) -> bool:
    """True if the desktop's Night Light switch is on (it may only act at night)."""
    for schema, _name in NIGHT_LIGHT_SCHEMAS:
        try:
            if run(["get", schema, "night-light-enabled"]) == "true":
                return True
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return False


def likely_causes(proc: Path = Path("/proc"), run: Runner = _gsettings) -> list[str]:
    """Plain-language list, e.g. ["Redshift is running", "Night Light is turned on in
    your display settings"]."""
    out = [f"{name} is running" for name in running_tools(proc)]
    if night_light_on(run):
        out.append("Night Light is turned on in your display settings")
    return out


def start_warning(proc: Path = Path("/proc")) -> str:
    """Shown at start only if a colour program is running right now (Night Light that
    is merely switched on is not mentioned until it actually changes the colours)."""
    tools = running_tools(proc)
    if not tools:
        return ""
    names = " and ".join(tools)
    verb = "is" if len(tools) == 1 else "are"
    return (
        f"{names} {verb} running. Two programs changing the screen colours at the same time "
        "overwrite each other. CHROMA will not stop it; if the colours change under CHROMA, "
        "CHROMA pauses itself and tells you."
    )
