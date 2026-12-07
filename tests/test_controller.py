"""Controller behaviour (Qt-free) over an in-process OwnerSession + mock."""

from __future__ import annotations

import pytest

from chroma.controller import Controller
from chroma.models import GammaRamp, Output, ValidationError, WatchdogUnavailable
from chroma.presets import get_preset
from chroma.ramps import FilterSettings, compute_ramp
from chroma.session import OwnerSession


def NEUTRAL_D(d):
    return FilterSettings((1.0, 1.0, 1.0), 0.0, d)


def ramps(mock):
    return {c: mock.current_ramp(c) for c in (63, 64)}


@pytest.fixture
def ctl(session):
    c = Controller(session, transition_seconds=0)  # fades are tested separately below
    v = c.start()
    assert v.session_state == "ready"
    yield c
    c.shutdown()


def test_a01_start_neutral(ctl, mock, baseline):
    v = ctl.view()
    assert v.preset_key is None and v.strength == 0.35 and v.can_apply
    assert mock.write_count() == 0 and ramps(mock) == baseline


def test_select_preset_applies_last_strength(ctl, mock, baseline):
    assert ctl.select_preset("amber")
    st = get_preset("amber").settings(0.35)
    assert ramps(mock) == {c: compute_ramp(baseline[c], st) for c in baseline}
    assert ctl.view().message.startswith("Amber at 35%")


def test_strength_reapplies_active_preset(ctl, mock, baseline):
    ctl.select_preset("deep_red")
    ctl.set_strength(0.8)
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("deep_red").settings(0.8))
    ctl.select_preset("violet")  # keeps the last explicit strength
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("violet").settings(0.8))


def test_strength_while_neutral_is_stored_not_applied(ctl, mock):
    ctl.set_strength(0.6)
    assert mock.write_count() == 0
    assert ctl.view().strength == 0.6
    with pytest.raises(ValidationError):
        ctl.set_strength(1.5)


def test_dimming_applies(ctl, mock, baseline):
    ctl.select_preset("daylight")
    ctl.set_dimming(0.5)
    assert max(mock.current_ramp(64).red) == round(65535 * 0.5)
    with pytest.raises(ValidationError):
        ctl.set_dimming(0.2)


def test_dimming_works_without_a_palette_and_reset_clears_it(ctl, mock, baseline):
    assert ctl.set_dimming(0.8)
    v = ctl.view()
    assert v.preset_key is None and v.dimming == 0.8 and "dimmed to 80%" in v.message
    assert ramps(mock) == {c: compute_ramp(baseline[c], NEUTRAL_D(0.8)) for c in baseline}
    ctl.select_preset("amber")  # palette keeps the dimming
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("amber").settings(0.35, 0.8))
    assert ctl.reset()
    v = ctl.view()
    assert v.preset_key is None and v.dimming == 1.0 and v.strength == 0.35
    assert ramps(mock) == baseline


def test_dimming_back_to_100_restores_exact_baseline(ctl, mock, baseline, journal_dir):
    from chroma.recovery import JournalStore

    ctl.set_dimming(0.6)
    ctl.set_dimming(1.0)
    assert ramps(mock) == baseline
    assert ctl.view().message == "Original colours"
    assert not JournalStore(journal_dir).exists()  # nothing owned → journal cleared


def test_a15_monochrome_refused_without_side_effects(ctl, mock):
    ctl.select_preset("amber")
    n = mock.write_count()
    assert ctl.select_preset("monochrome") is False
    v = ctl.view()
    assert "unavailable" in v.message and v.preset_key == "amber"
    assert mock.write_count() == n


def test_reset_restores_and_neutral(ctl, mock, baseline):
    ctl.select_preset("amber")
    assert ctl.reset()
    v = ctl.view()
    assert v.preset_key is None and "restored" in v.message
    assert ramps(mock) == baseline


def test_apply_failure_keeps_previous_selection(ctl, mock, baseline):
    ctl.select_preset("amber")
    amber = ramps(mock)
    mock.inject_apply_failure(64, 1)
    assert ctl.select_preset("deep_red") is False
    v = ctl.view()
    assert v.level == "error" and "rolled back" in v.message
    assert v.preset_key == "amber"
    assert ramps(mock) == amber


