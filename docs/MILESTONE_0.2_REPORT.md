# Milestone 0.2 — report (2026-12-02)

Scope (SDD §9): seven functional RGB presets, optional information panels, accessible
UI, intensity and dimming, and a grayscale tile that says it is unavailable.
Decisions and deviations: `docs/DECISIONS.md`, section D (ADR-13–18, D14–D21).

## What changed since 0.1

| Area | 0.2 |
|---|---|
| Palette choice | 2 × 4 grid of cards: swatch, name, category, "✓ Active" or "Unavailable" text, selection outline |
| Information | an "i" button on every card opens one shared panel (category, description, limits). It never applies a filter. The SDD footer is shown at the bottom of the window |
| Intensity | slider 0–100 % (was "Strength") |
| Software dimming | new slider 50–100 %, works with or without a palette, says it does not change monitor brightness or backlight |
| Fades | about 300 ms, smoothstep easing, every channel moves in a straight line, last frame is the exact target; Reset cancels a fade and restores at once |
| Errors during a fade | rolled back, then the last complete selection is written again ("Kept: …") |
| Keyboard | arrow keys across the grid, Return/Enter applies, Tab order card → info → … → sliders → Reset, Ctrl+R |
| Theme | all text colours in `ui/theme.py`, contrast tested |
| New files | `src/chroma/info.py`, `src/chroma/resources/palette_info.json`, `src/chroma/ui/palette_card.py`, `src/chroma/ui/theme.py`, `tests/test_info.py` |
| Changed | `controller.py` (fades, dimming), `ramps.py` (`blend`, `same_output`, `NEUTRAL`), `ui/main_window.py` (rewritten), `app.py` (theme, fade duration), version 0.2.0.dev0 |
| Unchanged | backends, session, recovery journal, watchdog, CLI |

No new dependencies.

## Test results

Run in the development sandbox (mock backend, `DISPLAY` removed, XDG dirs in temp):

```
$ .venv/bin/python -m pytest
254 passed, 3 skipped in 16.79s        (skipped = opt-in Xvfb tests)
```

| File | Tests | New in 0.2 |
|---|---|---|
| test_ramps | 99 | 4 fade-math tests |
| test_controller | 25 | 12: dimming without a palette, fades, retarget, Reset during a fade, failures during a fade |
| test_info | 19 | all: copy matches the SDD verbatim, no sources, invalid files rejected |
| test_ui | 20 | rewritten for the grid: A10, A15, A17 (Tab order, arrow keys, 2× scaling), contrast, fades, dimming |
| others | 91 | unchanged apart from two tests now run with fades turned off |

Repeated 5 times for flakiness (`test_ui test_controller test_watchdog test_cli
test_recovery`): 97 passed each time.

Opt-in X11 tests on a private Xvfb (run outside the sandbox): `3 passed`.

Fades through the real watchdog process (script run by me, not part of the suite):

| Backend | Frames per fade | Slowest frame | Final ramp | Reset |
|---|---|---|---|---|
| private Xvfb (X11 code path) | 14 | 4.7 ms | byte-exact | 1.9 ms, byte-exact |
| file-backed mock | 8–10 | 28 ms | byte-exact | 18 ms, byte-exact |

Resources: the real `chroma` GUI with the mock backend, offscreen, idle for 10 s.

| | GUI | watchdog | total |
|---|---|---|---|
| RSS | 72–73 MiB | 20–21 MiB | ~94 MiB (target < 150) |
| idle CPU | 0.0–0.1 % | 0.0 % | (target < 1 %) |

On SIGTERM the GUI exited with code 0, and the watchdog restored and exited.

## Acceptance tests touched by 0.2

| ID | Status | Evidence |
|---|---|---|
| A01 | pass | `test_ui::test_a01…`: no card selected, zero writes |
| A02 / A03 | pass | unchanged; fades end on the exact target, and moving dimming back to 100 % gives the exact baseline (`test_controller::test_dimming_back_to_100…`) |
| A04 | pass | Reset during a fade is immediate and byte-exact (`test_reset_bypasses_fade`, `test_ui::test_reset_during_fade_is_immediate`) |
| A07 | pass | failure on a fade frame → rollback, then return to the previous selection (`test_failure_mid_fade…`, `test_failure_on_a_later_frame…`) |
| A09 | pass, reactive | external change during a fade → suspended, not fought (`test_external_change_mid_fade_suspends`) |
| **A10** | **pass** | `test_ui::test_a10…`: every information panel opened, with and without an active palette → zero writes, selection unchanged |
| A15 | pass | Monochrome card disabled, labelled "Unavailable", information still readable |
| A17 | **improved, not complete** | Tab order, arrow keys, Return, Ctrl+R, accessible names, contrast ≥ 4.5:1, rendering at 2× scale. No screen-reader test (milestone 0.5) |
| A18 | pass | a fade is a bounded burst (≤ ~21 frames per CRTC); idle afterwards: no writes |

## Owner-run result on the physical monitor (2026-12-02)

`chroma --backend x11` on HDMI-1 (C34H89x): the owner reports that the fades look smooth.
This is the owner's visual judgement; no measurements were taken on that display.

## Not done / unverified

- No screen-reader (Orca) test.
- Educational references not verified (SDD §11). The copy is the SDD's own text, and no
  sources are cited.
- The installed package metadata still says 0.1.0.dev0 (see DECISIONS, unresolved 9).
- Settings are not saved between runs (milestone 0.3). Intensity goes back to 35 % on
  each start.

## Owner-run test on the physical display

1. `.venv/bin/python -m pytest`: expect `254 passed, 3 skipped`.
2. `.venv/bin/chroma`: the mock backend; your screen does not change. Check the layout.
3. `.venv/bin/chroma --backend x11`: the real display. Click palettes and watch the fade.
   Try both sliders, the "i" buttons, the arrow keys and Ctrl+R.
4. If the screen stays tinted: `.venv/bin/chroma recover --backend x11`. Last resort, on
   this machine (no calibration loaded): `xrandr --output HDMI-1 --gamma 1:1:1`.
