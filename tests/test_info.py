"""Educational copy governance (SDD §3, §11).

The packaged copy must match the SDD word for word, cover every preset, cite no
sources until they are verified, and never touch a display when loaded.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from chroma import info
from chroma.presets import BUILTIN_PRESETS

SDD = Path(__file__).resolve().parent.parent / "CHROMA_SDD.md"


def sdd_section(name: str) -> str:
    text = SDD.read_text(encoding="utf-8")
    m = re.search(rf"^### {re.escape(name)}\n(.+?)\n\n", text, re.M | re.S)
    assert m, f"section {name!r} not found in SDD"
    return m.group(1).strip()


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
def test_copy_is_verbatim_from_sdd(bundle, preset):
    entry = bundle.palettes[preset.key]
    shown = f"{entry.description} {entry.limitations}"
    sdd = sdd_section(preset.name)
    if preset.available:
        assert shown == sdd
    else:
        # Monochrome: the SDD paragraph continues with implementation instructions,
        # which are replaced in the UI by the availability note.
        assert sdd.startswith(shown)
        assert entry.availability and "never replaced by dimming" in entry.availability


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
        (lambda d: d.update(schema_version=2), "schema"),
        (lambda d: d.pop("palettes"), "palettes"),
        (lambda d: d["palettes"]["amber"].update(description=""), "description"),
        (lambda d: d["palettes"]["amber"].update(limitations=7), "limitations"),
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