def test_external_change_suspends_then_resume(ctl, mock):
    ctl.select_preset("amber")
    mock.set_ramp_externally(63, GammaRamp.linear(1024))
    assert ctl.select_preset("violet") is False
    v = ctl.view()
    assert v.session_state == "suspended" and "resume" in v.actions and not v.can_apply
    ctl.reset()
    assert mock.current_ramp(63) == GammaRamp.linear(1024)
    ctl.resume()
    assert ctl.view().session_state == "ready"
    assert ctl.select_preset("violet")


def test_hotplug_keeps_selection_and_extends_it_to_the_new_display(ctl, mock, baseline):
    ctl.select_preset("amber")
    new65 = GammaRamp.linear(256)
    mock.set_topology(mock.outputs() + [Output("MOCK-DP-2", 65, 256, 104, "")], {65: new65})
    assert ctl.select_preset("violet")  # first try hits the change; it is handled and re-applied
    v = ctl.view()
    assert v.preset_key == "violet" and len(v.units) == 3 and v.can_apply
    violet = get_preset("violet").settings(0.35)
    assert mock.current_ramp(63) == compute_ramp(baseline[63], violet)
    assert mock.current_ramp(65) == compute_ramp(new65, violet)  # from its fresh capture
    ctl.reset()
    assert ramps(mock) == baseline and mock.current_ramp(65) == new65


def test_unsupported_backend_explains(mock, journal_dir):
    mock.set_environment(False, "Wayland session detected")
    c = Controller(OwnerSession(mock, journal_dir, supervised=True))
    v = c.start()
    assert v.session_state == "unsupported" and "Wayland" in v.message and not v.can_apply
    assert c.select_preset("amber") is False
    assert mock.write_count() == 0


class DeadSession:
    def open(self):
        raise WatchdogUnavailable("not running")

    def close(self, restore=True):
        return None


def test_watchdog_unavailable_at_start(mock):
    calls = []
    c = Controller(DeadSession(), recovery_runner=lambda: calls.append(1) or {"ok": True})
    v = c.start()
    assert v.session_state == "watchdog_unavailable" and not v.can_apply
    assert c.select_preset("amber") is False
    c.reset()  # Reset still does something useful: runs the recovery process
    assert calls == [1]


def test_listeners_notified(ctl):
    seen = []
    ctl.subscribe(lambda v: seen.append(v.preset_key))
    ctl.select_preset("amber")
    ctl.reset()
    assert seen == ["amber", None]


# --- fades (SDD §2: ~300 ms transitions; Reset bypasses them) ----------------------


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def fading(session, clock):
    c = Controller(session, transition_seconds=0.3, clock=clock)
    assert c.start().session_state == "ready"
    yield c
    c.shutdown()


def between(lo, hi, x):
    return min(lo, hi) <= x <= max(lo, hi)


def test_fade_reaches_exact_target(fading, clock, mock, baseline):
    amber = {c: compute_ramp(baseline[c], get_preset("amber").settings(0.35)) for c in baseline}
    assert fading.select_preset("amber")
    v = fading.view()
    assert v.animating and v.preset_key == "amber" and v.message.startswith("Amber at 35%")
    assert mock.write_count() == 0  # nothing until the first frame
    clock.now += 0.15
    assert fading.tick()
    mid = mock.current_ramp(63)
    assert mid != baseline[63] and mid != amber[63]
    for i in range(0, 1024, 37):  # every channel strictly on its way, never past the target
        assert between(baseline[63].blue[i], amber[63].blue[i], mid.blue[i])
        assert between(baseline[63].green[i], amber[63].green[i], mid.green[i])
    clock.now += 0.2
    assert fading.tick() is False
    assert ramps(mock) == amber
    assert not fading.view().animating
    assert fading.tick() is False  # idle: no more writes
    assert ramps(mock) == amber


def test_fade_write_count_is_bounded(fading, clock, mock):
    fading.select_preset("deep_red")
    while fading.tick():
        clock.now += 0.016
    # ~19 frames at 60 Hz, two CRTCs each — bounded, not continuous (A18)
    assert mock.write_count() <= 2 * 21


