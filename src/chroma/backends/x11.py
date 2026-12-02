"""X11/XRandR backend via ctypes (SDD §4).

Direct XRRGetCrtcGamma / XRRSetCrtcGamma so ramps round-trip exactly (no xrandr
shell-out). Every native allocation is freed in ``finally``; every pointer is checked;
each operation ends with XSync and an X error check.

Uses XRRGetScreenResourcesCurrent (cached topology) rather than XRRGetScreenResources,
which forces an output re-probe that can flicker some displays.

Threading: one instance per process, used from one thread. In CHROMA that is the
watchdog's main thread, so X11 calls are serialised by construction.

No DDC/CI, no backlight, no privileged calls. Only CRTC gamma ramps.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import os
from ctypes import (
    CFUNCTYPE,
    POINTER,
    Structure,
    byref,
    c_char_p,
    c_int,
    c_long,
    c_ubyte,
    c_ulong,
    c_ushort,
    c_void_p,
)
from typing import Mapping

from chroma.models import (
    BackendError,
    BackendUnavailable,
    Capabilities,
    GammaRamp,
    GammaSnapshot,
    Output,
    TopologyChanged,
)

XID = c_ulong
Time = c_ulong
Atom = c_ulong
RR_Connected = 0
AnyPropertyType = 0
MIN_RANDR = (1, 2)  # per-CRTC gamma


class XRRScreenResources(Structure):
    _fields_ = [
        ("timestamp", Time),
        ("configTimestamp", Time),
        ("ncrtc", c_int),
        ("crtcs", POINTER(XID)),
        ("noutput", c_int),
        ("outputs", POINTER(XID)),
        ("nmode", c_int),
        ("modes", c_void_p),
    ]


class XRROutputInfo(Structure):
    _fields_ = [
        ("timestamp", Time),
        ("crtc", XID),
        ("name", c_char_p),
        ("nameLen", c_int),
        ("mm_width", c_ulong),
        ("mm_height", c_ulong),
        ("connection", c_ushort),
        ("subpixel_order", c_ushort),
        ("ncrtc", c_int),
        ("crtcs", POINTER(XID)),
        ("nclone", c_int),
        ("clones", POINTER(XID)),
        ("nmode", c_int),
        ("npreferred", c_int),
        ("modes", POINTER(XID)),
    ]


class XRRCrtcGamma(Structure):
    _fields_ = [
        ("size", c_int),
        ("red", POINTER(c_ushort)),
        ("green", POINTER(c_ushort)),
        ("blue", POINTER(c_ushort)),
    ]


class XErrorEvent(Structure):
    _fields_ = [
        ("type", c_int),
        ("display", c_void_p),
        ("resourceid", XID),
        ("serial", c_ulong),
        ("error_code", c_ubyte),
        ("request_code", c_ubyte),
        ("minor_code", c_ubyte),
    ]


XErrorHandler = CFUNCTYPE(c_int, c_void_p, POINTER(XErrorEvent))


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested without an X server)
# ---------------------------------------------------------------------------


def check_environment(environ: Mapping[str, str], display_name: str | None = None) -> str | None:
    """Return a refusal reason, or None if an X11 session looks controllable.

    Refuses Wayland and Xwayland: there the X server does not own the physical
    outputs, so CRTC gamma changes cannot be verified (SDD §4, A08).
    """
    if environ.get("WAYLAND_DISPLAY"):
        return "Wayland session detected (WAYLAND_DISPLAY is set); X11 gamma control is not supported there"
    if environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return "Wayland session detected (XDG_SESSION_TYPE=wayland); not supported in this release"
    if not (display_name or environ.get("DISPLAY")):
        return "no X11 display (DISPLAY is not set)"
    return None


def parse_edid(edid: bytes) -> tuple[str, str]:
    """(identity hash, monitor name) from raw EDID. Hash omits nothing but is truncated."""
    if len(edid) < 128 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return ("", "")
    ident = hashlib.sha256(edid[:128]).hexdigest()[:16]
    name = ""
    for off in (54, 72, 90, 108):
        d = edid[off : off + 18]
        if d[0:3] == b"\x00\x00\x00" and d[3] == 0xFC:
            name = d[5:18].split(b"\x0a", 1)[0].decode("ascii", "replace").strip()
            break
    if not name:
        v = (edid[8] << 8) | edid[9]
        mfg = "".join(chr(((v >> s) & 0x1F) + 64) for s in (10, 5, 0))
        name = f"{mfg} {edid[11] << 8 | edid[10]:04X}"
    return (ident, name)


# ---------------------------------------------------------------------------
# Native bindings
# ---------------------------------------------------------------------------


class _Lib:
    _instance: "_Lib | None" = None

    def __init__(self) -> None:
        x11 = ctypes.util.find_library("X11") or "libX11.so.6"
        xrr = ctypes.util.find_library("Xrandr") or "libXrandr.so.2"
        self.x = ctypes.CDLL(x11)
        self.r = ctypes.CDLL(xrr)
        x, r = self.x, self.r
        x.XOpenDisplay.argtypes = [c_char_p]
        x.XOpenDisplay.restype = c_void_p
        x.XCloseDisplay.argtypes = [c_void_p]
        x.XCloseDisplay.restype = c_int
        x.XDefaultRootWindow.argtypes = [c_void_p]
        x.XDefaultRootWindow.restype = XID
        x.XDisplayString.argtypes = [c_void_p]
        x.XDisplayString.restype = c_char_p
        x.XSync.argtypes = [c_void_p, c_int]
        x.XSync.restype = c_int
        x.XFree.argtypes = [c_void_p]
        x.XFree.restype = c_int
        x.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
        x.XInternAtom.restype = Atom
        x.XSetErrorHandler.argtypes = [XErrorHandler]
        x.XSetErrorHandler.restype = c_void_p
        x.XGetErrorText.argtypes = [c_void_p, c_int, c_char_p, c_int]
        x.XGetErrorText.restype = c_int

        r.XRRQueryExtension.argtypes = [c_void_p, POINTER(c_int), POINTER(c_int)]
        r.XRRQueryExtension.restype = c_int
        r.XRRQueryVersion.argtypes = [c_void_p, POINTER(c_int), POINTER(c_int)]
        r.XRRQueryVersion.restype = c_int
        r.XRRGetScreenResourcesCurrent.argtypes = [c_void_p, XID]
        r.XRRGetScreenResourcesCurrent.restype = POINTER(XRRScreenResources)
        r.XRRFreeScreenResources.argtypes = [POINTER(XRRScreenResources)]
        r.XRRFreeScreenResources.restype = None
        r.XRRGetOutputInfo.argtypes = [c_void_p, POINTER(XRRScreenResources), XID]
        r.XRRGetOutputInfo.restype = POINTER(XRROutputInfo)
        r.XRRFreeOutputInfo.argtypes = [POINTER(XRROutputInfo)]
        r.XRRFreeOutputInfo.restype = None
        r.XRRGetCrtcGammaSize.argtypes = [c_void_p, XID]
        r.XRRGetCrtcGammaSize.restype = c_int
        r.XRRGetCrtcGamma.argtypes = [c_void_p, XID]
        r.XRRGetCrtcGamma.restype = POINTER(XRRCrtcGamma)
        r.XRRAllocGamma.argtypes = [c_int]
        r.XRRAllocGamma.restype = POINTER(XRRCrtcGamma)
        r.XRRSetCrtcGamma.argtypes = [c_void_p, XID, POINTER(XRRCrtcGamma)]
        r.XRRSetCrtcGamma.restype = None
        r.XRRFreeGamma.argtypes = [POINTER(XRRCrtcGamma)]
        r.XRRFreeGamma.restype = None
        r.XRRGetOutputProperty.argtypes = [
            c_void_p, XID, Atom, c_long, c_long, c_int, c_int, Atom,
            POINTER(Atom), POINTER(c_int), POINTER(c_ulong), POINTER(c_ulong),
            POINTER(POINTER(c_ubyte)),
        ]
        r.XRRGetOutputProperty.restype = c_int

        # Process-wide error trap. X errors are collected, not fatal.
        self.errors: list[tuple[int, int, int]] = []

        def _handler(_dpy, ev):  # pragma: no cover - needs an X server
            e = ev.contents
            self.errors.append((e.error_code, e.request_code, e.minor_code))
            return 0

        self._handler = XErrorHandler(_handler)  # keep a reference
        x.XSetErrorHandler(self._handler)

    @classmethod
    def get(cls) -> "_Lib":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance


class X11Backend:
    name = "x11"

    def __init__(self, display_name: str | None = None, environ: Mapping[str, str] | None = None):
        self._display_name = display_name
        self._environ = dict(os.environ if environ is None else environ)
        self._lib: _Lib | None = None
        self._dpy: int | None = None
        self._root = 0
        self._edid_atom = 0

    # -- connection ------------------------------------------------------------

    def _connect(self) -> None:
        if self._dpy:
            return
        reason = check_environment(self._environ, self._display_name)
        if reason:
            raise BackendUnavailable(reason)
        try:
            self._lib = _Lib.get()
        except OSError as exc:
            raise BackendUnavailable(f"libX11/libXrandr not available: {exc}") from exc
        name = (self._display_name or self._environ.get("DISPLAY", "")).encode()
        dpy = self._lib.x.XOpenDisplay(name)
        if not dpy:
            raise BackendUnavailable(f"cannot open X display {name.decode()!r}")
        self._dpy = dpy
        self._root = self._lib.x.XDefaultRootWindow(dpy)
        self._edid_atom = self._lib.x.XInternAtom(dpy, b"EDID", 1)

    def _sync_check(self, what: str) -> None:
        assert self._lib is not None
        self._lib.x.XSync(self._dpy, 0)
        if self._lib.errors:
            errs, self._lib.errors[:] = list(self._lib.errors), []
            texts = []
            for code, req, minor in errs:
                buf = ctypes.create_string_buffer(256)
                self._lib.x.XGetErrorText(self._dpy, code, buf, 256)
                texts.append(f"{buf.value.decode(errors='replace')} (request {req}.{minor})")
            raise BackendError(f"X error during {what}: {'; '.join(texts)}")

    def close(self) -> None:
        if self._dpy and self._lib is not None:
            self._lib.x.XCloseDisplay(self._dpy)
        self._dpy = None

    # -- ColorBackend ------------------------------------------------------------

    def probe(self) -> Capabilities:
        def no(reason: str) -> Capabilities:
            return Capabilities(backend="x11", supported=False, reason=reason, mutates_physical_display=True)

        try:
            self._connect()
        except BackendUnavailable as exc:
            return no(str(exc))
        assert self._lib is not None
        ev, er, major, minor = c_int(), c_int(), c_int(), c_int()
        if not self._lib.r.XRRQueryExtension(self._dpy, byref(ev), byref(er)):
            return no("the X server has no RandR extension")
        if not self._lib.r.XRRQueryVersion(self._dpy, byref(major), byref(minor)):
            return no("RandR version query failed")
        if (major.value, minor.value) < MIN_RANDR:
            return no(f"RandR {major.value}.{minor.value} < 1.2: no per-CRTC gamma")
        try:
            outputs = self.enumerate_outputs()
        except BackendError as exc:
            return no(str(exc))
        if any(o.name.upper().startswith("XWAYLAND") for o in outputs):
            return no("Xwayland detected; physical outputs cannot be verified")
        if not any(o.gamma_size > 0 for o in outputs):
            return no("no connected output with a non-zero gamma ramp size")
        dstr = (self._lib.x.XDisplayString(self._dpy) or b"").decode(errors="replace")
        session = self._environ.get("XDG_SESSION_ID", "")
        return Capabilities(
            backend="x11",
            supported=True,
            mutates_physical_display=True,
            session_identity=f"x11:{dstr}:session={session}:uid={os.getuid()}",
            grayscale=False,
            details=(("randr", f"{major.value}.{minor.value}"), ("display", dstr)),
        )

    def _edid(self, output_id: int) -> bytes:
        assert self._lib is not None
        if not self._edid_atom:
            return b""
        actual_type, actual_format = Atom(), c_int()
        nitems, after = c_ulong(), c_ulong()
        prop = POINTER(c_ubyte)()
        status = self._lib.r.XRRGetOutputProperty(
            self._dpy, output_id, self._edid_atom, 0, 256, 0, 0, AnyPropertyType,
            byref(actual_type), byref(actual_format), byref(nitems), byref(after), byref(prop),
        )
        try:
            if status != 0 or not prop or actual_format.value != 8 or nitems.value == 0:
                return b""
            return ctypes.string_at(prop, nitems.value)
        finally:
            if prop:
                self._lib.x.XFree(prop)

    def enumerate_outputs(self) -> list[Output]:
        self._connect()
        assert self._lib is not None
        r = self._lib.r
        res = r.XRRGetScreenResourcesCurrent(self._dpy, self._root)
        if not res:
            raise BackendError("XRRGetScreenResourcesCurrent returned NULL")
        outputs: list[Output] = []
        try:
            sizes: dict[int, int] = {}
            for i in range(res.contents.noutput):
                oid = res.contents.outputs[i]
                info = r.XRRGetOutputInfo(self._dpy, res, oid)
                if not info:
                    continue
                try:
                    inf = info.contents
                    if inf.connection != RR_Connected or not inf.crtc:
                        continue
                    name = ctypes.string_at(inf.name, inf.nameLen).decode(errors="replace")
                    crtc = int(inf.crtc)
                finally:
                    r.XRRFreeOutputInfo(info)
                if crtc not in sizes:
                    sizes[crtc] = int(r.XRRGetCrtcGammaSize(self._dpy, crtc))
                edid_hash, monitor = parse_edid(self._edid(oid))
                outputs.append(Output(name=name, crtc_id=crtc, gamma_size=sizes[crtc],
                                      output_id=int(oid), edid_hash=edid_hash, monitor_name=monitor))
        finally:
            r.XRRFreeScreenResources(res)
        self._sync_check("output enumeration")
        return outputs

    def _current_size(self, output: Output) -> int:
        current = {(o.name, o.crtc_id): o for o in self.enumerate_outputs()}
        o = current.get((output.name, output.crtc_id))
        if o is None:
            raise TopologyChanged(f"output {output.name} is no longer on CRTC {output.crtc_id}")
        if o.gamma_size != output.gamma_size:
            raise TopologyChanged(f"CRTC {output.crtc_id} gamma size changed {output.gamma_size} -> {o.gamma_size}")
        return o.gamma_size

    def capture(self, output: Output) -> GammaSnapshot:
        size = self._current_size(output)
        assert self._lib is not None
        g = self._lib.r.XRRGetCrtcGamma(self._dpy, output.crtc_id)
        if not g:
            raise BackendError(f"XRRGetCrtcGamma returned NULL for CRTC {output.crtc_id}")
        try:
            gc = g.contents
            if gc.size != size or not (gc.red and gc.green and gc.blue):
                raise BackendError(f"CRTC {output.crtc_id}: gamma size {gc.size}, expected {size}")
            ramp = GammaRamp(tuple(gc.red[:size]), tuple(gc.green[:size]), tuple(gc.blue[:size]))
        finally:
            self._lib.r.XRRFreeGamma(g)
        self._sync_check("gamma read")
        return GammaSnapshot(crtc_id=output.crtc_id, output_names=(output.name,), ramp=ramp)

    def apply(self, output: Output, ramp: GammaRamp) -> None:
        size = self._current_size(output)
        if ramp.size != size:
            raise BackendError(f"ramp size {ramp.size} != CRTC {output.crtc_id} gamma size {size}")
        assert self._lib is not None
        g = self._lib.r.XRRAllocGamma(size)
        if not g:
            raise BackendError("XRRAllocGamma failed")
        try:
            gc = g.contents
            if gc.size != size or not (gc.red and gc.green and gc.blue):
                raise BackendError("XRRAllocGamma returned an unexpected structure")
            for ptr, vals in ((gc.red, ramp.red), (gc.green, ramp.green), (gc.blue, ramp.blue)):
                arr = (c_ushort * size)(*vals)
                ctypes.memmove(ptr, arr, ctypes.sizeof(arr))
            self._lib.r.XRRSetCrtcGamma(self._dpy, output.crtc_id, g)
        finally:
            self._lib.r.XRRFreeGamma(g)
        self._sync_check(f"gamma write on CRTC {output.crtc_id}")

    def restore(self, snapshot: GammaSnapshot) -> None:
        outs = [o for o in self.enumerate_outputs() if o.crtc_id == snapshot.crtc_id]
        if not outs:
            raise TopologyChanged(f"CRTC {snapshot.crtc_id} is no longer active")
        self.apply(outs[0], snapshot.ramp)


# Size sanity for the struct layouts above (LP64). Checked by tests.
EXPECTED_SIZES_LP64 = {
    "XRRScreenResources": 64,
    "XRROutputInfo": 96,
    "XRRCrtcGamma": 32,
}
