"""Ramp mathematics, validation and presets (A02, A03, A11-gains, A15)."""

from __future__ import annotations

import math
import random

import pytest

from chroma.backends.mock import calibrated_ramp
from chroma.models import GammaRamp, PresetUnavailable, ValidationError
from chroma.presets import BUILTIN_PRESETS, DEFAULT_STRENGTH, PRESETS, get_preset
from chroma.ramps import (
    DIMMING_MIN,
    GAIN_MIN_CUSTOM,
    FilterSettings,
    channel_factor,
    compute_ramp,
)

RNG = random.Random(20261202)


def random_monotonic(size: int) -> GammaRamp:
    chans = []
    for _ in range(3):
        vals = sorted(RNG.randint(0, 65535) for _ in range(size))
        chans.append(tuple(vals))
    return GammaRamp(*chans)


def random_any(size: int) -> GammaRamp:
    return GammaRamp(*(tuple(RNG.randint(0, 65535) for _ in range(size)) for _ in range(3)))


BASELINES = [
    GammaRamp.linear(256),
    GammaRamp.linear(1024),
    calibrated_ramp(1024),
    calibrated_ramp(4096),
    random_monotonic(256),
    random_any(257),
    GammaRamp.linear(2),
]


def sdd_formula(b: int, s: float, g: float, d: float) -> int:
    """Literal SDD §4 formula with round-half-up."""
    x = b * ((1 - s) + s * g) * d
    x = min(max(x, 0.0), 65535.0)
    return int(math.floor(x + 0.5))


@pytest.mark.parametrize("base", BASELINES, ids=lambda b: f"size{b.size}")
@pytest.mark.parametrize("preset", [p for p in BUILTIN_PRESETS if p.available], ids=lambda p: p.key)
def test_a02_strength_zero_is_exact_baseline(base, preset):
    out = compute_ramp(base, preset.settings(0.0, 1.0))
    assert out == base
    assert out.to_bytes() == base.to_bytes()


@pytest.mark.parametrize("base", BASELINES, ids=lambda b: f"size{b.size}")
def test_daylight_any_strength_is_exact_baseline(base):
    for s in (0.0, 0.1, 0.35, 0.5, 0.77, 1.0):
        assert compute_ramp(base, get_preset("daylight").settings(s)) == base


def test_channel_factor_exactly_one_when_neutral():
    for g in (0.05, 0.1, 0.33, 0.72, 1.0):
        assert channel_factor(g, 0.0, 1.0) == 1.0
    for s in [i / 100 for i in range(101)]:
        assert channel_factor(1.0, s, 1.0) == 1.0