def test_retarget_mid_fade_starts_from_current_frame(fading, clock, mock, baseline):
    fading.select_preset("amber")
    clock.now += 0.15
    fading.tick()
    mid = mock.current_ramp(63)
    fading.select_preset("ocean_blue")
    clock.now += 0.01
    fading.tick()
    # no jump back to the baseline: the next frame starts near the previous one
    first = mock.current_ramp(63)
    assert abs(first.blue[1000] - mid.blue[1000]) < abs(baseline[63].blue[1000] - mid.blue[1000])
    clock.now += 1
    fading.tick()
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("ocean_blue").settings(0.35))


def test_reset_bypasses_fade(fading, clock, mock, baseline):
    fading.select_preset("violet")
    clock.now += 0.1
    fading.tick()
    assert ramps(mock) != baseline
    n = mock.write_count()
    assert fading.reset()
    assert ramps(mock) == baseline  # immediately, in one step
    assert not fading.view().animating
    writes_after_reset = mock.write_count()
    assert writes_after_reset - n <= 2
    clock.now += 1
    assert fading.tick() is False
    assert mock.write_count() == writes_after_reset and ramps(mock) == baseline


def test_failure_mid_fade_returns_to_previous_selection(fading, clock, mock, baseline):
    fading.select_preset("amber")
    clock.now += 1
    fading.tick()
    amber = ramps(mock)
    fading.select_preset("deep_red")
    mock.inject_apply_failure(64, 1)
    clock.now += 0.1
    assert fading.tick() is False
    v = fading.view()
    assert v.level == "error" and "Kept: Amber at 35%" in v.message
    assert v.preset_key == "amber" and not v.animating
    assert ramps(mock) == amber


def test_external_change_mid_fade_suspends(fading, clock, mock):
    fading.select_preset("amber")
    clock.now += 0.1
    fading.tick()
    mock.set_ramp_externally(63, GammaRamp.linear(1024))
    clock.now += 0.1
    assert fading.tick() is False
    v = fading.view()
    assert v.session_state == "suspended" and not v.animating
    assert mock.current_ramp(63) == GammaRamp.linear(1024)  # not fought


def test_watchdog_lost_mid_fade_stops(fading, clock):
    fading.select_preset("amber")
    calls = []
    fading._recovery_runner = lambda: calls.append(1) or {"ok": True, "journal_cleared": True}

    def dead(*a, **k):
        raise WatchdogUnavailable("gone")

    fading.session.apply_settings = dead
    clock.now += 0.1
    assert fading.tick() is False
    v = fading.view()
    assert v.session_state == "watchdog_unavailable" and not v.animating and v.preset_key is None
    assert calls == [1]


def test_unchanged_output_needs_no_fade(fading, mock):
    assert fading.select_preset("daylight")  # identical to the baseline
    assert not fading.view().animating and mock.write_count() == 0
    fading.set_strength(0.9)
    assert not fading.view().animating and mock.write_count() == 0


def test_finish_transition_jumps_to_exact_target(fading, mock, baseline):
    fading.set_dimming(0.7)
    fading.finish_transition()
    assert not fading.view().animating
    assert ramps(mock) == {c: compute_ramp(baseline[c], NEUTRAL_D(0.7)) for c in baseline}


def test_failure_on_a_later_frame_rewrites_previous_selection(fading, clock, mock, baseline):
    fading.select_preset("amber")
    clock.now += 1
    fading.tick()
    amber = ramps(mock)
    fading.select_preset("deep_red")
    clock.now += 0.1
    assert fading.tick()  # one good intermediate frame
    assert ramps(mock) != amber
    mock.inject_apply_failure(64, 1)
    clock.now += 0.1
    assert fading.tick() is False
    v = fading.view()
    assert "Kept: Amber at 35%" in v.message and v.preset_key == "amber"
    assert ramps(mock) == amber  # back to the exact previous selection
    assert fading.select_preset("deep_red")  # still usable afterwards


# --- 0.3: remembered settings, display choice, display changes ---------------------

from chroma.models import unit_key  # noqa: E402
from chroma.settings import Settings, SettingsStore  # noqa: E402


@pytest.fixture
def store(tmp_path):
    return SettingsStore(tmp_path / "config" / "settings.json")


def make(session, store, **kw):
    c = Controller(session, transition_seconds=0, settings_store=store, **kw)
    c.start()
    return c


