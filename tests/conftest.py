"""Shared fixtures.

Safety guard: every test runs with DISPLAY/WAYLAND_DISPLAY removed and XDG dirs
pointed at a temp directory, so no test can reach the host display or the user's
real runtime/config directories. Only the opt-in Xvfb test passes an explicit
private display.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# Before anything can create a QApplication (module-scoped fixtures run before the
# autouse env fixture): never let Qt or Xlib see the host display.
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.pop("DISPLAY", None)
os.environ.pop("WAYLAND_DISPLAY", None)

from chroma.backends import BackendSpec  # noqa: E402
from chroma.backends.mock import MockBackend  # noqa: E402
from chroma.session import OwnerSession  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch, request):
    rt = tmp_path / "runtime"
    rt.mkdir(mode=0o700)
    os.chmod(rt, 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    # Never read the real machine's /proc or desktop settings in tests (test_coexistence
    # tests these functions themselves, on fake inputs).
    if request.module.__name__.rsplit(".", 1)[-1] != "test_coexistence":
        from chroma import coexistence

        monkeypatch.setattr(coexistence, "running_tools", lambda *a, **k: [])
        monkeypatch.setattr(coexistence, "night_light_on", lambda *a, **k: False)
    yield


@pytest.fixture
def journal_dir(tmp_path) -> Path:
    return tmp_path / "runtime" / "chroma"


@pytest.fixture
def mock_path(tmp_path) -> Path:
    return tmp_path / "mock-display.json"


@pytest.fixture
def mock(mock_path) -> MockBackend:
    """File-backed mock so other processes can share it."""
    return MockBackend(mock_path)


@pytest.fixture
def spec(mock_path, mock) -> BackendSpec:
    return BackendSpec("mock", str(mock_path))


@pytest.fixture
def baseline(mock) -> dict:
    return {u.crtc_id: mock.current_ramp(u.crtc_id) for u in _units(mock)}


def _units(mock):
    from chroma.models import group_by_crtc

    return group_by_crtc(mock.outputs())


@pytest.fixture
def session(mock, journal_dir):
    s = OwnerSession(mock, journal_dir, supervised=True)
    yield s
    if s.lock is not None:
        s.close(restore=False)


@pytest.fixture
def opened(session):
    rep = session.open()
    assert rep.state == "ready", rep.message
    return session


def crash(session: OwnerSession) -> None:
    """Simulate the owner process dying: no restore, lock released by the kernel."""
    if session.lock is not None:
        session.lock.release()
        session.lock = None
    session.state = "closed"


PY = sys.executable


def unix_sockets_allowed() -> bool:
    """Some sandboxes forbid creating Unix sockets (socketpairs still work)."""
    import socket

    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
    except PermissionError:
        return False
    return True

