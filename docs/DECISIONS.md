# Architecture decisions and SDD deviations — milestones 0.1 to 0.4 and packaging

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
| D12 | §4 topology | *(0.1 only; replaced in 0.3, see ADR-21)* Changes are detected at apply/reset time; no RandR event subscription | Hotplug handling is milestone 0.3 |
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

**ADR-17: Educational copy is a separate, checked data file.** *(Text source and fields changed by DC-3.)*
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
| D14 | *(superseded by DC-3)* §11 "category, evidence limitations and optional source references" | `category`, `description`, `limitations` (SDD sentences, split), `sources: []` | Rewording the copy would mean writing new health claims. The SDD's own sentences already state the limits |
| D15 | *(superseded by DC-3)* §3 Monochrome text | The UI omits the SDD's implementation instructions ("mark unavailable…", "Never silently substitute…") and shows an availability note in their place: "Unavailable in this version: true grayscale needs a channel-mixing backend, which CHROMA does not have. It is never replaced by dimming." | Those sentences are developer instructions, not user copy. The note wording is new, not from the SDD |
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

## E. Owner-approved design changes

**DC-1 (2026-12-02): custom palettes are removed.** The owner wants the window to stay
minimalist, as in 0.2. Removed: custom RGB palettes (SDD §1 scope, §7 "Custom
palettes", the `custom_palettes` settings key, and the "custom palettes" part of §9
milestone 0.3). The SDD file itself is unchanged; this entry overrides it on that
point. Owner rule recorded at the same time: new features stay out of sight unless
needed.

**DC-2 (2026-12-02): CHROMA starts the way it was left.** The owner: "I want restore in
the start, it's important." SDD §2 says the default startup is a neutral desktop.
Now, at start, the last palette, intensity, dimming and display choice are applied
again, with the normal fade. Pressing Reset before closing means the next start is
neutral. The very first start (nothing saved) is still neutral, so A01 holds for a
fresh install. There is no switch in the window, by the owner's minimalism rule;
`"restore_last_filter_on_start": false` in the settings file turns it off.
Safety is unchanged: any stale journal is resolved first, and the filter is applied
through the same supervised session as a click. The mock backend keeps its own
settings file (`settings-mock.json`), so a simulated session never decides what the
real screen shows at start.

**DC-3 (2026-12-02): new palette texts.** The owner found the SDD §3 texts read as if
the app were useless: each panel was mostly a disclaimer, and positive facts sat under
a heading called "Limits". The owner approved a rewrite (`docs/PALETTE_TEXTS.md`),
which replaces SDD §3's educational copy:
- Each info panel has three parts: *What it does* (matches the real channel gains),
  *Why people choose it*, and *Tip*. Monochrome has *What it would do* and *Not
  available yet* instead of a tip. The category line and the "Limits" heading are gone.
