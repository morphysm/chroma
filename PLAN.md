# PLAN — CHROMA

Source of truth for task state. Design: CHROMA_SDD.md.

## Current state (2026-12-02)

- Milestone 0.1 committed (`10bd678`). Milestone 0.2 committed (`909b636`); the owner ran it on the physical monitor and reports the fades look smooth. Milestone 0.3 committed (`c0f5f6d`); the owner confirmed restore at start and the new palette texts work on the physical monitor (2026-12-02). Close test committed (`49973f2`). Milestone 0.4 committed on top (owner approved 2026-12-02); the owner checked the tray and the schedule on the physical desktop. Tests: 405 passed, 3 skipped (the skipped ones are opt-in Xvfb tests, which pass when run: 3/3).
- Default backend is mock. The X11 backend passed on a private Xvfb, and the owner ran `selftest` on the physical monitor (HDMI-1, C34H89x): both the reset and crash phases restored the original ramp byte for byte. That is one monitor with no calibration loaded.
- Owner run on the real machine (2026-12-02): pytest 208 passed / 3 skipped; mock GUI started and closed with no error; `probe --backend x11` gave CRTC 62, HDMI-1 (C34H89x), gamma size 1024, linear (no calibration loaded). The first selftest attempt aborted with nothing changed, because the owner typed `y`; the prompt now asks for the whole word YES and echoes the answer. The second attempt gave `SELFTEST PASS`.
- Milestone 0.1 committed on `main` as the first commit (approved by the owner, 2026-12-02). No remote; nothing pushed.

## Milestone 0.2 (approved by the owner 2026-12-02) — done, committed

- [x] 1. `resources/palette_info.json` + loader; copy verbatim from SDD §3, test-enforced
- [x] 2. Transition math: blend two settings so each channel fades linearly
- [x] 3. Controller: dimming without a palette, ~300 ms fades, Reset bypasses them, failure fallback
- [x] 4. UI: 2×4 palette cards, info panel (never applies, A10), intensity + dimming sliders, Reset, footer, theme + contrast
- [x] 5. Tests (A10, A15, A17 keyboard + scaling, transitions) and full suite
- [x] 6. Docs: DECISIONS, MILESTONE_0.2_REPORT, README; owner-run test steps
- Not in 0.2: settings file, custom palettes, monitor selector (0.3); tray, scheduler (0.4)

## Owner decisions

- 2026-12-02: keep the window minimalist, as in 0.2. New features stay out of sight unless needed.
- 2026-12-02: **closing the window must end CHROMA completely** (no process left running). Matches SDD §2: the window hides to the tray only if the user explicitly turns tray operation on; otherwise quit and restore. Verified: real GUI + X11 backend on a private Xvfb, closed the way a window manager does (WM_DELETE_WINDOW), 3/3 rounds: GUI exit 0 in ≤ 0.11 s, watchdog gone, no chroma process left, original ramp back byte for byte, no journal left. Guarded by `tests/test_watchdog.py::test_closing_the_window_ends_everything` (fails if the app stays alive after close). Tests: 331 passed, 3 skipped. Owner checked on the real machine: after closing, `pgrep` showed no CHROMA process. Committed.
- 2026-12-02: **restore at start is important** → CHROMA starts the way it was left (last palette, intensity, dimming, display). Reset before closing → next start neutral. No switch in the window. Recorded as DC-2.
- 2026-12-02: **custom palettes are removed from the design** (SDD §1 scope, §7, §9 0.3). The SDD file itself is unchanged; the change is recorded in docs/DECISIONS.md (DC-1).

## Milestone 0.3 (approved by the owner 2026-12-02) — done, committed

- [x] 7. DC-2: restore at start on by default (settings schema 2, v1 files migrated), separate settings file for the mock backend, tests, docs

Scope: versioned persistence, monitor selection, topology handling. No custom palettes. Nothing new visible with one monitor.

