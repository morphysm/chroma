"""Command line entry point.

    chroma [gui]   [--backend mock|x11]     the window (default backend: mock from source,
                                            x11 in the installed package)
    chroma probe   [--backend ...]          read-only capability/topology report
    chroma status                           recovery journal / owner status
    chroma recover [--dry-run|--force|--discard] [--json]
    chroma selftest --backend x11           user-run supervised apply/restore test
    chroma pause | reset | quit             tell the running CHROMA (menu icon's entries);
                                            reset without a running CHROMA = recover

``chroma recover`` is the documented terminal recovery command (SDD §5). It uses the
same journal, owner lock and ownership checks as the watchdog.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

from chroma import __version__, control, startup
from chroma.backends import BACKEND_NAMES, BackendSpec, create_backend
from chroma.models import ChromaError, GammaRamp, RecoveryUnavailable, group_by_crtc
from chroma.recovery import (
    JournalStore,
    OwnerLock,
    pid_is_chroma_watchdog,
    recover,
    runtime_dir,
)

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_INCOMPLETE = 0, 1, 2, 3


def default_backend() -> str:
    """The installed package (a PyInstaller bundle) works on the real display, so that
    `chroma` and `chroma recover` do what a user expects. From source the default stays
    the mock, so development and tests never change a real display by accident."""
    return "x11" if getattr(sys, "frozen", False) else "mock"


def _common(p: argparse.ArgumentParser) -> None:
    d = default_backend()
    p.add_argument("--backend", choices=BACKEND_NAMES, default=d,
                   help=f"display backend (default here: {d}; mock never changes a real display)")
    p.add_argument("--mock-state", help="mock display state file (default: <journal-dir>/mock-display.json)")
    p.add_argument("--display", help="X11 display name (default: $DISPLAY)")
    p.add_argument("--journal-dir", help="recovery directory (default: $XDG_RUNTIME_DIR/chroma)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="chroma", description="CHROMA colour filter (milestone 0.1)")
    ap.add_argument("--version", action="version", version=f"chroma {__version__}")
    sub = ap.add_subparsers(dest="cmd")

    g = sub.add_parser("gui", help="start the minimal GUI (default)")
    _common(g)
    g.add_argument("--heartbeat-timeout", type=float, default=15.0, help=argparse.SUPPRESS)

    p = sub.add_parser("probe", help="read-only capability and topology report")
    _common(p)
    p.add_argument("--json", action="store_true")

    s = sub.add_parser("status", help="show recovery journal and owner status")
    _common(s)

    r = sub.add_parser("recover", help="restore original ramps from the recovery journal")
    _common(r)
    mode = r.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report only; change nothing")
    mode.add_argument("--force", action="store_true",
                      help="also restore displays whose ramp was changed by another program "
                           "(overwrites their current settings; outputs and gamma size must still match)")
    mode.add_argument("--discard", action="store_true",
                      help="delete the journal without touching any display")
    r.add_argument("--json", action="store_true", help="machine-readable single-line result")

    for name, text in (("pause", "pause or resume the running CHROMA's filters"),
                       ("reset", "reset the running CHROMA; if none runs, recover"),
                       ("quit", "quit the running CHROMA (original colours come back)")):
        _common(sub.add_parser(name, help=text))

    t = sub.add_parser("selftest", help="supervised apply → reset → crash-restore test")
    _common(t)
    t.add_argument("--seconds", type=float, default=3.0)
    t.add_argument("--yes", action="store_true", help="skip the interactive confirmation")
    # `chroma watchdog ...` is internal (spawned by the GUI) and dispatched in main().
    return ap


def _journal_dir(args) -> Path:
    if args.journal_dir:
        return Path(args.journal_dir)
    return runtime_dir()


def _spec(args, journal_dir: Path | None) -> BackendSpec:
    mock_state = args.mock_state
    if args.backend == "mock" and not mock_state and journal_dir is not None:
        mock_state = str(journal_dir / "mock-display.json")
    return BackendSpec(args.backend, mock_state, args.display)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "watchdog":
        from chroma.watchdog import run_watchdog

        return run_watchdog(argv[1:])
    known = {"gui", "probe", "status", "recover", "selftest", "pause", "reset", "quit",
             "-h", "--help", "--version"}
    if not argv or argv[0] not in known:
        argv = ["gui", *argv]
    args = build_parser().parse_args(argv)
    try:
        return {
            "gui": cmd_gui,
            "probe": cmd_probe,
            "status": cmd_status,
            "recover": cmd_recover,
            "selftest": cmd_selftest,
            "pause": cmd_remote,
            "reset": cmd_remote,
            "quit": cmd_remote,
        }[args.cmd](args)
    except RecoveryUnavailable as exc:
        print(f"chroma: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        return EXIT_ERROR


# ---------------------------------------------------------------------------


def cmd_gui(args) -> int:
    from chroma.app import run_gui

    journal_dir = _journal_dir(args)
    # Already running (for example minimised): bring it back.
    ok, window_id = control.answer(control.send(control.socket_path(journal_dir), "show"))
    if ok:
        if window_id.isdigit():
            startup.activate(int(window_id))  # as a direct user action: no flashing icon
        startup.complete()  # no new window: end the desktop's busy cursor now
        return EXIT_OK
    if getattr(sys, "frozen", False):  # the installed package only
        from chroma import desktop_icon

        try:
            desktop_icon.ensure()  # first start: put the eye on the desktop, once
        except Exception:  # noqa: BLE001 — a missing icon must never stop CHROMA
            pass
    spec = _spec(args, journal_dir)
    if spec.name == "x11":
        print("CHROMA: real X11 display mode. Emergency restore from a terminal:\n"
              "    chroma recover --backend x11", file=sys.stderr)
    return run_gui(spec, journal_dir, heartbeat_timeout=args.heartbeat_timeout)


def cmd_remote(args) -> int:
    """The menu icon's right-click entries: pause, reset, quit."""
    startup.complete()  # these open no window: end the desktop's busy cursor now
    journal_dir = _journal_dir(args)
    if control.answer(control.send(control.socket_path(journal_dir), args.cmd))[0]:
        return EXIT_OK
    if args.cmd == "reset":
        # Nothing is running: a palette left on by a crash is put right by recovery.
        argv = ["recover", "--backend", args.backend, "--journal-dir", str(journal_dir)]
        if args.mock_state:
            argv += ["--mock-state", args.mock_state]
        if args.display:
            argv += ["--display", args.display]
        return main(argv)
    print("CHROMA is not running.")
    return EXIT_OK