@pytest.mark.parametrize("base", BASELINES[:4], ids=lambda b: f"size{b.size}")
def test_matches_sdd_formula(base):
    for _ in range(25):
        gains = tuple(RNG.uniform(0.05, 1.0) for _ in range(3))
        s = RNG.random()
        d = RNG.uniform(DIMMING_MIN, 1.0)
        out = compute_ramp(base, FilterSettings(gains, s, d))
        for ch_out, ch_in, g in zip(out.channels(), base.channels(), gains):
            for i in range(0, base.size, max(1, base.size // 64)):
                # The implementation's algebraically equal form may differ from the
                # literal form by floating-point rounding only at exact .5 ties.
                assert abs(ch_out[i] - sdd_formula(ch_in[i], s, g, d)) <= 1


def test_known_values_amber_full_strength():
    base = GammaRamp((0, 32768, 65535), (0, 32768, 65535), (0, 32768, 65535))
    out = compute_ramp(base, get_preset("amber").settings(1.0))
    assert out.red == (0, 32768, 65535)
    assert out.green == (0, round(32768 * 0.65), sdd_formula(65535, 1, 0.65, 1))
    assert out.blue == (0, sdd_formula(32768, 1, 0.20, 1), sdd_formula(65535, 1, 0.20, 1))


@pytest.mark.parametrize("base", BASELINES, ids=lambda b: f"size{b.size}")
def test_no_amplification_above_baseline(base):
    for p in (p for p in BUILTIN_PRESETS if p.available):
        for s in (0.2, 0.35, 1.0):
            for d in (0.5, 0.8, 1.0):
                out = compute_ramp(base, p.settings(s, d))
                for co, cb in zip(out.channels(), base.channels()):
                    assert all(o <= b for o, b in zip(co, cb))


def test_monotonicity_preserved():
    for _ in range(30):
        base = random_monotonic(RNG.choice([2, 16, 256, 1024]))
        assert base.is_monotonic()
        gains = tuple(RNG.uniform(0.05, 1.0) for _ in range(3))
        out = compute_ramp(base, FilterSettings(gains, RNG.random(), RNG.uniform(0.5, 1.0)))
        assert out.is_monotonic()


def test_a03_no_cumulative_drift_100_changes():
    base = calibrated_ramp(1024)
    presets = [p for p in BUILTIN_PRESETS if p.available]
    last = None
    for _ in range(100):
        p = RNG.choice(presets)
        st = p.settings(RNG.random(), RNG.uniform(0.5, 1.0))
        last = (st, compute_ramp(base, st))
    st, ramp = last
    assert compute_ramp(base, st) == ramp  # deterministic, independent of history
    assert compute_ramp(base, get_preset("amber").settings(0.0)) == base


def test_dimming_never_black():
    base = GammaRamp.linear(256)
    out = compute_ramp(base, FilterSettings((1.0, 1.0, 1.0), 0.0, DIMMING_MIN))
    assert max(out.red) >= 32767


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(gains=(1.0, 1.0, 1.01), strength=0.5),
        dict(gains=(1.0, 1.0, 0.04), strength=0.5),
        dict(gains=(1.0, 1.0), strength=0.5),
        dict(gains=(1.0, 1.0, float("nan")), strength=0.5),
        dict(gains=(1.0, 1.0, 1.0), strength=-0.01),
        dict(gains=(1.0, 1.0, 1.0), strength=1.01),
        dict(gains=(1.0, 1.0, 1.0), strength=float("inf")),
        dict(gains=(1.0, 1.0, 1.0), strength=True),
        dict(gains=(1.0, 1.0, 1.0), strength=0.5, dimming=0.49),
        dict(gains=(1.0, 1.0, 1.0), strength=0.5, dimming=0.0),
        dict(gains=(1.0, 1.0, 1.0), strength=0.5, dimming=1.2),
        dict(gains=("1", 1.0, 1.0), strength=0.5),
    ],
)
def test_a11_invalid_filter_values_rejected(kwargs):
    with pytest.raises(ValidationError):
        FilterSettings(**kwargs)


def test_custom_gain_floor():
    FilterSettings((1.0, 0.10, 0.10), 1.0, gain_min=GAIN_MIN_CUSTOM)
    with pytest.raises(ValidationError):
        FilterSettings((1.0, 0.10, 0.05), 1.0, gain_min=GAIN_MIN_CUSTOM)
    with pytest.raises(ValidationError):
        FilterSettings.from_dict({"gains": [1, 1, 1], "strength": 0.5, "gain_min": 0.0})


@pytest.mark.parametrize(
    "chans",
    [
        ((0, 1), (0, 1), (0,)),
        ((0, 65536), (0, 1), (0, 1)),
        ((0, -1), (0, 1), (0, 1)),
        ((0, 1.0), (0, 1), (0, 1)),
        ((0, True), (0, 1), (0, 1)),
        ((), (), ()),
    ],
)
def test_invalid_ramps_rejected(chans):
    with pytest.raises(ValidationError):
        GammaRamp(*chans)