- Card subtitles say when to use a palette (Amber: "Evening", Deep Red: "Night, in the
  dark", …) instead of a research category.
- Forest Green keeps one neutral sentence on green-light migraine and pain studies
  (owner decision): those studies use special lamps, not screen filters.
- The medical cautions stay once, in the footer, which is unchanged (still verbatim
  from the SDD).
- SDD §11's limits still hold and are now enforced by a test: no words claiming
  prevention, treatment, cure, relief, hormones, guarantees, prescriptions, diagnosis
  or Kelvin values. Sources are still not cited; they must be verified before a
  public release.
- `palette_info.json` schema 2 (`what`, `why`, optional `tip`, optional
  `availability`). `tests/test_info.py` now checks it word for word against
  `docs/PALETTE_TEXTS.md` instead of the SDD.

## F. Milestone 0.3 decisions

**ADR-19: Settings file.** `$XDG_CONFIG_HOME/chroma/settings.json` (or
`~/.config/chroma/settings.json`) for the real display; `settings-mock.json` for the
mock. Schema version 2. Fields: `last_preset`, `strength`, `dimming`,
`restore_last_filter_on_start` (default true, DC-2), `display`. Version 1 existed only
during 0.3 development; its restore value could not be chosen by the user, so
version-1 files are read with restore on and rewritten as version 2.
- Writes are atomic: a 0600 temp file, fsync, then rename, in a 0700 directory. A
  file is written only when something changed.
- An invalid field falls back to its default; the other fields are kept (A11).
- A file that cannot be parsed is renamed to `settings.json.damaged` (one copy kept)
  and defaults are used; the next save writes a clean file.
- A file from a newer CHROMA (higher schema version) is never overwritten. Neither
  is a symlink, which is not followed either.
- Keys this version does not know are preserved on save.
- Settings are saved only after a user action has finished: a fade that completed,
  a change with nothing to fade, or Reset. Crashes, hotplug and recovery are never
  saved as choices.
- Start: the last palette, intensity, dimming and display choice fade in (DC-2). After
  Reset, or on the very first start, the start is neutral (A01).

**ADR-20: Display choice.** The filter applies to "All displays" or to one display.
- A display is remembered by its output names and EDID hashes (`models.unit_key`),
  never by CRTC or output IDs, which can change after a re-login or hotplug (SDD §4).
- Displays that are not chosen return to their original ramp, through the same fade.
- The selector is shown only when two or more displays can be adjusted.
- If the chosen display disappears, the filter is never moved to a monitor the user
  did not pick. If it carried a filter, the recovery path applies (ADR-21) and the
  choice is kept for when it comes back. Otherwise the choice returns to "All
  displays", and any palette is switched off.

**ADR-21: Display changes are noticed by a read-only check every 2 s.** The watchdog
re-reads the output list (`XRRGetScreenResourcesCurrent`, output info, EDID; no gamma
reads or writes) between requests, at most every 2 s. A change is handled at once,
even when the GUI is idle:
- An owned display that is unchanged (same CRTC, gamma size, outputs, EDID) keeps its
  filter and its baseline. Its ramp is checked: if it is back at the original it is
  no longer owned; if it is anything else, CHROMA suspends (ADR-09).
- Every other display gets a fresh capture. The session never writes to a newly
  connected display on its own.
- If an owned display changed or disappeared, it cannot be verified: the unchanged
  owned displays are restored, its journal record is kept, and the session needs
  recovery (ADR-10). That is retried automatically whenever the displays change
  again, using the same rule as at startup (restore only a provably-owned ramp on the
  same display).
- While suspended, the check does nothing; the user's Resume or Reset decides.
- Reset after a change still restores every owned display.
Measured idle CPU with the check: watchdog ≤ 0.1 %.

**ADR-22: Display epoch.** The session counts display generations (`epoch`). `ping`
returns it, so the GUI's 2 s heartbeat notices changes the watchdog handled, without a
heavier call. Every apply carries the epoch its targets were computed for; if the
displays changed meanwhile, nothing is written and `TopologyChanged` is raised. The
controller then refreshes and fades the displays to the current choice. A newly
connected display therefore gets the filter (from its fresh capture) only when the
choice is "All displays". Watchdog protocol version 2.

| # | SDD | 0.3 implementation | Why |
|---|---|---|---|
| D22 | §7 example settings | `tray_enabled`, `schedule` and `custom_palettes` are not written | Tray and schedule are milestone 0.4; custom palettes were removed (DC-1). Unknown keys are preserved |
| D23 | §7 `restore_last_filter_on_start` (example: false) | Default true (DC-2); no switch in the window; it can be turned off in the file | Owner decisions DC-2 and the minimalism rule |
| D24 | §4 "restore still-valid owned ramps" on topology change | Still-valid owned displays keep their filter (and stay restorable) instead of being reset; they are restored at once only when another owned display became unverifiable | Plugging in a second monitor should not remove the filter from the first. Safety is unchanged: ownership and baselines are kept, and Reset restores them |
| D25 | §2 "monitor selector" | One choice: all displays or one display. No per-display palettes | Minimal UI; per-display palettes are not in the SDD |
| D26 | §4 topology detection | A 2 s read-only check instead of RandR event subscription | Same behaviour on the mock and X11, fully testable, ≤ 0.1 % CPU. RandR events can replace it later (0.5) |

### Unresolved in 0.3

11. **Hotplug has not been tested on real hardware.** There is one monitor here, and Xvfb
    cannot hotplug. All hotplug behaviour is tested on the mock only. Unknown on the
    real machine: whether the X server keeps a CRTC's gamma ramp when its monitor is
    unplugged and plugged back, and whether the monitor's standby drops the HDMI
    connection. If it does, that triggers the recovery path, and the automatic retry
    when the monitor wakes.
12. Calibration race on a newly connected display: if a colour daemon loads a
    calibration after CHROMA's capture, the next change sees a foreign ramp and
    suspends. That is safe (CHROMA does not fight), but the user has to choose Resume.
13. Restore at start can only be turned off by editing the settings file (DC-2).

## G. Milestone 0.4 decisions

Owner rules that shaped 0.4: keep the window minimalist (nothing new is visible until
turned on), and closing the window ends CHROMA completely unless the user turns the
tray on.

**ADR-23: Options dialog.** Schedule and tray are set in one dialog behind a single
"Options…" button. The main window shows a schedule line (and "Resume schedule") only
while the schedule is on, and "Resume filters" only while filters are paused. With one
monitor and nothing turned on, the window is 0.3's plus that button.

**ADR-24: Tray (SDD §2). Superseded by ADR-33 (no tray icon).** Off by default (`tray_enabled: false`). When it is on and
the desktop has a system tray: an icon in the palette's colour (grey when nothing is
applied or filters are paused), with Show CHROMA, Pause/Resume filters, Reset to
original colours and Quit CHROMA. Closing the window then only hides it, and the
first time per run the icon says where CHROMA went. `quitOnLastWindowClosed` follows
the tray, so closing a menu or dialog never ends a hidden CHROMA. Quit takes the
normal path: original colours restored, watchdog gone. Without a system tray the
option is greyed out and closing always quits, even if the file says otherwise.