def _ramp_kind(r: GammaRamp) -> str:
    lin = GammaRamp.linear(r.size).red
    tol = 65535 // max(1, r.size - 1) + 1  # X servers differ: i*257 vs i<<8 for 256 entries
    if r.red == r.green == r.blue and all(abs(a - b) <= tol for a, b in zip(r.red, lin)):
        return "linear identity (no calibration loaded)"
    if r.red == r.green == r.blue:
        return "non-linear, equal channels (gamma/brightness adjusted)"
    return "non-linear, per-channel (calibration or another colour tool active)"


def cmd_probe(args) -> int:
    journal_dir = Path(args.journal_dir) if args.journal_dir else None
    if args.backend == "mock" and journal_dir is None:
        try:
            journal_dir = runtime_dir()
        except RecoveryUnavailable:
            journal_dir = None
    backend = create_backend(_spec(args, journal_dir))
    result: dict[str, Any] = {}
    try:
        caps = backend.probe()
        result["capabilities"] = caps.to_dict()
        units = []
        if caps.supported:
            for u in group_by_crtc(backend.enumerate_outputs()):
                ramp = backend.capture(u.representative()).ramp
                units.append({
                    "crtc_id": u.crtc_id,
                    "outputs": [
                        {"name": o.name, "monitor": o.monitor_name, "edid": bool(o.edid_hash)}
                        for o in u.outputs
                    ],
                    "gamma_size": u.gamma_size,
                    "ramp": _ramp_kind(ramp),
                    "ramp_sha256": ramp.fingerprint()[:16],
                })
        result["units"] = units
    except ChromaError as exc:
        result["error"] = str(exc)
    finally:
        backend.close()
    if args.json:
        print(json.dumps(result))
    else:
        c = result.get("capabilities", {})
        print(f"backend: {c.get('backend')}  supported: {c.get('supported')}")
        if c.get("reason"):
            print(f"reason: {c['reason']}")
        print(f"physical display: {c.get('mutates_physical_display')}  grayscale: {c.get('grayscale')}")
        for k, v in c.get("details", []):
            print(f"{k}: {v}")
        for u in result.get("units", []):
            outs = ", ".join(f"{o['name']}" + (f" ({o['monitor']})" if o["monitor"] else "") for o in u["outputs"])
            print(f"CRTC {u['crtc_id']}: {outs} — gamma size {u['gamma_size']}, {u['ramp']}")
        if "error" in result:
            print(f"error: {result['error']}")
    print("probe is read-only: no display was changed.", file=sys.stderr)
    supported = result.get("capabilities", {}).get("supported", False)
    return EXIT_OK if supported and "error" not in result else EXIT_ERROR


