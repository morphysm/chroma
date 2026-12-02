"""Colour mathematics (SDD §4).

    R_c[i] = round(clamp(B_c[i] * ((1-s) + s*g_c) * d, 0, 65535))

Always computed from the captured baseline B, never from a previously filtered ramp,
so there is no cumulative drift. Gains and dimming never exceed 1, so no channel is
amplified above baseline.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from chroma.models import MAX_CHANNEL, GammaRamp, ValidationError

STRENGTH_MIN = 0.0
STRENGTH_MAX = 1.0
DIMMING_MIN = 0.50  # never permit a black output through software dimming
DIMMING_MAX = 1.0
GAIN_MIN_BUILTIN = 0.05  # Deep Red blue gain
GAIN_MIN_CUSTOM = 0.10
GAIN_MAX = 1.0


def _check_unit(name: str, value: float, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{name} must be a number, got {value!r}")
    v = float(value)
    if not math.isfinite(v) or v < lo or v > hi:
        raise ValidationError(f"{name} {value!r} outside [{lo}, {hi}]")
    return v


@dataclass(frozen=True)
class FilterSettings:
    gains: tuple[float, float, float]
    strength: float
    dimming: float = 1.0
    gain_min: float = GAIN_MIN_BUILTIN

    def __post_init__(self) -> None:
        if len(self.gains) != 3:
            raise ValidationError(f"expected 3 gains, got {len(self.gains)}")
        gains = tuple(
            _check_unit(f"{c} gain", g, self.gain_min, GAIN_MAX)
            for c, g in zip(("red", "green", "blue"), self.gains)
        )
        object.__setattr__(self, "gains", gains)
        object.__setattr__(
            self, "strength", _check_unit("strength", self.strength, STRENGTH_MIN, STRENGTH_MAX)
        )
        object.__setattr__(
            self, "dimming", _check_unit("dimming", self.dimming, DIMMING_MIN, DIMMING_MAX)
        )

    @property
    def is_neutral(self) -> bool:
        return self.dimming == 1.0 and (
            self.strength == 0.0 or all(g == 1.0 for g in self.gains)
        )

    def to_dict(self) -> dict:
        return {
            "gains": list(self.gains),
            "strength": self.strength,
            "dimming": self.dimming,
            "gain_min": self.gain_min,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "FilterSettings":
        gain_min = float(d.get("gain_min", GAIN_MIN_BUILTIN))
        if gain_min < GAIN_MIN_BUILTIN:
            raise ValidationError(f"gain_min {gain_min} below {GAIN_MIN_BUILTIN}")
        return cls(
            gains=tuple(d["gains"]),  # type: ignore[arg-type]
            strength=d["strength"],
            dimming=d.get("dimming", 1.0),
            gain_min=gain_min,
        )


def channel_factor(gain: float, strength: float, dimming: float) -> float:
    """((1-s) + s*g) * d, written as (1 - s*(1-g)) * d.

    Algebraically identical to the SDD form; this form evaluates to exactly 1.0 when
    s == 0 or g == 1, so neutral settings reproduce the baseline bit-exactly.
    """
    return (1.0 - strength * (1.0 - gain)) * dimming


def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def _scale_channel(values: tuple[int, ...], k: float) -> tuple[int, ...]:
    out = []
    for b in values:
        x = b * k
        if x < 0.0:
            x = 0.0
        elif x > MAX_CHANNEL:
            x = float(MAX_CHANNEL)
        out.append(_round_half_up(x))
    return tuple(out)


def compute_ramp(baseline: GammaRamp, settings: FilterSettings) -> GammaRamp:
    """Filtered ramp for one CRTC, derived from its captured baseline."""
    if not isinstance(baseline, GammaRamp):
        raise ValidationError("baseline must be a GammaRamp")
    s, d = settings.strength, settings.dimming
    ks = [channel_factor(g, s, d) for g in settings.gains]
    return GammaRamp(
        _scale_channel(baseline.red, ks[0]),
        _scale_channel(baseline.green, ks[1]),
        _scale_channel(baseline.blue, ks[2]),
    )