def test_ramp_bytes_roundtrip_and_fingerprint():
    r = calibrated_ramp(1024)
    assert GammaRamp.from_bytes(r.to_bytes(), r.size) == r
    assert len(r.to_bytes()) == 6 * 1024
    red = list(r.red)
    red[500] += 1
    r2 = GammaRamp(tuple(red), r.green, r.blue)
    assert r2.fingerprint() != r.fingerprint()
    with pytest.raises(ValidationError):
        GammaRamp.from_bytes(r.to_bytes()[:-2], r.size)


def test_presets_table_matches_sdd():
    expected = {
        "daylight": (1.00, 1.00, 1.00),
        "warm_ivory": (1.00, 0.91, 0.72),
        "amber": (1.00, 0.65, 0.20),
        "deep_red": (1.00, 0.10, 0.05),
        "forest_green": (0.55, 1.00, 0.55),
        "ocean_blue": (0.60, 0.78, 1.00),
        "violet": (0.85, 0.52, 1.00),
        "monochrome": None,
    }
    assert {p.key: p.gains for p in BUILTIN_PRESETS} == expected
    assert len(BUILTIN_PRESETS) == 8
    assert DEFAULT_STRENGTH == 0.35


def test_builtins_immutable():
    with pytest.raises(TypeError):
        PRESETS["amber"] = None  # type: ignore[index]
    with pytest.raises(AttributeError):
        get_preset("amber").gains = (1, 1, 1)  # type: ignore[misc]


def test_a15_monochrome_unavailable_not_substituted():
    mono = get_preset("monochrome")
    assert not mono.available
    with pytest.raises(PresetUnavailable):
        mono.settings(0.5)
    with pytest.raises(ValidationError):
        get_preset("nope")


# --- transitions (milestone 0.2) -------------------------------------------------

from chroma.ramps import NEUTRAL, blend, channel_factors, same_output  # noqa: E402

_ENDPOINTS = [NEUTRAL] + [
    p.settings(s, d)
    for p in BUILTIN_PRESETS
    if p.available
    for s in (0.0, 0.35, 1.0)
    for d in (0.5, 0.8, 1.0)
]


def test_blend_moves_each_channel_linearly_without_overshoot():
    pairs = [(a, b) for a in _ENDPOINTS[::5] for b in _ENDPOINTS[::7]]
    for a, b in pairs:
        fa, fb = channel_factors(a), channel_factors(b)
        prev = list(fa)
        for i in range(1, 20):
            t = i / 20
            f = channel_factors(blend(a, b, t))
            for c in range(3):
                assert f[c] == pytest.approx((1 - t) * fa[c] + t * fb[c], abs=1e-12)
                lo, hi = min(fa[c], fb[c]), max(fa[c], fb[c])
                assert lo - 1e-12 <= f[c] <= hi + 1e-12
                # monotone in t: never reverses direction
                assert (f[c] - prev[c]) * (fb[c] - fa[c]) >= -1e-12
                prev[c] = f[c]


def test_blend_stays_valid_at_extremes():
    deep_red_dim = get_preset("deep_red").settings(1.0, 0.5)  # factor 0.025 on blue
    for t in (0.0, 1e-9, 0.25, 0.5, 0.999999, 1.0, -3, 7):
        s = blend(deep_red_dim, NEUTRAL, t)
        assert 0.5 <= s.dimming <= 1.0 and all(0.05 <= g <= 1.0 for g in s.gains)
        s = blend(NEUTRAL, deep_red_dim, t)
        assert 0.5 <= s.dimming <= 1.0 and all(0.05 <= g <= 1.0 for g in s.gains)


def test_blend_frames_are_monotonic_ramps():
    base = calibrated_ramp(1024)
    assert base.is_monotonic()
    for t in (0.1, 0.5, 0.9):
        assert compute_ramp(base, blend(NEUTRAL, get_preset("amber").settings(0.8, 0.6), t)).is_monotonic()


def test_same_output():
    assert same_output(NEUTRAL, get_preset("daylight").settings(0.35))
    assert same_output(NEUTRAL, get_preset("amber").settings(0.0))
    assert not same_output(NEUTRAL, get_preset("amber").settings(0.01))
