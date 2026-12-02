# Architecture decisions and SDD deviations — milestones 0.1 and 0.2

Each entry gives the decision and the reason for it. The SDD itself is unchanged.

## A. Architecture decisions

**ADR-01: The watchdog is the owner process.** SDD §4 allows "one dedicated owner
thread or process" and §5 asks for "a separate watchdog/helper process that owns the
session". In 0.1 one process does both jobs: `chroma watchdog` holds the owner lock,
the journal and an `OwnerSession`, and it is the only process that calls the backend.
The GUI is a client (`WatchdogClient`) and never opens a gamma-capable X connection.
X11 calls are serialised because a single thread in a single process makes them.
Synchronous calls from the GUI thread need no cross-thread marshalling.

**ADR-02: All safety policy lives in `session.OwnerSession`.** Backends only read and
write ramps. The session enforces the safety rules:
- capture before mutation
- journal before mutation
- derive every ramp from the baseline
- read back every write
- roll back and report on any failure
- suspend on a foreign change
- restore only verified-owned ramps
- refuse physical mutation without supervision (A20)

The class is Qt-free and backend-agnostic. That lets tests drive it in-process with the
mock backend and lets the watchdog serve it unchanged.

**ADR-03: Ownership is proven by fingerprint.** For each CRTC the journal stores:
- the baseline ramp
- the SHA-256 of the last verified ramp CHROMA applied
- the SHA-256 of the ramp being written (`pending`), stored before the write

A CRTC is restored only when its current ramp's fingerprint matches one of these and
its unit identity is unchanged:
`(crtc_id, gamma_size, sorted (output name, output XID, EDID-hash))`.
This covers both crash windows (crash before the write and crash after the write but
before the journal update). Both are tested.

**ADR-04: "Restore only if session/topology match sufficiently" (SDD §5) is defined as
follows.** All three conditions must hold:
1. The session identity is equal. For X11 that is the display string, `XDG_SESSION_ID` and the uid.
2. The CRTC's unit identity is equal.
3. The current fingerprint is in the owned set.

Each CRTC is judged separately, so one changed monitor does not block restoring the
others. When any check fails the result is RECOVERY_REQUIRED: a warning, no writes, and
an explicit user choice between retry, discard and `recover --force`.

**ADR-05: Owner liveness uses `flock`.** The kernel releases the lock when the holder
dies, even after SIGKILL. "Lock free" therefore means "no live owner", with no PID-reuse
guessing. The lock file also holds the PID, so `chroma recover` can ask a live watchdog
to restore by sending SIGTERM. The PID is checked against `/proc/<pid>/cmdline` first.

**ADR-06: The watchdog lifecycle works as follows:**
- It runs `setsid`, so a terminal Ctrl+C reaches only the GUI and the GUI shuts down in order.
- SIGTERM, SIGINT and SIGHUP are handled through a wakeup fd, between requests only, never in the middle of a write.
- Idle waiting is a blocking `select`, not a polling loop (A18).
- The heartbeat interval is 2 s and the timeout 15 s, on CLOCK_MONOTONIC. That clock does not advance during system suspend, so resuming does not trigger a false expiry.
- It logs to `$XDG_RUNTIME_DIR/chroma/watchdog.log` (rotating, 256 KiB × 1). It never logs to the inherited stderr, which breaks exactly when the GUI dies.

**ADR-07: When the watchdog dies, the GUI disables changes and runs recovery out of
process.** The GUI runs `chroma recover --json` as a fresh subprocess, so the GUI still
never touches X11 gamma. Reset in that state does the same.

**ADR-08: A partial apply rolls back to the previous state, not to the baseline.** This
is the "already changed owned CRTCs" rule of SDD §5. If the rollback itself fails, the
session is SUSPENDED, the `pending` fingerprints stay in the journal, and Reset and
`chroma recover` still work.

**ADR-09: External changes cause suspension and a release of ownership.** A foreign ramp
is detected when the ramp before a write differs from what CHROMA last left there.
CHROMA then drops ownership of that CRTC, so neither Reset nor the watchdog overwrites
the other program's ramp. All filters are suspended. *Resume* adopts the current state
as the new baseline.

**ADR-10: Topology changes are handled as follows.** A change is detected before each
apply or reset by comparing a topology token. Owned CRTCs whose identity is unchanged
are restored. CRTCs whose outputs changed are kept in the journal as unverifiable, and
the session goes to RECOVERY_REQUIRED. Recapture happens only when nothing is left
unresolved. CHROMA never takes a possibly filtered ramp as a new baseline without the
user choosing to.

**ADR-11: The X11 backend uses `XRRGetScreenResourcesCurrent`.** It avoids the forced
output re-probe (and possible flicker) of `XRRGetScreenResources`. Other details:
- Every native allocation is freed in `finally`.
- A process-wide X error handler collects errors, and each operation ends with `XSync` plus an error check.
- Struct layouts are checked by tests (LP64).
- Only the default X screen is used.

