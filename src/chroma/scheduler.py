"""Day/evening schedule (SDD §6): pure time arithmetic, no Qt, no display access.

Two daily changes by the local wall clock, "morning" and "evening". Each one starts a
*period* that lasts until the other one. The rules, all deterministic (A12):

* The active period is the one whose change most recently happened. This also covers
  overnight periods (evening 21:00 → morning 08:00) and any order of the two times.
* A change happens at the first moment the wall clock shows its time or later:
  - on a daylight-saving gap (02:30 when clocks jump from 02:00 to 03:00) that is the
    end of the gap (03:00);
  - when an hour repeats (clocks go back), only the first occurrence counts, so a
    change never fires twice;
  - when both times fall in the same gap they happen at the same instant, and the
    later wall-clock time wins.
* Every comparison is made in UTC. (Python compares two times of the same zone by
  their clock face, which gets a repeated hour wrong.)
* A period is identified by the absolute time it started. The controller applies a
  period once; checking again, sleeping, or the clock being changed never repeats a
  change for the same period.

No location is used; times are the user's choice, not a prescription.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path

from chroma.settings import ScheduleSettings, parse_hhmm

MORNING, EVENING = "morning", "evening"


@dataclass(frozen=True)
class Slot:
    name: str  # MORNING or EVENING
    at: time
    preset: str
    strength: float


@dataclass(frozen=True)
class Period:
    slot: Slot
    start: datetime  # aware, in UTC

    @property
    def key(self) -> str:
        """Stable identity of this period (stored as the manual-choice marker)."""
        return self.start.isoformat()


def slots(s: ScheduleSettings) -> tuple[Slot, Slot]:
    return (
        Slot(MORNING, time(*parse_hhmm(s.morning)), s.morning_preset, s.morning_strength),
        Slot(EVENING, time(*parse_hhmm(s.evening)), s.evening_preset, s.evening_strength),
    )


def _wall(instant: datetime, zone: tzinfo) -> datetime:
    return instant.astimezone(zone).replace(tzinfo=None)


def change_time(day: date, at: time, zone: tzinfo) -> datetime:
    """The first instant on ``day`` at which the wall clock in ``zone`` shows ``at`` or
    later, in UTC."""
    naive = datetime.combine(day, at)
    a = naive.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)
    b = naive.replace(tzinfo=zone, fold=1).astimezone(timezone.utc)
    lo, hi = min(a, b), max(a, b)
    if _wall(lo, zone) >= naive:
        return lo  # ordinary time, or the first of a repeated hour
    # Skipped time (DST gap): search for the end of the gap, to the second.
    lo_s, hi_s = int(lo.timestamp()), int(hi.timestamp()) + 1
    while hi_s - lo_s > 1:
        mid = (lo_s + hi_s) // 2
        if _wall(datetime.fromtimestamp(mid, timezone.utc), zone) >= naive:
            hi_s = mid
        else:
            lo_s = mid
    return datetime.fromtimestamp(hi_s, timezone.utc)


def _changes(now: datetime, s: ScheduleSettings, days: range) -> list[Period]:
    if now.tzinfo is None:
        raise ValueError("the schedule needs an aware local time")
    zone = now.tzinfo
    today = now.astimezone(zone).date()
    out = []
    for offset in days:
        day = today + timedelta(days=offset)
        for slot in slots(s):
            out.append(Period(slot, change_time(day, slot.at, zone)))
    # Both times inside one daylight-saving gap become the same instant (the end of the
    # gap); then the later wall-clock time is the one that takes effect.
    return sorted(out, key=lambda p: (p.start, p.slot.at))


def current_period(now: datetime, s: ScheduleSettings) -> Period:
    """The period in effect at ``now``: the latest change at or before it."""
    utc = now.astimezone(timezone.utc) if now.tzinfo else now
    past = [p for p in _changes(now, s, range(-2, 1)) if p.start <= utc]
    return past[-1]


def next_change(now: datetime, s: ScheduleSettings) -> Period:
    """The next change strictly after ``now`` (of two at the same instant, the one
    that takes effect)."""
    utc = now.astimezone(timezone.utc) if now.tzinfo else now
    later = [p for p in _changes(now, s, range(0, 3)) if p.start > utc]
    return [p for p in later if p.start == later[0].start][-1]


def local_zone(environ: dict[str, str] | None = None) -> tzinfo:
    """The system time zone, with its daylight-saving rules.

    ``$TZ`` if it names a zone, else ``/etc/localtime``. Falls back to the current fixed
    UTC offset (then daylight-saving changes are only picked up after a restart)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    env = os.environ if environ is None else environ
    tz = env.get("TZ", "").lstrip(":")
    if tz:
        try:
            return ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    try:
        with Path("/etc/localtime").open("rb") as f:
            return ZoneInfo.from_file(f, key="localtime")
    except (OSError, ValueError):
        return datetime.now().astimezone().tzinfo or timezone.utc


_zone_cache: tuple[float, tzinfo] | None = None


def local_now(*, refresh_seconds: float = 600.0) -> datetime:
    """Now, in the system zone. The zone is re-read every 10 minutes, so a changed
    system time zone is followed without re-reading the file every heartbeat."""
    import time as _time

    global _zone_cache
    mono = _time.monotonic()
    if _zone_cache is None or mono - _zone_cache[0] > refresh_seconds:
        _zone_cache = (mono, local_zone())
    return datetime.now(_zone_cache[1])