**ADR-25: Pause filters.** The displays fade to their original colours; the choice is
kept and is not saved as "no palette". Resume filters, or choosing a palette, brings
it back. Reset ends a pause. A pause is not remembered across restarts.

**ADR-26: Schedule (SDD §6, A12, A13).** `scheduler.py` is pure time arithmetic:
- Two daily changes by the local wall clock, each with a palette and an intensity.
  The active period is the one whose change most recently happened, so any two
  different times work, including overnight.
- A change happens at the first moment the clock shows its time or later: at the end
  of a daylight-saving gap, and only the first time when an hour repeats. All
  comparisons are in UTC. (Python compares two times of one zone by their clock face,
  which got the repeated hour wrong; a test caught it.)
- A period is identified by its UTC start. The controller applies a period once; the
  2 s heartbeat compares the current period with the last one seen. Waking up after
  days, or the clock being changed, applies only what is current now, once.
- A palette, intensity or dimming chosen by hand while the schedule is on lasts until
  the next change. It is stored as that period's identity, so it also survives a
  restart within the same period.
- Reset pauses the schedule (saved) until Resume schedule.
- At start with the schedule on, the schedule decides, unless the user chose by hand
  in the same period (then DC-2 restores that choice) or the schedule is paused.
- The time zone is read from `$TZ` or `/etc/localtime`, with its daylight-saving rules,
  and re-read every 10 minutes.

**ADR-27: Another program changing the colours is noticed within 2 s (SDD §5, A09).**
While CHROMA has a filter on, the watchdog's 2 s check also reads each owned display's
ramp. If it is not what CHROMA wrote, CHROMA gives up that display (it never writes
back), suspends, and raises the epoch so the window shows why at the next heartbeat.
With no filter on, the check reads no ramps at all (tested: 50 checks, zero reads).
Verified with the X11 backend on a private Xvfb: quiet for 12 s with Amber on,
`xrandr --gamma` noticed within 2.5 s, nothing written back, Reset left the other
ramp alone.

**ADR-28: Waking from sleep.** The watchdog compares `CLOCK_BOOTTIME − CLOCK_MONOTONIC`
(time spent suspended) at each check. If it grew by more than 1 s and an owned display
shows exactly its captured original, the system reset the colours during sleep: CHROMA
puts its filter back, verified, without a message. Anything else after sleep is
treated as another program (ADR-27). A click right after waking, before the check, is
not mistaken for another program either. The heartbeat timeout uses the monotonic
clock, which stops during sleep, so waking up never looks like a crashed window.

