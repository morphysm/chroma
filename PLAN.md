# PLAN — CHROMA

Source of truth for task state. Design: CHROMA_SDD.md.

## Current state (2026-12-02)

- Milestone 0.1 committed (`10bd678`). Milestone 0.2 committed (`909b636`); the owner ran it on the physical monitor and reports the fades look smooth. Milestone 0.3 committed (`c0f5f6d`); the owner confirmed restore at start and the new palette texts work on the physical monitor (2026-12-02). Tests: 330 passed, 3 skipped (the skipped ones are opt-in Xvfb tests, which pass when run: 3/3).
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

## Blocked on the owner

1. Approve 0.4 (tray, scheduler, suspend/resume, coexistence) before any 0.4 work starts.