- [x] 1. `settings.py`: `$XDG_CONFIG_HOME/chroma/settings.json`, schema v1, atomic 0600 writes, corrupt file → safe defaults + file kept aside (A11)
- [x] 2. Controller remembers intensity (and last palette, dimming, display choice); neutral start stays default (A01); `restore_last_filter_on_start` honoured, default off, no UI switch
- [x] 3. Session/watchdog: per-display settings, topology check every 2 s in the watchdog (read-only), unchanged displays keep their filter, new displays get a fresh capture, unverifiable ones → recovery, automatic retry when a display comes back; epoch guard against stale requests
- [x] 4. Controller: display choice (all or one), re-apply to new displays when "all", topology events via heartbeat
- [x] 5. UI: display selector only when 2+ displays are connected
- [x] 6. Tests, full suite, Xvfb, docs (DECISIONS, MILESTONE_0.3_REPORT, README)

## Palette texts (owner request 2026-12-02)

Owner: the info texts read as if the app were useless (mostly disclaimers; positive facts under "Limits").
- [x] Draft rewrite of all eight: docs/PALETTE_TEXTS.md (What it does / Why people choose it / Tip; new card subtitles; footer unchanged)
- [x] Owner review: approved; Forest Green keeps one neutral sentence on migraine/pain studies
- [x] DC-3 in DECISIONS, palette_info.json schema 2, card subtitles, info panel layout, test_info (verbatim from PALETTE_TEXTS.md + forbidden-claims check). Tests: 330 passed, 3 skipped

## Milestone 0.4 (approved by the owner 2026-12-02) — done, committed

Scope (SDD §9): tray, opt-in scheduler, suspend/resume, coexistence. Owner rules: minimalist (new
things hidden until turned on); closing the window ends CHROMA unless the owner turns the tray on.

- [x] 1. Settings: `tray_enabled` (off), `schedule` (off; Daylight 08:00, Amber 21:00, 35 %; paused; manual-choice marker). Additive, schema stays 2
- [x] 2. `scheduler.py` (pure): morning/evening by local clock, overnight, DST gap → first moment after it, DST repeat → first occurrence only, next change
- [x] 3. Session/watchdog: while a filter is on, check owned ramps every 2 s (read-only) → another program changed them → suspend + tell the GUI (A09 without waiting for the next click); sleep detected (CLOCK_BOOTTIME − CLOCK_MONOTONIC) and the system reset a ramp to the original → put the filter back, anything else → suspend
- [x] 4. `coexistence.py`: Redshift / Gammastep / f.lux running, Cinnamon/GNOME Night Light on (read-only) → named in warnings; never stops other programs
- [x] 5. Controller: schedule (transitions via the 2 s heartbeat, once per transition, manual choice lasts until the next transition, Reset pauses the schedule (A13), Resume schedule, start-up rule), Pause/Resume filters
- [x] 6. UI: one small "Options" button → dialog (schedule, tray); schedule line only when the schedule is on; tray icon only when turned on (Show, Pause filters, Reset, Quit); closing hides only when the tray is on and available
- [x] 7. Tests (A09, A12, A13, tray/close, sleep), full suite, Xvfb, docs (DECISIONS G, MILESTONE_0.4_REPORT, README), owner test steps. Tests: 405 passed, 3 skipped

Owner check on the physical desktop (2026-12-02): the tray icon appears on the Cinnamon panel; after closing the window, clicking the icon brings it back. Pause filters and Resume filters from the tray menu work. Quit CHROMA from the tray restores the original colours and leaves no process (pgrep empty). The schedule applied the evening palette by itself at the set time. Sleep check skipped by the owner (still unverified on hardware).

## App icon and packages (owner request 2026-12-02)

Owner: the app is fine as it is (0.5 not wanted now). Wanted: a clickable icon that starts
CHROMA, usable as a normal shortcut; shareable packages; a Windows version. Icon design:
`eye_icon/Colorful Eye Tear Icon.png`.

