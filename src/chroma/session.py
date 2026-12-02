"""OwnerSession — the single authority that mutates gamma ramps.

All safety policy lives here (SDD §5):

* capture exact existing ramps before any mutation (no generic 1:1 reset);
* write the recovery journal *before* every mutation, clear it only after verified
  restoration;
* derive every ramp from the captured baseline (no drift);
* verify every write by reading it back;
* roll back already-changed CRTCs when a multi-CRTC apply fails, and report it;
* detect foreign ramp changes and topology changes; suspend rather than fight;
* refuse physical-display mutation unless supervised by the watchdog (A20).

The class is backend-agnostic and Qt-free. In production it runs inside the watchdog
process (``chroma.watchdog``); tests also drive it in-process with the mock backend.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol

from chroma.models import (
    BackendUnavailable,
    Capabilities,
    ChromaError,
    ControlUnit,
    ExternalChangeDetected,
    GammaRamp,
    ApplyFailed,
    JournalCorrupt,
    RecoveryRequired,
    RecoveryUnavailable,
    SessionLocked,
    SessionStateError,
    TopologyChanged,
    ValidationError,
    WatchdogUnavailable,
    group_by_crtc,
    topology_token,
    unit_from_dict,
    unit_to_dict,
)
from chroma.ramps import FilterSettings, compute_ramp
from chroma.recovery import (
    CrtcRecord,
    Journal,
    JournalStore,
    OwnerLock,
    RecoveryReport,
    recover,
    restore_verified,
    unit_identity_json,
)

# Session states
CLOSED = "closed"
UNSUPPORTED = "unsupported"  # backend refused (Wayland, no DISPLAY, no journal dir ...)
RECOVERY_REQUIRED = "recovery_required"  # stale journal / unverifiable CRTCs; no mutation
READY = "ready"
SUSPENDED = "suspended"  # external change or uncertain state; no mutation until resolved

SUSPEND_EXTERNAL = "external_change"
SUSPEND_UNCERTAIN = "uncertain_state"


@dataclass
class OpenReport:
    state: str
    capabilities: Capabilities | None
    units: list[ControlUnit] = field(default_factory=list)
    message: str = ""
    recovery: dict[str, Any] | None = None  # RecoveryReport.to_dict() of a stale journal

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "capabilities": self.capabilities.to_dict() if self.capabilities else None,
            "units": [unit_to_dict(u) for u in self.units],
            "message": self.message,
            "recovery": self.recovery,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "OpenReport":
        caps = d.get("capabilities")
        return cls(
            state=str(d["state"]),
            capabilities=Capabilities.from_dict(caps) if caps else None,
            units=[unit_from_dict(u) for u in d.get("units", [])],
            message=str(d.get("message", "")),
            recovery=d.get("recovery"),
        )


@dataclass
class RestoreReport:
    restored: list[int] = field(default_factory=list)
    at_baseline: list[int] = field(default_factory=list)
    foreign: list[int] = field(default_factory=list)  # left untouched, ownership dropped
    unverifiable: list[int] = field(default_factory=list)  # topology changed; kept in journal
    failed: dict[int, str] = field(default_factory=dict)
    journal_cleared: bool = False
    topology_changed: bool = False

    @property
    def clean(self) -> bool:
        return not (self.failed or self.unverifiable)

    def to_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        d["failed"] = {str(k): v for k, v in self.failed.items()}
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "RestoreReport":
        r = cls(**{k: v for k, v in d.items() if k != "failed"})
        r.failed = {int(k): v for k, v in d.get("failed", {}).items()}
        return r


class SessionAPI(Protocol):
    """What the controller needs. Implemented by OwnerSession (in-process) and
    WatchdogClient (proxy to the watchdog process)."""

    def open(self) -> OpenReport: ...
    def units(self) -> list[ControlUnit]: ...
    def apply_filter(self, settings: FilterSettings, crtcs: Iterable[int] | None = None) -> list[int]: ...
    def apply_settings(self, per_crtc: Mapping[int, FilterSettings], epoch: int | None = None) -> list[int]: ...
    def restore_all(self) -> RestoreReport: ...
    def resume(self) -> OpenReport: ...
    def resolve_stale(self, action: str) -> OpenReport: ...
    def status(self) -> dict[str, Any]: ...
    def ping(self) -> int: ...
    def close(self, restore: bool = True) -> RestoreReport | None: ...


log = logging.getLogger("chroma.session")

SLEEP_JUMP = 1.0  # seconds of suspend that count as "the computer was asleep"


def time_asleep() -> float:
    """Total time the computer has spent suspended since boot (Linux: CLOCK_BOOTTIME
    counts suspend, CLOCK_MONOTONIC does not). 0.0 where unavailable."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)
    except (AttributeError, OSError):
        return 0.0


