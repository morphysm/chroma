"""Core value types and error hierarchy.

Everything here is pure data: no I/O, no Qt, no X11.
"""

from __future__ import annotations

import hashlib
import sys
from array import array
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

MAX_CHANNEL = 65535
MAX_GAMMA_SIZE = 65536


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ChromaError(Exception):
    """Base class. ``data`` carries structured, JSON-serialisable details."""

    def __init__(self, message: str = "", data: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.data: dict[str, Any] = dict(data or {})

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


class ValidationError(ChromaError, ValueError):
    """Invalid input value (gain, strength, ramp, journal field...)."""


class BackendUnavailable(ChromaError):
    """The backend cannot operate in this session (no DISPLAY, Wayland, ...)."""


class BackendError(ChromaError):
    """A backend operation failed (X error, readback mismatch, ...)."""


class TopologyChanged(ChromaError):
    """Display topology differs from the one the baseline was captured on."""


class ExternalChangeDetected(ChromaError):
    """Another program changed ramps CHROMA owns. CHROMA suspends instead of fighting."""


class ApplyFailed(ChromaError):
    """Applying a filter failed. ``data`` says what was rolled back."""


class WatchdogUnavailable(ChromaError):
    """The watchdog is missing or dead; mutation of a physical display is refused."""


class RecoveryRequired(ChromaError):
    """A stale recovery journal must be resolved before any capture or mutation."""


class RecoveryUnavailable(ChromaError):
    """No safe place for the recovery journal; mutation is refused."""


class JournalCorrupt(ChromaError):
    """The recovery journal exists but fails validation."""


class SessionLocked(ChromaError):
    """Another CHROMA owner process is already running for this user."""


class PresetUnavailable(ChromaError):
    """The preset cannot be produced by the active backend (e.g. Monochrome)."""


class SessionStateError(ChromaError):
    """Operation not permitted in the session's current state."""


#: Exceptions that may cross the watchdog pipe, by name.
WIRE_EXCEPTIONS: dict[str, type[ChromaError]] = {
    cls.__name__: cls
    for cls in (
        ChromaError,
        ValidationError,
        BackendUnavailable,
        BackendError,
        TopologyChanged,
        ExternalChangeDetected,
        ApplyFailed,
        WatchdogUnavailable,
        RecoveryRequired,
        RecoveryUnavailable,
        JournalCorrupt,
        SessionLocked,
        PresetUnavailable,
        SessionStateError,
    )
}


# ---------------------------------------------------------------------------
# Gamma ramps
# ---------------------------------------------------------------------------


def _as_channel(name: str, values: Iterable[int]) -> tuple[int, ...]:
    out = tuple(values)
    for v in out:
        # bool is an int subclass; reject it explicitly.
        if type(v) is not int:
            raise ValidationError(f"{name} channel contains non-integer {v!r}")
        if v < 0 or v > MAX_CHANNEL:
            raise ValidationError(f"{name} channel value {v} outside 0..{MAX_CHANNEL}")
    return out


def _u16_le(values: tuple[int, ...]) -> bytes:
    arr = array("H", values)
    if sys.byteorder != "little":  # pragma: no cover - x86_64/arm64 are little-endian
        arr.byteswap()
    return arr.tobytes()


@dataclass(frozen=True)
class GammaRamp:
    """Three equal-length 16-bit channel lookup tables for one CRTC."""

    red: tuple[int, ...]
    green: tuple[int, ...]
    blue: tuple[int, ...]

    def __post_init__(self) -> None:
        r = _as_channel("red", self.red)
        g = _as_channel("green", self.green)
        b = _as_channel("blue", self.blue)
        if not (len(r) == len(g) == len(b)):
            raise ValidationError(
                f"ramp channel lengths differ: {len(r)}, {len(g)}, {len(b)}"
            )
        if not 1 <= len(r) <= MAX_GAMMA_SIZE:
            raise ValidationError(f"ramp size {len(r)} outside 1..{MAX_GAMMA_SIZE}")
        object.__setattr__(self, "red", r)
        object.__setattr__(self, "green", g)
        object.__setattr__(self, "blue", b)

    @property
    def size(self) -> int:
        return len(self.red)

    def channels(self) -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
        return (self.red, self.green, self.blue)

    def to_bytes(self) -> bytes:
        """Canonical serialisation: little-endian u16, red || green || blue."""
        return _u16_le(self.red) + _u16_le(self.green) + _u16_le(self.blue)

    @classmethod
    def from_bytes(cls, data: bytes, size: int) -> "GammaRamp":
        if size < 1 or size > MAX_GAMMA_SIZE:
            raise ValidationError(f"ramp size {size} outside 1..{MAX_GAMMA_SIZE}")
        if len(data) != 6 * size:
            raise ValidationError(f"ramp byte length {len(data)} != 6*{size}")
        arr = array("H")
        arr.frombytes(data)
        if sys.byteorder != "little":  # pragma: no cover
            arr.byteswap()
        vals = arr.tolist()
        return cls(tuple(vals[:size]), tuple(vals[size : 2 * size]), tuple(vals[2 * size :]))

    def fingerprint(self) -> str:
        """SHA-256 over size and canonical bytes. Identifies an exact ramp."""
        h = hashlib.sha256()
        h.update(b"chroma-ramp-v1:")
        h.update(str(self.size).encode())
        h.update(b":")
        h.update(self.to_bytes())
        return h.hexdigest()

    def is_monotonic(self) -> bool:
        return all(
            all(ch[i] <= ch[i + 1] for i in range(len(ch) - 1)) for ch in self.channels()
        )

    @classmethod
    def linear(cls, size: int) -> "GammaRamp":
        """Identity ramp. For mocks/tests only — never used as the normal reset."""
        if size == 1:
            vals: tuple[int, ...] = (MAX_CHANNEL,)
        else:
            vals = tuple((i * MAX_CHANNEL) // (size - 1) for i in range(size))
        return cls(vals, vals, vals)


# ---------------------------------------------------------------------------
# Topology
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Output:
    """A connected, active output and the CRTC that drives it."""

    name: str
    crtc_id: int
    gamma_size: int
    output_id: int = 0
    edid_hash: str = ""  # truncated SHA-256 of EDID; "" if unavailable
    monitor_name: str = ""  # from EDID descriptor, informational only

    def identity(self) -> tuple[str, int, str]:
        return (self.name, self.output_id, self.edid_hash)


@dataclass(frozen=True)
class ControlUnit:
    """One CRTC = one gamma ramp = one filter control.

    Cloned/mirrored outputs share a CRTC and therefore share one filter (SDD §4, A14).
    """

    crtc_id: int
    gamma_size: int
    outputs: tuple[Output, ...]

    @property
    def output_names(self) -> tuple[str, ...]:
        return tuple(o.name for o in self.outputs)

    @property
    def label(self) -> str:
        names = " + ".join(self.output_names)
        suffix = " (mirrored)" if len(self.outputs) > 1 else ""
        return f"{names}{suffix}"

    def identity(self) -> tuple[Any, ...]:
        return (
            self.crtc_id,
            self.gamma_size,
            tuple(sorted(o.identity() for o in self.outputs)),
        )

    def representative(self) -> Output:
        return self.outputs[0]


def unit_key(unit: ControlUnit) -> str:
    """A display's identity for user preferences: output names and EDID hashes only.

    CRTC and output IDs are left out on purpose: they can change after a hotplug or a
    new login (SDD §4), while a monitor on the same connector keeps this key.
    """
    return "+".join(sorted(f"{o.name}:{o.edid_hash}" for o in unit.outputs))


def group_by_crtc(outputs: Iterable[Output]) -> list[ControlUnit]:
    """Group outputs by CRTC; ignore outputs without a usable gamma ramp."""
    by_crtc: dict[int, list[Output]] = {}
    for o in outputs:
        if o.crtc_id <= 0 or o.gamma_size <= 0:
            continue
        by_crtc.setdefault(o.crtc_id, []).append(o)
    units = []
    for crtc_id in sorted(by_crtc):
        outs = sorted(by_crtc[crtc_id], key=lambda o: o.name)
        sizes = {o.gamma_size for o in outs}
        if len(sizes) != 1:  # pragma: no cover - impossible for a real CRTC
            raise BackendError(f"CRTC {crtc_id} reports inconsistent gamma sizes {sizes}")
        units.append(ControlUnit(crtc_id=crtc_id, gamma_size=sizes.pop(), outputs=tuple(outs)))
    return units


def topology_token(outputs: Iterable[Output]) -> str:
    """Stable fingerprint of the CRTC/output/EDID topology."""
    units = group_by_crtc(outputs)
    h = hashlib.sha256(b"chroma-topology-v1:")
    h.update(repr([u.identity() for u in units]).encode())
    return h.hexdigest()[:32]


@dataclass(frozen=True)
class GammaSnapshot:
    """The exact ramp of one CRTC at capture time."""

    crtc_id: int
    output_names: tuple[str, ...]
    ramp: GammaRamp
    unit_identity: tuple[Any, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class Capabilities:
    backend: str
    supported: bool
    reason: str = ""
    mutates_physical_display: bool = False
    session_identity: str = ""
    grayscale: bool = False  # true channel mixing; no backend provides it in 0.1
    details: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "supported": self.supported,
            "reason": self.reason,
            "mutates_physical_display": self.mutates_physical_display,
            "session_identity": self.session_identity,
            "grayscale": self.grayscale,
            "details": [list(d) for d in self.details],
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Capabilities":
        return cls(
            backend=str(d["backend"]),
            supported=bool(d["supported"]),
            reason=str(d.get("reason", "")),
            mutates_physical_display=bool(d.get("mutates_physical_display", False)),
            session_identity=str(d.get("session_identity", "")),
            grayscale=bool(d.get("grayscale", False)),
            details=tuple((str(k), str(v)) for k, v in d.get("details", [])),
        )


def output_to_dict(o: Output) -> dict[str, Any]:
    return {
        "name": o.name,
        "crtc_id": o.crtc_id,
        "gamma_size": o.gamma_size,
        "output_id": o.output_id,
        "edid_hash": o.edid_hash,
        "monitor_name": o.monitor_name,
    }


def output_from_dict(d: Mapping[str, Any]) -> Output:
    return Output(
        name=str(d["name"]),
        crtc_id=int(d["crtc_id"]),
        gamma_size=int(d["gamma_size"]),
        output_id=int(d.get("output_id", 0)),
        edid_hash=str(d.get("edid_hash", "")),
        monitor_name=str(d.get("monitor_name", "")),
    )


def unit_to_dict(u: ControlUnit) -> dict[str, Any]:
    return {
        "crtc_id": u.crtc_id,
        "gamma_size": u.gamma_size,
        "outputs": [output_to_dict(o) for o in u.outputs],
    }


def unit_from_dict(d: Mapping[str, Any]) -> ControlUnit:
    return ControlUnit(
        crtc_id=int(d["crtc_id"]),
        gamma_size=int(d["gamma_size"]),
        outputs=tuple(output_from_dict(o) for o in d["outputs"]),
    )