**ADR-12: Mock backend.** The mock is in-memory or file-backed under `flock`. The
file-backed mode lets the GUI, the watchdog, the recovery CLI and the test harness share
one simulated display. Process-kill tests (A05, A20) depend on that. The default mock
has:
- a non-linear "calibrated" 1024-entry CRTC (for A19)
- a 256-entry CRTC driving two mirrored outputs (for A14)

It can simulate failing CRTCs, foreign ramp changes, hotplug and unsupported sessions.

## B. Deviations from the SDD

| # | SDD | 0.1 implementation | Why |
|---|---|---|---|
| D1 | §8 repository list | Added `ramps.py`, `session.py`, `watchdog.py`, `ui/__init__.py`; tests `test_session/test_watchdog/test_cli/test_ui/test_offline/test_x11_probe/test_x11_xvfb.py` | Modularity: math, safety policy and process lifecycle each separate (ADR-01/02) |
| D2 | §8 lists `settings.py`, `scheduler.py`, `ui/palette_card.py`, `ui/tray.py`, `resources/palette_info.json`, `test_settings.py`, `test_scheduler.py` | Not created in 0.1. `ui/palette_card.py` and `resources/palette_info.json` were added in 0.2 (plus `info.py`, `ui/theme.py`, `tests/test_info.py`) | They belong to milestones 0.2–0.4 |
| D3 | §4 `ColorBackend` protocol | Added `name` and `close()`; `GammaSnapshot` carries `crtc_id`, output names | The protocol needs an identifier and resource cleanup; `restore(snapshot)` must know its CRTC |
| D4 | §4 formula `(1-s)+s·g` | Computed as `1 - s·(1-g)`; "round" = round-half-up | Algebraically identical. This form equals exactly 1.0 when s=0 or g=1, so neutral is bit-exact by construction. Tested against the literal formula (≤1 LSB, only at .5 ties) |
| D5 | §4 dimming 50–100 % "UI range" | Also enforced in the math layer (`FilterSettings`) | Stricter: no code path can produce black output |
| D6 | §2 defaults | Default backend is **mock**; physical display only with `--backend x11` | §9 "real display mutation only after safety tests pass"; owner instruction to use the mock first |
| D7 | §7 fallback dirs | No fallback for `$XDG_RUNTIME_DIR`; without it every change is refused | Without a private runtime dir there is no safe journal location |
| D8 | §5 recovery CLI | `chroma recover` with `--dry-run`, `--force`, `--discard`, `--json`; added `probe`, `status`, `selftest` | `--force` and `--discard` make the user's options explicit; `selftest` is the "explicit user-run command" for real-X11 testing (§12) |
| D9 | §2 UI | *(0.1 only; replaced in 0.2, see section D)* 0.1 UI is a combo box, a strength slider and Reset; no grid, dimming slider, info panels or 300 ms transitions | Those are milestone 0.2. Monochrome is listed but disabled (A15) |
| D10 | §8 "PySide6" | Dependency is `PySide6-Essentials` | Only QtCore/QtGui/QtWidgets are used. The meta-package adds WebEngine/Addons (~0.5 GB) |
| D11 | §5 coexistence | Foreign changes are detected at apply/reset time only; no polling, no Night Light/colord state query | Continuous detection is milestone 0.4; polling would also violate A18 |
| D12 | §4 topology | Changes are detected at apply/reset time; no RandR event subscription | Hotplug handling is milestone 0.3 |
| D13 | §4 Xwayland | Refused by `WAYLAND_DISPLAY`, `XDG_SESSION_TYPE=wayland`, or an output name starting with `XWAYLAND` | Physical outputs cannot be verified there |

## C. Unresolved technical constraints

1. **One physical monitor has been tested (0.1 code).** The owner ran `chroma selftest --backend x11` on
   HDMI-1 (Samsung C34H89x, 1024-entry ramp, linear, no calibration loaded) and it passed:
   reset and crash recovery both restored the ramp byte for byte. The X11 path was also tested
   on a private Xvfb (RandR 1.6, one CRTC, 256-entry ramp). Calibrated ramps, several monitors
   and real mirroring have been tested on the mock only.
2. **`libxcb-cursor0` is not installed** on the development machine. Qt 6.12's xcb
   plugin needs it, so the GUI cannot open on the real desktop until
   `sudo apt install libxcb-cursor0`. CHROMA detects this and prints that command
   instead of letting Qt abort.
3. On losing the X connection, Xlib's default IO error handler exits the watchdog. On a
   real X server loss the ramps are gone with the server, so there is nothing to restore.
4. If both the GUI and the watchdog are killed with SIGKILL, the journal remains and
   `chroma recover` (or the next start) handles it. There is no live restoration in
   that case.
5. Cinnamon colour management (`csd-color`) may load a calibration (vcgt) at login. That
   calibration is captured as the baseline and preserved. Night Light was off on this
   machine (`night-light-enabled false`).
6. The process listing from inside the sandbox could not confirm whether colord or
   `csd-color` is running on the host.
7. Licence not chosen (SDD §9).

## D. Milestone 0.2 decisions

