# PLAN — CHROMA

Source of truth for task state. Design: CHROMA_SDD.md.

## Current state (2026-12-02)

- Milestone 0.1 committed (`10bd678`). Milestone 0.2 committed on top (owner approved 2026-12-02); the owner ran it on the physical monitor and reports the fades look smooth. Tests: 254 passed, 3 skipped (the skipped ones are opt-in Xvfb tests, which pass when run: 3/3).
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

## Blocked on the owner

1. Approve 0.3 before any 0.3 work starts.
