"""Recovery journal, owner lock and stale-journal assessment (SDD §5).

Journal invariant: ``journal.json`` exists iff some CRTC is, or may be, in a state
CHROMA wrote. It is written *before* every mutation and cleared only after the
baseline has been written back and read back byte-for-byte.

Per CRTC the journal stores the baseline ramp and the fingerprints CHROMA may have
left on it (last verified ``applied`` and in-flight ``pending``). Recovery restores a
CRTC only when its current ramp matches one of those fingerprints and its outputs are
unchanged; anything else is somebody else's ramp and is left alone.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import json
import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from chroma.models import (
    MAX_GAMMA_SIZE,
    BackendError,
    ChromaError,
    ControlUnit,
    GammaRamp,
    GammaSnapshot,
    JournalCorrupt,
    RecoveryUnavailable,
    group_by_crtc,
)

JOURNAL_SCHEMA = 1
JOURNAL_NAME = "journal.json"
LOCK_NAME = "owner.lock"
MAX_JOURNAL_BYTES = 4 * 1024 * 1024


# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------


def ensure_private_dir(path: Path) -> Path:
    """Create/verify a user-private (0700, owned by us, not a symlink) directory."""
    path = Path(path)
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = os.lstat(path)
    except OSError as exc:
        raise RecoveryUnavailable(f"cannot create {path}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise RecoveryUnavailable(f"{path} is not a real directory")
    if st.st_uid != os.getuid():
        raise RecoveryUnavailable(f"{path} is not owned by the current user")
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)
    return path


def runtime_dir(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_RUNTIME_DIR/chroma``. No fallback: without a per-user runtime dir
    there is no safe journal location, and CHROMA refuses to mutate."""
    env = os.environ if environ is None else environ
    base = env.get("XDG_RUNTIME_DIR", "")
    if not base or not os.path.isabs(base):
        raise RecoveryUnavailable("XDG_RUNTIME_DIR is not set; no safe recovery journal location")
    try:
        st = os.stat(base)
    except OSError as exc:
        raise RecoveryUnavailable(f"XDG_RUNTIME_DIR {base} unusable: {exc}") from exc
    if st.st_uid != os.getuid() or (st.st_mode & 0o077):
        raise RecoveryUnavailable(f"XDG_RUNTIME_DIR {base} is not private to this user")
    return ensure_private_dir(Path(base) / "chroma")


# ---------------------------------------------------------------------------
# Journal model
# ---------------------------------------------------------------------------


def _enc_ramp(r: GammaRamp) -> dict[str, Any]:
    return {
        "size": r.size,
        "sha256": r.fingerprint(),
        "data": base64.b64encode(r.to_bytes()).decode("ascii"),
    }


def _dec_ramp(d: Mapping[str, Any]) -> GammaRamp:
    try:
        size = int(d["size"])
        if not 1 <= size <= MAX_GAMMA_SIZE:
            raise JournalCorrupt(f"ramp size {size} out of range")
        ramp = GammaRamp.from_bytes(base64.b64decode(d["data"], validate=True), size)
    except JournalCorrupt:
        raise
    except Exception as exc:
        raise JournalCorrupt(f"undecodable ramp: {exc}") from exc
    if ramp.fingerprint() != d.get("sha256"):
        raise JournalCorrupt("ramp checksum mismatch")
    return ramp


def _opt_fp(v: Any) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or len(v) != 64 or any(c not in "0123456789abcdef" for c in v):
        raise JournalCorrupt(f"invalid fingerprint {v!r}")
    return v