**ADR-13: The controller drives fades, one session call per frame.** The UI timer
calls `Controller.tick()` every 20 ms while a fade runs. The fade is time-based:
about 300 ms, with smoothstep easing, whatever the frame rate. Each frame is an
ordinary `apply_filter` through the watchdog, so it gets the journal entry, the
read-back check and rollback like any other change. The last frame is always the
exact target setting, never a blend. The watchdog therefore needs no timers, and
Reset can cancel a fade between any two frames. Measured: on a private Xvfb, 14
frames per fade, each under 5 ms; on the file-backed mock, 8–10 frames of about
25 ms each.

**ADR-14: Fades interpolate each channel's multiplier linearly.** `ramps.blend`
moves every channel's multiplier `(1 - s·(1-g))·d` in a straight line from start to
target. No channel overshoots or reverses direction, including when dimming and
palette change at the same time. The frame is expressed as strength 1, gains =
multiplier ÷ dimming. Those gains are a weighted average of the two endpoints'
effective gains, so they always pass the same validation as any other setting.

**ADR-15: Dimming is independent of the palette.** Dimming works with no palette
selected. It is kept when a palette is chosen. Reset returns dimming to 100 % (SDD
§2: Reset means immediate recovery to the original); the last chosen intensity is
kept for the next palette. Moving dimming back to 100 % with no palette writes the
exact baseline, and the journal is cleared because nothing is owned any more.

**ADR-16: A failure during a fade goes back to the last complete selection.** The
session rolls back the failed frame as before (ADR-08). The controller then writes
the last selection that was fully applied, in one step, so the screen matches the
UI again, and adds "Kept: …" to the error message. If that write also fails, the
message says to press Reset. An external change during a fade suspends, as before
(ADR-09). A lost watchdog cancels the fade and runs recovery (ADR-07).

**ADR-17: Educational copy is a separate, checked data file.**
`src/chroma/resources/palette_info.json` holds, for each palette, the category, a
description, the limitations and a `sources` list.
- The text is the SDD §3 copy, word for word. Each paragraph is split at a sentence
  boundary into "description" and "limitations". `tests/test_info.py` re-reads the SDD
  and fails if the two ever differ, so the wording can only change through the design
  document.
- `sources` is empty and `review.status` is `draft`: SDD §11 asks for verified
  references, and none has been verified yet.
- The information panel is not connected to the controller at all, so opening it
  cannot apply a filter (A10). A test also checks this with zero display writes.

**ADR-18: Accessibility in 0.2.**
- Each palette card is a checkable button. Its "selected" state is exposed to
  assistive technology and shown three ways: a thick outline, a different background
  and the text "✓ Active". Monochrome shows the text "Unavailable".
- Arrow keys move around the grid and Return/Enter applies. Tab visits each card,
  then its information button, then the sliders and Reset. An unavailable card's
  information button is still reachable.
- Every text/background pair in `ui/theme.py` is tested for WCAG contrast of at
  least 4.5:1 (lowest pair: 5.25:1).
- High-DPI is tested at `QT_SCALE_FACTOR=2`. The window content sits in a scroll
  area, so small windows stay usable.

| # | SDD | 0.2 implementation | Why |
|---|---|---|---|
| D14 | §11 "category, evidence limitations and optional source references" | `category`, `description`, `limitations` (SDD sentences, split), `sources: []` | Rewording the copy would mean writing new health claims. The SDD's own sentences already state the limits |
| D15 | §3 Monochrome text | The UI omits the SDD's implementation instructions ("mark unavailable…", "Never silently substitute…") and shows an availability note in their place: "Unavailable in this version: true grayscale needs a channel-mixing backend, which CHROMA does not have. It is never replaced by dimming." | Those sentences are developer instructions, not user copy. The note wording is new, not from the SDD |
| D16 | §2 "two-by-four palette grid" | 2 rows × 4 columns | Fits a compact, wide window. The SDD does not say which way round |
| D17 | §2 | Clicking the active card does nothing; "no palette" is reached with Reset | Avoids a hidden toggle. Daylight already looks identical to no palette |
| D18 | §2 | Reset also returns dimming to 100 % | The SDD does not say. Reset means "back to the original" |
| D19 | §2 "intensity" / §4 "strength" | UI label "Intensity", code name `strength` | Same value; each document's own word is kept |
| D20 | §2 monitor selector | Not in 0.2; an "Applies to:" line lists every controlled display | Monitor selection is milestone 0.3 |
| D21 | §10 UI response < 100 ms | The card is marked active at once. The display starts changing on the first frame (~20 ms), is about a quarter of the way at 100 ms (smoothstep easing) and arrives at ~300 ms | The 300 ms fade is required by SDD §2. "Response" is taken as the UI reacting and the fade starting |

### Unresolved in 0.2

8. Fades on the physical monitor were judged by eye only: the owner reports they look
   smooth on the C34H89x. Frame timings were measured on Xvfb only (14 frames per fade,
   each under 5 ms, byte-exact end).
9. The installed package metadata (`src/chroma.egg-info`) still says 0.1.0.dev0.
   Reinstalling needs setuptools, which is not in `.venv` and needs network access.
   `chroma --version` reads the source and says 0.2.0.dev0.
10. No screen reader (Orca) test has been run; only Qt's accessibility properties were
    checked. A full accessibility review is milestone 0.5.
