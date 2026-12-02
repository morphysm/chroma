# Milestone 0.1 — report (2026-12-02)

## Environment inspected

| Item | Found |
|---|---|
| OS | Linux Mint 22.3 (Zena), kernel 7.0.0-44-generic, x86_64, 12 CPUs, 15 GiB RAM |
| Session | `XDG_SESSION_TYPE=x11`, `XDG_CURRENT_DESKTOP=X-Cinnamon`, `DISPLAY=:0`, no `WAYLAND_DISPLAY` |
| Python | 3.12.3 (system), venv in `.venv/` |
| Native libs | `libX11.so.6`, `libXrandr.so.2` present; **`libxcb-cursor0` missing** (needed by the Qt xcb plugin) |
| Gamma tools | `xrandr`, `xgamma` present; no redshift, gammastep, xcalib or dispwin |
| Night Light | `org.cinnamon.settings-daemon.plugins.color night-light-enabled = false` |
| Virtual X | `Xvfb`, `Xephyr` installed (used for the private X11 test) |
| Host display | not reachable from the development sandbox (by design). No host display test was run |

## Dependencies

Declared in `pyproject.toml`:

| Package | Version installed | Role |
|---|---|---|
| PySide6-Essentials | 6.12.1 (+ shiboken6 6.12.1) | GUI (QtCore/QtGui/QtWidgets/QtTest) |
| pytest (dev extra) | 9.2.0 (+ iniconfig 2.3.1, packaging 26.4, pluggy 1.7.0, Pygments 2.21.0) | tests |
| setuptools ≥ 68, wheel | build only | packaging |

System, not pip-installable:

- `libX11.so.6` and `libXrandr.so.2`, loaded through ctypes by the X11 backend.
- `libxcb-cursor0`, needed for the GUI on X11 (`sudo apt install libxcb-cursor0`).
- `Xvfb`, needed only for the opt-in X11 integration tests.

Everything else comes from the standard library (ctypes, fcntl, select, socket.socketpair, json, hashlib).

## Test results

The full suite was run inside the development sandbox with the mock backend, `DISPLAY`
removed and XDG dirs pointed at temp dirs:

```
$ .venv/bin/python -m pytest
208 passed, 3 skipped in 12.77s       (skipped = opt-in Xvfb tests)
```

The process-based tests were repeated 5 times with no flakes:
`tests/test_watchdog.py tests/test_ui.py tests/test_cli.py tests/test_recovery.py` gave 61 passed each run.

X11 backend against a private Xvfb server. This was run outside the sandbox, because Xvfb
needs `/tmp` for its lock file. Xvfb was display `:1`, and the test refuses to run if
its display equals the host's:

```
$ CHROMA_XVFB_TESTS=1 .venv/bin/python -m pytest tests/test_x11_xvfb.py
3 passed in 0.21s
```

Supervised end-to-end runs on the same private Xvfb, through the real watchdog process:

```
$ chroma probe --backend x11 --display <xvfb>
backend: x11  supported: True   randr: 1.6
CRTC 59: screen — gamma size 256
$ chroma selftest --yes --seconds 0.5 --backend x11 --display <xvfb>
[reset] applied Warm Ivory 25% to CRTCs [59]; ramps changed: [59]
[reset] byte-for-byte restoration: PASS
[crash] applied Warm Ivory 25% to CRTCs [59]; ramps changed: [59]
[crash] watchdog pid … exited with 0 after disconnect
[crash] byte-for-byte restoration: PASS
SELFTEST PASS
```

Resource measurement: the real `chroma` GUI ran on the mock backend with
`QT_QPA_PLATFORM=offscreen`, idle, sampled over 10 s. This is not a measurement on the
target desktop compositor.

| | GUI | watchdog | total |
|---|---|---|---|
| RSS | 73.1 MiB | 20.9 MiB | 94.0 MiB (target < 150 MiB) |
| idle CPU | 0.00 % | 0.00 % | (target < 1 %) |

On SIGTERM the GUI exited with code 0 and the watchdog exited after restoring.

## Acceptance tests (SDD §10)

