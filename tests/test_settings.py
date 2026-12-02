"""Settings persistence (SDD §7, A11)."""

from __future__ import annotations

import json
import os
import stat

import pytest

from chroma.settings import (
    ALL_DISPLAYS,
    settings_path_for,
    SCHEMA_VERSION,
    Settings,
    SettingsError,
    SettingsStore,
    config_dir,
)


@pytest.fixture
def store(tmp_path):
    return SettingsStore(tmp_path / "config" / "chroma" / "settings.json")


def write(store, doc):
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(doc if isinstance(doc, str) else json.dumps(doc))


def test_missing_file_gives_defaults(store):
    r = store.load()
    assert r.settings == Settings() and r.problems == () and not r.read_only
    s = r.settings
    assert s.last_preset is None and s.strength == 0.35 and s.dimming == 1.0
    assert s.restore_last_filter_on_start is True and s.display == ALL_DISPLAYS  # DC-2


def test_round_trip_is_atomic_and_private(store):
    s = Settings(last_preset="amber", strength=0.6, dimming=0.8, display="HDMI-1:abc")
    assert store.save(s)
    mode = stat.S_IMODE(os.stat(store.path).st_mode)
    assert mode == 0o600
    assert stat.S_IMODE(os.stat(store.path.parent).st_mode) & 0o077 == 0
    assert list(store.path.parent.iterdir()) == [store.path]  # no temp files left
    doc = json.loads(store.path.read_text())
    assert doc["schema_version"] == SCHEMA_VERSION
    again = SettingsStore(store.path).load()
    assert again.settings == s and again.problems == ()


def test_unchanged_settings_are_not_rewritten(store):
    s = Settings(strength=0.5)
    assert store.save(s)
    m = store.path.stat().st_mtime_ns
    assert store.save(s) is False
    assert store.path.stat().st_mtime_ns == m


@pytest.mark.parametrize("bad", ["{not json", "[]", '"x"', "\xff", json.dumps({"strength": 0.5}),
                                 json.dumps({"schema_version": "1"}), json.dumps({"schema_version": 0})])
def test_a11_damaged_file_gives_defaults_and_is_kept_aside(store, bad):
    write(store, bad)
    original = store.path.read_bytes()
    r = store.load()
    assert r.settings == Settings()
    assert r.problems and "damaged" in r.problems[0]
    assert store.damaged_path.read_bytes() == original
    assert not store.path.exists()
    assert store.save(Settings(strength=0.4))  # next save writes a fresh file
    assert SettingsStore(store.path).load().settings.strength == 0.4


@pytest.mark.parametrize(
    "field, value",
    [
        ("strength", 1.5), ("strength", -0.1), ("strength", "0.5"), ("strength", True),
        ("strength", float("nan")), ("dimming", 0.2), ("dimming", 1.01),
        ("last_preset", "monochrome"), ("last_preset", "no_such"), ("last_preset", 3),
        ("restore_last_filter_on_start", "yes"), ("display", ""), ("display", 7),
    ],
)
def test_a11_invalid_values_fall_back_per_field(store, field, value):
    doc = {"schema_version": SCHEMA_VERSION, "last_preset": "violet", "strength": 0.7, "dimming": 0.9,
           field: value}
    raw = json.dumps(doc, allow_nan=True)
    write(store, raw)
    r = store.load()
    assert r.problems and field in r.problems[0]
    default = getattr(Settings(), field)
    assert getattr(r.settings, field) == default
    # the other fields survive
    for other, v in (("last_preset", "violet"), ("strength", 0.7), ("dimming", 0.9)):
        if other != field:
            assert getattr(r.settings, other) == v


def test_newer_schema_is_never_overwritten(store):
    write(store, {"schema_version": 99, "strength": 0.9, "future": [1, 2]})
    before = store.path.read_bytes()
    r = store.load()
    assert r.read_only and r.settings == Settings() and "newer" in r.problems[0]
    assert store.save(Settings(strength=0.2)) is False
    assert store.path.read_bytes() == before


def test_unknown_keys_are_preserved(store):
    write(store, {"schema_version": SCHEMA_VERSION, "strength": 0.5, "from_the_future": [1]})
    s = store.load().settings
    store.save(s.with_(strength=0.6))
    doc = json.loads(store.path.read_text())
    assert doc["from_the_future"] == [1] and doc["strength"] == 0.6


def test_oversized_file_rejected(store):
    write(store, json.dumps({"schema_version": 1, "pad": "x" * 70000}))
    r = store.load()
    assert r.settings == Settings() and "damaged" in r.problems[0]


def test_symlinked_file_is_not_followed(store, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"schema_version": 1, "strength": 0.9}))
    store.path.parent.mkdir(parents=True)
    store.path.symlink_to(target)
    r = store.load()
    assert r.read_only and r.settings == Settings()
    assert store.save(Settings(strength=0.1)) is False
    assert json.loads(target.read_text())["strength"] == 0.9


