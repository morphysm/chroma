"""OwnerSession safety behaviour with the mock backend (in-process).

Covers A01, A03, A04, A07, A08, A09, A14, A18 (no redundant writes), A19, A20.
"""

from __future__ import annotations

import os
import random

import pytest

from chroma.backends.mock import MockBackend, calibrated_ramp
from chroma.models import (
    ApplyFailed,
    BackendError,
    Capabilities,
    ExternalChangeDetected,
    GammaRamp,
    Output,
    RecoveryRequired,
    SessionLocked,
    SessionStateError,
    TopologyChanged,
    ValidationError,
    WatchdogUnavailable,
)
from chroma.presets import BUILTIN_PRESETS, get_preset
from chroma.ramps import compute_ramp
from chroma.recovery import Journal, JournalStore
from chroma.session import OwnerSession

AMBER = get_preset("amber").settings(0.35)
RED = get_preset("deep_red").settings(0.8)


def ramps(mock, crtcs=(63, 64)):
    return {c: mock.current_ramp(c) for c in crtcs}


def test_a01_open_is_neutral_and_writes_nothing(opened, mock, baseline):
    assert mock.write_count() == 0
    assert ramps(mock) == baseline
    assert not opened.store.exists()


def test_a14_clones_share_one_control(opened):
    units = opened.units()
    assert [u.crtc_id for u in units] == [63, 64]
    clone = units[1]
    assert clone.output_names == ("MOCK-DP-1", "MOCK-HDMI-1")
    assert "mirrored" in clone.label


def test_a14_clone_written_once_per_apply(opened, mock):
    before = mock.write_count()
    opened.apply_filter(AMBER)
    assert mock.write_count() - before == 2  # two CRTCs, three outputs


def test_a04_reset_restores_byte_for_byte(opened, mock, baseline):
    opened.apply_filter(AMBER)
    assert ramps(mock) != baseline
    assert opened.store.exists()
    rep = opened.restore_all()
    assert rep.restored == [63, 64] and rep.clean and rep.journal_cleared
    for c in baseline:
        assert mock.current_ramp(c).to_bytes() == baseline[c].to_bytes()
    assert not opened.store.exists()


def test_a04_normal_close_restores(opened, mock, baseline):
    opened.apply_filter(RED)
    rep = opened.close(restore=True)
    assert rep is not None and rep.journal_cleared
    assert ramps(mock) == baseline


def test_a19_existing_calibration_is_what_gets_restored(opened, mock, baseline):
    assert baseline[63] == calibrated_ramp(1024)
    assert baseline[63] != GammaRamp.linear(1024)
    opened.apply_filter(AMBER)
    opened.restore_all()
    assert mock.current_ramp(63) == calibrated_ramp(1024)


def test_filtered_ramp_derived_from_baseline(opened, mock, baseline):
    opened.apply_filter(AMBER)
    for c in baseline:
        assert mock.current_ramp(c) == compute_ramp(baseline[c], AMBER)


def test_a03_100_changes_no_drift(opened, mock, baseline):
    rng = random.Random(7)
    presets = [p for p in BUILTIN_PRESETS if p.available]
    for _ in range(100):
        st = rng.choice(presets).settings(rng.random(), rng.uniform(0.5, 1.0))
        opened.apply_filter(st)
        for c in baseline:
            assert mock.current_ramp(c) == compute_ramp(baseline[c], st)
    opened.apply_filter(get_preset("amber").settings(0.0))
    assert ramps(mock) == baseline
    assert not opened.store.exists()  # back at baseline: nothing owned


def test_unchanged_settings_do_not_rewrite(opened, mock):
    opened.apply_filter(AMBER)
    n = mock.write_count()
    assert opened.apply_filter(AMBER) == []
    assert mock.write_count() == n


