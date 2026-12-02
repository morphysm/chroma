"""Recovery journal, owner lock, stale-journal handling (A06 and crash windows)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from chroma.backends.mock import MockBackend
from chroma.models import GammaRamp, JournalCorrupt, Output, RecoveryUnavailable
from chroma.presets import get_preset
from chroma.ramps import compute_ramp
from chroma.recovery import (
    CrtcRecord,
    Journal,
    JournalStore,
    OwnerLock,
    recover,
    runtime_dir,
)
from chroma.session import OwnerSession

from conftest import crash

AMBER = get_preset("amber").settings(0.35)


def ramps(mock):
    return {c: mock.current_ramp(c) for c in (63, 64)}


def make_journal(baseline) -> Journal:
    rec = CrtcRecord(crtc_id=63, unit_identity=[63, 1024, [["X", 1, ""]]], baseline=baseline[63],
                     applied_fp="a" * 64)
    return Journal("mock", "mock:session-1", "t", 123, {63: rec})


# --------------------------------------------------------------------- storage


def test_roundtrip_and_atomic_write(journal_dir, baseline):
    store = JournalStore(journal_dir)
    j = make_journal(baseline)
    store.write(j)
    loaded = store.load()
    assert loaded.crtcs[63].baseline == baseline[63]
    assert loaded.crtcs[63].applied_fp == "a" * 64
    assert sorted(p.name for p in journal_dir.iterdir()) == ["journal.json"]  # no temp left
    assert os.stat(store.path).st_mode & 0o777 == 0o600
    store.clear()
    assert store.load() is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: "not json{",
        lambda d: json.dumps({**d, "schema_version": 99}),
        lambda d: json.dumps({**d, "app": "other"}),
        lambda d: json.dumps({**d, "crtcs": [{**d["crtcs"][0], "applied_fp": "zz"}]}),
        lambda d: json.dumps({**d, "crtcs": [{**d["crtcs"][0], "baseline": {**d["crtcs"][0]["baseline"], "sha256": "0" * 64}}]}),
        lambda d: json.dumps({**d, "crtcs": [{**d["crtcs"][0], "baseline": {**d["crtcs"][0]["baseline"], "size": 7}}]}),
        lambda d: json.dumps({**d, "crtcs": d["crtcs"] * 2}),
        lambda d: json.dumps({k: v for k, v in d.items() if k != "owner_pid"}),
        lambda d: json.dumps([]),
    ],
)
def test_corrupt_journal_detected(journal_dir, baseline, mutate):
    store = JournalStore(journal_dir)
    store.write(make_journal(baseline))
    d = json.loads(store.path.read_text())
    store.path.write_text(mutate(d))
    with pytest.raises(JournalCorrupt):
        store.load()


def test_oversized_and_symlinked_journal_rejected(journal_dir, tmp_path):
    store = JournalStore(journal_dir)
    store.path.write_bytes(b" " * (4 * 1024 * 1024 + 1))
    with pytest.raises(JournalCorrupt):
        store.load()
    store.path.unlink()
    (tmp_path / "evil.json").write_text("{}")
    store.path.symlink_to(tmp_path / "evil.json")
    with pytest.raises(JournalCorrupt):
        store.load()


def test_runtime_dir_requirements(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    with pytest.raises(RecoveryUnavailable):
        runtime_dir()
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    os.chmod(public, 0o755)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(public))
    with pytest.raises(RecoveryUnavailable):
        runtime_dir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", "relative/path")
    with pytest.raises(RecoveryUnavailable):
        runtime_dir()


def test_runtime_dir_created_private(tmp_path):
    d = runtime_dir()
    assert d.name == "chroma"
    assert os.stat(d).st_mode & 0o777 == 0o700


# ------------------------------------------------------------------ owner lock


def test_owner_lock_liveness_follows_process(journal_dir):
    code = (
        "import sys,time; sys.path[:0]=sys.argv[2:]\n"
        "from chroma.recovery import OwnerLock\n"
        "l=OwnerLock(sys.argv[1]); assert l.acquire(); print('locked', flush=True); time.sleep(60)\n"
    )
    p = subprocess.Popen([sys.executable, "-c", code, str(journal_dir), *sys.path],
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "locked"
        mine = OwnerLock(journal_dir)
        assert not mine.acquire()
        assert mine.live_owner_pid() == p.pid
        p.send_signal(signal.SIGKILL)
        p.wait()
        assert mine.live_owner_pid() is None
        assert mine.acquire()
        mine.release()
    finally:
        if p.poll() is None:
            p.kill()


# ------------------------------------------------------------ A06 / crash windows


def test_stale_journal_matching_is_restored_on_startup(mock, journal_dir, baseline):
    s1 = OwnerSession(mock, journal_dir, supervised=True)
    s1.open()
    s1.apply_filter(AMBER)
    crash(s1)
    assert ramps(mock) != baseline
    s2 = OwnerSession(mock, journal_dir, supervised=True)
    rep = s2.open()
    assert rep.state == "ready"
    assert rep.recovery["restored"] == [63, 64]
    assert "restored" in rep.message
    assert ramps(mock) == baseline
    assert s2.baseline(63) == baseline[63]  # recaptured from restored state, not the filter
    s2.close()


def test_a06_stale_journal_foreign_change_not_overwritten(mock, journal_dir, baseline):
    s1 = OwnerSession(mock, journal_dir, supervised=True)
    s1.open()
    s1.apply_filter(AMBER)
    crash(s1)
    other = GammaRamp.linear(1024)
    mock.set_ramp_externally(63, other)  # e.g. a calibration loader ran after the crash
    n = mock.write_count()
    s2 = OwnerSession(mock, journal_dir, supervised=True)
    rep = s2.open()
    assert rep.state == "recovery_required"
    assert "untouched" in rep.message and "foreign" in rep.message
    assert mock.current_ramp(63) == other  # not overwritten
    assert mock.current_ramp(64) == baseline[64]  # CHROMA's own ramp on 64 was restored
    assert mock.write_count() == n + 1
    assert set(s2.store.load().crtcs) == {63}  # only the unresolved CRTC remains
    rep = s2.resolve_stale("discard")
    assert rep.state == "ready"
    assert mock.current_ramp(63) == other
    assert s2.baseline(63) == other
    s2.close()


def test_a06_changed_topology_after_crash_no_blind_restore(mock, journal_dir, baseline):
    s1 = OwnerSession(mock, journal_dir, supervised=True)
    s1.open()
    s1.apply_filter(AMBER)
    crash(s1)
    filtered = ramps(mock)
    # After "login/hotplug" CRTC 63 drives a different panel (different EDID).
    outs = [Output("MOCK-eDP-1", 63, 1024, 101, "ffffffffffffffff")] + [
        o for o in mock.outputs() if o.crtc_id == 64
    ]
    mock.set_topology(outs)
    n = mock.write_count()
    s2 = OwnerSession(mock, journal_dir, supervised=True)
    rep = s2.open()
    assert rep.state == "recovery_required"
    assert "topology_changed" in rep.message
    assert mock.current_ramp(63) == filtered[63]
    assert mock.current_ramp(64) == baseline[64]
    assert mock.write_count() == n + 1


def test_a06_session_identity_mismatch_no_restore(mock, journal_dir, baseline):
    s1 = OwnerSession(mock, journal_dir, supervised=True)
    s1.open()
    s1.apply_filter(AMBER)
    crash(s1)
    store = JournalStore(journal_dir)
    j = store.load()
    j.session_identity = "mock:some-earlier-login"
    store.write(j)
    n = mock.write_count()
    s2 = OwnerSession(mock, journal_dir, supervised=True)
    rep = s2.open()
    assert rep.state == "recovery_required"
    assert "different display session" in rep.message
    assert mock.write_count() == n
    with pytest.raises(Exception):
        s2.apply_filter(AMBER)


def test_crash_after_journal_before_write(mock, journal_dir, baseline):
    """Journal says 'pending' but the write never happened: display is at baseline."""
    s1 = OwnerSession(mock, journal_dir, supervised=True)
    s1.open()
    s1._pending = {63: compute_ramp(baseline[63], AMBER).fingerprint()}
    s1._write_journal()
    crash(s1)
    s2 = OwnerSession(mock, journal_dir, supervised=True)
    rep = s2.open()
    assert rep.state == "ready"
    assert rep.recovery["restored"] == []
    assert not s2.store.exists()
    assert mock.write_count() == 0
    s2.close()


def test_crash_after_write_before_journal_update(mock, journal_dir, baseline):
    """Write happened, journal still says 'pending': pending fingerprint proves ownership."""
    s1 = OwnerSession(mock, journal_dir, supervised=True)
    s1.open()
    target = compute_ramp(baseline[63], AMBER)
    s1._pending = {63: target.fingerprint()}
    s1._write_journal()
    mock.apply(s1.units()[0].representative(), target)
    crash(s1)
    s2 = OwnerSession(mock, journal_dir, supervised=True)
    rep = s2.open()
    assert rep.state == "ready" and rep.recovery["restored"] == [63]
    assert mock.current_ramp(63) == baseline[63]
    s2.close()


def test_recover_force_restores_foreign_when_identity_matches(mock, journal_dir, baseline):
    s1 = OwnerSession(mock, journal_dir, supervised=True)
    s1.open()
    s1.apply_filter(AMBER)
    crash(s1)
    mock.set_ramp_externally(63, GammaRamp.linear(1024))
    store = JournalStore(journal_dir)
    rep = recover(store, mock, "mock:session-1", dry_run=True)
    assert rep.assessment.restorable == [64] and ramps(mock)[64] != baseline[64]
    rep = recover(store, mock, "mock:session-1")
    assert rep.restored == [64] and not rep.journal_cleared
    rep = recover(store, mock, "mock:session-1", force=True)
    assert rep.forced == [63] and rep.restored == [63] and rep.journal_cleared
    assert ramps(mock) == baseline


def test_corrupt_journal_on_startup_requires_decision(mock, journal_dir):
    JournalStore(journal_dir).path.write_text("garbage")
    s = OwnerSession(mock, journal_dir, supervised=True)
    rep = s.open()
    assert rep.state == "recovery_required" and "unreadable" in rep.message
    assert mock.write_count() == 0
    assert s.resolve_stale("discard").state == "ready"
    s.close()
