"""Application state (Qt-free).

The controller holds what the user chose (palette, intensity, dimming, display), turns
it into per-display ``FilterSettings`` and asks the session to apply them. It never
computes or writes ramps itself; the owner session derives them from the captured
baselines.

Startup restores how the user left CHROMA: the last palette, intensity, dimming and
display choice (owner decision DC-2). The first start, and any start after Reset, is
neutral (SDD §2, A01).

Changes fade over about 300 ms (SDD §2). The controller owns the fade: ``tick()``
applies the next frame, and the UI calls it from a timer while ``view().animating``
is true. Every frame goes through the same owner session (journal, read-back,
rollback). The last frame is always the exact target setting, never a blend. Reset
cancels any fade and restores the baseline in one step.

Display changes the watchdog handles on its own (hotplug) are noticed through the
heartbeat: ``ping`` returns the display epoch, and a new epoch triggers a refresh.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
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
    unit_key,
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
from chroma.settings import ALL_DISPLAYS, Settings, SettingsError, SettingsStore

UNAVAILABLE = "watchdog_unavailable"
STARTING = "starting"
CLOSED = "closed"

INFO, WARNING, ERROR = "info", "warning", "error"

TRANSITION_SECONDS = 0.3  # SDD §2: "interpolate transitions over about 300 ms"

Shown = dict[int, FilterSettings]  # per CRTC: what the display shows, relative to baseline


@dataclass(frozen=True)
class Selection:
    """What the user chose. ``preset_key`` None means no palette (dimming may still
    apply). ``display`` is ``"all"`` or one display's key (see ``models.unit_key``)."""

    preset_key: str | None
    strength: float
    dimming: float
    display: str = ALL_DISPLAYS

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
    start: Shown
    target: Shown
    t0: float
    duration: float


def _ease(p: float) -> float:
    return p * p * (3.0 - 2.0 * p)  # smoothstep: gentle start and end, no overshoot


def _same(a: Shown, b: Shown) -> bool:
    return a.keys() == b.keys() and all(same_output(a[c], b[c]) for c in a)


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
    displays: list[tuple[str, str]] = field(default_factory=list)  # (key, label)
    display: str = ALL_DISPLAYS


