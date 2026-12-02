"""Educational copy governance (SDD §11, DECISIONS DC-3).

The packaged copy must match the owner-approved docs/PALETTE_TEXTS.md word for word,
cover every preset, make none of the claims SDD §11 forbids, cite no sources until
they are verified, and never touch a display when loaded. The footer stays verbatim
from the SDD.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from chroma import info
from chroma.presets import BUILTIN_PRESETS

ROOT = Path(__file__).resolve().parent.parent
SDD = ROOT / "CHROMA_SDD.md"
TEXTS = ROOT / "docs" / "PALETTE_TEXTS.md"


def approved(name: str) -> tuple[str, dict[str, str]]:
    """(card subtitle, {part heading: text}) for one palette in PALETTE_TEXTS.md."""
    text = TEXTS.read_text(encoding="utf-8")
    m = re.search(rf"^## {re.escape(name)}\b.*?\n(.*?)(?=^## |^---|\Z)", text, re.M | re.S)
    assert m, f"palette {name!r} not found in PALETTE_TEXTS.md"
    subtitle = re.search(r"^Card subtitle: \*\*(.+?)\*\*", m.group(1), re.M)
    assert subtitle
    return subtitle.group(1), dict(re.findall(r"^- \*\*(.+?):\*\* (.+)$", m.group(1), re.M))


def sdd_footer() -> str:
    text = SDD.read_text(encoding="utf-8")
    m = re.search(r"^Global information footer: (.+)$", text, re.M)
    assert m
    return m.group(1).strip()


@pytest.fixture(scope="module")
def bundle():
    return info.load()


def test_every_preset_has_information(bundle):
    assert set(bundle.palettes) == {p.key for p in BUILTIN_PRESETS}
    for p in BUILTIN_PRESETS:
        assert bundle.palettes[p.key].category == p.category


@pytest.mark.parametrize("preset", BUILTIN_PRESETS, ids=lambda p: p.key)
def test_copy_is_verbatim_from_approved_texts(bundle, preset):
    entry = bundle.palettes[preset.key]
    subtitle, parts = approved(preset.name)
    assert preset.category == subtitle
    what = "What it does" if preset.available else "What it would do"
    expected = {what: entry.what, "Why people choose it": entry.why}
    if entry.tip:
        expected["Tip"] = entry.tip
    if entry.availability:
        expected["Not available yet"] = entry.availability
    assert parts == expected


FORBIDDEN = re.compile(
    r"\b(cure[sd]?|treat(s|ed|ment)?|prevent(s|ed|ion)?|heal(s|ing)?|therap\w*|relie(f|ves?)|"
    r"melatonin|hormone\w*|guarantee\w*|kelvin|\d+\s?K\b|prescri\w*|diagnos\w*)",
    re.I,
)


@pytest.mark.parametrize("preset", BUILTIN_PRESETS, ids=lambda p: p.key)
def test_no_forbidden_claims(bundle, preset):
    # SDD §11 / §3: no prevention, treatment, hormone or sleep promises, no Kelvin labels.
    e = bundle.palettes[preset.key]
    for text in (preset.category, e.what, e.why, e.tip or "", e.availability or ""):
        assert not FORBIDDEN.search(text), text


def test_footer_is_verbatim_from_sdd(bundle):
    assert bundle.footer == sdd_footer()


def test_no_unverified_sources(bundle):
    # SDD §11: no invented citations; references are verified before release.
    assert bundle.review_status == "draft"
    assert all(e.sources == () for e in bundle.palettes.values())


def test_only_unavailable_palettes_carry_an_availability_note(bundle):
    for p in BUILTIN_PRESETS:
        assert (bundle.palettes[p.key].availability is not None) == (not p.available)


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d.update(schema_version=1), "schema"),
        (lambda d: d.pop("palettes"), "palettes"),
        (lambda d: d["palettes"]["amber"].update(what=""), "what"),
        (lambda d: d["palettes"]["amber"].update(why=7), "why"),
        (lambda d: d["palettes"]["amber"].update(tip=""), "tip"),
        (lambda d: d["palettes"]["amber"].update(sources="x"), "sources"),
        (lambda d: d.update(footer="x" * 5000), "footer"),
    ],
)
def test_invalid_files_are_rejected(mutate, needle):
    raw = info.resources.files("chroma").joinpath("resources/palette_info.json").read_bytes()
    doc = json.loads(raw)
    mutate(doc)
    with pytest.raises(info.InfoUnavailable, match=needle):
        info.parse(json.dumps(doc).encode())


def test_garbage_and_oversize_rejected():
    with pytest.raises(info.InfoUnavailable):
        info.parse(b"\xff\xfe not json")
    with pytest.raises(info.InfoUnavailable):
        info.parse(b" " * (info.MAX_BYTES + 1))