def key_of(ctl, crtc):
    return next(unit_key(u) for u in ctl.units if u.crtc_id == crtc)


def test_a01_first_start_is_neutral(session, store, mock, baseline):
    c = make(session, store)
    v = c.view()
    assert v.preset_key is None and mock.write_count() == 0 and ramps(mock) == baseline
    c.shutdown()


def test_start_restores_how_it_was_left(session, store, mock, journal_dir, baseline):
    # DC-2: close with a palette on → the next start brings it back
    c = make(session, store)
    c.select_preset("amber")
    c.set_strength(0.6)
    c.set_dimming(0.9)
    c.shutdown()
    assert ramps(mock) == baseline  # closing still restores the original
    c2 = make(OwnerSession(mock, journal_dir, supervised=True), store)
    v = c2.view()
    assert v.preset_key == "amber" and v.strength == 0.6 and v.dimming == 0.9
    assert "restored from last time" in v.message
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("amber").settings(0.6, 0.9))
    c2.shutdown()


def test_reset_before_closing_means_neutral_start(session, store, mock, journal_dir, baseline):
    c = make(session, store)
    c.select_preset("amber")
    c.set_strength(0.6)
    c.reset()
    c.shutdown()
    c2 = make(OwnerSession(mock, journal_dir, supervised=True), store)
    v = c2.view()
    assert v.preset_key is None and v.strength == 0.6  # intensity kept for next palette
    assert ramps(mock) == baseline
    c2.shutdown()


def test_restore_at_start_can_be_turned_off_in_the_file(session, store, mock, baseline):
    store.save(Settings(last_preset="amber", restore_last_filter_on_start=False))
    c = make(session, store)
    assert c.view().preset_key is None and ramps(mock) == baseline
    c.shutdown()


def test_restore_at_start_after_a_crash_recovers_first(mock, store, journal_dir, baseline):
    from conftest import crash

    s1 = OwnerSession(mock, journal_dir, supervised=True)
    c = make(s1, store)
    c.select_preset("violet")
    crash(s1)  # filter and journal left behind
    s2 = OwnerSession(mock, journal_dir, supervised=True)
    c2 = make(s2, store)
    v = c2.view()
    # the crashed session's ramps were restored from the journal, then violet re-applied
    assert v.preset_key == "violet" and v.session_state == "ready"
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("violet").settings(0.35))
    c2.shutdown()
    assert ramps(mock) == baseline


def test_restore_last_filter_on_start_when_enabled(session, store, mock, journal_dir, baseline):
    store.save(Settings(last_preset="deep_red", strength=0.5, dimming=0.8,
                        restore_last_filter_on_start=True))
    c = make(session, store)
    assert c.view().preset_key == "deep_red"
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("deep_red").settings(0.5, 0.8))
    c.reset()
    assert ramps(mock) == baseline
    assert store.load().settings.last_preset is None  # Reset is a choice: remembered
    c.shutdown()


