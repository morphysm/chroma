# PLAN — CHROMA

Source of truth for task state. Design: CHROMA_SDD.md.

## Current state (2026-12-02)

- Milestone 0.1 implemented. Tests: 208 passed, 3 skipped (the skipped ones are opt-in Xvfb tests, which pass when run: 3/3).
- Default backend is mock. The X11 backend passed on a private Xvfb, and the owner ran `selftest` on the physical monitor (HDMI-1, C34H89x): both the reset and crash phases restored the original ramp byte for byte. That is one monitor with no calibration loaded.
- Owner run on the real machine (2026-12-02): pytest 208 passed / 3 skipped; mock GUI started and closed with no error; `probe --backend x11` gave CRTC 62, HDMI-1 (C34H89x), gamma size 1024, linear (no calibration loaded). The first selftest attempt aborted with nothing changed, because the owner typed `y`; the prompt now asks for the whole word YES and echoes the answer. The second attempt gave `SELFTEST PASS`.
- Milestone 0.1 committed on `main` as the first commit (approved by the owner, 2026-12-02). No remote; nothing pushed.

## Blocked on the owner

1. Approve milestone 0.1 → start 0.2. Do not start 0.2 before approval.

## Next (0.2, after approval)

- Palette grid of 2×4 cards, information panels that do not apply a filter (A10), `resources/palette_info.json`
- Dimming slider (50–100 %), ~300 ms interpolated transitions, with Reset bypassing them
- Accessibility pass on the new widgets
