"""Recovery CLI and other commands (in-process ``main`` plus one live-owner case)."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from chroma.cli import main
from chroma.models import GammaRamp
from chroma.presets import get_preset
from chroma.recovery import JournalStore
from chroma.session import OwnerSession

from conftest import crash

AMBER = get_preset("amber").settings(0.35)


def ramps(mock):
    return {c: mock.current_ramp(c) for c in (63, 64)}


def base_args(mock_path, journal_dir):
    return ["--backend", "mock", "--mock-state", str(mock_path), "--journal-dir", str(journal_dir)]


def crashed_session(mock, journal_dir):
    s = OwnerSession(mock, journal_dir, supervised=True)
    s.open()
    s.apply_filter(AMBER)
    crash(s)


def test_recover_nothing_to_do(mock_path, mock, journal_dir, capsys):
    assert main(["recover", *base_args(mock_path, journal_dir)]) == 0
    assert "nothing to recover" in capsys.readouterr().out
    assert mock.write_count() == 0


def test_recover_restores_stale_journal(mock_path, mock, journal_dir, baseline, capsys):
    crashed_session(mock, journal_dir)
    assert ramps(mock) != baseline
    assert main(["recover", *base_args(mock_path, journal_dir)]) == 0
    out = capsys.readouterr().out
    assert "restored and verified" in out
    assert ramps(mock) == baseline
    assert not JournalStore(journal_dir).exists()


def test_recover_dry_run_changes_nothing(mock_path, mock, journal_dir, baseline, capsys):
    crashed_session(mock, journal_dir)
    before, n = ramps(mock), mock.write_count()
    assert main(["recover", "--dry-run", *base_args(mock_path, journal_dir)]) == 0
    assert "would restore CRTCs [63, 64]" in capsys.readouterr().out
    assert ramps(mock) == before and mock.write_count() == n
    assert JournalStore(journal_dir).exists()


def test_recover_foreign_needs_force_or_discard(mock_path, mock, journal_dir, baseline, capsys):
    crashed_session(mock, journal_dir)
    other = GammaRamp.linear(1024)
    mock.set_ramp_externally(63, other)
    assert main(["recover", *base_args(mock_path, journal_dir)]) == 3
    assert mock.current_ramp(63) == other
    assert mock.current_ramp(64) == baseline[64]
    assert main(["recover", "--force", *base_args(mock_path, journal_dir)]) == 0
    assert ramps(mock) == baseline


def test_recover_discard_touches_nothing(mock_path, mock, journal_dir, capsys):
    crashed_session(mock, journal_dir)
    before, n = ramps(mock), mock.write_count()
    assert main(["recover", "--discard", *base_args(mock_path, journal_dir)]) == 0
    assert ramps(mock) == before and mock.write_count() == n
    assert not JournalStore(journal_dir).exists()


def test_recover_json(mock_path, mock, journal_dir, capsys):
    crashed_session(mock, journal_dir)
    assert main(["recover", "--json", *base_args(mock_path, journal_dir)]) == 0
    res = json.loads(capsys.readouterr().out.strip())
    assert res["ok"] and res["journal_cleared"] and res["restored"] == [63, 64]


def test_recover_wrong_backend_refuses(mock_path, mock, journal_dir, capsys):
    crashed_session(mock, journal_dir)
    rc = main(["recover", "--backend", "x11", "--journal-dir", str(journal_dir)])
    assert rc == 1
    assert "rerun with --backend mock" in capsys.readouterr().out


def test_recover_corrupt_journal(mock_path, mock, journal_dir, capsys):
    JournalStore(journal_dir).path.write_text("{")
    assert main(["recover", *base_args(mock_path, journal_dir)]) == 3
    assert "corrupt" in capsys.readouterr().out
    assert main(["recover", "--discard", *base_args(mock_path, journal_dir)]) == 0


def test_recover_with_live_watchdog_asks_it_to_restore(mock_path, mock, journal_dir, baseline):
    from chroma.backends import BackendSpec
    from chroma.watchdog import WatchdogClient

    c = WatchdogClient(BackendSpec("mock", str(mock_path)), journal_dir)
    try:
        c.start()
        c.open()
        c.apply_filter(AMBER)
        out = subprocess.run([sys.executable, "-m", "chroma", "recover", *base_args(mock_path, journal_dir)],
                             capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stdout + out.stderr
        assert "asking the running watchdog" in out.stdout
        assert ramps(mock) == baseline
        c.proc.wait(timeout=5)
    finally:
        c.close()


def test_status(mock_path, mock, journal_dir, capsys):
    assert main(["status", "--journal-dir", str(journal_dir)]) == 0
    assert "journal: none" in capsys.readouterr().out
    crashed_session(mock, journal_dir)
    assert main(["status", "--journal-dir", str(journal_dir)]) == 3
    assert "STALE" in capsys.readouterr().out


def test_probe_mock_is_read_only(mock_path, mock, journal_dir, capsys):
    assert main(["probe", *base_args(mock_path, journal_dir)]) == 0
    out = capsys.readouterr().out
    assert "CRTC 63" in out and "per-channel" in out and "mirrored" not in out
    assert mock.write_count() == 0


def test_a08_probe_x11_without_display(capsys):
    assert main(["probe", "--backend", "x11"]) == 1
    assert "DISPLAY is not set" in capsys.readouterr().out


def test_a08_probe_x11_wayland(monkeypatch, capsys):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("DISPLAY", ":0")  # Xwayland would be reachable; must still refuse
    assert main(["probe", "--backend", "x11", "--json"]) == 1
    res = json.loads(capsys.readouterr().out)
    assert not res["capabilities"]["supported"] and "Wayland" in res["capabilities"]["reason"]


def test_selftest_mock_passes(mock_path, mock, journal_dir, baseline, capsys):
    rc = main(["selftest", "--seconds", "0.2", *base_args(mock_path, journal_dir)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert out.count("byte-for-byte restoration: PASS") == 2
    assert ramps(mock) == baseline


def test_no_runtime_dir_is_an_explained_error(monkeypatch, capsys):
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert main(["recover"]) == 1
    assert "XDG_RUNTIME_DIR" in capsys.readouterr().err


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "chroma" in capsys.readouterr().out
