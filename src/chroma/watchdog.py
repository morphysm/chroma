"""Watchdog / owner helper process (SDD §5).

The watchdog is the only process that touches the display. It holds the owner lock,
runs an ``OwnerSession`` and serves the GUI over a private socketpair using
newline-delimited JSON. It restores the captured ramps and exits when:

* the GUI asks it to shut down (normal quit);
* the socket reaches EOF — the GUI exited or was killed, even with SIGKILL;
* no message arrives within the heartbeat timeout (GUI hung);
* it receives SIGTERM, SIGINT or SIGHUP.

It runs in its own session (``setsid``) so a Ctrl+C aimed at the GUI's terminal does
not race the GUI's own orderly shutdown. Signals are handled only at loop boundaries
(via a wakeup fd), never in the middle of a ramp write. Idle waiting is a blocking
``select`` — no polling loop (A18). Timing uses CLOCK_MONOTONIC, which does not advance
during system suspend, so resume does not fire a spurious heartbeat expiry.

The watchdog imports neither Qt nor anything GUI-related.
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import select
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from chroma.backends import BackendSpec, create_backend
from chroma.models import (
    WIRE_EXCEPTIONS,
    ChromaError,
    ControlUnit,
    WatchdogUnavailable,
    unit_from_dict,
    unit_to_dict,
)
from chroma.ramps import FilterSettings
from chroma.session import OpenReport, OwnerSession, RestoreReport

PROTOCOL_VERSION = 2  # 2: ping returns the display epoch; apply_settings
DEFAULT_HEARTBEAT_INTERVAL = 2.0
DEFAULT_HEARTBEAT_TIMEOUT = 15.0
DEFAULT_TOPOLOGY_INTERVAL = 2.0  # read-only display check; no writes unless something changed
MAX_LINE = 4 * 1024 * 1024
log = logging.getLogger("chroma.watchdog")


# ---------------------------------------------------------------------------
# Server (runs in the watchdog process)
# ---------------------------------------------------------------------------


class _Server:
    def __init__(
        self,
        sock: socket.socket,
        session: OwnerSession,
        heartbeat_timeout: float,
        topology_interval: float = DEFAULT_TOPOLOGY_INTERVAL,
    ):
        self.sock = sock
        self.session = session
        self.timeout = heartbeat_timeout
        self.topology_interval = topology_interval
        self.buf = b""
        self.exit_reason = ""
        self.exit_code = 0
        self._signals: list[int] = []
        self._sig_r, self._sig_w = os.pipe()
        os.set_blocking(self._sig_r, False)
        os.set_blocking(self._sig_w, False)

    def _install_signals(self) -> None:
        signal.set_wakeup_fd(self._sig_w, warn_on_full_buffer=False)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda signum, _frame: self._signals.append(signum))
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)

    def serve(self) -> int:
        self._install_signals()
        deadline = time.monotonic() + self.timeout
        next_poll = time.monotonic() + self.topology_interval
        while not self.exit_reason:
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                self._finish("heartbeat expired", code=0)
                break
            if self.topology_interval > 0 and now >= next_poll:
                self._poll_topology()
                next_poll = time.monotonic() + self.topology_interval
            wait = remaining
            if self.topology_interval > 0:
                wait = max(0.0, min(remaining, next_poll - time.monotonic()))
            try:
                ready, _, _ = select.select([self.sock, self._sig_r], [], [], wait)
            except InterruptedError:  # pragma: no cover - PEP 475 retries
                ready = []
            if self._signals or self._sig_r in ready:
                self._drain_sig()
                if self._signals:
                    self._finish(f"signal {signal.Signals(self._signals[0]).name}", code=0)
                    break
            if self.sock in ready:
                try:
                    chunk = self.sock.recv(65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    self._finish("client disconnected", code=0)
                    break
                deadline = time.monotonic() + self.timeout
                self.buf += chunk
                if len(self.buf) > MAX_LINE:
                    self._finish("oversized message", code=2)
                    break
                while b"\n" in self.buf and not self.exit_reason:
                    line, self.buf = self.buf.split(b"\n", 1)
                    self._handle_line(line)
        return self.exit_code

    def _poll_topology(self) -> None:
        try:
            if self.session.poll():
                log.info("handled on its own: %s", self.session.last_event)
        except Exception:  # noqa: BLE001 — a failed check must never kill the owner
            log.exception("display check failed")

    def _drain_sig(self) -> None:
        try:
            while os.read(self._sig_r, 64):
                pass
        except BlockingIOError:
            pass

    def _finish(self, reason: str, code: int, restore: bool = True) -> RestoreReport | None:
        self.exit_reason = reason
        log.info("watchdog exiting: %s", reason)
        report = None
        try:
            report = self.session.close(restore=restore)
            if report is not None and not report.journal_cleared:
                log.warning("restore incomplete on exit: %s", report.to_dict())
                code = code or 3
        except Exception:  # noqa: BLE001
            log.exception("restore on exit failed; journal kept for `chroma recover`")
            code = code or 3
        self.exit_code = code
        return report

    def _send(self, obj: dict[str, Any]) -> None:
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        try:
            self.sock.sendall(data)
        except OSError:
            pass  # client gone; EOF handling restores

    def _handle_line(self, line: bytes) -> None:
        try:
            req = json.loads(line)
            rid = req.get("id")
            op = req["op"]
            params = req.get("params", {})
        except (ValueError, KeyError, AttributeError):
            self._send({"id": None, "ok": False, "error": {"type": "ChromaError", "message": "bad request"}})
            return
        try:
            result = self._dispatch(op, params)
            self._send({"id": rid, "ok": True, "result": result})
        except ChromaError as exc:
            self._send({"id": rid, "ok": False, "error": _wire_error(exc)})
        except Exception as exc:  # noqa: BLE001
            log.exception("unexpected error in %s", op)
            self._send({"id": rid, "ok": False, "error": {"type": "ChromaError", "message": f"{type(exc).__name__}: {exc}"}})

    def _dispatch(self, op: str, p: dict[str, Any]) -> Any:
        s = self.session
        if op == "hello":
            return {"protocol": PROTOCOL_VERSION, "pid": os.getpid()}
        if op == "ping":
            return s.ping()
        if op == "open":
            return s.open().to_dict()
        if op == "status":
            return s.status()
        if op == "units":
            return [unit_to_dict(u) for u in s.units()]
        if op == "apply_filter":
            settings = FilterSettings.from_dict(p["settings"])
            crtcs = p.get("crtcs")
            return s.apply_filter(settings, crtcs)
        if op == "apply_settings":
            per_crtc = {int(k): FilterSettings.from_dict(v) for k, v in dict(p["settings"]).items()}
            epoch = p.get("epoch")
            return s.apply_settings(per_crtc, None if epoch is None else int(epoch))
        if op == "restore_all":
            return s.restore_all().to_dict()
        if op == "resume":
            return s.resume().to_dict()
        if op == "resolve_stale":
            return s.resolve_stale(str(p["action"])).to_dict()
        if op == "shutdown":
            report = self._finish("shutdown requested", code=0, restore=bool(p.get("restore", True)))
            return report.to_dict() if report else None
        raise ChromaError(f"unknown op {op!r}")


def _wire_error(exc: ChromaError) -> dict[str, Any]:
    return {"type": type(exc).__name__, "message": exc.message or str(exc), "data": exc.data}


def _setup_logging(journal_dir: Path) -> None:
    # Local, bounded log (SDD §7). Never the inherited stderr: if the GUI dies the
    # pipe would break exactly when the restore path needs to run.
    handler = logging.handlers.RotatingFileHandler(
        journal_dir / "watchdog.log", maxBytes=256 * 1024, backupCount=1
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger("chroma")
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)


def run_watchdog(argv: Iterable[str]) -> int:
    ap = argparse.ArgumentParser(prog="chroma watchdog")
    ap.add_argument("--fd", type=int, required=True)
    ap.add_argument("--journal-dir", required=True)
    ap.add_argument("--heartbeat-timeout", type=float, default=DEFAULT_HEARTBEAT_TIMEOUT)
    ap.add_argument("--topology-interval", type=float, default=DEFAULT_TOPOLOGY_INTERVAL)
    ap.add_argument("--backend", default="mock")
    ap.add_argument("--mock-state")
    ap.add_argument("--display")
    a = ap.parse_args(list(argv))
    journal_dir = Path(a.journal_dir)
    from chroma.recovery import ensure_private_dir

    ensure_private_dir(journal_dir)
    _setup_logging(journal_dir)
    sock = socket.socket(fileno=a.fd)
    spec = BackendSpec(a.backend, a.mock_state, a.display)
    backend = create_backend(spec)
    session = OwnerSession(backend, journal_dir, supervised=True)
    log.info("watchdog started pid=%d backend=%s", os.getpid(), spec.name)
    server = _Server(sock, session, a.heartbeat_timeout, a.topology_interval)
    try:
        return server.serve()
    finally:
        sock.close()


# ---------------------------------------------------------------------------
# Client (runs in the GUI / CLI process)
# ---------------------------------------------------------------------------


class WatchdogClient:
    """Proxy implementing ``SessionAPI`` by talking to a watchdog process.

    Synchronous and single-threaded on purpose: calls are short, and the GUI thread
    is the only caller, so there is nothing to marshal between threads.
    Any transport failure marks the client dead and raises ``WatchdogUnavailable``;
    after that every mutating call is refused (A20).
    """

    def __init__(
        self,
        spec: BackendSpec,
        journal_dir: Path | str,
        *,
        heartbeat_timeout: float = DEFAULT_HEARTBEAT_TIMEOUT,
        topology_interval: float = DEFAULT_TOPOLOGY_INTERVAL,
        request_timeout: float = 10.0,
        python: str | None = None,
    ):
        self.spec = spec
        self.journal_dir = Path(journal_dir)
        self.heartbeat_timeout = heartbeat_timeout
        self.topology_interval = topology_interval
        self.request_timeout = request_timeout
        self.python = python
        self.proc: subprocess.Popen | None = None
        self.sock: socket.socket | None = None
        self.dead = False
        self.dead_reason = ""
        self._next_id = 0
        self._buf = b""

    # lifecycle ---------------------------------------------------------------

    def start(self) -> int:
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        cmd = [
            *chroma_command(self.python), "watchdog",
            "--fd", str(child.fileno()),
            "--journal-dir", str(self.journal_dir),
            "--heartbeat-timeout", str(self.heartbeat_timeout),
            "--topology-interval", str(self.topology_interval),
            *self.spec.to_args(),
        ]
        try:
            self.proc = subprocess.Popen(
                cmd,
                pass_fds=(child.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            parent.close()
            child.close()
            raise WatchdogUnavailable(f"could not start the watchdog: {exc}") from exc
        child.close()
        self.sock = parent
        self.sock.settimeout(self.request_timeout)
        hello = self._call("hello")
        if hello.get("protocol") != PROTOCOL_VERSION:
            self._mark_dead("protocol mismatch")
            raise WatchdogUnavailable("watchdog protocol mismatch")
        return int(hello["pid"])

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    @property
    def alive(self) -> bool:
        return not self.dead and self.proc is not None and self.proc.poll() is None

    def _mark_dead(self, reason: str) -> None:
        if not self.dead:
            self.dead = True
            self.dead_reason = reason
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _call(self, op: str, **params: Any) -> Any:
        if self.dead or self.sock is None:
            raise WatchdogUnavailable(f"watchdog is not running ({self.dead_reason or 'not started'})")
        self._next_id += 1
        rid = self._next_id
        msg = (json.dumps({"id": rid, "op": op, "params": params}, separators=(",", ":")) + "\n").encode()
        try:
            self.sock.sendall(msg)
            while b"\n" not in self._buf:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise ConnectionError("watchdog closed the connection")
                self._buf += chunk
                if len(self._buf) > MAX_LINE:
                    raise ConnectionError("oversized reply")
        except (OSError, ConnectionError) as exc:
            self._mark_dead(f"{type(exc).__name__}: {exc}")
            raise WatchdogUnavailable(f"lost contact with the watchdog ({exc})") from exc
        line, self._buf = self._buf.split(b"\n", 1)
        reply = json.loads(line)
        if reply.get("id") != rid:
            self._mark_dead("reply id mismatch")
            raise WatchdogUnavailable("watchdog protocol error")
        if reply.get("ok"):
            return reply.get("result")
        err = reply.get("error") or {}
        cls = WIRE_EXCEPTIONS.get(err.get("type", ""), ChromaError)
        raise cls(err.get("message", "watchdog error"), err.get("data"))

    # SessionAPI -------------------------------------------------------------

    def open(self) -> OpenReport:
        return OpenReport.from_dict(self._call("open"))

    def units(self) -> list[ControlUnit]:
        return [unit_from_dict(u) for u in self._call("units")]

    def apply_filter(self, settings: FilterSettings, crtcs: Iterable[int] | None = None) -> list[int]:
        return list(self._call("apply_filter", settings=settings.to_dict(),
                               crtcs=None if crtcs is None else list(crtcs)))

    def apply_settings(self, per_crtc: Mapping[int, FilterSettings], epoch: int | None = None) -> list[int]:
        return list(self._call("apply_settings", epoch=epoch,
                               settings={str(c): st.to_dict() for c, st in per_crtc.items()}))

    def restore_all(self) -> RestoreReport:
        return RestoreReport.from_dict(self._call("restore_all"))

    def resume(self) -> OpenReport:
        return OpenReport.from_dict(self._call("resume"))

    def resolve_stale(self, action: str) -> OpenReport:
        return OpenReport.from_dict(self._call("resolve_stale", action=action))

    def status(self) -> dict[str, Any]:
        return self._call("status")

    def ping(self) -> int:
        return int(self._call("ping"))

    def close(self, restore: bool = True, wait: float = 5.0) -> RestoreReport | None:
        """Orderly shutdown. Falls back to SIGTERM (the watchdog restores on it)."""
        report = None
        if self.alive:
            try:
                res = self._call("shutdown", restore=restore)
                report = RestoreReport.from_dict(res) if res else None
            except ChromaError:
                pass
        self._mark_dead("closed")
        if self.proc is not None:
            try:
                self.proc.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=wait)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
        return report


def chroma_command(python: str | None = None) -> list[str]:
    """How to start another chroma process (watchdog, recovery).

    In the packaged app (PyInstaller sets ``sys.frozen``) the bundled program is
    ``sys.executable`` and takes chroma's arguments directly; otherwise it is
    ``python -m chroma``."""
    if python is None and getattr(sys, "frozen", False):
        return [sys.executable]
    return [python or sys.executable, "-m", "chroma"]


def run_recovery_process(
    spec: BackendSpec, journal_dir: Path | str, *, python: str | None = None, timeout: float = 30.0
) -> dict[str, Any]:
    """Run ``chroma recover --json`` in a fresh short-lived process.

    Used by the GUI when the watchdog dies, so the GUI process itself never touches
    the display (SDD §4: no GUI code manipulates X11)."""
    cmd = [*chroma_command(python), "recover", "--json",
           "--journal-dir", str(journal_dir), *spec.to_args()]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "message": f"recovery process failed: {exc}"}
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "message": f"recovery process exited {out.returncode}: {out.stderr.strip()[-300:]}"}


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run_watchdog(sys.argv[1:]))
