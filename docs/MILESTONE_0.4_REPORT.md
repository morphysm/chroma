# Milestone 0.4 — report (2026-12-02)

> Later the same day the owner replaced the tray icon: the eye is now CHROMA's only
> icon (DECISIONS ADR-33, version 0.4.1). The tray sections below describe 0.4.0.

Scope (SDD §9): tray, opt-in scheduler, suspend/resume and coexistence handling.
Owner rules applied: keep the window minimalist (nothing new is visible until turned
on), and closing the window ends CHROMA unless the user turns the tray on.
Decisions and deviations: `docs/DECISIONS.md`, section G (ADR-23–29, D27–D32).

## What changed since 0.3

| Area | 0.4 |
|---|---|
| Window | one "Options…" button. A schedule line appears only while the schedule is on; "Resume filters" only while filters are paused |
| Options | schedule (off; when turned on: Daylight 08:00, Amber 21:00, 35 %) and "Keep CHROMA running in the tray" (off; greyed out without a system tray) |
| Schedule | local clock, no location; overnight, daylight-saving gap and repeated hour handled; each change happens once; a choice by hand lasts until the next change, also across a restart; Reset pauses it (A13) |
| Tray | only when turned on: Show, Pause/Resume filters, Reset, Quit; closing then hides the window; Quit restores the original colours |
| Other programs | while a filter is on, the watchdog checks every 2 s that the displays still show CHROMA's ramp; if not, CHROMA pauses itself, says so, names the likely program (Redshift, Gammastep, f.lux, Night Light) and never writes back. A running colour program is mentioned at start |
| Sleep | detected from time spent suspended; if the system reset the colours, the filter is put back quietly; anything else is treated as another program |
| Second start | message: "CHROMA is already running … use its window or its tray icon" |
| New files | `scheduler.py`, `coexistence.py`, `ui/tray.py`, `ui/options.py`; tests `test_scheduler.py`, `test_coexistence.py` |
| Changed | `settings.py` (tray, schedule; schema stays 2), `session.py` (`poll`, owned-ramp check, sleep), `watchdog.py`, `controller.py`, `ui/main_window.py`, `app.py`, mock backend (`read_count`); version 0.4.0.dev0 |

No new dependencies (`zoneinfo` is in the standard library and uses the system's time
zone database).

## Test results

Development sandbox (mock backend, `DISPLAY` removed, XDG dirs in temp, the real
machine's `/proc` and desktop settings never read by tests):

```
$ .venv/bin/python -m pytest
405 passed, 3 skipped in 28.87s        (skipped = opt-in Xvfb tests)
```

| File | Tests | New in 0.4 |
|---|---|---|
| test_scheduler | 16 | all: day, exact change time, overnight, year end, any order of times, DST gap, DST repeated hour, every change exactly once across four DST weeks (A12), three days asleep, naive time refused, time zone lookup |
| test_controller | 61 | 19: schedule off does nothing, turning it on applies now, change happens once, choice by hand lasts until the next change, Reset pauses (A13), waking days later, clock set back, start rules (3), pause/resume, palette ends pause, change during pause, unchanged schedule keeps a hand choice, invalid schedule, turning off, other program noticed and named, running program at start, tray setting saved |
| test_session | 49 | 10: other program noticed by the 2 s check (A09), no ramp reads without a filter, unchanged filter only read, wake puts filter back, original colours without sleep = other program, wake with other ramp, mixed displays, click right after waking, failure to put back, short hiccup is not sleep |
| test_settings | 49 | 16: tray/schedule defaults off, round trip, 0.3 file loads cleanly, per-field fallback (10), equal times, invalid tray, time parsing |
| test_coexistence | 6 | all: process names, nothing running, start warning, Night Light read-only via gsettings, gsettings missing or slow, likely causes |
| test_ui | 31 | 6: nothing new visible by default, options turns the schedule on, equal times refused, Resume schedule after Reset, tray menu pause/resume/reset, tray on: closing hides and Quit ends |
| test_watchdog | 16 | 1: closing ends everything also when the tray setting is on but the desktop has no tray |
| others | 177 | unchanged |

Repeated 3 times (`test_ui test_controller test_watchdog test_cli test_recovery
test_session test_scheduler`): 211 passed each time.

Real X11 backend on a private Xvfb (outside the sandbox):
- `tests/test_x11_xvfb.py`: 3 passed.
- Other program (`xrandr --gamma` while Amber is on): the 12 s before stayed quiet;
  noticed within 2.5 s; window message named the cause; nothing written back; Reset
  left the other program's ramp alone.
- Closing the window (WM_DELETE_WINDOW), three rounds: GUI exit 0 within 0.06 s, watchdog
  gone, no chroma process left, original ramp back, no journal left.

Resources (real `chroma` GUI, mock backend, offscreen, Amber on, idle 10 s with the 2 s
checks running): GUI 76 MiB / 0 % CPU, watchdog 21 MiB / 0.3 % CPU. The mock backend
reads a JSON file under a lock for every check, so this overstates the X11 cost.

## Acceptance tests touched by 0.4

| ID | Status | Evidence |
|---|---|---|
| A09 | pass (mock + Xvfb) | noticed by the 2 s check, suspended, never fought; X11 run above |
| A12 | pass (fake clock) | midnight, DST gap, DST repeat, three days asleep, clock set back |
| A13 | pass | Reset during the schedule: original colours, schedule paused, two changes pass without writes |
| A18 | pass | no ramp reads without a filter; with a filter, reads only; idle CPU ≤ 0.3 % on the mock |

## Not done / unverified

- **Tray on the real Cinnamon panel**: not seen; the test displays have no system tray.
- **Sleep and wake on real hardware**: not done (the owner chose to skip it).
- **Schedule**: one real change checked by the owner (evening palette at the set time); midnight, daylight saving and sleep are tested with a fake clock only.
- Night Light naming only on Cinnamon/GNOME; the real Night Light was not switched on
  during testing (it is off on this machine).
- The schedule works only while CHROMA runs; no start at login (1.0).

## Owner-run check on the physical display

1. `.venv/bin/python -m pytest`: expect `405 passed, 3 skipped`.
2. `.venv/bin/chroma --backend x11`: the window looks like before, plus "Options…".
3. Tray: Options → tick "Keep CHROMA running in the tray" → OK. A round icon appears in
   the panel. Pick Amber, close the window: the screen stays Amber. Click the icon:
   the window comes back. Right-click the icon: Pause filters (normal colours), then
   Resume filters. Quit CHROMA: original colours; `pgrep -af "bin/chroma|chroma watchdog"`
   prints nothing. Turn the tray off again in Options if you prefer closing to quit.
4. Schedule: Options → tick the schedule, set Evening to two minutes from now → OK.
   At that minute the evening palette fades in. Press Reset: "Schedule paused after
   Reset."; "Resume schedule" brings it back.
5. Optional, sleep: with a palette on, suspend the computer and wake it. The palette
   should still be on, with no warning.
6. If the screen ever stays tinted: `.venv/bin/chroma recover --backend x11`. Last
   resort: `xrandr --output HDMI-1 --gamma 1:1:1`.

Owner results (2026-12-02, physical desktop, Linux Mint Cinnamon): the tray icon appears on the panel when turned on in Options; after closing the window, clicking the icon brings it back; Pause filters and Resume filters from the tray menu work; Quit CHROMA restores the original colours and leaves no process running (`pgrep` prints nothing). The schedule faded in the evening palette by itself at the time set in Options.