| ID | 0.1 status | Evidence |
|---|---|---|
| A01 | **pass** (mock) | `test_session::test_a01…`, `test_controller::test_a01…`, `test_ui::test_a01…` — neutral start, zero writes |
| A02 | **pass** | `test_ramps::test_a02…` — 7 presets × 7 baselines, bytes identical |
| A03 | **pass** | `test_ramps::test_a03…`, `test_session::test_a03_100_changes_no_drift` |
| A04 | **pass** (mock + Xvfb) | `test_session::test_a04…`, `test_watchdog::test_normal_quit…`, `test_ui::test_close_restores`, `test_ui::test_gui_process_signal_quits_and_restores` (SIGTERM, SIGINT), Xvfb selftest |
| A05 | **pass** (mock + Xvfb) | `test_watchdog::test_a05_kill_gui_watchdog_restores` (real SIGKILL of a GUI process), heartbeat expiry, SIGTERM/SIGINT/SIGHUP to the watchdog; Xvfb selftest "crash" phase |
| A06 | **pass** | `test_recovery::test_a06…` (foreign change, changed EDID, different session), corrupt journal → explicit decision |
| A07 | **pass** | `test_session::test_a07…` (rollback to baseline, rollback to previous filter, rollback failure → suspended + journal kept) |
| A08 | **pass** | `test_x11_probe`, `test_cli::test_a08…` (no `DISPLAY`; Wayland with `DISPLAY` also set), `test_session::test_a08…` |
| A09 | **pass, reactive only** | `test_session::test_a09…`, `test_controller::test_external_change…` — detected at apply/reset, not by polling (0.4) |
| A10 | n/a in 0.1 | information panels are milestone 0.2 |
| A11 | **partial** | invalid gains, strength and dimming rejected (`test_ramps::test_a11…`); corrupt *journal* → safe state. Settings file is milestone 0.3 |
| A12 | n/a in 0.1 | scheduler is milestone 0.4 |
| A13 | n/a in 0.1 | Reset → neutral is tested; schedule pausing is milestone 0.4 |
| A14 | **pass** (mock) | `test_session::test_a14…` — two outputs on one CRTC = one control, one write |
| A15 | **pass** | `test_ramps::test_a15…`, `test_controller::test_a15…`, `test_ui::test_a15…` |
| A16 | **pass** | `test_offline` — no network imports, only socketpair sockets, runtime calls denied and never attempted |
| A17 | **basic** | `test_ui::test_a17…` — tab focus, accessible names, Ctrl+R. A full accessibility review is milestone 0.5 |
| A18 | **pass** | `test_watchdog::test_a18…` (< 0.1 s CPU over 2 s of heartbeats, zero writes), `test_session::test_unchanged_settings_do_not_rewrite` |
| A19 | **pass** (mock + Xvfb) | `test_session::test_a19…`; Xvfb test applies a non-identity "calibration" and proves an exact round-trip |
| A20 | **pass** | `test_session::test_a20…` (physical backend without watchdog refused), `test_watchdog::test_a20…` (killed or missing watchdog → refused, zero writes) |

## Owner-run results on the physical machine (2026-12-02)

| Step | Result |
|---|---|
| `pytest` | 208 passed, 3 skipped |
| `chroma` (mock GUI) | started and exited with no error output |
| `chroma probe --backend x11` | read-only; `supported: True`, RandR 1.6, `:0`, CRTC 62 → HDMI-1 (C34H89x), gamma size 1024, linear identity (no calibration loaded) |
| `chroma selftest --backend x11` (attempt 1) | aborted before any change: the owner answered `y`. The prompt now asks for the whole word in capitals and echoes the answer |
| `chroma selftest --backend x11` (attempt 2) | **SELFTEST PASS**. Warm Ivory 25% applied to CRTC 62 → `[reset] byte-for-byte restoration: PASS`; applied again, GUI-side disconnect → `[crash] watchdog … exited with 0 after disconnect`, `[crash] byte-for-byte restoration: PASS` |
| GUI | the owner reports it "looked nice" and that Daylight looks like the normal screen. Not confirmed whether it was run on the mock or the x11 backend |

## Not done / unverified

- The physical-monitor test covers a single monitor with a linear ramp (no calibration). Not tested: a loaded calibration (vcgt), several monitors, mirrored outputs on real hardware, or hotplug.
- The GUI has not been opened on the real Cinnamon desktop, because `libxcb-cursor0` is missing.
- Per-output selection is not implemented in 0.1; filters apply to all controllable CRTCs (milestone 0.3).
- The educational copy (`palette_info.json`) has not been written (milestone 0.2).

## User-run physical display test (when you approve it)

1. `sudo apt install libxcb-cursor0` (only needed for the GUI).
2. `.venv/bin/python -m pytest` and confirm everything passes.
3. `.venv/bin/chroma probe --backend x11`. This is read-only. Check that your monitor and gamma size are listed.
4. `.venv/bin/chroma selftest --backend x11`. Type `YES`. The screen turns slightly warm for about 3 s, twice. Expect `SELFTEST PASS`.
5. If anything looks wrong: `.venv/bin/chroma recover --backend x11`. Last resort: `xrandr --output <NAME> --gamma 1:1:1`.
