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


def test_default_backend_is_mock_from_source_and_x11_when_installed(monkeypatch):
    import sys

    from chroma.cli import build_parser

    monkeypatch.delattr(sys, "frozen", raising=False)
    assert build_parser().parse_args(["recover"]).backend == "mock"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert build_parser().parse_args(["recover"]).backend == "x11"
    assert build_parser().parse_args(["gui", "--backend", "mock"]).backend == "mock"


def test_menu_entries_without_a_running_chroma(mock_path, mock, journal_dir, capsys):
    from chroma.cli import main

    for cmd in ("pause", "quit"):
        assert main([cmd, "--journal-dir", str(journal_dir)]) == 0
        assert "CHROMA is not running." in capsys.readouterr().out
    # Reset with nothing running is the emergency recovery
    assert main(["reset", "--backend", "mock", "--mock-state", str(mock_path),
                 "--journal-dir", str(journal_dir)]) == 0
    assert "nothing to recover" in capsys.readouterr().out


def test_control_refuses_unknown_commands(tmp_path):
    import pytest

    from chroma import control

    with pytest.raises(ValueError):
        control.send(tmp_path / "ctl", "rm -rf")
    assert control.send(tmp_path / "missing", "show") is None
    assert not control.usable(tmp_path / ("x" * 120))


def test_startup_remove_message_is_chunked_and_quoted():
    from chroma import startup

    chunks = startup.messages("cinnamon-123_TIME456")
    assert all(len(c) == 20 for c in chunks)
    text = b"".join(chunks)
    assert text.startswith(b"remove: ID=cinnamon-123_TIME456\0")
    assert text.rstrip(b"\0") == b"remove: ID=cinnamon-123_TIME456"
    assert startup.quote('a b"c\\') == '"a b\\"c\\\\"'


def test_startup_complete_only_with_an_id_and_a_display():
    from chroma import startup

    sent = []
    env = {"DESKTOP_STARTUP_ID": "x_TIME1", "DISPLAY": ":5"}
    assert startup.complete(env, send=sent.append) is True
    assert "DESKTOP_STARTUP_ID" not in env and b"remove: ID=x_TIME1" in b"".join(sent[0])
    assert startup.complete({"DISPLAY": ":5"}, send=sent.append) is False  # not started by the desktop
    assert startup.complete({"DESKTOP_STARTUP_ID": "y"}, send=sent.append) is False  # no display
    assert len(sent) == 1

    def broken(_):
        raise OSError("no X")

    assert startup.complete({"DESKTOP_STARTUP_ID": "z", "DISPLAY": ":5"}, send=broken) is False


def test_menu_entries_end_the_busy_cursor(monkeypatch, journal_dir, capsys):
    from chroma import startup
    from chroma.cli import main

    done = []
    monkeypatch.setattr(startup, "complete", lambda *a, **k: done.append(1) or True)
    assert main(["quit", "--journal-dir", str(journal_dir)]) == 0
    assert done == [1]


def test_click_time_comes_from_the_launchers_startup_id():
    from chroma import startup

    assert startup.click_time("nemo-desktop-123-x_TIME98765") == 98765
    assert startup.click_time("no-time-here") == 0
    assert startup.click_time("") == 0


def test_activate_asks_the_window_manager_with_the_click_time():
    from chroma import startup

    sent = []
    env = {"DISPLAY": ":5", "DESKTOP_STARTUP_ID": "nemo_TIME4242"}
    assert startup.activate(0x600007, env, send=lambda w, t: sent.append((w, t))) is True
    assert sent == [(0x600007, 4242)]
    assert env["DESKTOP_STARTUP_ID"] == "nemo_TIME4242"  # still there for complete()
    assert startup.activate(0x600007, {"DISPLAY": ":5"}, send=lambda w, t: sent.append((w, t)))
    assert sent[-1] == (0x600007, 0)  # started without a launcher: no click time
    assert startup.activate(0x600007, {}, send=lambda w, t: sent.append((w, t))) is False  # no display
    assert startup.activate(0, {"DISPLAY": ":5"}, send=lambda w, t: sent.append((w, t))) is False


def test_second_start_brings_the_running_window_forward(monkeypatch, tmp_path):
    import socket
    import threading

    from chroma import control, startup
    from chroma.cli import main
    from conftest import unix_sockets_allowed

    if not unix_sockets_allowed():
        pytest.skip("this environment forbids Unix sockets (the menu icon's channel)")
    import tempfile

    from pathlib import Path

    journal = Path(tempfile.mkdtemp(prefix="ch"))
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(control.socket_path(journal)))
    srv.listen(1)

    def running_chroma():
        conn, _ = srv.accept()
        with conn:
            assert conn.recv(64) == b"show\n"
            conn.sendall(b"ok 6291463\n")

    t = threading.Thread(target=running_chroma)
    t.start()
    calls = []
    monkeypatch.setattr(startup, "activate", lambda w, *a, **k: calls.append(("activate", w)))
    monkeypatch.setattr(startup, "complete", lambda *a, **k: calls.append(("complete",)))
    try:
        assert main(["--journal-dir", str(journal)]) == 0
    finally:
        t.join(2)
        srv.close()
    assert calls == [("activate", 6291463), ("complete",)]


def test_control_answer_parsing():
    from chroma import control

    assert control.answer("ok") == (True, "")
    assert control.answer("ok 123") == (True, "123")
    assert control.answer("unknown") == (False, "")
    assert control.answer(None) == (False, "")