def test_damaged_settings_explained_and_defaults_used(session, store, mock):
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{oops")
    c = make(session, store)
    v = c.view()
    assert v.level == "warning" and "damaged" in v.message and v.strength == 0.35
    assert mock.write_count() == 0
    c.shutdown()


def test_watchdog_loss_is_not_saved_as_a_choice(session, store):
    c = make(session, store)
    c.select_preset("amber")
    calls = []
    c._recovery_runner = lambda: calls.append(1) or {"ok": True, "journal_cleared": True}

    def dead(*a, **k):
        raise WatchdogUnavailable("gone")

    c.session.ping = dead
    c.heartbeat()
    assert c.view().session_state == "watchdog_unavailable"
    assert store.load().settings.last_preset == "amber"


def test_filter_on_one_display_only(ctl, mock, baseline):
    k63 = key_of(ctl, 63)
    assert ctl.view().displays == [(k63, "MOCK-eDP-1"), (key_of(ctl, 64), "MOCK-DP-1 + MOCK-HDMI-1 (mirrored)")]
    ctl.select_preset("amber")
    assert ctl.set_display(k63)
    amber = get_preset("amber").settings(0.35)
    assert mock.current_ramp(63) == compute_ramp(baseline[63], amber)
    assert mock.current_ramp(64) == baseline[64]  # the other display returns to its original
    assert ctl.set_display("all")
    assert mock.current_ramp(64) == compute_ramp(baseline[64], amber)
    with pytest.raises(ValidationError):
        ctl.set_display("MOCK-XX:nothing")


def test_display_choice_is_remembered_by_monitor_not_crtc(session, store, mock, journal_dir):
    c = make(session, store)
    k64 = key_of(c, 64)
    c.set_display(k64)
    c.shutdown()
    assert store.load().settings.display == k64
    # Same monitors, but the X server assigned different CRTC numbers after a re-login
    moved = [Output(o.name, {63: 70, 64: 71}[o.crtc_id], o.gamma_size, o.output_id, o.edid_hash)
             for o in mock.outputs()]
    mock.set_topology(moved)
    c2 = make(OwnerSession(mock, journal_dir, supervised=True), store)
    assert c2.view().display == k64
    assert key_of(c2, 71) == k64
    c2.shutdown()


def test_remembered_display_missing_falls_back_to_all(session, store):
    store.save(Settings(display="MOCK-GONE:0000"))
    c = make(session, store)
    assert c.view().display == "all"
    c.shutdown()


PLUG = Output("MOCK-DP-2", 65, 256, 104, "")


def test_heartbeat_picks_up_hotplug_and_extends_filter(ctl, mock, baseline):
    ctl.select_preset("amber")
    new65 = GammaRamp.linear(256)
    mock.set_topology(mock.outputs() + [PLUG], {65: new65})
    assert ctl.session.poll_topology()  # what the watchdog does every 2 s
    ctl.heartbeat()
    v = ctl.view()
    assert len(v.units) == 3 and v.preset_key == "amber" and "connected: MOCK-DP-2" in v.message
    assert mock.current_ramp(65) == compute_ramp(new65, get_preset("amber").settings(0.35))


def test_hotplug_with_one_display_chosen_leaves_new_display_alone(ctl, mock, baseline):
    ctl.select_preset("amber")
    ctl.set_display(key_of(ctl, 63))
    new65 = GammaRamp.linear(256)
    mock.set_topology(mock.outputs() + [PLUG], {65: new65})
    ctl.session.poll_topology()
    n = mock.write_count()
    ctl.heartbeat()
    assert mock.write_count() == n and mock.current_ramp(65) == new65
    assert ctl.view().display == key_of(ctl, 63)


def test_heartbeat_without_change_does_nothing(ctl, mock):
    ctl.select_preset("amber")
    n = mock.write_count()
    for _ in range(5):
        ctl.session.poll_topology()
        ctl.heartbeat()
    assert mock.write_count() == n


def test_unplugging_filtered_display_then_replugging(ctl, mock, baseline):
    original = mock.outputs()
    ctl.select_preset("amber")
    mock.set_topology([o for o in original if o.crtc_id != 64])
    ctl.session.poll_topology()
    ctl.heartbeat()
    v = ctl.view()
    assert v.session_state == "recovery_required" and v.preset_key is None and not v.can_apply
    assert "retry_recovery" in v.actions
    assert mock.current_ramp(63) == baseline[63]
    mock.set_topology(original)
    ctl.session.poll_topology()
    ctl.heartbeat()
    v = ctl.view()
    assert v.session_state == "ready" and "came back" in v.message
    assert ramps(mock) == baseline
    assert ctl.select_preset("violet")


def test_chosen_display_unplugged_turns_choice_back_to_all(ctl, mock):
    original = mock.outputs()
    ctl.set_display(key_of(ctl, 64))  # no palette yet: nothing on screen
    mock.set_topology([o for o in original if o.crtc_id != 64])
    ctl.session.poll_topology()
    ctl.heartbeat()
    v = ctl.view()
    assert v.display == "all" and v.session_state == "ready" and len(v.units) == 1


def test_fade_retargets_after_display_change(session, mock, baseline):
    clock = FakeClock()
    c = Controller(session, transition_seconds=0.3, clock=clock)
    c.start()
    c.select_preset("amber")
    clock.now += 0.1
    c.tick()
    new65 = GammaRamp.linear(256)
    mock.set_topology(mock.outputs() + [PLUG], {65: new65})
    session.poll_topology()
    c.heartbeat()
    assert c.view().animating
    while c.tick():
        clock.now += 0.05
    amber = get_preset("amber").settings(0.35)
    assert mock.current_ramp(63) == compute_ramp(baseline[63], amber)
    assert mock.current_ramp(65) == compute_ramp(new65, amber)
    c.shutdown()


# --- 0.4: schedule (SDD §6, A12, A13), pause, other programs ----------------------------

from datetime import datetime, timedelta  # noqa: E402

from chroma.settings import ScheduleSettings  # noqa: E402

zoneinfo = pytest.importorskip("zoneinfo")
STO = zoneinfo.ZoneInfo("Europe/Stockholm")
ON = ScheduleSettings(enabled=True)  # Daylight 08:00, Amber 21:00, 35 %


class Now:
    def __init__(self, *args):
        self.t = datetime(*args, tzinfo=STO)

    def __call__(self):
        return self.t

    def set(self, *args):
        self.t = datetime(*args, tzinfo=STO)

    def advance(self, **kw):
        self.t += timedelta(**kw)


def amber(baseline, crtc=63, strength=0.35):
    return compute_ramp(baseline[crtc], get_preset("amber").settings(strength))


def sched(session, store, now, **kw):
    return make(session, store, now=now, **kw)


def test_schedule_off_by_default_does_nothing(session, store, mock):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    for _ in range(10):
        now.advance(hours=3)
        c.heartbeat()
    assert mock.write_count() == 0 and c.view().schedule_line == ""


def test_turning_the_schedule_on_applies_it_now(session, store, mock, baseline):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    v = c.view()
    assert v.preset_key == "amber" and v.message == "Schedule (evening): Amber at 35%."
    assert v.schedule_line == "Schedule: Amber now, Daylight at 08:00."
    assert mock.current_ramp(63) == amber(baseline)
    assert store.load().settings.schedule.enabled


def test_scheduled_change_happens_once(session, store, mock, baseline):
    now = Now(2026, 6, 10, 20, 59)
    c = sched(session, store, now)
    c.set_schedule(ON)  # morning period: Daylight = original colours
    assert ramps(mock) == baseline
    now.set(2026, 6, 10, 21, 0, 1)
    c.heartbeat()
    assert mock.current_ramp(63) == amber(baseline)
    writes = mock.write_count()
    for _ in range(50):
        now.advance(seconds=2)
        c.heartbeat()
    assert mock.write_count() == writes  # no duplicate transition


def test_choice_by_hand_lasts_until_the_next_change(session, store, mock, baseline):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.select_preset("violet")
    v = c.view()
    assert v.schedule_line == "Schedule: your own choice until 08:00, then Daylight."
    assert "resume_schedule" in v.actions
    now.set(2026, 6, 11, 7, 59)
    c.heartbeat()
    assert c.view().preset_key == "violet"
    now.set(2026, 6, 11, 8, 0)
    c.heartbeat()
    assert c.view().preset_key == "daylight" and ramps(mock) == baseline
    assert store.load().settings.schedule.override is None


def test_reset_pauses_until_next_change(session, store, mock, baseline):
    now = Now(2026, 6, 10, 20, 59)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.reset()
    v = c.view()
    assert ramps(mock) == baseline and v.preset_key is None
    assert v.schedule_line == "Schedule: paused until 21:00, then Amber."
    assert "resume_schedule" in v.actions
    now.set(2026, 6, 10, 21, 0)
    c.heartbeat()
    assert mock.current_ramp(63) == amber(baseline)
    assert store.load().settings.schedule.override is None


def test_legacy_permanent_pause_migrates(session, store, mock, baseline):
    from dataclasses import replace
    store.save(Settings(schedule=replace(ON, paused=True)))
    now = Now(2026, 6, 10, 20, 59)
    c = sched(session, store, now)
    assert not c.schedule.paused and c.schedule.override is not None
    assert ramps(mock) == baseline
    now.set(2026, 6, 10, 21, 0)
    c.heartbeat()
    assert mock.current_ramp(63) == amber(baseline)


def test_waking_up_days_later_applies_only_the_current_period(session, store, mock, baseline):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    writes = mock.write_count()
    now.set(2026, 6, 13, 9, 0)  # the computer slept for three days
    c.heartbeat()
    assert c.view().preset_key == "daylight" and ramps(mock) == baseline
    assert mock.write_count() == writes + 2  # one change, one write per display


def test_clock_set_back_follows_the_clock(session, store, mock, baseline):
    now = Now(2026, 6, 10, 21, 5)
    c = sched(session, store, now)
    c.set_schedule(ON)
    assert c.view().preset_key == "amber"
    now.set(2026, 6, 10, 20, 0)  # the user corrected the clock
    c.heartbeat()
    assert c.view().preset_key == "daylight"


def test_start_with_schedule_on_follows_the_schedule(session, store, mock, journal_dir, baseline):
    store.save(Settings(last_preset="violet", schedule=ON))
    c = sched(session, store, Now(2026, 6, 10, 22, 0))
    assert c.view().preset_key == "amber" and mock.current_ramp(63) == amber(baseline)
    c.shutdown()


def test_start_keeps_a_choice_by_hand_from_the_same_period(session, store, mock, journal_dir, baseline):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.select_preset("violet")
    c.shutdown()
    now.set(2026, 6, 10, 23, 30)
    c2 = sched(OwnerSession(mock, journal_dir, supervised=True), store, now)
    v = c2.view()
    assert v.preset_key == "violet" and "your own choice" in v.schedule_line
    c2.shutdown()
    now.set(2026, 6, 11, 9, 0)  # next start after the morning change: the schedule decides
    c3 = sched(OwnerSession(mock, journal_dir, supervised=True), store, now)
    assert c3.view().preset_key == "daylight"
    c3.shutdown()


def test_start_after_reset_stays_neutral_and_paused(session, store, mock, journal_dir, baseline):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.reset()
    c.shutdown()
    c2 = sched(OwnerSession(mock, journal_dir, supervised=True), store, now)
    assert ramps(mock) == baseline and c2.view().schedule_line == "Schedule: paused until 08:00, then Daylight."
    c2.shutdown()


def test_pause_and_resume_filters_keep_the_choice(session, store, mock, baseline):
    c = make(session, store)
    c.select_preset("amber")
    assert c.pause_filters()
    v = c.view()
    assert ramps(mock) == baseline and v.filters_paused and "resume_filters" in v.actions
    assert v.preset_key == "amber"  # kept, not forgotten
    assert store.load().settings.last_preset == "amber"  # not saved as "no palette"
    assert c.resume_filters()
    assert mock.current_ramp(63) == amber(baseline) and not c.view().filters_paused


def test_choosing_a_palette_ends_a_pause(session, store, mock, baseline):
    c = make(session, store)
    c.select_preset("amber")
    c.pause_filters()
    c.select_preset("violet")
    assert not c.view().filters_paused
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("violet").settings(0.35))