def test_journal_written_before_mutation(mock, journal_dir):
    """Wrap the backend: at the moment of every apply, the journal must already
    contain the fingerprint of the ramp being written."""

    class Spy(MockBackend):
        seen: list = []

        def apply(self, output, ramp):
            j = JournalStore(journal_dir).load()
            assert j is not None, "journal missing at mutation time"
            rec = j.crtcs[output.crtc_id]
            # a filter write must be pending; a restore writes the journalled baseline
            assert ramp.fingerprint() in (rec.pending_fp, rec.baseline_fp)
            Spy.seen.append(output.crtc_id)
            super().apply(output, ramp)

    spy = Spy(mock._path)
    s = OwnerSession(spy, journal_dir, supervised=True)
    s.open()
    s.apply_filter(AMBER)
    s.apply_filter(RED)
    s.restore_all()  # restore goes through backend.restore -> apply; journal exists then too
    assert Spy.seen[:4] == [63, 64, 63, 64]
    s.close()


def test_journal_after_apply_records_applied_not_pending(opened):
    opened.apply_filter(AMBER)
    j = opened.store.load()
    assert set(j.crtcs) == {63, 64}
    for rec in j.crtcs.values():
        assert rec.applied_fp and rec.pending_fp is None


def test_a07_partial_failure_rolls_back_to_baseline(opened, mock, baseline):
    mock.inject_apply_failure(64, times=1)  # 63 is written first, then 64 fails
    with pytest.raises(ApplyFailed) as ei:
        opened.apply_filter(AMBER)
    data = ei.value.data
    assert data["failed_crtc"] == 64
    assert data["rolled_back"] == [63]
    assert data["rollback_errors"] == {}
    assert "MOCK-HDMI-1" in str(ei.value) or "MOCK-DP-1" in str(ei.value)
    assert ramps(mock) == baseline
    assert not opened.store.exists()
    assert opened.state == "ready"  # clean rollback: user may retry


def test_a07_partial_failure_rolls_back_to_previous_filter(opened, mock, baseline):
    opened.apply_filter(AMBER)
    amber = ramps(mock)
    mock.inject_apply_failure(64, times=1)
    with pytest.raises(ApplyFailed):
        opened.apply_filter(RED)
    assert ramps(mock) == amber
    j = opened.store.load()
    assert all(r.pending_fp is None for r in j.crtcs.values())
    opened.restore_all()
    assert ramps(mock) == baseline


def test_a07_rollback_failure_suspends_and_keeps_journal(mock, journal_dir, baseline):
    class Flaky(MockBackend):
        calls = 0

        def apply(self, output, ramp):
            Flaky.calls += 1
            # call 1: 63 ok; call 2: 64 fails; call 3: rollback of 63 fails
            if Flaky.calls in (2, 3):
                raise BackendError("simulated failure")
            super().apply(output, ramp)

    s = OwnerSession(Flaky(mock._path), journal_dir, supervised=True)
    s.open()
    with pytest.raises(ApplyFailed) as ei:
        s.apply_filter(AMBER)
    assert ei.value.data["rollback_errors"].keys() == {"63"}
    assert s.state == "suspended"
    j = s.store.load()
    assert j.crtcs[63].pending_fp == compute_ramp(baseline[63], AMBER).fingerprint()
    with pytest.raises(SessionStateError):
        s.apply_filter(AMBER)
    rep = s.restore_all()  # Reset still works
    assert rep.restored == [63]
    assert ramps(mock) == baseline
    assert s.state == "ready"
    s.close()


def test_readback_mismatch_is_failure_not_success(mock, journal_dir):
    from chroma.models import GammaSnapshot

    class BadReadback(MockBackend):
        armed = False

        def apply(self, output, ramp):
            super().apply(output, ramp)
            BadReadback.armed = True

        def capture(self, output):
            snap = super().capture(output)
            if BadReadback.armed and output.crtc_id == 63:
                r = list(snap.ramp.red)
                r[-1] ^= 1
                return GammaSnapshot(snap.crtc_id, snap.output_names,
                                     GammaRamp(tuple(r), snap.ramp.green, snap.ramp.blue))
            return snap

    s = OwnerSession(BadReadback(mock._path), journal_dir, supervised=True)
    s.open()
    with pytest.raises(ApplyFailed) as ei:
        s.apply_filter(AMBER)
    assert ei.value.data["failed_crtc"] == 63
    assert s.state == "suspended"  # cannot verify the rollback either
    assert s.store.exists()  # journal kept for recovery
    s.close(restore=False)


