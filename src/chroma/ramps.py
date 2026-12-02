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


NEUTRAL = FilterSettings((1.0, 1.0, 1.0), 0.0, 1.0)


def channel_factors(settings: FilterSettings) -> tuple[float, float, float]:
    """Per-channel multipliers this setting applies to the baseline."""
    return tuple(  # type: ignore[return-value]
        channel_factor(g, settings.strength, settings.dimming) for g in settings.gains
    )


def same_output(a: FilterSettings, b: FilterSettings) -> bool:
    """True if both settings produce identical ramps from any baseline."""
    return channel_factors(a) == channel_factors(b)


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def blend(a: FilterSettings, b: FilterSettings, t: float) -> FilterSettings:
    """Intermediate setting for a transition from ``a`` (t=0) to ``b`` (t=1).

    Each channel's multiplier moves linearly: factor(t) = (1-t)·factor(a) + t·factor(b),
    so a fade never overshoots or reverses on any channel. The result is expressed as
    strength 1 with gains = factor / dimming. Those gains are a weighted average of the
    two effective gains (1 - s·(1-g)), so they stay within the validated range.

    Callers apply ``a`` and ``b`` themselves at the end points: a blend is only for the
    frames in between, and the final frame is always the exact target setting.
    """
    t = _clamp(float(t), 0.0, 1.0)
    wa = (1.0 - t) * a.dimming
    wb = t * b.dimming
    dim = wa + wb  # >= DIMMING_MIN > 0
    gain_min = min(a.gain_min, b.gain_min)
    ea = [1.0 - a.strength * (1.0 - g) for g in a.gains]
    eb = [1.0 - b.strength * (1.0 - g) for g in b.gains]
    gains = tuple(_clamp((wa * x + wb * y) / dim, gain_min, GAIN_MAX) for x, y in zip(ea, eb))
    return FilterSettings(gains, 1.0, _clamp(dim, DIMMING_MIN, DIMMING_MAX), gain_min=gain_min)  # type: ignore[arg-type]
