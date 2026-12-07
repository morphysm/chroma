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

Display changes the watchdog handles on its own (hotplug, another program changing the
colours) are noticed through the heartbeat: ``ping`` returns the epoch, and a new epoch
triggers a refresh.

0.4 adds:

* Pause filters / Resume filters (the menu icon's right-click entry): the displays show their original colours,
  the choice is kept, and nothing is forgotten or saved as "no palette".
* The optional schedule (SDD §6). The heartbeat (every 2 s) applies a scheduled
  change once per period (``scheduler.py``); if it could not be applied it is tried
  again (30 s, then doubling up to 10 min) until it is, the user takes over, or the
  period ends. It changes palette and intensity; dimming and the display choice stay
  as the user set them. The schedule line says what the displays really show. Choosing a palette, intensity or dimming
  by hand while the schedule is on lasts until the next scheduled change. Reset pauses
  the schedule until the next scheduled change. With the schedule on, CHROMA starts with
  what the schedule says for now, unless the user chose by hand in this same period.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable, Mapping

from chroma import coexistence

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
from chroma.scheduler import current_period, local_now, next_change
from chroma.settings import (
    ALL_DISPLAYS,
    ScheduleSettings,
    Settings,
    SettingsError,
    SettingsStore,
    validate_schedule,
)

UNAVAILABLE = "watchdog_unavailable"
STARTING = "starting"
CLOSED = "closed"

INFO, WARNING, ERROR = "info", "warning", "error"

TRANSITION_SECONDS = 0.3  # SDD §2: "interpolate transitions over about 300 ms"
# A scheduled change that could not be applied is tried again: first after 30 s, then
# twice as long each time, at most every 10 minutes (a failing display is not hammered).
SCHEDULE_RETRY_FIRST = 30.0
SCHEDULE_RETRY_MAX = 600.0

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
    filters_paused: bool = False
    schedule_line: str = ""  # empty when the schedule is off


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
        now: Callable[[], datetime] | None = None,
        likely_causes: Callable[[], list[str]] | None = None,
        start_warning: Callable[[], str] | None = None,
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
        self.filters_paused = False
        self.suspend_reason = ""
        self._now = now or local_now
        self._period: str | None = None  # schedule period last seen (see scheduler.Period.key)
        # What the schedule is putting on the displays in this period, and its name
        # ("morning"/"evening"), until it is confirmed applied or the user takes over.
        self._sched_target: tuple[Selection, str] | None = None
        self._sched_retry_at = 0.0
        self._sched_backoff = SCHEDULE_RETRY_FIRST
        # Looked up at call time so tests can replace the coexistence probes.
        self._likely_causes = likely_causes or (lambda: coexistence.likely_causes())
        self._start_warning = start_warning or (lambda: coexistence.start_warning())

    # observers ---------------------------------------------------------------

    def subscribe(self, fn: Callable[[ViewState], None]) -> None:
        self._listeners.append(fn)

    def view(self) -> ViewState:
        actions = []
        if self.session_state == SUSPENDED:
            actions.append("resume")
        if self.session_state == RECOVERY_REQUIRED:
            actions += ["retry_recovery", "discard_recovery"]
        if self.filters_paused:
            actions.append("resume_filters")
        sched = self._settings.schedule
        line = self._schedule_line()
        if line and (sched.paused or sched.override == self._period):
            actions.append("resume_schedule")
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
            filters_paused=self.filters_paused,
            schedule_line=line,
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
        if self.session_state != READY:
            return self.view()
        s = self._settings
        if s.schedule.enabled and s.schedule.paused:
            # Migrate the old permanent Reset pause to the current period.
            self._update_schedule(paused=False, override=current_period(self._now(), s.schedule).key)
            self._save()
            s = self._settings
        if s.restore_last_filter_on_start:
            self.dimming = s.dimming  # a scheduled palette keeps the user's dimming
        if not self._schedule_check() and s.restore_last_filter_on_start and (
            s.last_preset or s.dimming < 1.0
        ):
            # DC-2: start the way the user left it (Reset before closing → neutral).
            sel = Selection(s.last_preset, s.strength, s.dimming, self.display)
            self._change(sel, by_hand=False, message=f"{sel.describe()} — restored from last time.")
        warning = self._start_warning()
        if warning:
            self._say(f"{self.message} {warning}".strip(), WARNING if self.level == INFO else self.level)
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
        self.suspend_reason = st.get("suspend_reason", "") or ""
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
        return self._change(replace(self.selection, display=key), by_hand=False)

    # pause (menu icon) ---------------------------------------------------------

    def pause_filters(self) -> bool:
        """Show the original colours for now, keeping the choice (and the schedule)."""
        if self.filters_paused:
            return True
        self.filters_paused = True
        return self._change(self.selection, by_hand=False,
                            message="Filters paused. Your palette comes back when you resume them.")

    def resume_filters(self) -> bool:
        if not self.filters_paused:
            return True
        self.filters_paused = False
        return self._change(self.selection, by_hand=False)

    def toggle_pause(self) -> bool:
        return self.resume_filters() if self.filters_paused else self.pause_filters()

    # schedule --------------------------------------------------------------------

    @property
    def schedule(self) -> ScheduleSettings:
        return self._settings.schedule

    def set_schedule(self, new: ScheduleSettings | Mapping[str, Any]) -> bool:
        """Turn the schedule on or off, or change its times and palettes. Turning it on
        (or changing it) applies what it says for now."""
        raw = new.to_dict() if isinstance(new, ScheduleSettings) else dict(new)
        sched, problems = validate_schedule(raw)
        if problems:
            raise ValidationError("; ".join(problems))
        old = self._settings.schedule
        sched = replace(sched, paused=False, override=None)
        if sched == replace(old, paused=False, override=None):
            return True  # nothing changed: keep a pause or a manual choice as it is
        self._settings = self._settings.with_(schedule=sched)
        self._period = None
        if not (sched.enabled and self._schedule_check()):
            self._save()
            self._notify()
        return True

    def resume_schedule(self) -> bool:
        if not self._settings.schedule.enabled:
            return False
        self._update_schedule(paused=False, override=None)
        self.filters_paused = False
        self._period = None
        ok = self._schedule_check()
        self._save()
        self._notify()
        return ok

    def _update_schedule(self, **changes: Any) -> None:
        self._settings = self._settings.with_(schedule=replace(self._settings.schedule, **changes))

    def _schedule_check(self) -> bool:
        """Apply the schedule if a new period started (or ``_period`` was cleared).
        Returns True if the schedule decided what the displays show."""
        sched = self._settings.schedule
        if not sched.enabled:
            self._period = None
            self._sched_target = None
            return False
        if self.session_state != READY:
            return False
        try:
            period = current_period(self._now(), sched)
        except (ValueError, OverflowError):
            return False
        if period.key == self._period:
            return self._schedule_retry()
        self._period = period.key
        self._sched_target = None
        self._sched_backoff = SCHEDULE_RETRY_FIRST
        if sched.paused or sched.override == period.key:
            return False  # paused by Reset, or the user chose by hand in this period
        if sched.override is not None:
            self._update_schedule(override=None)
        slot = period.slot
        # Dimming and the display choice stay as the user set them.
        sel = Selection(slot.preset, slot.strength, self.dimming, self.display)
        self._sched_target = (sel, slot.name)
        self._apply_scheduled()
        return True

    def _apply_scheduled(self) -> None:
        sel, name = self._sched_target
        sel = replace(sel, dimming=self.dimming, display=self.display)
        self._change(sel, by_hand=False, message=f"Schedule ({name}): {sel.describe()}.")
        self._save()
        self._sched_retry_at = self._clock() + self._sched_backoff

    def _schedule_applied(self) -> bool:
        """The schedule's palette for this period is what was last fully applied."""
        if self._sched_target is None:
            return True
        sel, _ = self._sched_target
        c = self._committed
        return c.preset_key == sel.preset_key and c.strength == sel.strength

    def _schedule_retry(self) -> bool:
        """Same period: if its change did not get onto the displays, try again later."""
        if self._sched_target is None or self._fade is not None:
            return False
        sched = self._settings.schedule
        if sched.paused or sched.override == self._period or self._schedule_applied():
            self._sched_target = None  # done, or the user took over
            return False
        if self._clock() < self._sched_retry_at:
            return False
        self._sched_backoff = min(self._sched_backoff * 2, SCHEDULE_RETRY_MAX)
        self._apply_scheduled()
        return True

    def _schedule_line(self) -> str:
        sched = self._settings.schedule
        if not sched.enabled:
            return ""
        if sched.paused:
            return "Schedule paused after Reset."
        try:
            now = self._now()
            cur, nxt = current_period(now, sched), next_change(now, sched)
        except (ValueError, OverflowError):
            return ""
        at = nxt.start.astimezone(now.tzinfo).strftime("%H:%M")
        then = get_preset(nxt.slot.preset).name
        name = get_preset(cur.slot.preset).name
        # Say what the displays show, not only what the schedule intends.
        if self.filters_paused:
            return f"Schedule: filters paused, {then} at {at}."
        if sched.override == cur.key:
            if self.preset_key is None and self.dimming >= 1.0:
                return f"Schedule: paused until {at}, then {then}."
            return f"Schedule: your own choice until {at}, then {then}."
        pending = cur.key != self._period or (self._fade is None and not self._schedule_applied())
        if pending:
            return f"Schedule: {name} not applied yet, {then} at {at}."
        return f"Schedule: {name} now, {then} at {at}."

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
        if self.filters_paused:
            return self._neutral()
        st = sel.settings()
        return {
            u.crtc_id: st if sel.display == ALL_DISPLAYS or unit_key(u) == sel.display else NEUTRAL
            for u in self.units
        }

    def _change(self, sel: Selection, *, by_hand: bool = True, message: str | None = None) -> bool:
        """``by_hand``: the user chose a palette, intensity or dimming. That ends a pause
        and, with the schedule on, lasts until the next scheduled change."""
        if by_hand:
            self.filters_paused = False
            if self._settings.schedule.enabled and not self._settings.schedule.paused and self._period:
                self._update_schedule(override=self._period)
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
            self._say(message or sel.describe(), INFO)
            self._save()
            self._notify()
            return True
        if not can_apply:
            self._say(self.message or "Display changes are not available.", self.level)
            self._notify()
            return False
        self._set_selection(sel)
        self._say(message or sel.describe(), INFO)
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
            self._say(self._explain(str(exc)), WARNING)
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
        self.filters_paused = False
        self._shown = self._neutral()
        self._committed = Selection(None, self.strength, 1.0, self.display)

    def reset(self) -> bool:
        """Immediate restore of the captured baseline. Cancels any fade (SDD §2: Reset
        bypasses transitions). The schedule resumes at its next change."""
        self._forget_selection()
        schedule_note = ""
        if self._settings.schedule.enabled:
            period = current_period(self._now(), self._settings.schedule)
            self._period = period.key
            self._sched_target = None
            self._update_schedule(paused=False, override=period.key)
            schedule_note = " The schedule resumes at the next scheduled change."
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
        self.message += schedule_note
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
                self._period = None
                self._schedule_check()
        except WatchdogUnavailable as exc:
            self._on_watchdog_lost(str(exc))
        except ChromaError as exc:
            self._sync()
            self._say(str(exc), ERROR)
        self._notify()

    # display changes -------------------------------------------------------------

    def heartbeat(self) -> None:
        """Called every 2 s by the UI. A ping, plus the schedule's clock check. If the
        watchdog handled something on its own (a display change, another program
        changing the colours), refresh. Writes only when a scheduled change is due."""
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
        self._schedule_check()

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
                if self.suspend_reason == "external_change":
                    message = self._explain(message)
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

    def _explain(self, message: str) -> str:
        """Name the likely other program, if one can be seen (read-only check)."""
        try:
            causes = self._likely_causes()
        except Exception:  # noqa: BLE001 — a hint must never break the warning itself
            causes = []
        return f"{message} Likely cause: {'; '.join(causes)}." if causes else message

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