def test_a09_external_change_suspends_and_does_not_fight(opened, mock, baseline):
    opened.apply_filter(AMBER)
    night_light = compute_ramp(baseline[63], get_preset("warm_ivory").settings(0.9))
    mock.set_ramp_externally(63, night_light)
    n = mock.write_count()
    with pytest.raises(ExternalChangeDetected):
        opened.apply_filter(RED)
    assert mock.write_count() == n  # nothing written in response
    assert opened.state == "suspended"
    with pytest.raises(SessionStateError):
        opened.apply_filter(RED)
    rep = opened.restore_all()
    assert rep.restored == [64]
    assert mock.current_ramp(63) == night_light  # the other program's ramp is untouched
    assert mock.current_ramp(64) == baseline[64]
    assert not opened.store.exists()
    resumed = opened.resume()
    assert resumed.state == "ready"
    assert opened.baseline(63) == night_light  # adopted as new baseline


def test_external_change_detected_on_reset(opened, mock, baseline):
    opened.apply_filter(AMBER)
    foreign = GammaRamp.linear(1024)
    mock.set_ramp_externally(63, foreign)
    rep = opened.restore_all()
    assert rep.foreign == [63] and rep.restored == [64]
    assert mock.current_ramp(63) == foreign


def test_hotplug_new_output_keeps_filter_and_captures_new_display(opened, mock, baseline):
    opened.apply_filter(AMBER)
    amber = ramps(mock)
    epoch = opened.epoch
    new65 = GammaRamp.linear(512)
    outs = mock.outputs() + [Output("MOCK-DP-2", 65, 512, 104, "1234abcd1234abcd")]
    mock.set_topology(outs, {65: new65})
    n = mock.write_count()
    with pytest.raises(TopologyChanged) as ei:
        opened.apply_filter(RED)  # targets were computed for the old displays
    assert ei.value.data["restored"] == [] and ei.value.data["unverifiable"] == []
    assert mock.write_count() == n  # nothing written: unchanged displays keep their filter
    assert ramps(mock) == amber and mock.current_ramp(65) == new65
    assert opened.state == "ready" and opened.epoch > epoch
    assert [u.crtc_id for u in opened.units()] == [63, 64, 65]
    assert opened.baseline(63) == baseline[63] and opened.baseline(65) == new65
    assert opened.store.exists()  # still owns 63 and 64
    # Reset still restores everything CHROMA owns
    rep = opened.restore_all()
    assert rep.restored == [63, 64]
    assert ramps(mock) == baseline and not opened.store.exists()


def test_reset_right_after_hotplug_restores_owned_displays(opened, mock, baseline):
    opened.apply_filter(AMBER)
    mock.set_topology(mock.outputs() + [Output("MOCK-DP-2", 65, 512, 104, "")])
    rep = opened.restore_all()
    assert rep.topology_changed and rep.restored == [63, 64]
    assert ramps(mock) == baseline and not opened.store.exists()


def test_topology_change_on_owned_crtc_is_not_blindly_restored(opened, mock, baseline):
    opened.apply_filter(AMBER)
    amber64 = mock.current_ramp(64)
    # Unplug the projector: CRTC 64 now drives a different output set.
    outs = [o for o in mock.outputs() if o.name != "MOCK-DP-1"]
    mock.set_topology(outs)
    n = mock.write_count()
    with pytest.raises(TopologyChanged) as ei:
        opened.apply_filter(RED)
    assert ei.value.data["unverifiable"] == [64]
    assert ei.value.data["restored"] == [63]
    assert mock.current_ramp(63) == baseline[63]
    assert mock.current_ramp(64) == amber64  # untouched
    assert mock.write_count() == n + 1
    assert opened.state == "recovery_required"
    assert set(opened.store.load().crtcs) == {64}
    with pytest.raises(RecoveryRequired):
        opened.apply_filter(RED)
    rep = opened.resolve_stale("discard")
    assert rep.state == "ready"


def test_a08_unsupported_environment_never_mutates(mock, journal_dir):
    mock.set_environment(False, "Wayland session detected")
    s = OwnerSession(mock, journal_dir, supervised=True)
    rep = s.open()
    assert rep.state == "unsupported" and "Wayland" in rep.message
    with pytest.raises(SessionStateError):
        s.apply_filter(AMBER)
    assert s.restore_all().restored == []
    assert mock.write_count() == 0
    s.close()


