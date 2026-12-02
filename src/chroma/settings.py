"""User preferences (SDD §7): ``$XDG_CONFIG_HOME/chroma/settings.json``.

Versioned schema, atomic private writes, safe defaults for a damaged file, no
secrets. Preferences only: recovery state lives in ``$XDG_RUNTIME_DIR/chroma``, never
here. CHROMA starts the way it was left (``restore_last_filter_on_start``, default
true since schema 2; owner decision DC-2): the last palette, intensity, dimming and
display choice are applied at start. Reset before closing means the next start is
neutral.

Schema history: 1 (0.3 development) had ``restore_last_filter_on_start`` default
false with no way to change it in the window, so a version-1 value is never a user
choice; version-1 files are read as version 2 with that field set to true.

0.4 added ``tray_enabled`` (default false: closing the window quits) and ``schedule``
(default off). Both are additive with safe defaults, so the schema stays 2; CHROMA 0.3
keeps them as unknown keys.

Damaged files are never silently destroyed. An unreadable file is renamed to
``settings.json.damaged`` (one copy kept) and defaults are used. A file written by a
newer CHROMA (higher schema version) is left untouched, and nothing is saved over it.
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from chroma.models import ChromaError
from chroma.presets import DEFAULT_STRENGTH, PRESETS
from chroma.ramps import DIMMING_MAX, DIMMING_MIN, STRENGTH_MAX, STRENGTH_MIN

log = logging.getLogger("chroma.settings")

SCHEMA_VERSION = 2
MAX_BYTES = 64 * 1024
ALL_DISPLAYS = "all"
_KEY_MAX = 512
_KNOWN = {"schema_version", "last_preset", "strength", "dimming",
          "restore_last_filter_on_start", "display", "tray_enabled", "schedule"}
_PERIOD_MAX = 64


def parse_hhmm(value: Any) -> tuple[int, int]:
    """"HH:MM" (24-hour) → (hour, minute). Raises ValueError."""
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise ValueError(f"{value!r} is not a time like 21:00")
    h, m = value[:2], value[3:]
    if not (h.isdigit() and m.isdigit()) or not (0 <= int(h) <= 23 and 0 <= int(m) <= 59):
        raise ValueError(f"{value!r} is not a time like 21:00")
    return int(h), int(m)


@dataclass(frozen=True)
class ScheduleSettings:
    """SDD §6: optional, local clock only, default off. Two daily changes."""

    enabled: bool = False
    morning: str = "08:00"
    evening: str = "21:00"
    morning_preset: str = "daylight"
    evening_preset: str = "amber"
    morning_strength: float = DEFAULT_STRENGTH
    evening_strength: float = DEFAULT_STRENGTH
    # Reset pauses the schedule until the user chooses Resume schedule (SDD §6, A13).
    paused: bool = False
    # Start of the schedule period in which the user chose something by hand (ISO
    # time). That choice lasts until the next scheduled change, also across restarts.
    override: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled, "morning": self.morning, "evening": self.evening,
            "morning_preset": self.morning_preset, "evening_preset": self.evening_preset,
            "morning_strength": self.morning_strength, "evening_strength": self.evening_strength,
            "paused": self.paused, "override": self.override,
        }


def validate_schedule(raw: Any) -> tuple[ScheduleSettings, list[str]]:
    """Per-field validation with fallback to defaults. Also used by the options dialog."""
    d = ScheduleSettings()
    problems: list[str] = []
    if not isinstance(raw, Mapping):
        return d, ["schedule is invalid; using the default (off)"]

    def flag(key: str, default: bool) -> bool:
        v = raw.get(key, default)
        if not isinstance(v, bool):
            problems.append(f"schedule.{key} must be true or false; using {str(default).lower()}")
            return default
        return v

    def hhmm(key: str, default: str) -> str:
        v = raw.get(key, default)
        try:
            parse_hhmm(v)
        except ValueError as exc:
            problems.append(f"schedule.{key}: {exc}; using {default}")
            return default
        return v

    def preset(key: str, default: str) -> str:
        v = raw.get(key, default)
        if not isinstance(v, str) or v not in PRESETS or not PRESETS[v].available:
            problems.append(f"schedule.{key} {v!r} is not an available palette; using {default}")
            return default
        return v

    morning, evening = hhmm("morning", d.morning), hhmm("evening", d.evening)
    if morning == evening:
        problems.append("schedule: morning and evening must be different times; using 08:00 and 21:00")
        morning, evening = d.morning, d.evening
    override = raw.get("override")
    if override is not None and (not isinstance(override, str) or len(override) > _PERIOD_MAX):
        problems.append("schedule.override is invalid; ignored")
        override = None
    sched = ScheduleSettings(
        enabled=flag("enabled", d.enabled),
        morning=morning,
        evening=evening,
        morning_preset=preset("morning_preset", d.morning_preset),
        evening_preset=preset("evening_preset", d.evening_preset),
        morning_strength=_number(raw, "morning_strength", STRENGTH_MIN, STRENGTH_MAX,
                                 d.morning_strength, problems, "schedule."),
        evening_strength=_number(raw, "evening_strength", STRENGTH_MIN, STRENGTH_MAX,
                                 d.evening_strength, problems, "schedule."),
        paused=flag("paused", d.paused),
        override=override,
    )
    return sched, problems


class SettingsError(ChromaError):
    """The settings file cannot be written."""


@dataclass(frozen=True)
class Settings:
    last_preset: str | None = None
    strength: float = DEFAULT_STRENGTH
    dimming: float = 1.0
    restore_last_filter_on_start: bool = True
    display: str = ALL_DISPLAYS  # "all", or a display key (see models.unit_key)
    tray_enabled: bool = False  # SDD §2: closing hides to the tray only if the user turns this on
    schedule: ScheduleSettings = field(default_factory=ScheduleSettings)
    # Keys this version does not know, kept so a newer version's data is not lost.
    extra: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def to_dict(self) -> dict[str, Any]:
        d = dict(self.extra)
        d.update(
            schema_version=SCHEMA_VERSION,
            last_preset=self.last_preset,
            strength=self.strength,
            dimming=self.dimming,
            restore_last_filter_on_start=self.restore_last_filter_on_start,
            display=self.display,
            tray_enabled=self.tray_enabled,
            schedule=self.schedule.to_dict(),
        )
        return d

    def with_(self, **changes: Any) -> "Settings":
        return replace(self, **changes)


@dataclass(frozen=True)
class LoadResult:
    settings: Settings
    problems: tuple[str, ...] = ()
    read_only: bool = False  # newer schema on disk: do not overwrite
    migrated: bool = False  # older schema on disk: rewrite at the next save


def settings_path_for(backend: str, environ: Mapping[str, str] | None = None) -> Path:
    """The real display uses ``settings.json``. Any other backend (the mock) has its
    own file, so a simulated session never decides what the real screen does at start."""
    name = "settings.json" if backend == "x11" else f"settings-{backend}.json"
    return config_dir(environ) / name


def config_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("XDG_CONFIG_HOME", "")
    if not base or not os.path.isabs(base):  # XDG: relative paths are invalid, ignore
        base = os.path.join(env.get("HOME") or os.path.expanduser("~"), ".config")
    return Path(base) / "chroma"


def _number(d: Mapping[str, Any], key: str, lo: float, hi: float, default: float,
            problems: list[str], prefix: str = "") -> float:
    v = d.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        problems.append(f"{prefix}{key} {v!r} is invalid; using {default}")
        return default
    return float(v)


def parse(raw: bytes) -> LoadResult:
    """Validate a settings document. Invalid fields fall back to their defaults."""
    if len(raw) > MAX_BYTES:
        raise ValueError("settings file is too large")
    doc = json.loads(raw.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("settings file is not a JSON object")
    version = doc.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError("settings file has no valid schema_version")
    if version > SCHEMA_VERSION:
        return LoadResult(
            Settings(),
            (f"settings were written by a newer CHROMA (schema {version}); defaults are used "
             "and the file is left unchanged",),
            read_only=True,
        )
    if version < 1:
        raise ValueError(f"unknown settings schema {version}")

    problems: list[str] = []
    d = Settings()
    preset = doc.get("last_preset")
    if preset is not None and (not isinstance(preset, str) or preset not in PRESETS
                               or not PRESETS[preset].available):
        problems.append(f"last_preset {preset!r} is not an available palette; ignored")
        preset = None
    if version == 1:
        restore = True  # migration: see module docstring
    else:
        restore = doc.get("restore_last_filter_on_start", True)
        if not isinstance(restore, bool):
            problems.append("restore_last_filter_on_start must be true or false; using true")
            restore = True
    display = doc.get("display", ALL_DISPLAYS)
    if not isinstance(display, str) or not display or len(display) > _KEY_MAX:
        problems.append("display is invalid; using all displays")
        display = ALL_DISPLAYS
    tray = doc.get("tray_enabled", False)
    if not isinstance(tray, bool):
        problems.append("tray_enabled must be true or false; using false")
        tray = False
    schedule, schedule_problems = validate_schedule(doc.get("schedule", {}))
    problems += schedule_problems
    extra = {k: v for k, v in doc.items() if k not in _KNOWN}
    settings = Settings(
        last_preset=preset,
        strength=_number(doc, "strength", STRENGTH_MIN, STRENGTH_MAX, d.strength, problems),
        dimming=_number(doc, "dimming", DIMMING_MIN, DIMMING_MAX, d.dimming, problems),
        restore_last_filter_on_start=restore,
        display=display,
        tray_enabled=tray,
        schedule=schedule,
        extra=MappingProxyType(extra),
    )
    return LoadResult(settings, tuple(problems), migrated=version < SCHEMA_VERSION)


class SettingsStore:
    def __init__(self, path: Path | str | None = None, environ: Mapping[str, str] | None = None):
        self.path = Path(path) if path is not None else config_dir(environ) / "settings.json"
        self.read_only = False
        self._last_saved: dict[str, Any] | None = None

    @property
    def damaged_path(self) -> Path:
        return self.path.with_name(self.path.name + ".damaged")

    def load(self) -> LoadResult:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return LoadResult(Settings())
        except OSError as exc:
            # e.g. a symlink (O_NOFOLLOW) or no permission: do not touch it, do not save over it
            self.read_only = True
            return LoadResult(Settings(), (f"cannot read {self.path} ({exc}); defaults are used",), True)
        try:
            with os.fdopen(fd, "rb") as f:
                raw = f.read(MAX_BYTES + 1)
            result = parse(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            kept = self._set_aside()
            msg = f"the settings file was damaged ({exc}); defaults are used"
            if kept:
                msg += f" and the old file was kept as {self.damaged_path.name}"
            log.warning(msg)
            return LoadResult(Settings(), (msg,))
        self.read_only = result.read_only
        if not result.problems and not result.migrated:
            self._last_saved = result.settings.to_dict()
        return result

    def _set_aside(self) -> bool:
        try:
            os.replace(self.path, self.damaged_path)
            return True
        except OSError:
            return False

    def save(self, settings: Settings) -> bool:
        """Atomically write the settings if they changed. Returns True if written."""
        if self.read_only:
            return False
        doc = settings.to_dict()
        if doc == self._last_saved:
            return False
        data = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode()
        directory = self.path.parent
        tmp = directory / f".{self.path.name}.{os.getpid()}.tmp"
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            st = os.lstat(directory)
            if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
                raise SettingsError(f"{directory} is not a private directory")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
            finally:
                if tmp.exists():
                    tmp.unlink()
        except OSError as exc:
            raise SettingsError(f"cannot save settings to {self.path}: {exc}") from exc
        self._last_saved = doc
        return True
