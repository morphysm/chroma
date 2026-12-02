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


def test_topology_change_resets_selection(ctl, mock, baseline):
    ctl.select_preset("amber")
    mock.set_topology(mock.outputs() + [Output("MOCK-DP-2", 65, 256, 104, "")])
    assert ctl.select_preset("violet") is False
    v = ctl.view()
    assert v.preset_key is None and len(v.units) == 3 and v.can_apply
    assert ramps(mock) == baseline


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

    fading.session.apply_filter = dead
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
