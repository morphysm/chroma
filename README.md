# CHROMA — Circadian & Chromatic Environment

Offline desktop colour filter for Linux Mint / Cinnamon on X11. It changes CRTC gamma
ramps only. It never touches hardware brightness, DDC/CI or backlight, and it needs no
network, account or root. **Not a medical device.**

Status: **milestone 0.4 (automation)**. Design: [`CHROMA_SDD.md`](CHROMA_SDD.md).
Decisions and deviations from the SDD: [`docs/DECISIONS.md`](docs/DECISIONS.md).
Test results: [`docs/MILESTONE_0.1_REPORT.md`](docs/MILESTONE_0.1_REPORT.md),
[`docs/MILESTONE_0.2_REPORT.md`](docs/MILESTONE_0.2_REPORT.md),
[`docs/MILESTONE_0.3_REPORT.md`](docs/MILESTONE_0.3_REPORT.md).

## What it contains

Milestone 0.1, the safe foundation:

- ramp mathematics (SDD §4), applied to the captured baseline every time
- a mock display backend (the default) and an X11/XRandR backend using ctypes
- capability detection: refuses Wayland/Xwayland, a missing `DISPLAY`, or no RandR gamma
- capture → apply → reset with byte-for-byte restoration and read-back checks
- a recovery journal written before each change, a watchdog process, and the `chroma recover` command

Milestone 0.2, the palette experience:

- a 2 × 4 grid of palette cards; Monochrome is shown as unavailable
- an "i" button on each card that opens information about the palette without applying it
- Intensity (0–100 %) and software dimming (50–100 %; the monitor's own brightness is never touched)
- fades of about 300 ms between settings; Reset (Ctrl+R) is always immediate
- keyboard use: Tab, arrow keys across the grid, Return to apply

Milestone 0.3, personalization (custom palettes were removed from the design by the owner):

- CHROMA starts the way you left it: the last palette fades back in (press Reset before closing to start with original colours); settings in `~/.config/chroma/settings.json`
- "Apply to: All displays / one display", shown only when two or more displays are connected
- monitors plugged in or out while CHROMA runs are noticed within about 2 s, with the same safety rules as at startup

Milestone 0.4, automation (all off until turned on under **Options…**):

- schedule: a morning and an evening palette by your computer's clock (default when turned on: Daylight at 08:00, Amber at 21:00); choosing a palette yourself lasts until the next change; Reset pauses the schedule
- tray icon (Show, Pause filters, Reset, Quit): only when turned on; then closing the window hides it. Off (the default), closing the window quits CHROMA and restores the original colours
- another program changing the colours (Night Light, Redshift, …) is noticed within about 2 s while a filter is on; CHROMA pauses itself, names the likely program, and never fights it
- after the computer wakes from sleep, a filter the system had reset is put back quietly

Not yet: accessibility review, resource profiling on the target desktop, grayscale feasibility (0.5).

## Install (development)

```bash
cd ~/Downloads/chroma
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
# Needed only for the GUI on the real desktop (Qt ≥ 6.5 xcb plugin):
sudo apt install libxcb-cursor0
```

Requires Python ≥ 3.10. Tested here with Python 3.12.3, PySide6-Essentials 6.12.1 and pytest 9.2.0.

## Run

```bash
.venv/bin/chroma                       # GUI on the MOCK backend: your screen does not change
.venv/bin/chroma probe --backend x11   # read-only report of your outputs and current ramps
.venv/bin/chroma status                # is a watchdog running? is there a recovery journal?
```

The real display is used only when you pass `--backend x11` explicitly:

```bash
.venv/bin/chroma selftest --backend x11   # asks for YES; tints the screen for ~3 s, twice
.venv/bin/chroma --backend x11            # GUI on the real display
```

## Emergency recovery

If the screen is left tinted, for example after a crash:

```bash
chroma recover --backend x11            # restores only ramps CHROMA provably wrote
chroma recover --backend x11 --dry-run  # shows what would be restored
chroma recover --backend x11 --force    # also overwrites ramps another program changed
                                        #   (outputs and gamma size must still match)
chroma recover --backend x11 --discard  # forgets the journal and touches nothing
```

If a running watchdog holds the session, `recover` sends it SIGTERM, and the watchdog
restores the ramps and exits. As a last resort, `xrandr --output <NAME> --gamma 1:1:1`
resets an output to a linear ramp. That also discards any calibration that was loaded.

## How recovery works

```
GUI process ──(socketpair, JSON lines, 2 s heartbeat)──► watchdog process ──► display
  (Qt; never touches X11 gamma)                          (owner lock, journal, OwnerSession)
```

- The watchdog is the only process that writes gamma ramps.
- It writes `$XDG_RUNTIME_DIR/chroma/journal.json` (atomically, mode 0600) before every change.
- It restores the ramps and exits when the GUI quits or closes the socket (including after SIGKILL), when no heartbeat arrives for 15 s, or when it receives SIGTERM, SIGINT or SIGHUP.
- If the watchdog dies, the GUI disables all changes and runs `chroma recover` in a new process.
- On the next start, a stale journal is restored automatically only if three things hold: it comes from the same session, the outputs are unchanged, and the current ramp is one CHROMA wrote. In every other case CHROMA shows a warning and changes nothing.

Nothing is guaranteed if both processes are killed with SIGKILL, or if the X server goes
away. The journal and `chroma recover` remain for that case.

## Known limitations

- Physical testing so far: one monitor (HDMI, 1024-entry ramp, no calibration loaded) passed `chroma selftest` with the 0.1 code. The owner ran the 0.2 window on that monitor and reports smooth fades; the automated 0.2 checks ran on the mock backend and a private Xvfb. Calibrated displays, several monitors and real mirroring have been tested on the mock backend only.
- Screenshots and remote-desktop streams may not show gamma changes.
- Software dimming lowers tonal precision and does not reduce backlight power.
- The palette texts were rewritten with the owner (docs/PALETTE_TEXTS.md); their references have not been verified yet (SDD §11).
- Plugging monitors in and out has been tested on the mock backend only.
- Starting the way you left it has no switch in the window; `"restore_last_filter_on_start": false` in the settings file turns it off.
- Monochrome is unavailable, because gamma ramps cannot mix channels.
- The schedule only works while CHROMA is running; CHROMA does not start by itself at login yet.
- The tray and waking from sleep have not been tested on the physical desktop yet (no tray and no sleep in the test display).

## Tests

```bash
.venv/bin/python -m pytest                       # mock backend; never touches a display
CHROMA_XVFB_TESTS=1 .venv/bin/python -m pytest tests/test_x11_xvfb.py   # private Xvfb
```

Licence: not chosen yet (SDD §9, to be decided with the project owner before distribution).