**ADR-29: Naming the likely other program.** `coexistence.py` looks, read-only, for
running Redshift, Gammastep and f.lux processes, and at the desktop's Night Light
switch (Cinnamon and GNOME, via `gsettings get`). A running program is mentioned at
start; Night Light that is only switched on is mentioned only when the colours
actually change under CHROMA. CHROMA never stops or reconfigures another program.

| # | SDD | 0.4 implementation | Why |
|---|---|---|---|
| D27 | §6 "morning and evening times, preset and strength" | Each change has its own palette and intensity; a scheduled change sets software dimming to 100 % | So "Daylight in the morning" really means the normal screen; dimming chosen by hand still lasts until the next change |
| D28 | §5 "emergency tray Reset" | The tray (and its Reset) exists only when the user turns the tray on | Owner rules (minimalism; closing quits). With the tray off the window is always open, so Reset (Ctrl+R) is always reachable, and `chroma recover` remains |
| D29 | §6 "re-evaluate on resume, clock changes and DST" | Re-evaluated every 2 s against the wall clock instead of subscribing to system events | Covers all three cases with one rule; deterministic and testable with a fake clock; a change is at most 2 s late |
| D30 | §5 detect "colord or similar" | colord is not treated as a conflicting controller | It loads a calibration once at login, which CHROMA captures as the original; if it changes the ramp later, ADR-27 catches it like any other program |
| D31 | §6 scheduling | The schedule only works while CHROMA runs; there is no start at login | Autostart belongs with the desktop launcher (1.0). Turning the tray on lets the window be closed without stopping the schedule |
| D32 | ADR-22 epoch | The epoch now also changes when the watchdog suspends because of another program, or cannot put a filter back after sleep | One cheap signal for "the owner did something on its own" |

### Unresolved in 0.4

14. Tray checked by the owner on the real Cinnamon panel (2026-12-02), then removed by
    the owner's decision (ADR-33).
15. Sleep and wake have not been tested on real hardware. Whether this X server keeps
    the ramps across suspend is unknown; both cases are handled and tested on the mock.
16. Night Light is only named on Cinnamon and GNOME; other desktops get the general
    message.
17. Resolved by ADR-33: a second start brings the running window back.

## H. App icon and Linux package (owner request 2026-12-02)

**ADR-30: Icon.** The owner's design (`eye_icon/`, copied to
`packaging/icons/source.png`) is scaled by `packaging/make_icons.py` to the Linux
menu sizes (16–512 px), a Windows `.ico` (16–256 px) and a 256 px app icon
(`resources/chroma.png`). The window and taskbar use it; the tray keeps its dot in
the palette's colour, which shows the state.

**ADR-31: Linux package.** A `.deb` built with PyInstaller (one folder, own Python and
Qt) under `/opt/chroma`, plus `/usr/bin/chroma` and a menu entry with the icon and
right-click entries (ADR-33). No install
scripts: the system's own triggers refresh the menu and icon cache. Needs glibc
2.38 or newer (built on Linux Mint 22). Third-party notices (Python, Qt/PySide6
under LGPL-3.0 as unmodified shared libraries, PyInstaller) are in
`/usr/share/doc/morphysm-chroma/copyright`.

Package name (owner, 2026-12-02): `morphysm-chroma`, with `Conflicts: chroma` and
`Replaces: chroma`, so it takes the place of the 0.4.0 package `chroma`; Maintainer
`Morphysm` with the owner's account email (owner's choice, visible to anyone who gets the
package). The app keeps its names: CHROMA, the `chroma` command, `/opt/chroma`,
`chroma.desktop`, icon `chroma`. Simulated with `apt-get -s` against this machine's
package list: `Remv chroma [0.4.0]`, `Inst morphysm-chroma (0.4.1)`. Here the old package
is on hold, which blocks that until it is released (`apt-mark unhold chroma`).

**ADR-32: Packaged program.** When frozen, child processes (watchdog, recovery) are
started as the bundled program itself instead of `python -m chroma`, and the default
backend is x11, so `chroma` and `chroma recover` do what a user expects. From source
the default stays the mock (tests and development never touch the real display).
Verified on a private Xvfb with the program unpacked from the `.deb`: selftest
byte-for-byte PASS, recover, start with the last palette, close via the window
manager three times (exit 0, watchdog gone, original ramp back, no journal), stop
by SIGTERM with nothing left.