def test_scheduled_change_during_a_pause_waits_for_resume(session, store, mock, baseline):
    now = Now(2026, 6, 10, 20, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.pause_filters()
    now.set(2026, 6, 10, 21, 0)
    c.heartbeat()
    assert ramps(mock) == baseline and c.view().preset_key == "amber"
    assert c.view().schedule_line == "Schedule: filters paused, Daylight at 08:00."
    c.resume_filters()
    assert mock.current_ramp(63) == amber(baseline)
    assert c.view().schedule_line == "Schedule: Amber now, Daylight at 08:00."


def test_saving_an_unchanged_schedule_keeps_a_choice_by_hand(session, store):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.select_preset("violet")
    c.set_schedule(ON)
    assert c.view().preset_key == "violet"


def test_invalid_schedule_refused(session, store):
    c = make(session, store)
    with pytest.raises(ValidationError):
        c.set_schedule({"enabled": True, "morning": "21:00", "evening": "21:00"})
    assert not c.schedule.enabled


def test_turning_the_schedule_off_leaves_the_screen_as_it_is(session, store, mock, baseline):
    now = Now(2026, 6, 10, 22, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.set_schedule(ScheduleSettings(enabled=False))
    assert mock.current_ramp(63) == amber(baseline) and c.view().schedule_line == ""
    now.set(2026, 6, 11, 8, 0)
    c.heartbeat()
    assert mock.current_ramp(63) == amber(baseline)


def test_another_program_is_noticed_and_named(session, store, mock, baseline):
    c = make(session, store, likely_causes=lambda: ["Redshift is running"])
    c.select_preset("amber")
    other = compute_ramp(baseline[63], get_preset("warm_ivory").settings(0.9))
    mock.set_ramp_externally(63, other)
    writes = mock.write_count()
    assert session.poll()  # the watchdog's 2 s check
    c.heartbeat()
    v = c.view()
    assert v.session_state == "suspended" and v.level == "warning" and "resume" in v.actions
    assert "Another program" in v.message and "Likely cause: Redshift is running." in v.message
    assert mock.write_count() == writes and mock.current_ramp(63) == other


def test_running_colour_program_mentioned_at_start(session, store):
    c = make(session, store, start_warning=lambda: "Redshift is running. CHROMA will not stop it.")
    v = c.view()
    assert v.level == "warning" and "Redshift is running" in v.message



class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def count_applies(c):
    calls = []
    orig = c.session.apply_settings

    def counted(*a, **kw):
        calls.append(1)
        return orig(*a, **kw)

    c.session.apply_settings = counted
    return calls


def test_failed_scheduled_change_is_retried(session, store, mock, baseline):
    now, clk = Now(2026, 6, 10, 20, 59), Clock()
    c = sched(session, store, now, clock=clk)
    c.set_schedule(ON)
    mock.inject_apply_failure(63, times=1)
    now.set(2026, 6, 10, 21, 0, 1)
    c.heartbeat()
    v = c.view()
    assert v.preset_key == "daylight" and ramps(mock) == baseline
    assert v.schedule_line == "Schedule: Amber not applied yet, Daylight at 08:00."
    calls = count_applies(c)
    for _ in range(14):  # 28 s: not yet
        now.advance(seconds=2)
        clk.t += 2
        c.heartbeat()
    assert not calls
    clk.t += 2
    c.heartbeat()
    v = c.view()
    assert v.preset_key == "amber" and mock.current_ramp(63) == amber(baseline)
    assert v.schedule_line == "Schedule: Amber now, Daylight at 08:00."
    n = len(calls)
    for _ in range(50):
        clk.t += 60
        c.heartbeat()
    assert len(calls) == n  # applied: no more attempts


def test_scheduled_retries_back_off(session, store, mock):
    now, clk = Now(2026, 6, 10, 20, 59), Clock()
    c = sched(session, store, now, clock=clk)
    c.set_schedule(ON)
    mock.inject_apply_failure(63, times=-1)
    now.set(2026, 6, 10, 21, 0, 1)
    c.heartbeat()
    calls = count_applies(c)
    attempts = []
    for step in range(0, 1300, 2):  # about 22 minutes of heartbeats
        clk.t = 1000.0 + step
        before = len(calls)
        c.heartbeat()
        if len(calls) > before:
            attempts.append(step)
    assert attempts[:4] == [30, 90, 210, 450]  # 30, 60, 120, 240 s apart
    assert all(b - a <= 600 for a, b in zip(attempts, attempts[1:]))


def test_choice_by_hand_stops_the_retries(session, store, mock, baseline):
    now, clk = Now(2026, 6, 10, 20, 59), Clock()
    c = sched(session, store, now, clock=clk)
    c.set_schedule(ON)
    mock.inject_apply_failure(63, times=1)
    now.set(2026, 6, 10, 21, 0, 1)
    c.heartbeat()
    c.select_preset("violet")
    clk.t += 1000
    c.heartbeat()
    v = c.view()
    assert v.preset_key == "violet" and "your own choice" in v.schedule_line


def test_scheduled_change_keeps_the_dimming(session, store, mock, baseline):
    now = Now(2026, 6, 10, 20, 0)
    c = sched(session, store, now)
    c.set_schedule(ON)
    c.set_dimming(0.8)
    now.set(2026, 6, 10, 21, 0)
    c.heartbeat()
    v = c.view()
    assert v.preset_key == "amber" and v.dimming == 0.8
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("amber").settings(0.35, 0.8))


def test_start_with_schedule_on_keeps_the_saved_dimming(session, store, mock, baseline):
    store.save(Settings(dimming=0.8, schedule=ON))
    c = sched(session, store, Now(2026, 6, 10, 22, 0))
    v = c.view()
    assert v.preset_key == "amber" and v.dimming == 0.8
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("amber").settings(0.35, 0.8))
    c.shutdown()
