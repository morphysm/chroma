"""Controller behaviour (Qt-free) over an in-process OwnerSession + mock."""

from __future__ import annotations

import pytest

from chroma.controller import Controller
from chroma.models import GammaRamp, Output, ValidationError, WatchdogUnavailable
from chroma.presets import get_preset
from chroma.ramps import compute_ramp
from chroma.session import OwnerSession


def ramps(mock):
    return {c: mock.current_ramp(c) for c in (63, 64)}


@pytest.fixture
def ctl(session):
    c = Controller(session)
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