| # | SDD | Packaging | Why |
|---|---|---|---|
| D33 | §9 (1.0) licence before distribution | Resolved 2026-12-02: the owner chose GPL-3.0 (applied as GPL-3.0-or-later, the FSF's standard notice); see ADR-38 | — |

**ADR-33: The eye is the only icon (owner, 2026-12-02). Its "Keep CHROMA running" part is superseded by ADR-35.** The owner saw two icons in
the panel (the eye launcher and the tray dot) and chose "the eye does it all":
- The tray icon is removed (`ui/tray.py` deleted).
- The setting is now "Keep CHROMA running" (`keep_running`; an early 0.4 file's
  `tray_enabled` is read as it and renamed at the next save). On: closing only hides
  the window, and a Quit button (and Ctrl+Q) appears in it. Off (default): closing
  quits, as before.
- The running window listens on a Unix socket, `$XDG_RUNTIME_DIR/chroma/ctl` (private
  directory, 0700), for one-line commands: `show`, `pause` (toggles), `reset`, `quit`.
  They call the controller like the window's own buttons; nothing touches the display
  outside the watchdog. The socket is removed on quit; a stale one left by a crash is
  taken over only if nothing answers on it.
- Starting CHROMA while it runs (clicking the eye) sends `show` and ends at once
  (resolves unresolved item 17). The menu entry's right-click actions run
  `chroma pause|reset|quit`; `reset` with nothing running is `chroma recover`.
- Safety rule: the window only hides if this listener works. Otherwise closing quits,
  so a hidden CHROMA can always be brought back or stopped.
- The offline test now allows exactly this: a Unix stream socket in `control.py`; still
  no network families, no TCP/UDP, no Qt network access.

Owner, physical Cinnamon panel (2026-12-02, morphysm-chroma 0.4.1): right-clicking the
eye shows Pause or resume filters, Reset to original colours and Quit CHROMA.

Verified with the packaged program on a private Xvfb: closing hid the window (unmapped)
with the palette kept; a second start returned in 0.2 s and mapped the window again;
pause, resume and quit worked from the command line; quit restored the ramp, left no
process, socket or journal. The unit tests that need Unix sockets are skipped where an
environment forbids them (this development sandbox); outside it, all 416 pass.

| # | SDD | Change | Why |
|---|---|---|---|
| D34 | §2 tray | No tray icon; its menu moved to the menu entry's right-click actions | Owner decision: one icon, the eye |

**ADR-34: No lingering busy cursor (owner report, 2026-12-02, 0.4.2).** Quit from the
eye's right-click menu left the desktop's busy cursor spinning for more than 10 s.
Cause: the menu entry has `StartupNotify=true`, which the desktop also applies to its
actions; it then waits for a window from `chroma quit`, which never opens one, until
its timeout. Fix: `chroma pause|reset|quit`, and a second start that only brings the
running window back, send the freedesktop startup-notification `remove` message for
their `DESKTOP_STARTUP_ID` (`startup.py`: one X client message to the root window,
nothing else). A normal start keeps the busy cursor until its window appears (Qt
ends it). Verified on a private Xvfb with a listener in place of the desktop: all six
cases sent `remove: ID=…` correctly, including an ID with a space. Version 0.4.2 (a
rebuilt 0.4.1 would not install over the installed 0.4.1).
Owner, physical desktop: the busy cursor now stops right after Quit.

**ADR-35: X always quits (owner, 2026-12-02, 0.4.3).** With "Keep CHROMA running" on
(carried over from the tray setting), X only hid the window and nothing showed that
CHROMA still ran; the owner had to find CHROMA again in the file manager to quit it.
Owner's choice: closing the window always ends CHROMA and brings back the original
colours. To keep a palette on, minimise the window: the eye stays in the panel, and
clicking it (or starting CHROMA again) restores the window. The option, the extra Quit
button and the hide logic are removed; `tray_enabled` / `keep_running` in a settings
file are ignored and dropped at the next save. The eye's right-click entries (pause,
reset, quit) and "a second start brings the window back" stay (ADR-33).

