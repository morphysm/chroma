"""Application state (Qt-free).

The controller holds what the user chose (preset, strength, dimming), turns it into
``FilterSettings`` and asks the session to apply it. It never computes or writes ramps
itself; the owner session derives them from the captured baselines.

Startup is neutral: no filter until the user picks a palette (SDD §2, A01).

Changes fade over about 300 ms (SDD §2). The controller owns the fade: ``tick()``
applies the next frame, and the UI calls it from a timer while ``view().animating``
is true. Every frame goes through the same owner session (journal, read-back,
rollback). The last frame is always the exact target setting, never a blend. Reset
cancels any fade and restores the baseline in one step.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from chroma.models import (
    ApplyFailed,
    Capabilities,
    ChromaError,
    ControlUnit,
    ExternalChangeDetected,
    PresetUnavailable,
    TopologyChanged,
    ValidationError,
    WatchdogUnavailable,
    unit_from_dict,
)
from chroma.presets import DEFAULT_STRENGTH, get_preset
from chroma.ramps import (
    DIMMING_MAX,
    DIMMING_MIN,
    NEUTRAL,
    STRENGTH_MAX,
    STRENGTH_MIN,
    FilterSettings,
    blend,
    same_output,
)
from chroma.session import (
    READY,
    RECOVERY_REQUIRED,
    SUSPENDED,
    UNSUPPORTED,
    OpenReport,
    SessionAPI,
)

UNAVAILABLE = "watchdog_unavailable"
STARTING = "starting"
CLOSED = "closed"

INFO, WARNING, ERROR = "info", "warning", "error"

TRANSITION_SECONDS = 0.3  # SDD §2: "interpolate transitions over about 300 ms"


@dataclass(frozen=True)
class Selection:
    """What the user chose. ``preset_key`` None means no palette (dimming may still apply)."""

    preset_key: str | None
    strength: float
    dimming: float

    def settings(self) -> FilterSettings:
        if self.preset_key is None:
            return FilterSettings((1.0, 1.0, 1.0), 0.0, self.dimming)
        return get_preset(self.preset_key).settings(self.strength, self.dimming)

    def describe(self) -> str:
        dim = "" if self.dimming >= 1.0 else f", dimmed to {round(self.dimming * 100)}%"
        if self.preset_key is None:
            return f"No palette{dim}" if dim else "Original colours"
        return f"{get_preset(self.preset_key).name} at {round(self.strength * 100)}%{dim}"


@dataclass
class _Fade:
    start: FilterSettings
    target: FilterSettings
    t0: float
    duration: float


def _ease(p: float) -> float:
    return p * p * (3.0 - 2.0 * p)  # smoothstep: gentle start and end, no overshoot


@dataclass
class ViewState:
    """Snapshot handed to the UI after every change."""

    session_state: str
    message: str
    level: str
    capabilities: Capabilities | None
    units: list[ControlUnit]
    preset_key: str | None  # active palette; None = no palette
    strength: float  # last explicitly selected strength
    dimming: float
    can_apply: bool
    animating: bool = False  # a fade is in progress; the UI should call tick()
    recovery: dict[str, Any] | None = None
    actions: list[str] = field(default_factory=list)  # extra actions the UI may offer


class Controller:
    def __init__(
        self,
        session: SessionAPI,
        *,
        start_session: Callable[[], Any] | None = None,
        recovery_runner: Callable[[], dict[str, Any]] | None = None,
        transition_seconds: float = TRANSITION_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.session = session
        self._start_session = start_session
        self._recovery_runner = recovery_runner
        self.session_state = STARTING
        self.capabilities: Capabilities | None = None
        self.units: list[ControlUnit] = []
        self.preset_key: str | None = None
        self.strength = DEFAULT_STRENGTH
        self.dimming = 1.0
        self.message = ""
        self.level = INFO
        self.recovery: dict[str, Any] | None = None
        self._listeners: list[Callable[[ViewState], None]] = []
        self._closed = False
        self.transition_seconds = max(0.0, float(transition_seconds))
        self._clock = clock
        self._fade: _Fade | None = None
        self._shown: FilterSettings = NEUTRAL  # what the display shows now, relative to baseline
        self._committed = Selection(None, self.strength, 1.0)  # last selection fully applied

    # observers ---------------------------------------------------------------

    def subscribe(self, fn: Callable[[ViewState], None]) -> None:
        self._listeners.append(fn)

    def view(self) -> ViewState:
        actions = []
        if self.session_state == SUSPENDED:
            actions.append("resume")
        if self.session_state == RECOVERY_REQUIRED:
            actions += ["retry_recovery", "discard_recovery"]
        return ViewState(
            session_state=self.session_state,
            message=self.message,
            level=self.level,
            capabilities=self.capabilities,
            units=list(self.units),
            preset_key=self.preset_key,
            strength=self.strength,
            dimming=self.dimming,
            can_apply=self.session_state == READY,
            animating=self._fade is not None,
            recovery=self.recovery,
            actions=actions,
        )

    def _notify(self) -> None:
        v = self.view()
        for fn in list(self._listeners):
            fn(v)

    def _say(self, message: str, level: str = INFO) -> None:
        self.message = message
        self.level = level

    # lifecycle ---------------------------------------------------------------

    def start(self) -> ViewState:
        try:
            if self._start_session is not None:
                self._start_session()
            self._adopt(self.session.open())
        except WatchdogUnavailable as exc:
            self.session_state = UNAVAILABLE
            self._say(f"{exc}. Display changes are disabled.", ERROR)
        except ChromaError as exc:
            self.session_state = UNAVAILABLE
            self._say(str(exc), ERROR)
        self._notify()
        return self.view()

    def _adopt(self, rep: OpenReport) -> None:
        self.session_state = rep.state
        if rep.capabilities is not None:
            self.capabilities = rep.capabilities
        self.units = rep.units
        self.recovery = rep.recovery
        level = {READY: INFO, UNSUPPORTED: ERROR}.get(rep.state, WARNING)
        if rep.state == READY and rep.recovery and rep.recovery.get("restored"):
            level = WARNING
        self._say(rep.message, level)

    def _sync(self) -> None:
        """Re-read session state after an error."""
        try:
            st = self.session.status()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
            return
        self.session_state = st["state"]
        self.units = [unit_from_dict(u) for u in st["units"]]

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._fade = None
        try:
            self.session.close(restore=True)
        except ChromaError:
            pass
        self.session_state = CLOSED

    # user actions ------------------------------------------------------------

    @property
    def selection(self) -> Selection:
        return Selection(self.preset_key, self.strength, self.dimming)

    def select_preset(self, key: str) -> bool:
        preset = get_preset(key)
        if not preset.available:
            # A15: explicitly unavailable; never substituted with dimming.
            self._say(
                f"{preset.name} is unavailable: true grayscale needs a channel-mixing backend, "
                "which this version does not have.",
                WARNING,
            )
            self._notify()
            return False
        return self._change(Selection(key, self.strength, self.dimming))

    def set_strength(self, value: float) -> bool:
        value = self._check("strength", value, STRENGTH_MIN, STRENGTH_MAX)
        return self._change(Selection(self.preset_key, value, self.dimming))

    def set_dimming(self, value: float) -> bool:
        """Software dimming of the colour signal (50–100 %). Works with or without a
        palette. Never touches hardware brightness or the backlight."""
        value = self._check("dimming", value, DIMMING_MIN, DIMMING_MAX)
        return self._change(Selection(self.preset_key, self.strength, value))

    @staticmethod
    def _check(name: str, value: float, lo: float, hi: float) -> float:
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise ValidationError(f"{name} must be a number") from None
        if not lo <= v <= hi:
            raise ValidationError(f"{name} {v} outside [{lo}, {hi}]")
        return v

    def _set_selection(self, sel: Selection) -> None:
        self.preset_key, self.strength, self.dimming = sel.preset_key, sel.strength, sel.dimming

    def _change(self, sel: Selection) -> bool:
        try:
            target = sel.settings()
        except (PresetUnavailable, ValidationError) as exc:
            self._say(str(exc), WARNING)
            self._notify()
            return False
        if self._fade is None and same_output(target, self._shown):
            # Nothing on the display changes (e.g. strength while no palette is active).
            self._set_selection(sel)
            self._committed = sel
            self._say(sel.describe(), INFO)
            self._notify()
            return True
        if self.session_state != READY:
            self._say(self.message or "Display changes are not available.", self.level)
            self._notify()
            return False
        self._set_selection(sel)
        self._say(sel.describe(), INFO)
        if self.transition_seconds <= 0.0:
            ok = self._frame(target, final=True)
            self._notify()
            return ok
        # Start (or retarget) a fade from whatever the display shows right now.
        self._fade = _Fade(self._shown, target, self._clock(), self.transition_seconds)
        self._notify()
        return True

    def tick(self) -> bool:
        """Apply the next fade frame. Returns True while the fade continues."""
        fade = self._fade
        if fade is None:
            return False
        p = (self._clock() - fade.t0) / fade.duration
        if p >= 1.0:
            self._fade = None
            self._frame(fade.target, final=True)
            self._notify()
            return False
        frame = blend(fade.start, fade.target, _ease(max(0.0, p)))
        if same_output(frame, self._shown):
            return True
        if not self._frame(frame, final=False):
            self._notify()
            return False
        return True

    def finish_transition(self) -> None:
        """Jump to the end of a running fade (exact target, one write)."""
        if self._fade is not None:
            self._fade.duration = 1e-9
            self._fade.t0 = self._clock() - 1.0
            self.tick()

    def _frame(self, settings: FilterSettings, *, final: bool) -> bool:
        """Apply one frame through the session. On error: stop the fade, explain, and
        leave the controller describing what the display really shows."""
        try:
            self.session.apply_filter(settings)
        except WatchdogUnavailable as exc:
            self._fade = None
            self._on_watchdog_lost(str(exc))
            return False
        except TopologyChanged as exc:
            # The session restored what it could and recaptured (or needs recovery).
            self._fade = None
            self._forget_selection()
            self._sync()
            self._say(str(exc), WARNING)
            return False
        except ExternalChangeDetected as exc:
            self._fade = None
            self._set_selection(self._committed)
            self._sync()
            self._say(str(exc), WARNING)
            return False
        except ApplyFailed as exc:
            # The session rolled back to the previous frame. Go back to the last
            # selection that was fully applied, so the screen matches the UI again.
            self._fade = None
            self._sync()
            self._say(str(exc), ERROR)
            self._fall_back()
            return False
        except ChromaError as exc:
            self._fade = None
            self._set_selection(self._committed)
            self._sync()
            self._say(str(exc), ERROR)
            return False
        self._shown = settings
        if final:
            self._committed = self.selection
        return True

    def _fall_back(self) -> None:
        committed = self._committed
        self._set_selection(committed)
        target = committed.settings()
        if self.session_state != READY:
            return
        if same_output(target, self._shown):
            self._say(self.message + f" Kept: {committed.describe()}.", ERROR)
            return
        try:
            self.session.apply_filter(target)
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
            return
        except ChromaError:
            self._sync()
            self._say(
                self.message + " Returning to the previous setting also failed: press Reset.",
                ERROR,
            )
            return
        self._shown = target
        self._say(self.message + f" Kept: {committed.describe()}.", ERROR)

    def _forget_selection(self) -> None:
        """The display is (or will be) back at its baseline: no palette, no dimming."""
        self._fade = None
        self.preset_key = None
        self.dimming = 1.0
        self._shown = NEUTRAL
        self._committed = Selection(None, self.strength, 1.0)

    def reset(self) -> bool:
        """Immediate restore of the captured baseline. Cancels any fade (SDD §2: Reset
        bypasses transitions)."""
        self._forget_selection()
        if self.session_state == UNAVAILABLE:
            self._run_recovery()
            self._notify()
            return False
        try:
            rep = self.session.restore_all()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
            self._notify()
            return False
        except ChromaError as exc:
            self._sync()
            self._say(f"Reset failed: {exc}. Run `chroma recover` from a terminal.", ERROR)
            self._notify()
            return False
        self._sync()
        if rep.topology_changed and self.session_state == READY:
            self._say("The display configuration changed; original settings restored.", WARNING)
        elif rep.failed or rep.unverifiable:
            self._say(
                "Some displays could not be restored. Run `chroma recover` from a terminal.",
                ERROR,
            )
        elif rep.foreign:
            self._say(
                "Original settings restored where CHROMA still owned the display. Displays "
                "changed by another program were left as they are.",
                WARNING,
            )
        elif self.session_state == SUSPENDED:
            self._say("CHROMA's filters were removed. Filters stay suspended until you choose Resume.", WARNING)
        else:
            self._say("Original display settings restored.", INFO)
        self._notify()
        return not (rep.failed or rep.unverifiable)

    def resume(self) -> None:
        self._session_call(self.session.resume)

    def retry_recovery(self) -> None:
        self._session_call(lambda: self.session.resolve_stale("retry"))

    def discard_recovery(self) -> None:
        """Forget the stale journal without touching the display, then capture the
        current state as baseline."""
        self._session_call(lambda: self.session.resolve_stale("discard"))

    def _session_call(self, fn: Callable[[], OpenReport]) -> None:
        self._fade = None
        try:
            self._adopt(fn())
            self._forget_selection()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
        except ChromaError as exc:
            self._sync()
            self._say(str(exc), ERROR)
        self._notify()

    def heartbeat(self) -> None:
        """Called periodically by the UI. A ping only — never a ramp read or write."""
        if self.session_state in (UNAVAILABLE, CLOSED, STARTING):
            return
        try:
            self.session.ping()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
            self._notify()

    def _on_watchdog_lost(self, reason: str) -> None:
        self.session_state = UNAVAILABLE
        self._forget_selection()
        self._say(f"The watchdog stopped ({reason}). Display changes are disabled.", ERROR)
        self._run_recovery()

    def _run_recovery(self) -> None:
        if self._recovery_runner is None:
            self._say(self.message + " Run `chroma recover` from a terminal.", ERROR)
            return
        res = self._recovery_runner()
        if res.get("ok") and res.get("journal_cleared", False):
            restored = res.get("restored") or []
            extra = " Original display settings were restored." if restored else " No filter was active."
            self._say(f"The watchdog stopped. Display changes are disabled.{extra} Restart CHROMA to continue.", ERROR)
        else:
            self._say(
                "The watchdog stopped and automatic recovery was incomplete: "
                f"{res.get('message', '')} Run `chroma recover` from a terminal.",
                ERROR,
            )
