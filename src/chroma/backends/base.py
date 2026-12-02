"""Typed backend interface (SDD §4).

Backends are mechanical: they read and write ramps. All safety policy — journal before
mutation, ownership checks, rollback, verification — lives in ``chroma.session``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from chroma.models import Capabilities, GammaRamp, GammaSnapshot, Output


@runtime_checkable
class ColorBackend(Protocol):
    name: str

    def probe(self) -> Capabilities:
        """Check the session can be controlled. Must not mutate anything."""
        ...

    def enumerate_outputs(self) -> list[Output]:
        """Connected outputs with an active CRTC. Must not mutate anything."""
        ...

    def capture(self, output: Output) -> GammaSnapshot:
        """Read the exact current ramp of the output's CRTC."""
        ...

    def apply(self, output: Output, ramp: GammaRamp) -> None:
        """Write a ramp to the output's CRTC. Raises on any detected error."""
        ...

    def restore(self, snapshot: GammaSnapshot) -> None:
        """Write a snapshot's ramp back to its CRTC (size-checked)."""
        ...

    def close(self) -> None:
        ...
