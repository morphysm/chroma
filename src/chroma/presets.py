"""Built-in palettes (SDD §3). Immutable.

RGB gains are illustrative engineering values relative to the captured baseline —
not measured spectral output, not Kelvin values, not prescriptions.
Educational copy lives separately in resources/palette_info.json (see chroma.info).
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from chroma.models import PresetUnavailable, ValidationError
from chroma.ramps import GAIN_MIN_BUILTIN, FilterSettings

DEFAULT_STRENGTH = 0.35  # initial suggestion (SDD §2)


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    swatch: str  # representative, not a calibrated light sample
    gains: tuple[float, float, float] | None  # None: not expressible as RGB gains
    category: str

    @property
    def available(self) -> bool:
        return self.gains is not None

    def settings(self, strength: float, dimming: float = 1.0) -> FilterSettings:
        if self.gains is None:
            raise PresetUnavailable(
                f"{self.name} needs a channel-mixing backend, which is not available. "
                "It is not substituted with dimming.",
                {"preset": self.key},
            )
        return FilterSettings(self.gains, strength, dimming, gain_min=GAIN_MIN_BUILTIN)


BUILTIN_PRESETS: tuple[Preset, ...] = (
    Preset("daylight", "Daylight", "#E5EFFF", (1.00, 1.00, 1.00), "Neutral reference"),
    Preset("warm_ivory", "Warm Ivory", "#F3E2BE", (1.00, 0.91, 0.72), "Visual comfort"),
    Preset("amber", "Amber", "#E6A14C", (1.00, 0.65, 0.20), "Circadian research"),
    Preset("deep_red", "Deep Red", "#A82E30", (1.00, 0.10, 0.05), "Visual physiology"),
    Preset("forest_green", "Forest Green", "#76A17B", (0.55, 1.00, 0.55), "Experimental research"),
    Preset(
        "ocean_blue",
        "Ocean Blue",
        "#6896C4",
        (0.60, 0.78, 1.00),
        "Light physiology / subjective associations",
    ),
    Preset("violet", "Violet", "#9679B4", (0.85, 0.52, 1.00), "Traditional associations"),
    Preset("monochrome", "Monochrome", "#999999", None, "Personal preference"),
)

PRESETS = MappingProxyType({p.key: p for p in BUILTIN_PRESETS})


def get_preset(key: str) -> Preset:
    try:
        return PRESETS[key]
    except KeyError:
        raise ValidationError(f"unknown preset {key!r}") from None