class PhysicalMock(MockBackend):
    """Mock that claims to drive a physical display (to test the A20 gate)."""

    def probe(self):
        c = super().probe()
        return Capabilities(**{**c.__dict__, "mutates_physical_display": True})


def test_a20_physical_display_requires_watchdog(mock, journal_dir):
    s = OwnerSession(PhysicalMock(mock._path), journal_dir, supervised=False)
    assert s.open().state == "ready"
    with pytest.raises(WatchdogUnavailable):
        s.apply_filter(AMBER)
    assert mock.write_count() == 0
    s.close()


def test_supervised_physical_session_may_apply(mock, journal_dir):
    s = OwnerSession(PhysicalMock(mock._path), journal_dir, supervised=True)
    s.open()
    assert s.apply_filter(AMBER) == [63, 64]
    s.close()


def test_single_owner(opened, mock, journal_dir):
    other = OwnerSession(mock, journal_dir, supervised=True)
    with pytest.raises(SessionLocked):
        other.open()


def test_no_safe_journal_location_refuses(mock, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    s = OwnerSession(mock, link, supervised=True)
    rep = s.open()
    assert rep.state == "unsupported"
    assert mock.write_count() == 0


def test_journal_write_failure_prevents_mutation(opened, mock, monkeypatch):
    def boom(_j):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(opened.store, "write", boom)
    with pytest.raises(Exception) as ei:
        opened.apply_filter(AMBER)
    assert "journal" in str(ei.value)
    assert mock.write_count() == 0


def test_apply_validates_ramp_size(opened):
    with pytest.raises(ValidationError):
        opened.apply({63: GammaRamp.linear(256)})
    with pytest.raises(ValidationError):
        opened.apply({99: GammaRamp.linear(256)})


def test_journal_file_is_private(opened):
    opened.apply_filter(AMBER)
    st = os.stat(opened.store.path)
    assert st.st_mode & 0o777 == 0o600
    assert os.stat(opened.store.directory).st_mode & 0o777 == 0o700
    assert isinstance(Journal.from_json(opened.store.path.read_text()), Journal)


# --- 0.3: per-display settings and topology polling ---------------------------------

from chroma.ramps import NEUTRAL  # noqa: E402

PLUG = Output("MOCK-DP-2", 65, 512, 104, "1234abcd1234abcd")


def test_apply_settings_per_display(opened, mock, baseline):
    opened.apply_settings({63: AMBER, 64: NEUTRAL}, epoch=opened.epoch)
    assert mock.current_ramp(63) == compute_ramp(baseline[63], AMBER)
    assert mock.current_ramp(64) == baseline[64]
    assert opened.status()["applied"] == [63]


def test_stale_epoch_is_refused_without_writing(opened, mock):
    stale = opened.epoch
    mock.set_topology(mock.outputs() + [PLUG])
    assert opened.poll_topology()
    n = mock.write_count()
    with pytest.raises(TopologyChanged):
        opened.apply_settings({63: AMBER}, epoch=stale)
    assert mock.write_count() == n


def test_poll_without_change_reads_only(opened, mock):
    opened.apply_filter(AMBER)
    n, epoch = mock.write_count(), opened.epoch
    for _ in range(50):
        assert opened.poll_topology() is False
    assert mock.write_count() == n and opened.epoch == epoch and opened.last_event is None


def test_poll_hotplug_while_idle_is_quiet(opened, mock, baseline):
    mock.set_topology(mock.outputs() + [PLUG])
    assert opened.poll_topology()
    ev = opened.last_event
    assert ev["level"] == "info" and "connected: MOCK-DP-2" in ev["message"]
    assert opened.state == "ready" and [u.crtc_id for u in opened.units()] == [63, 64, 65]
    assert mock.write_count() == 0 and not opened.store.exists()


def test_poll_hotplug_with_filter_keeps_it(opened, mock):
    opened.apply_filter(AMBER)
    amber = ramps(mock)
    n = mock.write_count()
    mock.set_topology(mock.outputs() + [PLUG])
    assert opened.poll_topology()
    assert opened.state == "ready" and ramps(mock) == amber and mock.write_count() == n
    assert set(opened.store.load().crtcs) == {63, 64}


def test_poll_unplug_owned_display_then_replug_restores_automatically(opened, mock, baseline):
    original = mock.outputs()
    opened.apply_filter(AMBER)
    amber64 = mock.current_ramp(64)
    mock.set_topology([o for o in original if o.crtc_id != 64])  # mirrored pair unplugged
    assert opened.poll_topology()
    assert opened.state == "recovery_required" and opened.last_event["level"] == "warning"
    assert mock.current_ramp(63) == baseline[63]  # still-verifiable display restored
    assert mock.current_ramp(64) == amber64  # unverifiable: untouched
    assert opened.poll_topology() is False  # same topology: no repeated attempts
    mock.set_topology(original)  # plugged back in
    assert opened.poll_topology()
    assert opened.state == "ready" and "came back" in opened.last_event["message"]
    assert ramps(mock) == baseline and not opened.store.exists()


def test_poll_replug_of_changed_display_stays_in_recovery(opened, mock, baseline):
    original = mock.outputs()
    opened.apply_filter(AMBER)
    mock.set_topology([o for o in original if o.crtc_id != 64])
    opened.poll_topology()
    # a different monitor now on CRTC 64: no blind restore
    other = Output("MOCK-HDMI-1", 64, 256, 102, "ffffffffffffffff")
    mock.set_topology([o for o in original if o.crtc_id != 64] + [other])
    n = mock.write_count()
    assert opened.poll_topology() is False
    assert opened.state == "recovery_required" and mock.write_count() == n


def test_poll_all_displays_gone_while_idle(opened, mock):
    original = mock.outputs()
    mock.set_topology([])
    assert opened.poll_topology()
    assert opened.state == "ready" and opened.units() == []
    mock.set_topology(original)
    assert opened.poll_topology()
    assert [u.crtc_id for u in opened.units()] == [63, 64]


def test_poll_does_nothing_while_suspended(opened, mock):
    opened.apply_filter(AMBER)
    mock.set_ramp_externally(63, GammaRamp.linear(1024))
    with pytest.raises(ExternalChangeDetected):
        opened.apply_filter(RED)
    mock.set_topology(mock.outputs() + [PLUG])
    assert opened.poll_topology() is False and opened.state == "suspended"


def test_poll_foreign_ramp_on_kept_display_suspends(opened, mock):
    opened.apply_filter(AMBER)
    foreign = calibrated_ramp(256)
    mock.set_ramp_externally(64, foreign)
    mock.set_topology(mock.outputs() + [PLUG])
    assert opened.poll_topology()
    assert opened.state == "suspended" and opened.last_event["level"] == "warning"
    assert mock.current_ramp(64) == foreign


def test_poll_kept_display_reset_to_original_by_someone_else(opened, mock, baseline):
    opened.apply_filter(AMBER)
    mock.set_ramp_externally(64, baseline[64])
    mock.set_topology(mock.outputs() + [PLUG])
    assert opened.poll_topology()
    assert opened.state == "ready" and opened.status()["applied"] == [63]


# --- 0.4: another program changes the colours; the computer sleeps ---------------------


class Sleep:
    """Fake time_asleep(): how long the computer has been suspended in total."""

    def __init__(self):
        self.total = 0.0

    def __call__(self) -> float:
        return self.total


@pytest.fixture
def sleep():
    return Sleep()


@pytest.fixture
def sleepy(mock, journal_dir, sleep):
    s = OwnerSession(mock, journal_dir, supervised=True, asleep=sleep)
    assert s.open().state == "ready"
    yield s
    if s.lock is not None:
        s.close(restore=False)


def test_a09_poll_notices_another_program_without_waiting_for_a_click(opened, mock, baseline):
    opened.apply_filter(AMBER)
    epoch = opened.epoch
    night_light = compute_ramp(baseline[63], get_preset("warm_ivory").settings(0.9))
    mock.set_ramp_externally(63, night_light)
    n = mock.write_count()
    assert opened.poll() is True
    assert mock.write_count() == n  # never fights back
    assert opened.state == "suspended" and opened.suspend_reason == "external_change"
    assert opened.epoch == epoch + 1 and opened.last_event["level"] == "warning"
    assert "Another program" in opened.last_event["message"]
    rep = opened.restore_all()  # Reset: only CHROMA's own display goes back
    assert rep.restored == [64] and mock.current_ramp(63) == night_light


def test_poll_without_a_filter_reads_no_ramps(opened, mock):
    reads, writes = mock.read_count(), mock.write_count()
    for _ in range(50):
        assert opened.poll() is False
    assert (mock.read_count(), mock.write_count()) == (reads, writes)


def test_poll_with_filter_unchanged_only_reads(opened, mock):
    opened.apply_filter(AMBER)
    writes, epoch = mock.write_count(), opened.epoch
    for _ in range(20):
        assert opened.poll() is False
    assert mock.write_count() == writes and opened.epoch == epoch and opened.state == "ready"


def test_wake_from_sleep_puts_the_filter_back_quietly(sleepy, mock, baseline, sleep):
    sleepy.apply_filter(AMBER)
    amber63 = mock.current_ramp(63)
    mock.set_ramp_externally(63, baseline[63])  # the system reset the colours while asleep
    sleep.total += 3600
    epoch = sleepy.epoch
    assert sleepy.poll() is False  # nothing for the window to do
    assert mock.current_ramp(63) == amber63 and sleepy.state == "ready" and sleepy.epoch == epoch
    sleepy.restore_all()
    assert ramps(mock) == baseline


def test_original_colours_without_sleep_mean_another_program(sleepy, mock, baseline):
    sleepy.apply_filter(AMBER)
    mock.set_ramp_externally(63, baseline[63])
    assert sleepy.poll() is True
    assert sleepy.state == "suspended" and mock.current_ramp(63) == baseline[63]


def test_wake_with_a_different_ramp_suspends(sleepy, mock, sleep):
    sleepy.apply_filter(AMBER)
    mock.set_ramp_externally(63, GammaRamp.linear(1024))
    sleep.total += 60
    assert sleepy.poll() is True and sleepy.state == "suspended"
    assert mock.current_ramp(63) == GammaRamp.linear(1024)


def test_wake_reset_on_one_display_and_other_program_on_another(sleepy, mock, baseline, sleep):
    sleepy.apply_filter(AMBER)
    mock.set_ramp_externally(63, baseline[63])
    other = calibrated_ramp(256)
    mock.set_ramp_externally(64, other)
    sleep.total += 60
    writes = mock.write_count()
    assert sleepy.poll() is True and sleepy.state == "suspended"
    assert mock.write_count() == writes
    rep = sleepy.restore_all()
    # neither display is CHROMA's any more: 63 shows its original, 64 the other program's
    assert rep.restored == [] and rep.failed == {}
    assert mock.current_ramp(63) == baseline[63]
    assert mock.current_ramp(64) == other and not sleepy.store.exists()


def test_click_right_after_waking_is_not_mistaken_for_another_program(sleepy, mock, baseline, sleep):
    sleepy.apply_filter(AMBER)
    mock.set_ramp_externally(63, baseline[63])
    mock.set_ramp_externally(64, baseline[64])
    sleep.total += 60
    sleepy.apply_filter(RED)  # before the 2 s check ran
    assert sleepy.state == "ready"
    assert mock.current_ramp(63) == compute_ramp(baseline[63], RED)


def test_failure_to_put_the_filter_back_after_sleep_suspends(sleepy, mock, baseline, sleep):
    sleepy.apply_filter(AMBER)
    mock.set_ramp_externally(63, baseline[63])
    mock.inject_apply_failure(63)
    sleep.total += 60
    assert sleepy.poll() is True
    assert sleepy.state == "suspended" and "woke up" in sleepy.message


def test_short_scheduling_hiccup_is_not_sleep(sleepy, mock, baseline, sleep):
    sleepy.apply_filter(AMBER)
    mock.set_ramp_externally(63, baseline[63])
    sleep.total += 0.5  # below the threshold
    assert sleepy.poll() is True and sleepy.state == "suspended"