def test_unwritable_directory_raises_settings_error(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    os.chmod(ro, 0o500)
    try:
        s = SettingsStore(ro / "chroma" / "settings.json")
        with pytest.raises(SettingsError):
            s.save(Settings(strength=0.5))
    finally:
        os.chmod(ro, 0o700)


def test_config_dir_follows_xdg_with_fallback(tmp_path):
    assert config_dir({"XDG_CONFIG_HOME": str(tmp_path), "HOME": "/h"}) == tmp_path / "chroma"
    assert config_dir({"XDG_CONFIG_HOME": "relative/dir", "HOME": "/h"}) == config_dir({"HOME": "/h"})
    assert str(config_dir({"HOME": "/h"})) == "/h/.config/chroma"


def test_settings_contain_no_runtime_or_recovery_state(store):
    store.save(Settings(last_preset="amber"))
    keys = set(json.loads(store.path.read_text()))
    assert keys == {"schema_version", "last_preset", "strength", "dimming",
                    "restore_last_filter_on_start", "display", "schedule"}


def test_version_1_files_are_migrated_to_restore_at_start(store):
    # 0.3 development files: restore was false only because nothing could change it
    write(store, {"schema_version": 1, "last_preset": "amber", "strength": 0.6,
                  "restore_last_filter_on_start": False})
    r = store.load()
    assert r.migrated and r.problems == ()
    assert r.settings.restore_last_filter_on_start is True
    assert r.settings.last_preset == "amber" and r.settings.strength == 0.6
    assert store.save(r.settings)  # rewritten as the current schema even if unchanged
    assert json.loads(store.path.read_text())["schema_version"] == SCHEMA_VERSION


def test_restore_can_still_be_turned_off_in_the_file(store):
    write(store, {"schema_version": SCHEMA_VERSION, "restore_last_filter_on_start": False})
    assert store.load().settings.restore_last_filter_on_start is False


def test_mock_backend_has_its_own_settings_file(tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path)}
    assert settings_path_for("x11", env) == tmp_path / "chroma" / "settings.json"
    assert settings_path_for("mock", env) == tmp_path / "chroma" / "settings-mock.json"


# --- 0.4: keep running and schedule -----------------------------------------------------------

from chroma.settings import ScheduleSettings, parse_hhmm, validate_schedule  # noqa: E402


def test_schedule_default_off(store):
    s = store.load().settings
    assert s.schedule == ScheduleSettings() and s.schedule.enabled is False  # SDD §6
    assert (s.schedule.morning, s.schedule.morning_preset) == ("08:00", "daylight")
    assert (s.schedule.evening, s.schedule.evening_preset) == ("21:00", "amber")


def test_schedule_round_trip(store):
    sched = ScheduleSettings(enabled=True, morning="07:30", evening="22:15", evening_preset="deep_red",
                             evening_strength=0.8, paused=True, override="2026-12-02T21:00:00+01:00")
    store.save(Settings(schedule=sched))
    again = SettingsStore(store.path).load()
    assert again.problems == () and again.settings.schedule == sched


def test_0_3_file_without_new_keys_loads_cleanly(store):
    write(store, {"schema_version": 2, "last_preset": "amber", "strength": 0.6, "dimming": 1.0,
                  "restore_last_filter_on_start": True, "display": "all"})
    r = store.load()
    assert r.problems == () and r.settings.schedule == ScheduleSettings()


@pytest.mark.parametrize("field, value", [
    ("morning", "8:00"), ("morning", "24:00"), ("evening", "21:60"), ("evening", 2100),
    ("morning_preset", "monochrome"), ("evening_preset", "nope"), ("evening_strength", 2),
    ("enabled", "yes"), ("paused", 1), ("override", 5),
])
def test_invalid_schedule_fields_fall_back_one_by_one(field, value):
    raw = {"enabled": True, "evening_preset": "violet", field: value}
    sched, problems = validate_schedule(raw)
    assert problems and field in problems[0]
    assert getattr(sched, field) == getattr(ScheduleSettings(), field)
    if field != "enabled":
        assert sched.enabled is True
    if field != "evening_preset":
        assert sched.evening_preset == "violet"


def test_same_morning_and_evening_time_rejected():
    sched, problems = validate_schedule({"morning": "09:00", "evening": "09:00"})
    assert problems and (sched.morning, sched.evening) == ("08:00", "21:00")


def test_invalid_schedule_falls_back(store):
    write(store, {"schema_version": 2, "schedule": "x"})
    r = store.load()
    assert r.settings.schedule == ScheduleSettings() and len(r.problems) == 1


def test_early_0_4_close_settings_are_ignored_and_dropped(store):
    # owner, 2026-12-02: closing the window always quits; the old options are retired
    write(store, {"schema_version": 2, "tray_enabled": True, "keep_running": True})
    r = store.load()
    assert r.problems == () and "keep_running" not in r.settings.extra
    store.save(r.settings.with_(strength=0.5))
    saved = json.loads(store.path.read_text())
    assert "keep_running" not in saved and "tray_enabled" not in saved


def test_parse_hhmm():
    assert parse_hhmm("00:00") == (0, 0) and parse_hhmm("23:59") == (23, 59)
    for bad in ("7:00", "07:0", "ab:cd", "-1:00", "12:00:00", None):
        with pytest.raises(ValueError):
            parse_hhmm(bad)
