"""Watchdog process behaviour with a file-backed mock display (A04, A05, A18, A20).

These tests start real processes and kill them; the mock display state lives in a
file so every process sees the same simulated CRTCs.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from chroma.controller import Controller
from chroma.models import SessionLocked, WatchdogUnavailable
from chroma.presets import get_preset
from chroma.recovery import JournalStore, OwnerLock
from chroma.watchdog import WatchdogClient, run_recovery_process

AMBER = get_preset("amber").settings(0.35)


def ramps(mock):
    return {c: mock.current_ramp(c) for c in (63, 64)}


def wait_until(pred, timeout=10.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def owner_gone(journal_dir: Path):
    return lambda: OwnerLock(journal_dir).live_owner_pid() is None


@pytest.fixture
def client(spec, journal_dir):
    c = WatchdogClient(spec, journal_dir)
    yield c
    c.close()


def started(client):
    client.start()
    rep = client.open()
    assert rep.state == "ready", rep.message
    return client


def test_normal_quit_restores_through_watchdog(client, mock, baseline, journal_dir):
    started(client)
    assert client.apply_filter(AMBER) == [63, 64]
    assert ramps(mock) != baseline
    rep = client.close()
    assert rep.journal_cleared and rep.restored == [63, 64]
    assert ramps(mock) == baseline
    assert client.proc.returncode == 0
    assert not JournalStore(journal_dir).exists()


GUI_SCRIPT = r"""
import sys, time
from chroma.backends import BackendSpec
from chroma.presets import get_preset
from chroma.watchdog import WatchdogClient
c = WatchdogClient(BackendSpec("mock", sys.argv[1]), sys.argv[2])
c.start()
assert c.open().state == "ready"
c.apply_filter(get_preset("deep_red").settings(0.9))
print(c.pid, flush=True)
time.sleep(120)
"""


def test_a05_kill_gui_watchdog_restores(mock_path, mock, baseline, journal_dir):
    gui = subprocess.Popen([sys.executable, "-c", GUI_SCRIPT, str(mock_path), str(journal_dir)],
                           stdout=subprocess.PIPE, text=True)
    try:
        wd_pid = int(gui.stdout.readline())
        assert ramps(mock) != baseline
        assert JournalStore(journal_dir).exists()
        gui.send_signal(signal.SIGKILL)
        gui.wait()
        assert wait_until(owner_gone(journal_dir)), "watchdog did not exit"
        assert ramps(mock) == baseline
        assert not JournalStore(journal_dir).exists()
        assert not Path(f"/proc/{wd_pid}").exists() or Path(f"/proc/{wd_pid}/stat").read_text().split()[2] == "Z"
    finally:
        if gui.poll() is None:
            gui.kill()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_watchdog_signals_restore(client, mock, baseline, journal_dir, sig):
    started(client)
    client.apply_filter(AMBER)
    os.kill(client.pid, sig)
    client.proc.wait(timeout=10)
    assert client.proc.returncode == 0
    assert ramps(mock) == baseline
    assert not JournalStore(journal_dir).exists()
    with pytest.raises(WatchdogUnavailable):
        client.apply_filter(AMBER)


def test_heartbeat_expiry_restores(spec, mock, baseline, journal_dir):
    c = WatchdogClient(spec, journal_dir, heartbeat_timeout=1.0)
    try:
        started(c)
        c.apply_filter(AMBER)
        c.proc.wait(timeout=10)  # no pings → watchdog gives up
        assert ramps(mock) == baseline
        with pytest.raises(WatchdogUnavailable):
            c.ping()
    finally:
        c.close()


def test_pings_keep_session_alive(spec, mock, journal_dir):
    c = WatchdogClient(spec, journal_dir, heartbeat_timeout=1.0)
    try:
        started(c)
        c.apply_filter(AMBER)
        for _ in range(6):
            time.sleep(0.3)
            assert isinstance(c.ping(), int)
        assert c.alive
    finally:
        c.close()


def test_a20_killed_watchdog_refuses_mutation(client, mock, journal_dir):
    started(client)
    os.kill(client.pid, signal.SIGKILL)
    client.proc.wait()
    n = mock.write_count()
    with pytest.raises(WatchdogUnavailable):
        client.apply_filter(AMBER)
    assert mock.write_count() == n
    with pytest.raises(WatchdogUnavailable):
        client.apply_filter(AMBER)  # stays refused


def test_a20_missing_watchdog_controller_refuses(spec, mock, journal_dir):
    c = WatchdogClient(spec, journal_dir, python="/nonexistent/python")
    ctl = Controller(c, start_session=c.start)
    v = ctl.start()
    assert v.session_state == "watchdog_unavailable" and not v.can_apply
    assert ctl.select_preset("amber") is False
    assert mock.write_count() == 0


def test_watchdog_killed_after_apply_gui_runs_recovery(spec, mock, baseline, journal_dir):
    c = WatchdogClient(spec, journal_dir)
    ctl = Controller(c, start_session=c.start, transition_seconds=0,
                     recovery_runner=lambda: run_recovery_process(spec, journal_dir))
    try:
        assert ctl.start().session_state == "ready"
        assert ctl.select_preset("amber")
        os.kill(c.pid, signal.SIGKILL)  # both the filter and the journal are left behind
        c.proc.wait()
        assert ramps(mock) != baseline
        ctl.heartbeat()
        v = ctl.view()
        assert v.session_state == "watchdog_unavailable"
        assert "restored" in v.message
        assert ramps(mock) == baseline
        assert not JournalStore(journal_dir).exists()
        n = mock.write_count()
        assert ctl.select_preset("deep_red") is False
        assert mock.write_count() == n
    finally:
        ctl.shutdown()


def test_second_instance_refused(client, spec, journal_dir):
    started(client)
    other = WatchdogClient(spec, journal_dir)
    try:
        other.start()
        with pytest.raises(SessionLocked):
            other.open()
    finally:
        other.close()
    assert isinstance(client.ping(), int)


def _cpu_ticks(pid: int) -> int:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])  # utime + stime


def test_a18_idle_watchdog_no_busy_loop_no_writes(client, mock):
    started(client)
    client.apply_filter(AMBER)
    n = mock.write_count()
    t0 = _cpu_ticks(client.pid)
    for _ in range(8):  # ~2 s of normal heartbeats
        time.sleep(0.25)
        client.ping()
    used = _cpu_ticks(client.pid) - t0
    hz = os.sysconf("SC_CLK_TCK")
    assert used / hz < 0.10, f"watchdog used {used / hz:.3f}s CPU while idle"
    assert mock.write_count() == n


def test_watchdog_does_not_load_qt(client):
    started(client)
    maps = Path(f"/proc/{client.pid}/maps").read_text()
    assert "Qt6" not in maps and "PySide6" not in maps and "shiboken" not in maps


def test_watchdog_runs_in_own_session(client):
    started(client)
    assert os.getsid(client.pid) != os.getsid(0)  # terminal Ctrl+C does not reach it


# --- Owner rule (2026-12-02): closing the window ends CHROMA completely ------------

CLOSE_SCRIPT = r"""
import sys
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from chroma.app import run_gui
from chroma.backends import BackendSpec