def cmd_status(args) -> int:
    journal_dir = _journal_dir(args)
    store = JournalStore(journal_dir)
    lock = OwnerLock(journal_dir)
    pid = lock.live_owner_pid()
    print(f"recovery dir: {journal_dir}")
    print(f"owner (watchdog): {'running, pid %d' % pid if pid else 'not running'}")
    try:
        j = store.load()
    except ChromaError as exc:
        print(f"journal: CORRUPT ({exc}) — `chroma recover --discard` removes it")
        return EXIT_INCOMPLETE
    if j is None:
        print("journal: none (no CHROMA ramp is active)")
        return EXIT_OK
    state = "active session" if pid else "STALE — run `chroma recover`"
    print(f"journal: {state}; backend {j.backend}; session {j.session_identity}")
    for rec in j.crtcs.values():
        outs = ", ".join(o[0] for o in rec.unit_identity[2])
        print(f"  CRTC {rec.crtc_id} [{outs}] applied={'yes' if rec.applied_fp else 'no'} "
              f"pending={'yes' if rec.pending_fp else 'no'}")
    return EXIT_OK if pid else EXIT_INCOMPLETE


def _take_ownership(lock: OwnerLock, out) -> bool:
    """Acquire the owner lock; if a live watchdog holds it, ask it to restore and exit."""
    if lock.acquire():
        return True
    pid = lock.live_owner_pid()
    if not pid or pid < 0 or not pid_is_chroma_watchdog(pid):
        out(f"owner lock is held by an unexpected process (pid {pid}); not touching anything")
        return False
    out(f"asking the running watchdog (pid {pid}) to restore and exit")
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if lock.acquire():
            return True
        time.sleep(0.1)
    out("watchdog did not exit within 10 s")
    return False


def cmd_recover(args) -> int:
    msgs: list[str] = []
    out = (lambda m: msgs.append(m)) if args.json else print
    journal_dir = _journal_dir(args)
    spec = _spec(args, journal_dir)
    store = JournalStore(journal_dir)
    lock = OwnerLock(journal_dir)
    result: dict[str, Any] = {"ok": False, "journal_cleared": False, "restored": []}

    def finish(code: int) -> int:
        result["message"] = " ".join(msgs)
        if args.json:
            print(json.dumps(result))
        return code

    if not _take_ownership(lock, out):
        return finish(EXIT_ERROR)
    backend = None
    try:
        if args.discard:
            store.clear()
            out("recovery journal discarded; no display was changed")
            result.update(ok=True, journal_cleared=True)
            return finish(EXIT_OK)
        try:
            exists = store.exists()
            j = store.load() if exists else None
        except ChromaError as exc:
            out(f"journal is corrupt ({exc}); nothing changed. Use --discard to remove it.")
            return finish(EXIT_INCOMPLETE)
        if j is None:
            out("nothing to recover: no CHROMA ramp is recorded as active")
            result.update(ok=True, journal_cleared=True)
            return finish(EXIT_OK)
        if j.backend != spec.name:
            out(f"journal was written by the {j.backend!r} backend; rerun with --backend {j.backend}")
            return finish(EXIT_ERROR)
        backend = create_backend(spec)
        caps = backend.probe()
        if not caps.supported:
            out(f"backend unavailable: {caps.reason}; nothing changed")
            return finish(EXIT_ERROR)
        rep = recover(store, backend, caps.session_identity, dry_run=args.dry_run, force=args.force)
        assert rep is not None
        out(rep.assessment.summary())
        if args.dry_run:
            out(f"dry run: would restore CRTCs {rep.assessment.restorable + rep.forced}")
            result.update(ok=True, dry_run=True, report=rep.to_dict())
            return finish(EXIT_OK)
        for crtc in rep.restored:
            out(f"CRTC {crtc}: original ramp restored and verified")
        for crtc, err in rep.failed.items():
            out(f"CRTC {crtc}: restore FAILED: {err}")
        result.update(ok=rep.journal_cleared, journal_cleared=rep.journal_cleared,
                      restored=rep.restored, report=rep.to_dict())
        if not rep.journal_cleared:
            out("some displays were left untouched (not provably CHROMA's ramp). "
                "Use --force to overwrite them with the recorded originals, or --discard to forget them.")
            return finish(EXIT_INCOMPLETE)
        return finish(EXIT_OK)
    except ChromaError as exc:
        out(f"recovery error: {exc}")
        return finish(EXIT_ERROR)
    finally:
        if backend is not None:
            backend.close()
        lock.release()