@dataclass
class CrtcRecord:
    crtc_id: int
    unit_identity: list[Any]  # [crtc_id, gamma_size, [[name, output_id, edid_hash], ...]]
    baseline: GammaRamp
    applied_fp: str | None = None  # last applied and read-back-verified ramp
    pending_fp: str | None = None  # written to journal before mutation, cleared after

    @property
    def baseline_fp(self) -> str:
        return self.baseline.fingerprint()

    @property
    def owned_fps(self) -> set[str]:
        """Ramps CHROMA itself may have left on this CRTC (excluding baseline)."""
        return {fp for fp in (self.applied_fp, self.pending_fp) if fp}

    def to_dict(self) -> dict[str, Any]:
        return {
            "crtc_id": self.crtc_id,
            "unit_identity": self.unit_identity,
            "baseline": _enc_ramp(self.baseline),
            "applied_fp": self.applied_fp,
            "pending_fp": self.pending_fp,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "CrtcRecord":
        try:
            crtc_id = int(d["crtc_id"])
            ident = d["unit_identity"]
            if not (isinstance(ident, list) and len(ident) == 3 and isinstance(ident[2], list)):
                raise JournalCorrupt("bad unit_identity")
            rec = cls(
                crtc_id=crtc_id,
                unit_identity=json.loads(json.dumps(ident)),
                baseline=_dec_ramp(d["baseline"]),
                applied_fp=_opt_fp(d.get("applied_fp")),
                pending_fp=_opt_fp(d.get("pending_fp")),
            )
        except JournalCorrupt:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise JournalCorrupt(f"bad CRTC record: {exc}") from exc
        if rec.unit_identity[0] != crtc_id or rec.unit_identity[1] != rec.baseline.size:
            raise JournalCorrupt(f"CRTC {crtc_id} identity inconsistent with baseline")
        return rec


def unit_identity_json(unit: ControlUnit) -> list[Any]:
    """JSON-normalised unit identity (tuples become lists)."""
    return json.loads(json.dumps(unit.identity()))


@dataclass
class Journal:
    backend: str
    session_identity: str
    topology_token: str
    owner_pid: int
    crtcs: dict[int, CrtcRecord] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    schema_version: int = JOURNAL_SCHEMA

    def to_json(self) -> str:
        return json.dumps(
            {
                "schema_version": self.schema_version,
                "app": "chroma",
                "backend": self.backend,
                "session_identity": self.session_identity,
                "topology_token": self.topology_token,
                "owner_pid": self.owner_pid,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
                "crtcs": [r.to_dict() for _, r in sorted(self.crtcs.items())],
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, text: str) -> "Journal":
        try:
            d = json.loads(text)
        except ValueError as exc:
            raise JournalCorrupt(f"journal is not JSON: {exc}") from exc
        if not isinstance(d, dict) or d.get("app") != "chroma":
            raise JournalCorrupt("not a CHROMA journal")
        if d.get("schema_version") != JOURNAL_SCHEMA:
            raise JournalCorrupt(f"unsupported journal schema {d.get('schema_version')!r}")
        try:
            records = [CrtcRecord.from_dict(r) for r in d["crtcs"]]
            j = cls(
                backend=str(d["backend"]),
                session_identity=str(d["session_identity"]),
                topology_token=str(d["topology_token"]),
                owner_pid=int(d["owner_pid"]),
                created_at=float(d["created_at"]),
                updated_at=float(d["updated_at"]),
            )
        except JournalCorrupt:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise JournalCorrupt(f"bad journal field: {exc}") from exc
        for r in records:
            if r.crtc_id in j.crtcs:
                raise JournalCorrupt(f"duplicate CRTC {r.crtc_id}")
            j.crtcs[r.crtc_id] = r
        return j


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


class JournalStore:
    def __init__(self, directory: Path):
        self.directory = ensure_private_dir(Path(directory))
        self.path = self.directory / JOURNAL_NAME

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> Journal | None:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise JournalCorrupt(f"cannot open journal: {exc}") from exc
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                raise JournalCorrupt("journal is not a regular file owned by this user")
            if st.st_size > MAX_JOURNAL_BYTES:
                raise JournalCorrupt(f"journal too large ({st.st_size} bytes)")
            data = f.read(MAX_JOURNAL_BYTES + 1)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JournalCorrupt("journal is not UTF-8") from exc
        return Journal.from_json(text)

    def write(self, journal: Journal) -> None:
        """Atomic, durable replace: temp file (0600, O_EXCL) + fsync + rename + dir fsync."""
        journal.updated_at = time.time()
        payload = journal.to_json().encode("utf-8")
        tmp = self.directory / f".{JOURNAL_NAME}.{os.getpid()}.tmp"
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        self._fsync_dir()

    def clear(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.path)
        self._fsync_dir()

    def _fsync_dir(self) -> None:
        with contextlib.suppress(OSError):
            dfd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)


# ---------------------------------------------------------------------------
# Owner lock — at most one owner (watchdog) per user; liveness via flock
# ---------------------------------------------------------------------------


class OwnerLock:
    """Exclusive ``flock`` held by the owner process for its lifetime.

    The kernel drops the lock when the holder dies (even on SIGKILL), so "lock is
    free" reliably means "no live owner" — no PID-reuse guesswork.
    """

    def __init__(self, directory: Path):
        self.path = ensure_private_dir(Path(directory)) / LOCK_NAME
        self._fd: int | None = None

    def acquire(self) -> bool:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return False
            raise
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        os.fsync(fd)
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def live_owner_pid(self) -> int | None:
        """PID of a live owner, or None if nobody holds the lock."""
        if self._fd is not None:
            return os.getpid()
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                data = os.read(fd, 32).decode(errors="replace").strip()
                return int(data) if data.isdigit() else -1
            fcntl.flock(fd, fcntl.LOCK_UN)
            return None
        finally:
            os.close(fd)


def pid_is_chroma_watchdog(pid: int) -> bool:
    """Best-effort check that ``pid`` is our watchdog before signalling it."""
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    if Path(f"/proc/{pid}").stat().st_uid != os.getuid():
        return False
    return b"chroma" in b" ".join(cmd) and b"watchdog" in cmd


# ---------------------------------------------------------------------------
# Assessment & recovery
# ---------------------------------------------------------------------------

# CRTC status values
OWNED = "owned"  # current ramp is one CHROMA wrote; safe to restore
AT_BASELINE = "at_baseline"  # nothing to do
FOREIGN = "foreign"  # someone else's ramp; do not touch
CHANGED = "topology_changed"  # CRTC now drives different outputs/size; do not touch
MISSING = "missing"  # CRTC inactive / gone
UNREADABLE = "unreadable"


@dataclass
class CrtcAssessment:
    crtc_id: int
    status: str
    detail: str = ""
    outputs: list[str] = field(default_factory=list)


@dataclass
class Assessment:
    session_matches: bool
    journal_session: str
    current_session: str
    crtcs: list[CrtcAssessment]

    @property
    def restorable(self) -> list[int]:
        if not self.session_matches:
            return []
        return [c.crtc_id for c in self.crtcs if c.status == OWNED]

    @property
    def unresolved(self) -> list[CrtcAssessment]:
        """CRTCs that will not be restored automatically."""
        if not self.session_matches:
            return [c for c in self.crtcs if c.status != AT_BASELINE]
        return [c for c in self.crtcs if c.status not in (OWNED, AT_BASELINE)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_matches": self.session_matches,
            "journal_session": self.journal_session,
            "current_session": self.current_session,
            "crtcs": [c.__dict__ for c in self.crtcs],
        }

    def summary(self) -> str:
        lines = []
        if not self.session_matches:
            lines.append(
                "The recovery journal belongs to a different display session "
                f"({self.journal_session!r}, now {self.current_session!r}); nothing is restored automatically."
            )
        for c in self.crtcs:
            outs = ", ".join(c.outputs) or "?"
            lines.append(f"CRTC {c.crtc_id} [{outs}]: {c.status}{' — ' + c.detail if c.detail else ''}")
        return "\n".join(lines)


def assess_journal(journal: Journal, backend, session_identity: str) -> Assessment:
    try:
        units = {u.crtc_id: u for u in group_by_crtc(backend.enumerate_outputs())}
    except ChromaError as exc:
        return Assessment(
            session_matches=False,
            journal_session=journal.session_identity,
            current_session=session_identity,
            crtcs=[CrtcAssessment(r.crtc_id, UNREADABLE, str(exc)) for r in journal.crtcs.values()],
        )
    result = []
    for rec in sorted(journal.crtcs.values(), key=lambda r: r.crtc_id):
        names = [o[0] for o in rec.unit_identity[2]]
        unit = units.get(rec.crtc_id)
        if unit is None:
            result.append(CrtcAssessment(rec.crtc_id, MISSING, "CRTC no longer active", names))
            continue
        if unit_identity_json(unit) != rec.unit_identity:
            result.append(
                CrtcAssessment(
                    rec.crtc_id,
                    CHANGED,
                    f"now drives {list(unit.output_names)} (gamma size {unit.gamma_size})",
                    names,
                )
            )
            continue
        try:
            cur = backend.capture(unit.representative()).ramp
        except ChromaError as exc:
            result.append(CrtcAssessment(rec.crtc_id, UNREADABLE, str(exc), names))
            continue
        fp = cur.fingerprint()
        if fp == rec.baseline_fp:
            result.append(CrtcAssessment(rec.crtc_id, AT_BASELINE, "", names))
        elif fp in rec.owned_fps:
            result.append(CrtcAssessment(rec.crtc_id, OWNED, "last ramp written by CHROMA", names))
        else:
            result.append(
                CrtcAssessment(rec.crtc_id, FOREIGN, "ramp was changed by another program", names)
            )
    return Assessment(
        session_matches=journal.session_identity == session_identity,
        journal_session=journal.session_identity,
        current_session=session_identity,
        crtcs=result,
    )


@dataclass
class RecoveryReport:
    assessment: Assessment
    restored: list[int] = field(default_factory=list)
    failed: dict[int, str] = field(default_factory=dict)
    journal_cleared: bool = False
    dry_run: bool = False
    forced: list[int] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.journal_cleared

    def to_dict(self) -> dict[str, Any]:
        return {
            "assessment": self.assessment.to_dict(),
            "restored": self.restored,
            "failed": {str(k): v for k, v in self.failed.items()},
            "journal_cleared": self.journal_cleared,
            "dry_run": self.dry_run,
            "forced": self.forced,
        }


def restore_verified(backend, unit: ControlUnit, baseline: GammaRamp) -> None:
    """Write the baseline and read it back; raise unless byte-for-byte identical."""
    backend.restore(GammaSnapshot(crtc_id=unit.crtc_id, output_names=unit.output_names, ramp=baseline))
    back = backend.capture(unit.representative()).ramp
    if back.to_bytes() != baseline.to_bytes():
        raise BackendError(f"CRTC {unit.crtc_id}: read-back after restore differs from baseline")


def recover(
    store: JournalStore,
    backend,
    session_identity: str,
    *,
    dry_run: bool = False,
    force: bool = False,
) -> RecoveryReport | None:
    """Resolve a stale journal. Returns None when there is no journal.

    Default: restore only CRTCs whose current ramp CHROMA provably wrote, in the same
    session, with unchanged outputs. ``force`` additionally restores FOREIGN and
    session-mismatched CRTCs whose outputs and gamma size still match (explicit user
    request only — it overwrites whatever is there now). Never touches CHANGED/MISSING.
    """
    journal = store.load()
    if journal is None:
        return None
    assessment = assess_journal(journal, backend, session_identity)
    report = RecoveryReport(assessment=assessment, dry_run=dry_run)
    targets = set(assessment.restorable)
    if force:
        forced = {
            c.crtc_id
            for c in assessment.crtcs
            if c.status in (OWNED, FOREIGN) and c.crtc_id not in targets
        }
        report.forced = sorted(forced)
        targets |= forced
    if dry_run:
        return report
    units = {u.crtc_id: u for u in group_by_crtc(backend.enumerate_outputs())}
    for crtc_id in sorted(targets):
        try:
            restore_verified(backend, units[crtc_id], journal.crtcs[crtc_id].baseline)
            report.restored.append(crtc_id)
        except (ChromaError, KeyError) as exc:
            report.failed[crtc_id] = str(exc)
    done = set(report.restored) | {c.crtc_id for c in assessment.crtcs if c.status == AT_BASELINE}
    if done >= set(journal.crtcs):
        store.clear()
        report.journal_cleared = True
    else:
        # Keep only what is still unresolved, so a later run does not re-touch
        # CRTCs that were verified.
        for crtc_id in done:
            journal.crtcs.pop(crtc_id, None)
        store.write(journal)
    return report


def summarize_units(units: Iterable[ControlUnit]) -> str:
    return "; ".join(f"{u.label} [CRTC {u.crtc_id}, {u.gamma_size} entries]" for u in units)