class Controller:
    def __init__(
        self,
        session: SessionAPI,
        *,
        start_session: Callable[[], Any] | None = None,
        recovery_runner: Callable[[], dict[str, Any]] | None = None,
        transition_seconds: float = TRANSITION_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        settings_store: SettingsStore | None = None,
    ):
        self.session = session
        self._start_session = start_session
        self._recovery_runner = recovery_runner
        self._store = settings_store
        self._settings = Settings()
        self.session_state = STARTING
        self.capabilities: Capabilities | None = None
        self.units: list[ControlUnit] = []
        self.preset_key: str | None = None
        self.strength = DEFAULT_STRENGTH
        self.dimming = 1.0
        self.display = ALL_DISPLAYS
        self.message = ""
        self.level = INFO
        self.recovery: dict[str, Any] | None = None
        self._listeners: list[Callable[[ViewState], None]] = []
        self._closed = False
        self.transition_seconds = max(0.0, float(transition_seconds))
        self._clock = clock
        self._fade: _Fade | None = None
        self._shown: Shown = {}
        self._committed = Selection(None, self.strength, 1.0)  # last selection fully applied
        self._epoch = 0  # display epoch the controller's targets are computed for
        self._reapplying = False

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
            can_apply=self.session_state == READY and bool(self.units),
            animating=self._fade is not None,
            recovery=self.recovery,
            actions=actions,
            displays=self.display_choices(),
            display=self.display,
        )

    def _notify(self) -> None:
        v = self.view()
        for fn in list(self._listeners):
            fn(v)

    def _say(self, message: str, level: str = INFO) -> None:
        self.message = message
        self.level = level

    def display_choices(self) -> list[tuple[str, str]]:
        return [(unit_key(u), u.label) for u in self.units]

    # lifecycle ---------------------------------------------------------------

    def start(self) -> ViewState:
        problems = self._load_settings()
        try:
            if self._start_session is not None:
                self._start_session()
            self._adopt(self.session.open())
            if self.session_state == READY:
                self._sync()
                self._check_display_choice()
        except WatchdogUnavailable as exc:
            self.session_state = UNAVAILABLE
            self._say(f"{exc}. Display changes are disabled.", ERROR)
        except ChromaError as exc:
            self.session_state = UNAVAILABLE
            self._say(str(exc), ERROR)
        if problems:
            note = "Settings: " + "; ".join(problems) + "."
            self._say(f"{self.message} {note}".strip(), WARNING if self.level == INFO else self.level)
        self._notify()
        s = self._settings
        if self.session_state == READY and s.restore_last_filter_on_start and (
            s.last_preset or s.dimming < 1.0
        ):
            # DC-2: start the way the user left it (Reset before closing → neutral).
            sel = Selection(s.last_preset, s.strength, s.dimming, self.display)
            if self._change(sel) and self.level == INFO:
                self._say(f"{sel.describe()} — restored from last time.", INFO)
                self._notify()
        return self.view()

    def _adopt(self, rep: OpenReport) -> None:
        self.session_state = rep.state
        if rep.capabilities is not None:
            self.capabilities = rep.capabilities
        self.units = rep.units
        self.recovery = rep.recovery
        self._shown = self._neutral()
        level = {READY: INFO, UNSUPPORTED: ERROR}.get(rep.state, WARNING)
        if rep.state == READY and rep.recovery and rep.recovery.get("restored"):
            level = WARNING
        self._say(rep.message, level)

    def _sync(self) -> bool:
        """Re-read session state (after an error, or to learn the display epoch)."""
        try:
            st = self.session.status()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
            return False
        self._read_status(st)
        return True

    def _read_status(self, st: dict[str, Any]) -> None:
        self.session_state = st["state"]
        self.units = [unit_from_dict(u) for u in st["units"]]
        self._epoch = int(st.get("epoch", self._epoch))
        self._shown = {u.crtc_id: self._shown.get(u.crtc_id, NEUTRAL) for u in self.units}

    def _neutral(self) -> Shown:
        return {u.crtc_id: NEUTRAL for u in self.units}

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

    # settings ----------------------------------------------------------------

    def _load_settings(self) -> tuple[str, ...]:
        if self._store is None:
            return ()
        res = self._store.load()
        self._settings = res.settings
        self.strength = res.settings.strength
        self.display = res.settings.display
        self._committed = Selection(None, self.strength, 1.0, self.display)
        return res.problems

    def _save(self) -> None:
        """Remember the user's last complete choice. Only called after a user action
        succeeded; crashes, hotplug and recovery are not user choices."""
        if self._store is None:
            return
        c = self._committed
        new = self._settings.with_(
            last_preset=c.preset_key, strength=c.strength, dimming=c.dimming, display=c.display
        )
        try:
            self._store.save(new)
            self._settings = new
        except SettingsError as exc:
            self._say(f"{self.message} (Settings were not saved: {exc})".strip(), WARNING)

    def _check_display_choice(self) -> None:
        if self.display != ALL_DISPLAYS and self.display not in {k for k, _ in self.display_choices()}:
            self.display = ALL_DISPLAYS
            self._committed = replace(self._committed, display=ALL_DISPLAYS)

    # user actions ------------------------------------------------------------

    @property
    def selection(self) -> Selection:
        return Selection(self.preset_key, self.strength, self.dimming, self.display)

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
        return self._change(replace(self.selection, preset_key=key))

    def set_strength(self, value: float) -> bool:
        value = self._check("strength", value, STRENGTH_MIN, STRENGTH_MAX)
        return self._change(replace(self.selection, strength=value))

    def set_dimming(self, value: float) -> bool:
        """Software dimming of the colour signal (50–100 %). Works with or without a
        palette. Never touches hardware brightness or the backlight."""
        value = self._check("dimming", value, DIMMING_MIN, DIMMING_MAX)
        return self._change(replace(self.selection, dimming=value))

    def set_display(self, key: str) -> bool:
        """Apply the filter to every display ("all") or to one display only."""
        if key != ALL_DISPLAYS and key not in {k for k, _ in self.display_choices()}:
            raise ValidationError(f"unknown display {key!r}")
        return self._change(replace(self.selection, display=key))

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
        self.preset_key, self.strength, self.dimming, self.display = (
            sel.preset_key, sel.strength, sel.dimming, sel.display,
        )

    def _targets(self, sel: Selection) -> Shown:
        st = sel.settings()
        return {
            u.crtc_id: st if sel.display == ALL_DISPLAYS or unit_key(u) == sel.display else NEUTRAL
            for u in self.units
        }

    def _change(self, sel: Selection) -> bool:
        try:
            target = self._targets(sel)
        except (PresetUnavailable, ValidationError) as exc:
            self._say(str(exc), WARNING)
            self._notify()
            return False
        can_apply = self.session_state == READY and bool(self.units)
        no_filter = sel.preset_key is None and sel.dimming >= 1.0
        if self._fade is None and (_same(target, self._shown) if can_apply else no_filter):
            # Nothing on the display changes (e.g. intensity while no palette is active).
            self._set_selection(sel)
            self._committed = sel
            self._say(sel.describe(), INFO)
            self._save()
            self._notify()
            return True
        if not can_apply:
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
        self._fade = _Fade(dict(self._shown), target, self._clock(), self.transition_seconds)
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
            return self._fade is not None  # a display change may have started a new fade
        e = _ease(max(0.0, p))
        frame = {c: blend(fade.start.get(c, NEUTRAL), t, e) for c, t in fade.target.items()}
        if _same(frame, self._shown):
            return True
        if not self._frame(frame, final=False):
            self._notify()
            return self._fade is not None
        return True

    def finish_transition(self) -> None:
        """Jump to the end of a running fade (exact target, one write)."""
        if self._fade is not None:
            self._fade.duration = 1e-9
            self._fade.t0 = self._clock() - 1.0
            self.tick()

    def _frame(self, per_crtc: Shown, *, final: bool) -> bool:
        """Apply one frame through the session. On error: stop the fade, explain, and
        leave the controller describing what the display really shows."""
        try:
            self.session.apply_settings(per_crtc, epoch=self._epoch)
        except WatchdogUnavailable as exc:
            self._fade = None
            self._on_watchdog_lost(str(exc))
            return False
        except TopologyChanged as exc:
            # Displays changed under us. The session has already sorted them out;
            # refresh and bring the displays in line with the current choice.
            self._fade = None
            return self._on_displays_changed(str(exc))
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
        self._shown = dict(per_crtc)
        if final:
            self._committed = self.selection
            self._save()
        return True

    def _fall_back(self) -> None:
        committed = self._committed
        self._set_selection(committed)
        if self.session_state != READY:
            return
        target = self._targets(committed)
        if _same(target, self._shown):
            self._say(self.message + f" Kept: {committed.describe()}.", ERROR)
            return
        try:
            self.session.apply_settings(target, epoch=self._epoch)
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
        """The displays are (or will be) back at their baselines: no palette, no dimming."""
        self._fade = None
        self.preset_key = None
        self.dimming = 1.0
        self._shown = self._neutral()
        self._committed = Selection(None, self.strength, 1.0, self.display)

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
        self._check_display_choice()
        self._shown = self._neutral()
        if rep.failed or rep.unverifiable:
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
        elif rep.topology_changed:
            self._say("The display configuration changed; original settings restored.", WARNING)
        else:
            self._say("Original display settings restored.", INFO)
        self._save()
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
            message, level = self.message, self.level
            if self._sync():
                self._check_display_choice()
                self._forget_selection()
                self._say(message, level)
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
        except ChromaError as exc:
            self._sync()
            self._say(str(exc), ERROR)
        self._notify()

    # display changes -------------------------------------------------------------

    def heartbeat(self) -> None:
        """Called periodically by the UI. A ping only — never a ramp read or write.
        If the watchdog handled a display change on its own, refresh."""
        if self.session_state in (UNAVAILABLE, CLOSED, STARTING):
            return
        try:
            epoch = self.session.ping()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
            self._notify()
            return
        if type(epoch) is int and epoch != self._epoch:
            self._on_displays_changed()
            self._notify()

    def _on_displays_changed(self, fallback_message: str = "") -> bool:
        """Refresh after a display change. Returns True if the displays now match (or
        are fading towards) the current selection."""
        try:
            st = self.session.status()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
            return False
        self._fade = None
        applied = set(st.get("applied", []))
        self._read_status(st)
        ev = st.get("event") or {}
        fresh = ev.get("epoch") == self._epoch
        message = (ev.get("message") if fresh else "") or fallback_message or "The displays changed."
        level = INFO if fresh and ev.get("level") == INFO else WARNING

        if self.session_state != READY:
            if self.session_state == SUSPENDED:
                self._set_selection(self._committed)
            else:
                self._forget_selection()
            self._say(message, WARNING)
            return False

        # Displays CHROMA still owns keep what they show; all others show their new baseline.
        self._shown = {
            u.crtc_id: self._shown.get(u.crtc_id, NEUTRAL) if u.crtc_id in applied else NEUTRAL
            for u in self.units
        }
        if self.display != ALL_DISPLAYS and self.display not in {k for k, _ in self.display_choices()}:
            # The chosen display went away: turn the filter off rather than move it elsewhere.
            had_filter = self.preset_key is not None or self.dimming < 1.0
            self.display = ALL_DISPLAYS
            self._forget_selection()
            if had_filter:
                message += " The chosen display was disconnected, so the filter was turned off."
        self._say(message, level)

        target = self._targets(self.selection)
        if _same(target, self._shown):
            return True
        # Bring every display in line with the current choice, e.g. a newly connected
        # display when the filter applies to all displays (after the session's fresh
        # capture of that display).
        if self.transition_seconds > 0.0:
            self._fade = _Fade(dict(self._shown), target, self._clock(), self.transition_seconds)
            return True
        if self._reapplying:
            return False
        self._reapplying = True
        try:
            ok = self._frame(target, final=True)
            if ok:
                self._say(message, level)
            return ok
        finally:
            self._reapplying = False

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
