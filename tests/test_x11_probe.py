"""X11 backend pieces that need no X server (A08)."""

from __future__ import annotations

import ctypes

import pytest

from chroma.backends import x11
from chroma.backends.x11 import X11Backend, check_environment, parse_edid


@pytest.mark.parametrize(
    "env, expect",
    [
        ({}, "DISPLAY is not set"),
        ({"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, "Wayland"),
        ({"DISPLAY": ":0", "XDG_SESSION_TYPE": "wayland"}, "Wayland"),
        ({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}, None),
        ({"XDG_SESSION_TYPE": "x11"}, "DISPLAY is not set"),
    ],
)
def test_check_environment(env, expect):
    reason = check_environment(env)
    if expect is None:
        assert reason is None
    else:
        assert expect in reason


def test_a08_probe_refuses_without_connecting():
    b = X11Backend(environ={"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"})
    caps = b.probe()
    assert not caps.supported and "Wayland" in caps.reason
    assert caps.mutates_physical_display
    assert b._dpy is None  # never opened a connection
    with pytest.raises(Exception):
        b.enumerate_outputs()


def _edid(name: bytes | None) -> bytes:
    e = bytearray(128)
    e[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    # manufacturer "DEL": D=4 E=5 L=12 -> 0b0_00100_00101_01100
    v = (4 << 10) | (5 << 5) | 12
    e[8], e[9] = v >> 8, v & 0xFF
    e[10], e[11] = 0x34, 0x12
    if name is not None:
        e[54:57] = b"\x00\x00\x00"
        e[57] = 0xFC
        e[59:72] = (name + b"\x0a").ljust(13, b" ")
    return bytes(e)


def test_parse_edid_name_and_hash():
    h, n = parse_edid(_edid(b"DELL U2720Q"))
    assert n == "DELL U2720Q" and len(h) == 16
    h2, n2 = parse_edid(_edid(None))
    assert n2 == "DEL 1234" and h2 != h


def test_parse_edid_garbage():
    assert parse_edid(b"") == ("", "")
    assert parse_edid(b"\x01" * 128) == ("", "")


def test_struct_layouts_lp64():
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        pytest.skip("layout table is for LP64")
    for name, size in x11.EXPECTED_SIZES_LP64.items():
        assert ctypes.sizeof(getattr(x11, name)) == size, name
