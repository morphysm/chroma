"""X11 backend against a private, throw-away Xvfb server.

Opt-in (CHROMA_XVFB_TESTS=1): Xvfb must be able to create its lock file in /tmp,
which some sandboxes forbid. The test never uses $DISPLAY: it starts its own server
with -displayfd, refuses TCP, and passes that display explicitly. The host display
cannot be touched.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from chroma.backends.x11 import X11Backend
from chroma.models import GammaRamp, group_by_crtc
from chroma.presets import get_preset
from chroma.ramps import compute_ramp
from chroma.session import OwnerSession

pytestmark = [
    pytest.mark.xvfb,
    pytest.mark.skipif(os.environ.get("CHROMA_XVFB_TESTS") != "1", reason="set CHROMA_XVFB_TESTS=1"),
    pytest.mark.skipif(shutil.which("Xvfb") is None, reason="Xvfb not installed"),
]


@pytest.fixture
def xvfb():
    r, w = os.pipe()
    proc = subprocess.Popen(
        ["Xvfb", "-displayfd", str(w), "-nolisten", "tcp", "-screen", "0", "1024x768x24"],
        pass_fds=(w,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    os.close(w)
    buf = b""
    with os.fdopen(r, "rb", buffering=0) as f:
        while not buf.endswith(b"\n"):
            c = f.read(1)
            if not c:
                break
            buf += c
    if not buf.strip():
        proc.kill()
        pytest.skip("Xvfb did not start")
    display = ":" + buf.decode().strip()
    host = os.environ.get("CHROMA_HOST_DISPLAY_GUARD", ":0")
    assert display != host, "refusing to run against what looks like the host display"
    yield display
    proc.terminate()
    proc.wait(timeout=10)


def backend(display):
    return X11Backend(display_name=display, environ={"DISPLAY": display, "XDG_SESSION_TYPE": "x11"})


def test_probe_and_roundtrip(xvfb):
    b = backend(xvfb)
    caps = b.probe()
    if not caps.supported:
        pytest.skip(f"Xvfb offers no usable CRTC gamma: {caps.reason}")
    units = group_by_crtc(b.enumerate_outputs())
    assert units
    u = units[0]
    original = b.capture(u.representative()).ramp
    # Simulate an existing calibration, then prove exact round-trips on a real X server.
    calib = compute_ramp(original, get_preset("warm_ivory").settings(0.3))
    b.apply(u.representative(), calib)
    assert b.capture(u.representative()).ramp == calib
    b.apply(u.representative(), original)
    assert b.capture(u.representative()).ramp.to_bytes() == original.to_bytes()
    b.close()


def test_owner_session_on_xvfb(xvfb, journal_dir):
    b = backend(xvfb)
    if not b.probe().supported:
        pytest.skip("no usable CRTC gamma")
    s = OwnerSession(b, journal_dir, supervised=True)
    assert s.open().state == "ready"
    base = {u.crtc_id: s.baseline(u.crtc_id) for u in s.units()}
    s.apply_filter(get_preset("amber").settings(0.5))
    for u in s.units():
        assert b.capture(u.representative()).ramp == compute_ramp(base[u.crtc_id], get_preset("amber").settings(0.5))
    rep = s.restore_all()
    assert rep.journal_cleared
    for u in s.units():
        assert b.capture(u.representative()).ramp.to_bytes() == base[u.crtc_id].to_bytes()
    s.close()


def test_linear_is_not_assumed(xvfb):
    b = backend(xvfb)
    if not b.probe().supported:
        pytest.skip("no usable CRTC gamma")
    u = group_by_crtc(b.enumerate_outputs())[0]
    ramp = b.capture(u.representative()).ramp
    assert isinstance(ramp, GammaRamp) and ramp.size == u.gamma_size
    b.close()