- [x] 1. Icon sizes from the owner's design (`packaging/make_icons.py`: Linux PNGs 16–512, `chroma.ico`, app icon)
- [x] 2. App uses the icon (window, taskbar); works when frozen (watchdog/recover started from the bundled program; default backend x11 when packaged)
- [x] 3. Linux package: `dist/chroma_0.4.0_amd64.deb` (41 MB) via `packaging/linux/build_deb.sh`; menu entry with icon + "Restore original colours" action; version 0.4.0
- [x] 4. Tests; bundled program checked on a private Xvfb (selftest, recover, close ×3, SIGTERM). Owner installed 0.4.0 and saw two panel icons (eye + tray dot)
- [x] 4b. Owner decision "the eye does it all": tray icon removed; "Keep CHROMA running" option; clicking the eye brings a running CHROMA back; right-click entries Pause/Reset/Quit via `$XDG_RUNTIME_DIR/chroma/ctl`; Quit button when keep-running is on. Version 0.4.1, `dist/chroma_0.4.1_amd64.deb`. Tests: 416 passed outside the sandbox (6 skipped inside it: no Unix sockets there); packaged keep-running and close checks PASS on Xvfb
- [x] 4c. Package renamed (owner): `morphysm-chroma` 0.4.1, Conflicts/Replaces `chroma`, Maintainer Morphysm + account email; doc dir `/usr/share/doc/morphysm-chroma`; output `dist/morphysm-chroma_0.4.1_amd64.deb`. App names unchanged (CHROMA, `chroma`, chroma.desktop). Packaged checks PASS on Xvfb; apt simulation: removes chroma 0.4.0, installs morphysm-chroma (old package is on hold here: unhold first)
- [ ] 4d. Owner installs and checks. Done (owner, 2026-12-02): morphysm-chroma 0.4.1 installed; right-click on the eye in the Cinnamon panel shows Pause, Reset and Quit. Owner: Quit left the busy cursor spinning > 10 s → fixed in 0.4.2 (ADR-34), `dist/morphysm-chroma_0.4.2_amd64.deb`; tests 419 passed outside the sandbox. Owner: 0.4.2 installed, busy cursor gone after Quit (2026-12-02). Owner then got stuck: X only hid the window (keep running was on, carried over from the tray setting) and no icon was visible to bring it back or quit; asks for a desktop icon at install.
- [x] 4e. Owner decisions: X always quits (keep-running removed, ADR-35); eye on the desktop at first start of the installed program (ADR-36). Version 0.4.3, `dist/morphysm-chroma_0.4.3_amd64.deb`. Tests 428 passed outside the sandbox; packaged close, desktop-icon and spinner checks PASS on Xvfb
- [x] 4f. Owner installed 0.4.3 (19:59). The eye on the owner's desktop was put there by my check at 19:55 (HOME not isolated; fixed), not by the install. Owner's first start of 0.4.3 (19:59:47) found that icon and wrote the once-only note, so deleting it and starting again correctly did not bring it back (my test instruction was wrong; I checked the note 22 s before that start). Note removed by me at the owner's test (20:04). Owner confirmed (2026-12-02): after quitting and starting from the menu, the eye appears on the desktop. Owner: the desktop eye only flashed the panel icon for a minimised CHROMA → fixed in 0.4.4 (ADR-37), verified under muffin on Xvfb; `dist/morphysm-chroma_0.4.4_amd64.deb`; tests 432 passed. Owner confirmed 0.4.4 (2026-12-02): the desktop eye brings a minimised CHROMA back; X ends CHROMA and the original colours come back. Done: then X quits; minimise keeps palette and the eye brings it back
- [x] 4h. Committed on main as `3750b27` (owner asked, 2026-12-02); not pushed
- [x] 4g. Licence (owner): GPL-3.0 → `LICENSE` (GPL-3.0-or-later), Copyright (C) 2026 Morphysm; pyproject, README, package copyright file. Version 0.4.5
- [ ] 5. Windows: deferred by the owner ("another day", 2026-12-02)

## Blocked on the owner

1. Windows version: decide whether to go ahead (large: new display part, Windows limits strong palettes without an admin setting the SDD forbids, cannot be built or tested on this Linux machine).
2. Finish the check in step 4d.
4. 0.5: not wanted now (owner, 2026-12-02).