class OwnerSession:
    def __init__(self, backend, journal_dir: Path | str, *, supervised: bool,
                 asleep: Callable[[], float] = time_asleep):
        self.backend = backend
        self.journal_dir = Path(journal_dir)
        self.supervised = supervised
        self.state = CLOSED
        self.message = ""
        self.suspend_reason = ""
        self.caps: Capabilities | None = None
        self.store: JournalStore | None = None
        self.lock: OwnerLock | None = None
        self._units: dict[int, ControlUnit] = {}
        self._baselines: dict[int, GammaRamp] = {}
        self._applied: dict[int, GammaRamp] = {}  # CRTCs carrying a verified CHROMA ramp
        self._pending: dict[int, str] = {}  # in-flight/uncertain fingerprints
        self._unverifiable: dict[int, CrtcRecord] = {}  # records kept after topology change
        self._topology = ""  # topology the current baselines were captured for
        self._polled = ""  # last topology seen by poll_topology()
        self._journal_created = 0.0
        # Display generation: bumped whenever the set of control units may have changed.
        # Requests carrying an older epoch are refused (stale targets).
        self.epoch = 0
        self.last_event: dict[str, Any] | None = None
        # Sleep detection (0.4): a jump in time_asleep() means the computer was suspended.
        self._asleep = asleep
        self._asleep_seen = asleep()
        self._slept = False  # woke up since owned ramps were last checked

    # ------------------------------------------------------------------ open

    def open(self) -> OpenReport:
        if self.state != CLOSED:
            raise SessionStateError(f"session already open ({self.state})")
        caps = self.backend.probe()
        self.caps = caps
        if not caps.supported:
            return self._set(UNSUPPORTED, caps.reason or "backend unsupported")
        try:
            self.store = JournalStore(self.journal_dir)
            self.lock = OwnerLock(self.journal_dir)
        except RecoveryUnavailable as exc:
            return self._set(UNSUPPORTED, f"{exc} — display changes are disabled")
        if not self.lock.acquire():
            pid = self.lock.live_owner_pid()
            self.lock = None
            raise SessionLocked(
                f"CHROMA is already running (process {pid}). Click CHROMA's icon to bring "
                "its window back, or right-click the icon and choose Quit CHROMA.",
                {"pid": pid},
            )
        return self._resolve_and_capture(action="auto")

    def resolve_stale(self, action: str) -> OpenReport:
        """``retry`` | ``discard`` (forget journal, touch nothing) | ``force``."""
        if self.state != RECOVERY_REQUIRED:
            raise SessionStateError("no stale recovery journal to resolve")
        if action not in ("retry", "discard", "force"):
            raise ValidationError(f"unknown action {action!r}")
        return self._resolve_and_capture(action=action)

    def _resolve_and_capture(self, action: str, *, allow_empty: bool = False) -> OpenReport:
        assert self.store is not None and self.caps is not None
        recovery_dict = None
        if action == "discard":
            self.store.clear()
            self._unverifiable.clear()
        elif self.store.exists():
            try:
                rep: RecoveryReport | None = recover(
                    self.store, self.backend, self.caps.session_identity, force=(action == "force")
                )
            except JournalCorrupt as exc:
                return self._set(
                    RECOVERY_REQUIRED,
                    f"The recovery journal is unreadable ({exc}). Nothing was changed. "
                    "Discard it to continue with the current display state.",
                )
            if rep is not None:
                recovery_dict = rep.to_dict()
                self._unverifiable = {} if rep.journal_cleared else self._journal_records()
                if not rep.journal_cleared:
                    r = self._set(
                        RECOVERY_REQUIRED,
                        "A previous CHROMA session did not exit cleanly and some displays could "
                        "not be verified as CHROMA's own changes. They were left untouched.\n"
                        + rep.assessment.summary(),
                    )
                    r.recovery = recovery_dict
                    return r
        try:
            self._capture_all(allow_empty=allow_empty)
        except BackendUnavailable as exc:
            return self._set(UNSUPPORTED, str(exc))
        msg = "Ready."
        if recovery_dict and recovery_dict["restored"]:
            msg = (
                "A previous session did not exit cleanly; its filter was removed and the "
                "original display settings were restored."
            )
        r = self._set(READY, msg)
        r.recovery = recovery_dict
        return r

    def _capture_all(self, *, allow_empty: bool = False) -> None:
        if self.store is not None and self.store.exists():
            raise RecoveryRequired("unresolved recovery journal; refusing to capture")
        outputs = self.backend.enumerate_outputs()
        units = group_by_crtc(outputs)
        if not units and not allow_empty:
            raise BackendUnavailable("no connected output with an adjustable gamma ramp")
        baselines = {u.crtc_id: self.backend.capture(u.representative()).ramp for u in units}
        self._units = {u.crtc_id: u for u in units}
        self._baselines = baselines
        self._applied.clear()
        self._pending.clear()
        self._topology = self._polled = topology_token(outputs)
        self.epoch += 1

    def _set(self, state: str, message: str) -> OpenReport:
        self.state = state
        self.message = message
        if state != SUSPENDED:
            self.suspend_reason = ""
        return OpenReport(
            state=state,
            capabilities=self.caps,
            units=list(self._units.values()) if state in (READY, SUSPENDED) else [],
            message=message,
        )

    # -------------------------------------------------------------- queries

    def units(self) -> list[ControlUnit]:
        return list(self._units.values())

    def baseline(self, crtc_id: int) -> GammaRamp:
        return self._baselines[crtc_id]

    def ping(self) -> int:
        """Liveness check. Returns the epoch so a client can notice what the owner
        handled on its own (display changes, another program changing the colours)
        without a heavier call."""
        return self.epoch

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "message": self.message,
            "suspend_reason": self.suspend_reason,
            "supervised": self.supervised,
            "capabilities": self.caps.to_dict() if self.caps else None,
            "units": [unit_to_dict(u) for u in self._units.values()],
            "applied": sorted(self._applied),
            "pending": sorted(self._pending),
            "journal": bool(self.store and self.store.exists()),
            "epoch": self.epoch,
            "event": self.last_event,
        }

    # -------------------------------------------------------------- mutation

    def _require_mutation_allowed(self) -> None:
        if self.state == RECOVERY_REQUIRED:
            raise RecoveryRequired(self.message)
        if self.state == SUSPENDED:
            raise SessionStateError(f"filters are suspended: {self.message}")
        if self.state != READY:
            raise SessionStateError(f"display changes are not available ({self.state}): {self.message}")
        assert self.caps is not None
        if self.caps.mutates_physical_display and not self.supervised:
            raise WatchdogUnavailable("refusing to change a physical display without the watchdog")
        if self.store is None or self.lock is None or not self.lock.held:
            raise RecoveryUnavailable("no recovery journal / ownership; refusing to change the display")

    def apply_filter(self, settings: FilterSettings, crtcs: Iterable[int] | None = None) -> list[int]:
        """Compute ramps from the captured baselines and apply them."""
        if not isinstance(settings, FilterSettings):
            raise ValidationError("settings must be FilterSettings")
        targets = sorted(self._units) if crtcs is None else sorted(set(crtcs))
        ramps = {c: compute_ramp(self._baselines[c], settings) for c in targets if c in self._baselines}
        if len(ramps) != len(targets):
            raise ValidationError(f"unknown CRTC in {targets}")
        return self.apply(ramps)

    def apply_settings(self, per_crtc: Mapping[int, FilterSettings], epoch: int | None = None) -> list[int]:
        """Apply a (possibly different) setting to each listed CRTC, from its baseline.

        ``epoch`` is the display epoch the caller computed its targets for. If the
        displays changed since then, nothing is written and TopologyChanged is raised.
        """
        if epoch is not None and epoch != self.epoch:
            raise TopologyChanged(
                self.message if self.last_event else "The display configuration changed.",
                {"epoch": self.epoch, "stale_epoch": epoch},
            )
        ramps: dict[int, GammaRamp] = {}
        for crtc, settings in per_crtc.items():
            if not isinstance(settings, FilterSettings):
                raise ValidationError("settings must be FilterSettings")
            if crtc not in self._baselines:
                raise ValidationError(f"unknown CRTC {crtc}")
            ramps[crtc] = compute_ramp(self._baselines[crtc], settings)
        return self.apply(ramps)

    def apply(self, ramps: Mapping[int, GammaRamp]) -> list[int]:
        """Apply per-CRTC ramps all-or-nothing. Returns the CRTCs actually written."""
        self._require_mutation_allowed()
        for crtc, ramp in ramps.items():
            unit = self._units.get(crtc)
            if unit is None:
                raise ValidationError(f"CRTC {crtc} is not a captured control unit")
            if not isinstance(ramp, GammaRamp) or ramp.size != unit.gamma_size:
                raise ValidationError(f"CRTC {crtc}: ramp size must be {unit.gamma_size}")
        self._check_topology()

        # Verify every target still shows what we last left there.
        self._note_sleep()
        current: dict[int, GammaRamp] = {}
        for crtc in sorted(ramps):
            cur = self.backend.capture(self._units[crtc].representative()).ramp
            expected = self._applied.get(crtc, self._baselines[crtc])
            if cur != expected and not (self._slept and cur == self._baselines[crtc]):
                self._on_external_change([crtc])
                raise ExternalChangeDetected(self.message, {"crtcs": [crtc]})
            current[crtc] = cur

        changes = {c: r for c, r in ramps.items() if r != current[c]}
        if not changes:
            return []

        # Journal first: from here on a crash leaves a recoverable record.
        for crtc, ramp in changes.items():
            self._pending[crtc] = ramp.fingerprint()
        try:
            self._write_journal()
        except OSError as exc:
            for crtc in changes:
                self._pending.pop(crtc, None)
            raise RecoveryUnavailable(f"cannot write the recovery journal ({exc}); display not changed") from exc

        done: list[int] = []
        failed_crtc: int | None = None
        cause: Exception | None = None
        for crtc in sorted(changes):
            unit = self._units[crtc]
            try:
                self.backend.apply(unit.representative(), changes[crtc])
                back = self.backend.capture(unit.representative()).ramp
                if back != changes[crtc]:
                    raise ApplyFailed(f"CRTC {crtc}: read-back differs from written ramp")
                done.append(crtc)
            except Exception as exc:  # noqa: BLE001 — any failure must trigger rollback
                failed_crtc, cause = crtc, exc
                break

        if failed_crtc is None:
            for crtc in done:
                self._pending.pop(crtc, None)
                if changes[crtc] == self._baselines[crtc]:
                    self._applied.pop(crtc, None)
                else:
                    self._applied[crtc] = changes[crtc]
            self._write_journal()
            return done

        rolled_back, unchanged, rollback_errors = self._rollback(done + [failed_crtc])
        self._write_journal()
        data = {
            "failed_crtc": failed_crtc,
            "failed_outputs": list(self._units[failed_crtc].output_names),
            "cause": f"{type(cause).__name__}: {cause}",
            "rolled_back": rolled_back,
            "unchanged": unchanged,
            "rollback_errors": {str(k): v for k, v in rollback_errors.items()},
        }
        names = ", ".join(self._units[failed_crtc].output_names)
        if rollback_errors:
            self._suspend(
                SUSPEND_UNCERTAIN,
                f"Applying the filter failed on {names} and rollback was incomplete. "
                "Press Reset, or run `chroma recover` from a terminal.",
            )
            raise ApplyFailed(self.message, data)
        msg = f"Applying the filter failed on {names} ({cause}). All displays were rolled back to their previous state."
        raise ApplyFailed(msg, data)

    def _rollback(self, crtcs: list[int]) -> tuple[list[int], list[int], dict[int, str]]:
        rolled_back: list[int] = []
        unchanged: list[int] = []
        errors: dict[int, str] = {}
        for crtc in reversed(crtcs):
            unit = self._units[crtc]
            prev = self._applied.get(crtc, self._baselines[crtc])
            try:
                cur = self.backend.capture(unit.representative()).ramp
                if cur == prev:
                    unchanged.append(crtc)
                else:
                    restore_verified(self.backend, unit, prev)
                    rolled_back.append(crtc)
                self._pending.pop(crtc, None)
            except Exception as exc:  # noqa: BLE001
                errors[crtc] = str(exc)  # pending fingerprint stays in the journal
        return rolled_back, unchanged, errors

    def restore_all(self) -> RestoreReport:
        """Reset: write captured baselines back to every CRTC CHROMA owns, verify,
        then clear the journal. Never overwrites a foreign ramp."""
        report = RestoreReport()
        if self.state in (CLOSED, UNSUPPORTED) or self.store is None:
            return report
        if self.state == RECOVERY_REQUIRED:
            report.journal_cleared = not self.store.exists()
            return report
        outputs = self.backend.enumerate_outputs()
        if topology_token(outputs) != self._topology:
            # Sort out the new displays first; then Reset still restores every display
            # CHROMA owns (unchanged displays keep their ownership through a change).
            report = self._handle_topology_change(outputs)
            if self.state == RECOVERY_REQUIRED:
                return report
        for crtc in sorted(set(self._applied) | set(self._pending)):
            self._restore_one(crtc, self._units[crtc], report)
        self._write_journal()
        report.journal_cleared = not self.store.exists()
        if report.clean and self.state == SUSPENDED and self.suspend_reason == SUSPEND_UNCERTAIN:
            self._set(READY, "Display settings restored.")
        return report

    def _restore_one(self, crtc: int, unit: ControlUnit, report: RestoreReport) -> None:
        baseline = self._baselines[crtc]
        owned = {fp for fp in (self._pending.get(crtc),) if fp}
        if crtc in self._applied:
            owned.add(self._applied[crtc].fingerprint())
        try:
            cur = self.backend.capture(unit.representative()).ramp
            if cur == baseline:
                report.at_baseline.append(crtc)
            elif cur.fingerprint() in owned:
                restore_verified(self.backend, unit, baseline)
                report.restored.append(crtc)
            else:
                report.foreign.append(crtc)
        except ChromaError as exc:
            report.failed[crtc] = str(exc)
            return
        self._applied.pop(crtc, None)
        self._pending.pop(crtc, None)

    def _check_topology(self) -> None:
        outputs = self.backend.enumerate_outputs()
        if topology_token(outputs) != self._topology:
            rep = self._handle_topology_change(outputs)
            raise TopologyChanged(self.message, rep.to_dict())

    def poll(self) -> bool:
        """The watchdog's periodic, read-only check (every 2 s).

        1. Display topology (``poll_topology``).
        2. Only while CHROMA has a filter on: is every owned display still showing what
           CHROMA put there? If another program changed it, suspend at once (A09)
           instead of waiting for the next click. If the computer just woke up and the
           system had put the original ramp back, put the filter back (silently).
        Returns True if the GUI should refresh (the epoch changed).
        """
        self._note_sleep()
        if self.poll_topology():
            return True
        if self.state != READY or not self._applied:
            self._slept = False
            return False
        return self._check_owned()

    def _note_sleep(self) -> None:
        seen = self._asleep()
        if seen - self._asleep_seen > SLEEP_JUMP:
            self._slept = True
            log.info("woke from sleep (%.0f s asleep)", seen - self._asleep_seen)
        self._asleep_seen = seen

    def _check_owned(self) -> bool:
        reset: list[int] = []
        foreign: list[int] = []
        for crtc, ours in sorted(self._applied.items()):
            unit = self._units.get(crtc)
            if unit is None:
                continue
            try:
                cur = self.backend.capture(unit.representative()).ramp
            except ChromaError:
                return False  # the next topology check sorts it out
            if cur == ours:
                continue
            if self._slept and cur == self._baselines[crtc]:
                reset.append(crtc)
            else:
                foreign.append(crtc)
        self._slept = False
        if foreign:
            for crtc in reset:  # already showing the original: nothing left to restore
                self._applied.pop(crtc, None)
            self._on_external_change(foreign)
            self.epoch += 1
            self._event("warning")
            return True
        for crtc in reset:
            unit = self._units[crtc]
            try:
                self.backend.apply(unit.representative(), self._applied[crtc])
                if self.backend.capture(unit.representative()).ramp != self._applied[crtc]:
                    raise ApplyFailed("read-back differs")
            except ChromaError as exc:
                self._suspend(
                    SUSPEND_UNCERTAIN,
                    f"After the computer woke up, CHROMA could not put its filter back ({exc}). "
                    "Press Reset, or run `chroma recover` from a terminal.",
                )
                self.epoch += 1
                self._event("warning")
                return True
            log.info("CRTC %s: the system reset the colours during sleep; filter put back", crtc)
        return False

    def poll_topology(self) -> bool:
        """Read-only topology check, called periodically by the watchdog.

        Returns True if something was handled (the epoch and ``last_event`` changed).
        Never writes unless a change is detected, and then only to restore or to
        bring back a display that a recovery is waiting for.
        """
        if self.state not in (READY, RECOVERY_REQUIRED) or self.store is None:
            return False
        try:
            outputs = self.backend.enumerate_outputs()
        except ChromaError:
            return False
        token = topology_token(outputs)
        if token == self._polled:
            return False
        self._polled = token
        if self.state == READY:
            if token == self._topology:
                return False
            self._handle_topology_change(outputs)
            self._event("info" if self.state == READY else "warning")
            return True
        # RECOVERY_REQUIRED: a display may have come back. Retry the same safe automatic
        # path as at startup (restore only provably-owned ramps on matching displays).
        previous = self.message
        rep = self._resolve_and_capture("auto", allow_empty=True)
        self._polled = token
        if rep.state != READY:
            self.message = previous if rep.state == RECOVERY_REQUIRED else rep.message
            return False
        restored = (rep.recovery or {}).get("restored") or []
        self.message = (
            "A display came back; CHROMA's earlier filter was removed from it and the original "
            "colours restored." if restored else "The displays changed; recovery is no longer needed."
        )
        self._event("warning")
        return True

    def _event(self, level: str) -> None:
        self.last_event = {"epoch": self.epoch, "state": self.state, "message": self.message, "level": level}

    def _handle_topology_change(self, outputs) -> RestoreReport:
        """Displays were added, removed or rearranged.

        * Every owned display that is unchanged (same CRTC, gamma size, outputs, EDID)
          keeps its filter and its baseline.
        * Other displays get a fresh capture; new displays are never written here.
        * If an owned display changed or disappeared, its ramp can no longer be
          verified: the unchanged owned displays are restored, its journal record is
          kept, and the session needs recovery (retried automatically when it returns).
        """
        report = RestoreReport(topology_changed=True)
        new_units = {u.crtc_id: u for u in group_by_crtc(outputs)}
        owned = sorted(set(self._applied) | set(self._pending))
        kept = [c for c in owned if c in new_units and new_units[c].identity() == self._units[c].identity()]
        lost = [c for c in owned if c not in kept]
        self.epoch += 1

        if lost:
            for crtc in kept:
                self._restore_one(crtc, new_units[crtc], report)
            for crtc in lost:
                report.unverifiable.append(crtc)
                self._unverifiable[crtc] = self._record(crtc)
                self._applied.pop(crtc, None)
                self._pending.pop(crtc, None)
            self._write_journal()
            names = ", ".join(n for c in lost for n in self._units[c].output_names)
            self._set(
                RECOVERY_REQUIRED,
                f"The display configuration changed while a filter was active on {names}. That "
                "display could not be verified and was left untouched. CHROMA will restore it "
                "automatically if it comes back; otherwise choose Retry or Discard.",
            )
            report.journal_cleared = not (self.store and self.store.exists())
            return report

        foreign: list[int] = []
        for crtc in kept:
            unit = new_units[crtc]
            try:
                cur = self.backend.capture(unit.representative()).ramp
            except ChromaError as exc:
                report.failed[crtc] = str(exc)
                continue
            expected = self._applied.get(crtc, self._baselines[crtc])
            if cur == expected:
                continue
            if cur == self._baselines[crtc]:
                self._applied.pop(crtc, None)  # reset by someone else to the original: fine
                self._pending.pop(crtc, None)
            else:
                foreign.append(crtc)
        baselines: dict[int, GammaRamp] = {}
        for crtc, unit in new_units.items():
            if crtc in kept and crtc in self._baselines:
                baselines[crtc] = self._baselines[crtc]
            else:
                baselines[crtc] = self.backend.capture(unit.representative()).ramp
        old_units = self._units
        self._units = new_units
        self._baselines = baselines
        self._topology = self._polled = topology_token(outputs)
        self._write_journal()
        if foreign:
            self._on_external_change(foreign)
        else:
            added = [u.label for c, u in new_units.items() if c not in old_units]
            removed = [u.label for c, u in old_units.items() if c not in new_units]
            parts = []
            if added:
                parts.append("connected: " + ", ".join(added))
            if removed:
                parts.append("disconnected: " + ", ".join(removed))
            detail = "; ".join(parts) or "rearranged"
            self._set(READY, f"Displays changed ({detail}).")
        report.journal_cleared = not (self.store and self.store.exists())
        return report

    def _on_external_change(self, crtcs: list[int]) -> None:
        # The ramp is no longer ours: drop ownership so neither Reset nor the watchdog
        # overwrites the other program's ramp.
        for crtc in crtcs:
            self._applied.pop(crtc, None)
            self._pending.pop(crtc, None)
        self._write_journal()
        names = ", ".join(n for c in crtcs for n in self._units[c].output_names)
        self._suspend(
            SUSPEND_EXTERNAL,
            f"Another program changed the colour of {names} (for example Night Light, Redshift "
            "or a calibration tool). Simultaneous gamma controllers conflict, so CHROMA has "
            "suspended its filters instead of fighting. Choose Resume to adopt the current "
            "display state as the new baseline.",
        )

    def _suspend(self, reason: str, message: str) -> None:
        self.state = SUSPENDED
        self.suspend_reason = reason
        self.message = message

    def resume(self) -> OpenReport:
        """Leave SUSPENDED: restore what is still ours, then recapture baselines."""
        if self.state != SUSPENDED:
            raise SessionStateError("not suspended")
        rep = self.restore_all()
        if self.state == RECOVERY_REQUIRED:
            return self._set(RECOVERY_REQUIRED, self.message)
        if not rep.clean or (self.store and self.store.exists()):
            return self._set(SUSPENDED, "Some displays could not be restored; resume refused.")
        self._capture_all()
        return self._set(READY, "Resumed with the current display state as baseline.")

    # -------------------------------------------------------------- journal

    def _record(self, crtc: int) -> CrtcRecord:
        applied = self._applied.get(crtc)
        return CrtcRecord(
            crtc_id=crtc,
            unit_identity=unit_identity_json(self._units[crtc]),
            baseline=self._baselines[crtc],
            applied_fp=applied.fingerprint() if applied is not None else None,
            pending_fp=self._pending.get(crtc),
        )

    def _journal_records(self) -> dict[int, CrtcRecord]:
        try:
            j = self.store.load() if self.store else None
        except JournalCorrupt:
            return {}
        return dict(j.crtcs) if j else {}

    def _write_journal(self) -> None:
        assert self.store is not None and self.caps is not None
        records = dict(self._unverifiable)
        for crtc in set(self._applied) | set(self._pending):
            records[crtc] = self._record(crtc)
        if not records:
            self.store.clear()
            self._journal_created = 0.0
            return
        journal = Journal(
            backend=self.caps.backend,
            session_identity=self.caps.session_identity,
            topology_token=self._topology,
            owner_pid=os.getpid(),
            crtcs=records,
        )
        if self._journal_created:
            journal.created_at = self._journal_created
        self._journal_created = journal.created_at
        self.store.write(journal)

    # -------------------------------------------------------------- close

    def close(self, restore: bool = True) -> RestoreReport | None:
        report = None
        try:
            if restore and self.state in (READY, SUSPENDED):
                report = self.restore_all()
        finally:
            if self.lock is not None:
                self.lock.release()
                self.lock = None
            self.state = CLOSED
            try:
                self.backend.close()
            except Exception:  # noqa: BLE001
                pass
        return report