**ADR-36: The eye on the desktop (owner, 2026-12-02, 0.4.3).** A package must not write
into home folders when it is installed (that runs as the system). The installed program
does it instead, the first time each person starts it (`desktop_icon.py`): a copy of the
menu entry in their desktop folder (XDG user dirs, so translated folder names work),
executable (Nemo's trusted launcher) and marked `metadata::trusted`; only if the folder
exists and has no `chroma.desktop`; once (a marker in `~/.config/chroma`), so a deleted
icon is not put back. From source it never runs. Removing the package leaves that icon
(it belongs to the person). Verified with the packaged program on a private Xvfb with a
stand-in home: icon created (mode 755, identical to the menu entry); after deleting it
and starting again, not put back; nothing left running.
Incident: the closing and busy-cursor checks run right after it set only the XDG
folders, not HOME, so the packaged program put the eye on the owner's real desktop
(2026-12-02 19:55, before the owner installed 0.4.3). The owner noticed. The file was
identical to what CHROMA makes; the "once" marker went to the temporary folder, so the
owner's own first start is still untested. All check scripts now use a stand-in HOME.
After removing that marker, the owner's first start put the eye on the desktop (owner,
physical desktop, 2026-12-02).

| # | SDD | Change | Why |
|---|---|---|---|
| D35 | §2 close behaviour | No option to keep CHROMA running when closed; minimise instead | Owner: a hidden CHROMA with no icon was a trap |
| D36 | — | First start of the installed program writes one launcher to the desktop | Owner request; the package itself cannot |

**ADR-37: The desktop eye brings CHROMA back (owner report, 2026-12-02, 0.4.4).** With
CHROMA minimised, clicking the eye on the desktop made the panel icon flash, but the
window did not come back. Cause: the second start asked the running window to show
itself; that window's own activation request carries the time of the last X event it
saw, which is older than the person's click, so Cinnamon's window manager (muffin)
treats it as focus stealing and only marks the window "demands attention". Fix: the
running window answers `show` with its window id, and the second start (launched by
the click) sends EWMH `_NET_ACTIVE_WINDOW` itself with source indication 2 (a direct
user action, as panels and `wmctrl -a` do) and the click time from its startup id
(`startup.activate`). This is a window-manager request from the short-lived process,
not display (gamma) state; the GUI process still never talks to X11 itself.
Verified under muffin 6.6.3 (Cinnamon's window manager) on a private Xvfb: an app's own
request with an old time left a minimised window iconic and flashing (the owner's bug);
the new request alone restored and focused a window that never restores itself; the
full flow (CHROMA minimised, another app focused and clicked, desktop eye clicked)
restored and focused CHROMA three times out of three, no flashing.
Owner, physical Cinnamon desktop: the desktop eye now brings a minimised CHROMA back.

**ADR-38: Licence (owner, 2026-12-02, 0.4.5).** CHROMA is free software under the GNU
GPL, version 3 or (at your option) any later version; Copyright (C) 2026 Morphysm.
Full text in `LICENSE`; `pyproject.toml` declares `GPL-3.0-or-later`; the package's
`/usr/share/doc/morphysm-chroma/copyright` starts with the GPL notice, followed by the
third-party notices. The bundled Qt/PySide6 is LGPL-3.0, which allows this. The owner
chose "GPL-3.0"; "or later" is the FSF's standard notice and was applied without asking
again (changing it to "only" is a one-line edit).


**ADR-39: Schedule fixes (owner, 2026-12-05).** A review of the schedule found:
- A scheduled change that could not be applied is tried again: 30 s, then doubling, at
  most every 10 minutes, until it is applied, the user chooses by hand, Reset, or the
  period ends. Before, it was marked done and never retried in that period.
- The schedule line says what the displays show ("filters paused", "not applied yet"),
  not only what the schedule intends.
- A scheduled change keeps the user's dimming and display choice (before: dimming went
  back to 100% twice a day).
- Both times inside one daylight-saving gap: the later wall-clock time wins.
A start-at-login option was built and then removed the same day (owner: keep it simple);
D31 stands. The schedule works while CHROMA runs, minimised included (checked with the
mock display, real clock, window minimised, old and new code). X still quits (ADR-35).
Still for the owner to decide: Reset pausing the schedule until Resume (A13), a gradual
scheduled change, and Options edits replacing a choice by hand.
Unverified on the real display: sleep/wake and real clock changes.
