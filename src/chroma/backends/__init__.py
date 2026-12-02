"""Backend construction. Imports are lazy so the mock never loads libX11."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from chroma.backends.base import ColorBackend
from chroma.models import ValidationError

BACKEND_NAMES = ("mock", "x11")


@dataclass(frozen=True)
class BackendSpec:
    """Serialisable recipe so the watchdog process can build the same backend."""

    name: str = "mock"
    mock_state: str | None = None  # file-backed mock display shared between processes
    display: str | None = None  # X11 display name; None = $DISPLAY

    def __post_init__(self) -> None:
        if self.name not in BACKEND_NAMES:
            raise ValidationError(f"unknown backend {self.name!r}; choose from {BACKEND_NAMES}")

    def to_args(self) -> list[str]:
        args = ["--backend", self.name]
        if self.mock_state:
            args += ["--mock-state", self.mock_state]
        if self.display:
            args += ["--display", self.display]
        return args


def create_backend(spec: BackendSpec) -> ColorBackend:
    if spec.name == "mock":
        from chroma.backends.mock import MockBackend

        return MockBackend(Path(spec.mock_state) if spec.mock_state else None)
    if spec.name == "x11":
        from chroma.backends.x11 import X11Backend

        return X11Backend(display_name=spec.display)
    raise ValidationError(f"unknown backend {spec.name!r}")  # pragma: no cover
