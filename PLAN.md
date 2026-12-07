# PLAN — CHROMA

Source of truth for task state. Design: `CHROMA_SDD.md` (targets Linux Mint 22.3, Cinnamon, X11 only).
Full decision record: `docs/DECISIONS.md`. Earlier, longer PLAN: `git show 099a4b7:PLAN.md`.

## Goal

- Next: a Windows version of CHROMA (owner, 2026-12-02: "We do the windows version another day", then "it is our next step").
- Linux version is done: 0.4.6 (schedule fixes), committed on `main`, not pushed.

## Done

- Schedule fixes, 0.4.6 (2026-12-05): failed scheduled change retried (30 s, doubling, max 10 min) until applied, hand choice or Reset; schedule line says what is shown (filters paused / not applied yet); scheduled change keeps dimming and display choice, start keeps saved dimming when restore-on-start is on; DST tie → later wall-clock time wins. `src/chroma/controller.py`, `src/chroma/scheduler.py`, 6 new tests + 1 extended in `tests/test_controller.py`, `tests/test_scheduler.py`. Suite: 430 passed, 11 skipped (sandbox).
- Portable Linux 0.4.5 ZIP built: dist/CHROMA-0.4.5-Linux-x86_64.zip; archive integrity and executable help checked, full GUI on another machine unverified.

- Milestones 0.1–0.4 committed: `10bd678`, `909b636`, `c0f5f6d`, `49973f2` (close test), `f81a197`.
- Icons from the owner's design: `packaging/make_icons.py`, `packaging/icons/` (`source.png`, PNG 16–512, `chroma.ico` 16–256), `src/chroma/resources/chroma.png`.
- Frozen program support: `src/chroma/watchdog.py` (`chroma_command`), `src/chroma/cli.py` (`default_backend` = x11 when frozen), `packaging/chroma_entry.py`.
- Linux package `morphysm-chroma` (Conflicts/Replaces `chroma`): `packaging/linux/build_deb.sh`, `packaging/linux/chroma.desktop`, `packaging/THIRD_PARTY_NOTICES.txt` → `dist/morphysm-chroma_0.4.5_amd64.deb` (41 MB, not in git).
- Eye is the only icon; tray removed: `src/chroma/ui/tray.py` deleted; `src/chroma/control.py`, `src/chroma/ui/remote.py` (socket `$XDG_RUNTIME_DIR/chroma/ctl`: ping/show/pause/reset/quit); `src/chroma/app.py`, `src/chroma/ui/main_window.py`, `src/chroma/ui/options.py`, `src/chroma/controller.py`, `src/chroma/settings.py` (`_RETIRED` tray keys), `src/chroma/session.py`.
- X always quits, minimise keeps the palette: `src/chroma/ui/main_window.py`, `src/chroma/settings.py`.
- Busy cursor ended by short commands (0.4.2): `src/chroma/startup.py` (`complete`).
- Eye on the desktop at first start, once (0.4.3): `src/chroma/desktop_icon.py`, `src/chroma/cli.py`.
- Desktop eye restores a minimised window (0.4.4): `src/chroma/startup.py` (`activate`, `click_time`), `src/chroma/control.py` (`answer`), `src/chroma/ui/remote.py` (`show` → `ok <winId>`), `src/chroma/app.py`, `src/chroma/cli.py`.
- Licence GPL-3.0-or-later, Copyright (C) 2026 Morphysm (0.4.5): `LICENSE`, `pyproject.toml`, `README.md`, `src/chroma/__init__.py`, `packaging/THIRD_PARTY_NOTICES.txt`.
- Tests: `tests/test_cli.py`, `tests/test_ui.py`, `tests/test_watchdog.py`, `tests/test_settings.py`, `tests/test_offline.py`, `tests/test_desktop_icon.py`, `tests/conftest.py`. 432 passed, 3 skipped outside the sandbox (424 passed, 11 skipped inside: no Unix sockets there).
- Docs: `docs/DECISIONS.md` (ADR-30 to ADR-38), `docs/MILESTONE_0.4_REPORT.md`, `README.md`.
- Owner checked on the physical Cinnamon desktop: menu and desktop eye, right-click Pause/Reset/Quit, no busy cursor after Quit, desktop eye restores a minimised CHROMA (0.4.4), X quits and restores the colours (0.4.4).

## Decisions

