# Milestone 0.3 — report (2026-12-02)

Scope (SDD §9, changed by the owner): versioned persistence, monitor selection and
topology handling. **Custom palettes were removed from the design by the owner**
(DECISIONS DC-1), CHROMA now starts the way it was left (DC-2), and the palette texts
were rewritten (DC-3, `docs/PALETTE_TEXTS.md`). Owner rule: keep
the window minimalist; nothing new is visible with one monitor.
Decisions and deviations: `docs/DECISIONS.md`, sections E and F (ADR-19–22, D22–D26).

## What changed since 0.2

| Area | 0.3 |
|---|---|
| Settings | `~/.config/chroma/settings.json` (follows `$XDG_CONFIG_HOME`; the mock uses `settings-mock.json`): last palette, intensity, dimming, display choice, `restore_last_filter_on_start` (on). Saved only after a finished user action. Schema 2 |
| Start | starts the way it was left: the last palette fades in (DC-2). After Reset, or on the very first start: neutral (A01) |
| Display choice | "Apply to: All displays / one display", shown only when 2+ displays are connected; remembered by monitor (output name + EDID), not by CRTC number |
| Display changes | the watchdog checks the display list every 2 s (read-only). Unchanged displays keep their filter; new displays get a fresh capture and, with "All displays", the filter; an owned display that disappears goes to recovery, retried automatically when it comes back |
| Safety | every apply carries a display epoch; stale requests are refused without writing. Reset after a change still restores every owned display |
| Window | one hidden-by-default row (display selector); new card subtitles and info panel (What it does / Why people choose it / Tip) |
| New files | `src/chroma/settings.py`, `tests/test_settings.py` |
| Changed | `session.py` (poll, per-display apply, epoch), `watchdog.py` (2 s check, protocol 2), `controller.py` (settings, display choice, refresh), `models.py` (`unit_key`), `ui/main_window.py` (selector), `app.py`; version 0.3.0.dev0 |

No new dependencies.

## Test results

Run in the development sandbox (mock backend, `DISPLAY` removed, XDG dirs in temp):

```
$ .venv/bin/python -m pytest
330 passed, 3 skipped in 20.76s        (skipped = opt-in Xvfb tests)
```

| File | Tests | New or changed in 0.3 |
|---|---|---|
| test_settings | 33 | all: defaults, round trip, 0600, damaged file kept aside, per-field fallback, newer schema not overwritten, symlink not followed, unknown keys kept, version-1 migration, separate mock file |
| test_session | 39 | 12: per-display apply, stale epoch, poll is read-only, hotplug idle/with filter, unplug → recovery → automatic restore on replug, changed monitor stays in recovery, all displays gone, suspended, foreign ramp. 1 rewritten for the new rule (unchanged displays keep their filter) |
| test_controller | 42 | 17: first start neutral, start restores how it was left, Reset before closing → neutral start, restore turned off in the file, restore after a crash, damaged settings, crash not saved, one-display filter, choice remembered across CRTC renumbering, hotplug via heartbeat, fade retargeting |
| test_ui | 25 | 5: selector shown/hidden, hotplug through the real watchdog process, settings written to the mock's own file, the window starts the way it was left |
| test_info | 28 | copy checked word for word against docs/PALETTE_TEXTS.md; no forbidden claims (8 new) |
| others | 163 | unchanged apart from ping now returning the epoch |

Repeated 3 times (`test_ui test_controller test_watchdog test_cli test_recovery
test_session`): 158 passed each time.

Opt-in X11 tests on a private Xvfb (outside the sandbox): `3 passed`. Fades through the
real watchdog on that Xvfb: 16 frames per fade, slowest 1.9 ms, final ramp byte-exact,
Reset 0.9 ms byte-exact.

Resources: the real `chroma` GUI with the mock backend, offscreen, idle for 10 s, with
the 2 s display check running:

| | GUI | watchdog |
|---|---|---|
| RSS | 74 MiB | 20 MiB |
| idle CPU | 0 % | 0.1 % |

## Acceptance tests touched by 0.3

| ID | Status | Evidence |
|---|---|---|
| A01 | pass, as changed by DC-2 | the first start is neutral with zero writes (`test_a01_first_start_is_neutral`); later starts restore the last choice by owner decision |
| A06 | pass (mock) | changed monitor on the same CRTC → no blind restore (`test_poll_replug_of_changed_display_stays_in_recovery`) |
| **A11** | **pass** | damaged or invalid settings → defaults or per-field fallback, damaged file kept (`test_settings`); invalid gains (0.1) |
| A14 | pass | the mirrored pair is one choice in the selector and one control |
| A18 | pass | the 2 s check reads only: 50 checks → zero writes (`test_poll_without_change_reads_only`); idle CPU ≤ 0.1 % |
| A19 | pass | baselines of unchanged displays survive a hotplug |

## Not done / unverified

- **No hotplug on real hardware.** One monitor here; Xvfb cannot hotplug. See DECISIONS,
  unresolved 11–12.
- The display selector has only been seen with the mock's two simulated displays.
- Restore at start has no switch in the window (owner rule); it can be turned off in the file only.
- The installed package metadata still says 0.1.0.dev0 (DECISIONS, unresolved 9).

## Owner-run check on the physical display

1. `.venv/bin/python -m pytest`: expect `330 passed, 3 skipped`.
2. `.venv/bin/chroma --backend x11`: the window should look exactly like 0.2 (no
   selector with one monitor). Pick a palette, move Intensity, close the window. The
   original colours come back when it closes.
3. Start it again: the same palette fades back in, with the message "… restored from
   last time".
4. Press Reset, close, start again: original colours.
5. Optional: with a palette on, switch the monitor off at its power button for about
   10 s and back on. Report what CHROMA's message says. Either outcome is safe; this
   tells us how the C34H89x behaves (DECISIONS, unresolved 11).
6. If the screen stays tinted: `.venv/bin/chroma recover --backend x11`. Last resort:
   `xrandr --output HDMI-1 --gamma 1:1:1`.

Owner result (2026-12-02, physical monitor HDMI-1, C34H89x): restore at start works.
`recover --backend x11` afterwards said "nothing to recover", as expected after a clean
close. Steps 1, 4 and 5 not reported.
The new palette texts (DC-3) were checked by the owner in the real window: fine.

Owner question after commit (2026-12-02): does CHROMA keep running after the window is
closed? No. Checked with the real `chroma` GUI and the X11 backend on a private Xvfb,
closing the window as a window manager does (WM_DELETE_WINDOW), three rounds: the GUI
exited with code 0 within 0.11 s, the watchdog exited, no chroma process remained, the
original ramp was back byte for byte and no journal was left. New automated test:
`test_closing_the_window_ends_everything` (shown to fail if the app stays alive after
close). Note: on Xvfb, a newly connected client can read a stale gamma ramp; ramp checks
on Xvfb must use one reader that stays connected.