qapp = QApplication(sys.argv)

def close_window():
    windows = [w for w in qapp.topLevelWidgets() if w.isVisible()]
    print("closing", len(windows), flush=True)
    for w in windows:
        w.close()  # what the window's X button does

QTimer.singleShot(2500, close_window)
sys.exit(run_gui(BackendSpec("mock", sys.argv[1]), Path(sys.argv[2])))
"""


def _chroma_processes(journal_dir) -> list[str]:
    found = []
    for d in Path("/proc").iterdir():
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode()
            state = (d / "stat").read_text().rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            continue
        if str(journal_dir) in cmd and state != "Z":
            found.append(f"{d.name}: {cmd}")
    return found


def _last_session(tmp_path, **extra):
    """The last session left Amber on, so the window starts with a filter (DC-2)."""
    config = tmp_path / "config" / "chroma"
    config.mkdir(parents=True)
    (config / "settings-mock.json").write_text(json.dumps(
        {"schema_version": 2, "last_preset": "amber", "strength": 0.6, "dimming": 1.0,
         "restore_last_filter_on_start": True, "display": "all", **extra}))


@pytest.fixture
def short_journal_dir():
    """A journal dir short enough for the control socket (Unix socket paths ≤ 107 bytes)."""
    from conftest import unix_sockets_allowed

    if not unix_sockets_allowed():
        pytest.skip("this environment forbids Unix sockets (the menu icon's channel)")
    import shutil
    import tempfile

    d = Path(tempfile.mkdtemp(prefix="ch"))
    d.chmod(0o700)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_closing_the_window_ends_everything(mock_path, mock, baseline, journal_dir, tmp_path):
    _last_session(tmp_path)
    gui = subprocess.Popen([sys.executable, "-c", CLOSE_SCRIPT, str(mock_path), str(journal_dir)],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert wait_until(lambda: ramps(mock) != baseline, timeout=10), "filter never applied"
        assert _chroma_processes(journal_dir), "the watchdog should be running while the window is open"
        assert gui.stdout.readline().strip() == "closing 1"
        assert gui.wait(timeout=10) == 0  # the GUI process ends by itself
    finally:
        if gui.poll() is None:
            gui.kill()
    assert _chroma_processes(journal_dir) == []  # nothing keeps running
    assert ramps(mock) == baseline  # original colours back
    assert not JournalStore(journal_dir).exists()


MINIMISE_SCRIPT = CLOSE_SCRIPT.replace("w.close()  # what the window's X button does",
                                       "w.showMinimized()  # the window's - button")


def test_minimised_chroma_is_reached_by_the_eye_and_quits(mock_path, mock, baseline, short_journal_dir, tmp_path):
    from chroma import control
    from chroma.cli import main

    journal_dir = short_journal_dir
    ctl = control.socket_path(journal_dir)
    _last_session(tmp_path, keep_running=True)  # an early 0.4 setting: now ignored
    gui = subprocess.Popen([sys.executable, "-c", MINIMISE_SCRIPT, str(mock_path), str(journal_dir)],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert wait_until(lambda: ramps(mock) != baseline, timeout=10), "filter never applied"
        assert gui.stdout.readline().strip() == "closing 1"
        time.sleep(0.5)
        assert gui.poll() is None and ramps(mock) != baseline  # minimised: palette stays on
        # a second start (clicking the eye) brings the running window back and ends at once
        start = time.monotonic()
        assert main(["--backend", "mock", "--mock-state", str(mock_path), "--journal-dir", str(journal_dir)]) == 0
        assert time.monotonic() - start < 2 and gui.poll() is None
        assert control.send(ctl, "pause") == "ok"
        assert wait_until(lambda: ramps(mock) == baseline, timeout=5)
        assert control.send(ctl, "pause") == "ok"  # resume
        assert wait_until(lambda: ramps(mock) != baseline, timeout=5)
        assert main(["quit", "--journal-dir", str(journal_dir)]) == 0
        assert gui.wait(timeout=10) == 0
    finally:
        if gui.poll() is None:
            gui.kill()
    assert _chroma_processes(journal_dir) == []
    assert ramps(mock) == baseline
    assert not JournalStore(journal_dir).exists()
    assert not ctl.exists()  # the socket is removed on quit
    assert control.send(ctl, "show") is None


def test_closing_quits_even_with_an_early_0_4_keep_running_setting(mock_path, mock, baseline, journal_dir, tmp_path):
    _last_session(tmp_path, keep_running=True, tray_enabled=True)
    gui = subprocess.Popen([sys.executable, "-c", CLOSE_SCRIPT, str(mock_path), str(journal_dir)],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert wait_until(lambda: ramps(mock) != baseline, timeout=10), "filter never applied"
        assert gui.stdout.readline().strip() == "closing 1"
        assert gui.wait(timeout=10) == 0  # owner rule: X always ends CHROMA
    finally:
        if gui.poll() is None:
            gui.kill()
    assert _chroma_processes(journal_dir) == []
    assert ramps(mock) == baseline


def test_child_processes_use_python_m_chroma_from_source(monkeypatch):
    from chroma.watchdog import chroma_command

    monkeypatch.delattr(sys, "frozen", raising=False)
    assert chroma_command() == [sys.executable, "-m", "chroma"]
    assert chroma_command("/x/python") == ["/x/python", "-m", "chroma"]


def test_child_processes_use_the_bundled_program_when_packaged(monkeypatch):
    from chroma.watchdog import chroma_command

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert chroma_command() == [sys.executable]
    assert chroma_command("/x/python") == ["/x/python", "-m", "chroma"]  # explicit wins
