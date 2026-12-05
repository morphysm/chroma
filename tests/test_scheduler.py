"""Schedule time rules (SDD §6, A12): overnight, daylight saving, sleep, no repeats."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from chroma.scheduler import (
    EVENING,
    MORNING,
    change_time,
    current_period,
    local_zone,
    next_change,
)
from chroma.settings import ScheduleSettings

zoneinfo = pytest.importorskip("zoneinfo")
try:
    NY = zoneinfo.ZoneInfo("America/New_York")
    STO = zoneinfo.ZoneInfo("Europe/Stockholm")
except zoneinfo.ZoneInfoNotFoundError:  # pragma: no cover - no tz database
    pytest.skip("no time zone database", allow_module_level=True)

DEFAULT = ScheduleSettings(enabled=True)  # Daylight 08:00, Amber 21:00


def at(zone, *args, fold=0):
    return datetime(*args, tzinfo=zone, fold=fold)


def test_daytime_and_next_change():
    now = at(STO, 2026, 6, 10, 12, 0)
    p = current_period(now, DEFAULT)
    assert p.slot.name == MORNING and p.slot.preset == "daylight"
    assert p.start == at(STO, 2026, 6, 10, 8, 0)  # aware datetimes compare as instants
    n = next_change(now, DEFAULT)
    assert n.slot.name == EVENING and n.slot.preset == "amber" and n.start == at(STO, 2026, 6, 10, 21, 0)
    assert n.start.tzinfo == timezone.utc


@pytest.mark.parametrize("hour, minute, slot, start_day", [
    (20, 59, MORNING, 10), (21, 0, EVENING, 10), (23, 30, EVENING, 10),
])
def test_evening_starts_exactly_on_time(hour, minute, slot, start_day):
    p = current_period(at(STO, 2026, 6, 10, hour, minute), DEFAULT)
    assert p.slot.name == slot and p.start.astimezone(STO).day == start_day


def test_overnight_period_crosses_midnight():
    p = current_period(at(STO, 2026, 6, 11, 3, 0), DEFAULT)
    assert p.slot.name == EVENING and p.start == at(STO, 2026, 6, 10, 21, 0)
    assert next_change(at(STO, 2026, 6, 11, 3, 0), DEFAULT).start == at(STO, 2026, 6, 11, 8, 0)
    # year boundary
    p = current_period(at(STO, 2027, 1, 1, 0, 30), DEFAULT)
    assert p.start == at(STO, 2026, 12, 31, 21, 0)


def test_any_order_of_the_two_times():
    s = ScheduleSettings(enabled=True, morning="10:00", evening="02:00")
    assert current_period(at(STO, 2026, 6, 10, 1, 0), s).slot.name == MORNING  # since 10:00 yesterday
    assert current_period(at(STO, 2026, 6, 10, 3, 0), s).slot.name == EVENING
    assert current_period(at(STO, 2026, 6, 10, 11, 0), s).slot.name == MORNING


def test_dst_gap_changes_at_the_end_of_the_gap():
    # 2026-03-08, New York: clocks jump from 02:00 to 03:00; 02:30 never happens
    t = change_time(at(NY, 2026, 3, 8).date(), datetime.strptime("02:30", "%H:%M").time(), NY)
    assert t == datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)  # 03:00 EDT
    s = ScheduleSettings(enabled=True, morning="08:00", evening="02:30")
    just_before = datetime(2026, 3, 8, 6, 59, 59, tzinfo=timezone.utc).astimezone(NY)  # 01:59:59 EST
    assert current_period(just_before, s).slot.name == MORNING
    assert current_period(t, s).slot.name == EVENING


def test_dst_repeated_hour_changes_only_once():
    # 2026-11-01, New York: 01:00–02:00 happens twice; the change at 01:30 fires on the first
    s = ScheduleSettings(enabled=True, morning="08:00", evening="01:30")
    first = at(NY, 2026, 11, 1, 1, 30, fold=0)
    second = at(NY, 2026, 11, 1, 1, 30, fold=1)
    assert second.astimezone(timezone.utc) - first.astimezone(timezone.utc) == timedelta(hours=1)
    p1, p2 = current_period(first, s), current_period(second, s)
    assert p1.slot.name == EVENING and p1.key == p2.key  # same period, not a new change
    assert next_change(at(NY, 2026, 11, 1, 1, 45, fold=1), s).slot.name == MORNING


@pytest.mark.parametrize("zone, evening, start", [
    ("America/New_York", "01:30", datetime(2026, 10, 29, tzinfo=timezone.utc)),  # repeat
    ("America/New_York", "02:30", datetime(2026, 3, 5, tzinfo=timezone.utc)),  # gap
    ("Europe/Stockholm", "02:30", datetime(2026, 10, 22, tzinfo=timezone.utc)),  # repeat
    ("Europe/Stockholm", "02:30", datetime(2026, 3, 26, tzinfo=timezone.utc)),  # gap
])
def test_a12_every_change_happens_exactly_once_around_dst(zone, evening, start):
    tz = zoneinfo.ZoneInfo(zone)
    s = ScheduleSettings(enabled=True, morning="08:00", evening=evening)
    seen, order = set(), []
    t = start
    while t < start + timedelta(days=7):
        key = current_period(t.astimezone(tz), s).key
        if not order or order[-1] != key:
            assert key not in seen, f"period {key} came back at {t}"
            seen.add(key)
            order.append(key)
        t += timedelta(minutes=5)
    assert len(order) in (14, 15)  # two changes a day for 7 days (+ the one in effect at the start)


def test_long_sleep_gives_one_current_period():
    before = at(STO, 2026, 6, 10, 22, 0)
    after = at(STO, 2026, 6, 13, 9, 0)  # woke up three days later
    assert current_period(before, DEFAULT).slot.name == EVENING
    p = current_period(after, DEFAULT)
    assert p.slot.name == MORNING and p.start == at(STO, 2026, 6, 13, 8, 0)


def test_period_key_is_independent_of_how_now_is_expressed():
    a = current_period(at(STO, 2026, 6, 10, 23, 0), DEFAULT)
    b = current_period(at(STO, 2026, 6, 10, 23, 0).astimezone(STO), DEFAULT)
    assert a.key == b.key == "2026-06-10T19:00:00+00:00"


def test_naive_time_refused():
    with pytest.raises(ValueError):
        current_period(datetime(2026, 6, 10, 12, 0), DEFAULT)


def test_local_zone_follows_tz_and_falls_back():
    assert getattr(local_zone({"TZ": "Europe/Stockholm"}), "key", None) == "Europe/Stockholm"
    z = local_zone({"TZ": "Not/AZone"})
    assert datetime(2026, 1, 1, tzinfo=z).utcoffset() is not None


def test_both_times_in_one_dst_gap_later_clock_time_wins():
    berlin = zoneinfo.ZoneInfo("Europe/Berlin")  # 2026-03-29: 02:00 -> 03:00
    for morning, evening, winner in (("02:40", "02:10", MORNING), ("02:10", "02:40", EVENING)):
        s = ScheduleSettings(enabled=True, morning=morning, evening=evening)
        p = current_period(at(berlin, 2026, 3, 29, 3, 30), s)
        assert p.slot.name == winner and p.start == at(berlin, 2026, 3, 29, 3, 0)
        assert next_change(at(berlin, 2026, 3, 29, 0, 30), s).slot.name == winner
