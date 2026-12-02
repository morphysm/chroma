"""Educational palette information (SDD §3, §11).

The copy lives in ``resources/palette_info.json``, separate from code. It is read-only
reference text: loading or showing it never touches the display (A10). The text is
taken verbatim from ``docs/PALETTE_TEXTS.md``, approved by the owner (DECISIONS DC-3);
``tests/test_info.py`` enforces that, so any wording change goes through that document
first. Each palette has: what it does, why people choose it, an optional tip, and an
availability note for palettes this version cannot apply.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from types import MappingProxyType
from typing import Any, Mapping

from chroma.models import ChromaError

SCHEMA_VERSION = 2
MAX_BYTES = 256 * 1024
_TEXT_MAX = 2000


class InfoUnavailable(ChromaError):
    """The packaged palette information is missing or invalid."""


@dataclass(frozen=True)
class PaletteInfo:
    key: str
    category: str
    what: str
    why: str
    tip: str | None
    availability: str | None
    sources: tuple[str, ...]


@dataclass(frozen=True)
class InfoBundle:
    footer: str
    review_status: str
    review_note: str
    palettes: Mapping[str, PaletteInfo]


def _text(d: Mapping[str, Any], key: str, where: str, *, optional: bool = False) -> str | None:
    v = d.get(key)
    if v is None and optional:
        return None
    if not isinstance(v, str) or not v.strip() or len(v) > _TEXT_MAX:
        raise InfoUnavailable(f"{where}.{key}: expected non-empty text (≤ {_TEXT_MAX} chars)")
    return v


def parse(raw: bytes) -> InfoBundle:
    if len(raw) > MAX_BYTES:
        raise InfoUnavailable("palette information file is too large")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InfoUnavailable(f"palette information is not valid JSON: {exc}") from None
    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA_VERSION:
        raise InfoUnavailable("palette information has an unknown schema version")
    review = doc.get("review")
    palettes = doc.get("palettes")
    if not isinstance(review, dict) or not isinstance(palettes, dict):
        raise InfoUnavailable("palette information is missing 'review' or 'palettes'")
    out: dict[str, PaletteInfo] = {}
    for key, entry in palettes.items():
        where = f"palettes.{key}"
        if not isinstance(entry, dict):
            raise InfoUnavailable(f"{where}: expected an object")
        sources = entry.get("sources", [])
        if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
            raise InfoUnavailable(f"{where}.sources: expected a list of text")
        out[key] = PaletteInfo(
            key=key,
            category=_text(entry, "category", where),  # type: ignore[arg-type]
            what=_text(entry, "what", where),  # type: ignore[arg-type]
            why=_text(entry, "why", where),  # type: ignore[arg-type]
            tip=_text(entry, "tip", where, optional=True),
            availability=_text(entry, "availability", where, optional=True),
            sources=tuple(sources),
        )
    return InfoBundle(
        footer=_text(doc, "footer", "info"),  # type: ignore[arg-type]
        review_status=_text(review, "status", "review"),  # type: ignore[arg-type]
        review_note=_text(review, "note", "review"),  # type: ignore[arg-type]
        palettes=MappingProxyType(out),
    )


@lru_cache(maxsize=1)
def load() -> InfoBundle:
    """The packaged palette information. Raises InfoUnavailable if it is unusable."""
    try:
        raw = resources.files("chroma").joinpath("resources/palette_info.json").read_bytes()
    except OSError as exc:
        raise InfoUnavailable(f"palette information file not found: {exc}") from None
    return parse(raw)