- Eye is the only icon (owner): two panel icons looked buggy.
- X always quits; keep-running removed (owner): with keep-running on, the owner was left with a hidden CHROMA and no icon to reach it.
- Package `morphysm-chroma`, Maintainer Morphysm + owner's account email (owner's choice); app names stay CHROMA / `chroma` / `chroma.desktop`.
- Desktop icon made by the program at first start, not by the package: a package must not write into home folders.
- Second start asks the window manager itself (`_NET_ACTIVE_WINDOW`, source 2, click time): the running window's own request had an older time, so muffin only flashed the panel icon.
- GPL-3.0-or-later (owner chose GPL-3.0; "or later" is the FSF standard notice, a one-line change to "only").
- `eye_icon/` and `dist/` not committed: the design is already `packaging/icons/source.png`; build output is rebuilt by `build_deb.sh`.
- 0.5 (accessibility milestone) not wanted now (owner).
- Version bumped for every build the owner installs: apt skips a same-version reinstall.

## Failed approaches (do not retry)

- Check scripts without stand-in HOME/XDG_CONFIG_HOME/XDG_RUNTIME_DIR: the packaged program wrote `~/Desktop/chroma.desktop` on the owner's real desktop. Always isolate all three.
- Reproducing the desktop-eye flashing with CHROMA 0.4.3 under bare muffin on Xvfb (startup id `_TIME0`, real clicks, forced newer `_NET_WM_USER_TIME`): never reproduced. Only an app's own `_NET_ACTIVE_WINDOW` with an old time did.
- Unix-socket tests inside the sandbox: `socket(AF_UNIX)` is forbidden there; run the suite outside.
- Takeover test inside one process: the blocking ping deadlocks; use a fake external server.
- Reading a ctypes `c_char` array field: truncates at NUL; use `ctypes.string_at`.
- `xwininfo` map state to judge visibility: lists unmapped windows; use `WM_STATE` under a window manager.
- Xvfb conflict check starting from a zero ramp: false negative; set gamma 1:1:1 first.
- Installing over the old `chroma` package: it was on hold; `sudo apt-mark unhold chroma` first.
- Treating `.gitmodules` as a real file: it exists only inside sandboxed commands (Claude Code's sandbox puts an empty placeholder there); outside, there is no such file. Ignore it in `git status`.
- Tray icon plus eye; keep-running option: removed by the owner (see Decisions).

## Open bugs

- 2026-12-07: owner approved changing Reset to pause only until the next scheduled change. Implemented in controller, with migration of existing permanent pauses on startup and updated schedule status; 119 controller, UI and scheduler tests passed outside sandbox. Built dist/morphysm-chroma_0.4.7_amd64.deb; owner installed 0.4.7. Physical minimized-window behavior remains unverified. Root cause of original pause is unverified.
- Schedule, needs owner sign-off (changes SDD/decisions): (d) the scheduled change is a 300 ms switch, not gradual; (e) any edit in Options throws away a hand choice and applies the schedule at once.
- Schedule fixes: minimised scheduled change confirmed by the owner (0.4.6); sleep/wake and real clock changes still unverified. Built: dist/morphysm-chroma_0.4.6_amd64.deb (41 MB, not in git); package metadata and `chroma --version` checked. Start at login: built and removed (owner, 2026-12-05: keep it simple).
- Owner's earlier "schedule did not work" report (0.4.4): not reproduced; 0.4.6 confirmed working minimised by the owner.
- Unverified on hardware: sleep/wake, monitor hotplug, calibration race (`docs/DECISIONS.md` items 11, 12, 15).
- Unverified: screen reader (Orca) use (item 10).
- Owner installed 0.4.6 (2026-12-05) and confirmed on the physical desktop: with CHROMA minimised, the palette changed at the set time.

## Next 3 steps

1. Ask the owner, one question at a time, before any Windows code: (a) approve Windows as a design change (the SDD covers Linux X11 only); (b) where to build and test it (this Linux machine cannot build or run a Windows program; options: a Windows PC, or GitHub Actions on `morphysm/chroma`, which needs a push the owner must approve); (c) accept that strong palettes may be clipped on Windows (unverified: Windows `SetDeviceGammaRamp` refuses extreme ramps unless an admin registry setting is changed, and SDD §5 forbids privileged changes).
2. Read-only survey of the Linux-only parts and write a Windows milestone plan for owner approval: `src/chroma/backends/x11.py` (new Windows backend behind `backends/base.py` `ColorBackend`), `src/chroma/watchdog.py` / `recovery.py` (signals, process handling), `src/chroma/control.py` + `ui/remote.py` (AF_UNIX socket path), `src/chroma/startup.py` and `desktop_icon.py` (X11/Nemo only), `src/chroma/coexistence.py`, `packaging/linux/` (Windows needs an installer; `packaging/icons/chroma.ico` exists).
3. After approval: build the Windows backend mock-first, with unit tests against a fake GDI on Linux; no real Windows display testing claimed until run on Windows.