def cmd_selftest(args) -> int:
    """User-run test on the chosen backend: capture → apply (via watchdog) → Reset →
    verify; then apply → abrupt disconnect → watchdog restores → verify."""
    from chroma.presets import get_preset
    from chroma.watchdog import WatchdogClient

    journal_dir = _journal_dir(args)
    spec = _spec(args, journal_dir)
    if spec.name == "x11" and not args.yes:
        print(
            "This changes the colour of your real display(s) for a few seconds, twice.\n"
            "It never touches hardware brightness. If anything looks wrong afterwards run:\n"
            "    chroma recover --backend x11\n"
            "Last resort (discards any loaded calibration): xrandr --output <NAME> --gamma 1:1:1\n"
            "Type YES (the whole word, in capitals) to continue: ", end="", flush=True)
        answer = sys.stdin.readline().strip()
        if answer != "YES":
            print(f"aborted: you typed {answer!r}, not YES; nothing changed")
            return EXIT_USAGE

    reader = create_backend(spec)  # read-only reference reads in this process

    def fingerprints() -> dict[int, str]:
        return {u.crtc_id: reader.capture(u.representative()).ramp.fingerprint()
                for u in group_by_crtc(reader.enumerate_outputs())}

    settings = get_preset("warm_ivory").settings(0.25)
    ok = True
    try:
        caps = reader.probe()
        if not caps.supported:
            print(f"unsupported: {caps.reason}")
            return EXIT_ERROR
        before = fingerprints()
        for phase in ("reset", "crash"):
            client = WatchdogClient(spec, journal_dir)
            client.start()
            rep = client.open()
            if rep.state != "ready":
                print(f"[{phase}] session not ready: {rep.state}: {rep.message}")
                client.close()
                return EXIT_ERROR
            changed = client.apply_filter(settings)
            mid = fingerprints()
            print(f"[{phase}] applied Warm Ivory 25% to CRTCs {changed}; ramps changed: "
                  f"{sorted(c for c in mid if mid[c] != before.get(c))}")
            end = time.monotonic() + args.seconds
            while time.monotonic() < end:
                client.ping()
                time.sleep(0.5)
            if phase == "reset":
                client.restore_all()
                client.close()
            else:
                pid = client.proc.pid
                client._mark_dead("simulated GUI crash")  # close the socket, no shutdown
                client.proc.wait(timeout=10)
                print(f"[{phase}] watchdog pid {pid} exited with {client.proc.returncode} after disconnect")
            after = fingerprints()
            same = after == before
            ok &= same
            print(f"[{phase}] byte-for-byte restoration: {'PASS' if same else 'FAIL'}")
        if JournalStore(journal_dir).exists():
            ok = False
            print("journal still present: FAIL (run `chroma recover`)")
    except ChromaError as exc:
        print(f"selftest error: {exc}\nRun `chroma recover --backend {spec.name}` if the display looks wrong.")
        return EXIT_ERROR
    finally:
        reader.close()
    print("SELFTEST", "PASS" if ok else "FAIL")
    return EXIT_OK if ok else EXIT_INCOMPLETE
