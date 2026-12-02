"""Mock display backend.

Simulates CRTCs, outputs, existing calibration, topology changes, failing CRTCs and
other gamma controllers. Never touches a real display.

In-memory by default. With ``state_path`` the simulated display lives in a JSON file
(guarded by ``fcntl.flock``) so the GUI, the watchdog, the recovery CLI and the test
harness — separate processes — observe one shared "display". That is what makes
process-kill tests (A05, A20) meaningful without hardware.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
from typing import Any, Iterator

from chroma.models import (
    MAX_CHANNEL,
    BackendError,
    BackendUnavailable,
    Capabilities,
    GammaRamp,
    GammaSnapshot,
    Output,
    TopologyChanged,
    output_from_dict,
    output_to_dict,
)

STATE_VERSION = 1


def calibrated_ramp(size: int, exponents=(0.92, 0.95, 1.08), peaks=(1.0, 0.98, 0.94)) -> GammaRamp:
    """A deliberately non-linear 'existing calibration' so tests can prove CHROMA
    restores what was there, not a generic 1:1 ramp (A19)."""
    chans = []
    for exp, peak in zip(exponents, peaks):
        if size == 1:
            chans.append((int(MAX_CHANNEL * peak),))
            continue
        chans.append(
            tuple(
                min(MAX_CHANNEL, int(round(MAX_CHANNEL * peak * (i / (size - 1)) ** exp)))
                for i in range(size)
            )
        )
    return GammaRamp(*chans)


def default_state() -> dict[str, Any]:
    """Two CRTCs: a calibrated 1024-entry laptop panel, and a 256-entry CRTC driving
    two mirrored outputs (clone mode, A14)."""
    outputs = [
        Output("MOCK-eDP-1", crtc_id=63, gamma_size=1024, output_id=101, edid_hash="a1b2c3d4e5f60718", monitor_name="Mock Panel"),
        Output("MOCK-HDMI-1", crtc_id=64, gamma_size=256, output_id=102, edid_hash="0f1e2d3c4b5a6978", monitor_name="Mock Monitor"),
        Output("MOCK-DP-1", crtc_id=64, gamma_size=256, output_id=103, edid_hash="99aa88bb77cc66dd", monitor_name="Mock Projector"),
    ]
    ramps = {63: calibrated_ramp(1024), 64: GammaRamp.linear(256)}
    return _make_state(outputs, ramps)


def _make_state(outputs: list[Output], ramps: dict[int, GammaRamp]) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "environment": {"supported": True, "reason": ""},
        "outputs": [output_to_dict(o) for o in outputs],
        "ramps": {str(k): _enc(v) for k, v in ramps.items()},
        "faults": {"fail_apply": {}, "corrupt_readback": []},
        "write_log": [],
        "read_count": 0,
    }


def _enc(r: GammaRamp) -> dict[str, Any]:
    return {"size": r.size, "data": base64.b64encode(r.to_bytes()).decode("ascii")}


def _dec(d: dict[str, Any]) -> GammaRamp:
    return GammaRamp.from_bytes(base64.b64decode(d["data"]), int(d["size"]))


class MockBackend:
    name = "mock"

    def __init__(self, state_path: Path | None = None, state: dict[str, Any] | None = None):
        self._path = Path(state_path) if state_path else None
        self._mem: dict[str, Any] | None = None
        if self._path is None:
            self._mem = copy.deepcopy(state) if state is not None else default_state()
        elif state is not None or not self._path.exists():
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._locked() as st:
                st.clear()
                st.update(copy.deepcopy(state) if state is not None else default_state())

    # -- state plumbing ----------------------------------------------------

    @contextlib.contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        if self._path is None:
            assert self._mem is not None
            yield self._mem
            return
        lock_path = self._path.with_name(self._path.name + ".lock")
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                st = json.loads(self._path.read_text()) if self._path.exists() else {}
            except (OSError, ValueError) as exc:
                raise BackendError(f"mock state unreadable: {exc}") from exc
            try:
                yield st
            finally:
                # Persist even when the block raised: fault counters must decrement.
                tmp = self._path.with_name(self._path.name + f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(st))
                os.replace(tmp, self._path)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @staticmethod
    def _outputs(st: dict[str, Any]) -> list[Output]:
        return [output_from_dict(o) for o in st["outputs"]]

    @staticmethod
    def _find(st: dict[str, Any], output: Output) -> Output:
        for o in MockBackend._outputs(st):
            if o.crtc_id == output.crtc_id and o.name == output.name:
                if o.gamma_size != output.gamma_size:
                    raise TopologyChanged(
                        f"CRTC {o.crtc_id} gamma size changed {output.gamma_size} -> {o.gamma_size}"
                    )
                return o
        raise TopologyChanged(f"output {output.name} no longer on CRTC {output.crtc_id}")

    # -- ColorBackend --------------------------------------------------------

    def probe(self) -> Capabilities:
        with self._locked() as st:
            env = st["environment"]
            return Capabilities(
                backend="mock",
                supported=bool(env["supported"]),
                reason=str(env.get("reason", "")) or ("" if env["supported"] else "unsupported"),
                mutates_physical_display=False,
                session_identity="mock:session-1",
                grayscale=False,
                details=(("note", "simulated display; no physical output is changed"),),
            )

    def enumerate_outputs(self) -> list[Output]:
        with self._locked() as st:
            if not st["environment"]["supported"]:
                raise BackendUnavailable(st["environment"].get("reason", "unsupported"))
            return self._outputs(st)

    def capture(self, output: Output) -> GammaSnapshot:
        with self._locked() as st:
            o = self._find(st, output)
            st["read_count"] = st.get("read_count", 0) + 1
            ramp = _dec(st["ramps"][str(o.crtc_id)])
            if o.crtc_id in st["faults"].get("corrupt_readback", []):
                r = list(ramp.red)
                r[-1] = (r[-1] + 1) % (MAX_CHANNEL + 1)
                ramp = GammaRamp(tuple(r), ramp.green, ramp.blue)
            names = tuple(sorted(x.name for x in self._outputs(st) if x.crtc_id == o.crtc_id))
            return GammaSnapshot(crtc_id=o.crtc_id, output_names=names, ramp=ramp)

    def apply(self, output: Output, ramp: GammaRamp) -> None:
        with self._locked() as st:
            o = self._find(st, output)
            if ramp.size != o.gamma_size:
                raise BackendError(f"ramp size {ramp.size} != gamma size {o.gamma_size}")
            fails = st["faults"]["fail_apply"]
            key = str(o.crtc_id)
            if key in fails and fails[key] != 0:
                if fails[key] > 0:
                    fails[key] -= 1
                raise BackendError(f"simulated X error on CRTC {o.crtc_id}")
            st["ramps"][key] = _enc(ramp)
            st["write_log"].append([o.crtc_id, ramp.fingerprint()[:16]])

    def restore(self, snapshot: GammaSnapshot) -> None:
        with self._locked() as st:
            outs = [o for o in self._outputs(st) if o.crtc_id == snapshot.crtc_id]
        if not outs:
            raise TopologyChanged(f"CRTC {snapshot.crtc_id} no longer active")
        self.apply(outs[0], snapshot.ramp)

    def close(self) -> None:
        pass

    # -- test / simulation hooks (not part of ColorBackend) --------------------

    def current_ramp(self, crtc_id: int) -> GammaRamp:
        with self._locked() as st:
            return _dec(st["ramps"][str(crtc_id)])

    def read_count(self) -> int:
        with self._locked() as st:
            return int(st.get("read_count", 0))

    def set_ramp_externally(self, crtc_id: int, ramp: GammaRamp) -> None:
        """Simulate another gamma controller (Night Light, Redshift, colord...)."""
        with self._locked() as st:
            st["ramps"][str(crtc_id)] = _enc(ramp)

    def inject_apply_failure(self, crtc_id: int, times: int = 1) -> None:
        """Fail the next ``times`` applies on a CRTC (-1 = always, 0 = clear)."""
        with self._locked() as st:
            st["faults"]["fail_apply"][str(crtc_id)] = times

    def corrupt_readback(self, crtc_id: int, enabled: bool = True) -> None:
        with self._locked() as st:
            lst = st["faults"].setdefault("corrupt_readback", [])
            if enabled and crtc_id not in lst:
                lst.append(crtc_id)
            if not enabled and crtc_id in lst:
                lst.remove(crtc_id)

    def set_topology(self, outputs: list[Output], ramps: dict[int, GammaRamp] | None = None) -> None:
        """Simulate hotplug / re-arrangement. Ramps of surviving CRTCs are kept."""
        with self._locked() as st:
            st["outputs"] = [output_to_dict(o) for o in outputs]
            for o in outputs:
                key = str(o.crtc_id)
                if ramps and o.crtc_id in ramps:
                    st["ramps"][key] = _enc(ramps[o.crtc_id])
                elif key not in st["ramps"] or _dec(st["ramps"][key]).size != o.gamma_size:
                    st["ramps"][key] = _enc(GammaRamp.linear(o.gamma_size))

    def set_environment(self, supported: bool, reason: str = "") -> None:
        with self._locked() as st:
            st["environment"] = {"supported": supported, "reason": reason}

    def write_count(self) -> int:
        with self._locked() as st:
            return len(st["write_log"])

    def outputs(self) -> list[Output]:
        with self._locked() as st:
            return self._outputs(st)
