# CHROMA
## Circadian & Chromatic Environment
### Software Design Document — v1.0 draft

**Target:** Linux Mint 22.3, Cinnamon, X11  
**Implementation:** Python 3, PySide6, XRandR  
**Product:** Offline desktop colour-filter utility; not a medical device.

## 1. Purpose

CHROMA applies adjustable colour filters to the entire desktop while the user continues reading, browsing or working. It combines practical visual-comfort and evening-light controls with optional educational descriptions of colour associations. It never increases hardware brightness, emits flashing effects, or presents colour therapy as a proven treatment.

### Scope

- Eight built-in palettes, adjustable strength, custom RGB palettes, optional software dimming.
- Optional short explanations for each palette, accessible without activating it.
- Per-monitor selection, optional day/evening scheduling, tray controls and instant reset.
- Local settings, no account, network access, telemetry, advertising or elevated privileges.

Out of scope: clinical light therapy, disease treatment, hardware brightness control, fullscreen illumination, Wayland support in the first release, and automated medical recommendations.

## 2. User experience

A compact, resizable dark window with restrained typography, a two-by-four palette grid, selected palette name, intensity slider, software dimming slider, monitor selector, and prominent Reset button. Use text labels and selection outlines rather than colour alone. The palette swatches are representative, not calibrated light samples. A small information button on each palette opens a collapsible panel; opening it does not apply the filter. Keyboard navigation, accessible labels, high-DPI scaling and readable contrast are mandatory.

Default startup: neutral desktop, 0% filter, no automatic scheduling until enabled. Clicking a palette applies it at the last explicitly selected strength (initial suggestion 35%). Controls update smoothly without strobing; debounce slider updates and interpolate transitions over about 300 ms. Reset bypasses transitions for immediate recovery. Provide a tray menu: Show, Pause filters, Reset, Quit. Closing the window hides it only when the user explicitly enables tray operation; otherwise quit and restore.

## 3. Built-in palettes and educational copy

RGB gains below are illustrative initial engineering values, not measured spectral output. All gains are relative to the captured baseline, with no channel amplification above baseline. Actual appearance depends on the display and existing calibration. Do not label arbitrary RGB settings with exact Kelvin values.

| Preset | Swatch | RGB gains (R,G,B) | Educational category |
|---|---|---|---|
| Daylight | #E5EFFF | 1.00, 1.00, 1.00 | Neutral reference |
| Warm Ivory | #F3E2BE | 1.00, 0.91, 0.72 | Visual comfort |
| Amber | #E6A14C | 1.00, 0.65, 0.20 | Circadian research |
| Deep Red | #A82E30 | 1.00, 0.10, 0.05 | Visual physiology |
| Forest Green | #76A17B | 0.55, 1.00, 0.55 | Experimental research |
| Ocean Blue | #6896C4 | 0.60, 0.78, 1.00 | Light physiology / subjective associations |
| Violet | #9679B4 | 0.85, 0.52, 1.00 | Traditional associations |
| Monochrome | #999999 | Not expressible as RGB gains | Personal preference |

### Daylight
Neutral colour balance preserves the desktop's original appearance. Daytime light exposure helps regulate the sleep–wake cycle, but this preset does not increase light output or replace outdoor daylight.

### Warm Ivory
A warmer appearance may feel more comfortable for reading or writing. Individual preferences differ. Adjust screen brightness, font size and room lighting as needed; a warm filter has not been shown to prevent eye disease.

### Amber
Reduces the relative output of the blue channel. Lower evening light exposure can support normal sleep timing, although the benefit depends on brightness, exposure duration and individual sensitivity. It does not guarantee better sleep.

### Deep Red
Strongly attenuates the green and blue channels. Dim red lighting may help preserve dark adaptation. Use low brightness and avoid tasks requiring accurate colour discrimination. A red screen is not a red-light photobiomodulation device.

### Forest Green
Green is often associated with calmness and nature. Experimental studies have investigated controlled green-light exposure for migraine and pain. An ordinary desktop filter is not equivalent to those protocols and is not an established treatment.

### Ocean Blue
Cool colours may be experienced as crisp or stimulating. Short-wavelength light can influence alertness and circadian timing, depending on exposure. This filter does not increase absolute blue output; avoid bright screens near bedtime.

### Violet
Violet is traditionally associated with reflection and contemplation. These associations are subjective and culturally variable. Specific medical benefits of a violet desktop filter have not been established.

### Monochrome
Removing colour may reduce subjective visual distraction. This is a preference and accessibility option, not a medical treatment. True grayscale requires a channel-mixing backend; mark unavailable until implemented and tested. Never silently substitute dimming for grayscale.

Global information footer: Ordinary screen blue light has not been shown to cause retinal damage under normal use. Filters do not replace eye examinations, breaks, ergonomic adjustments or medical treatment. Stop using a filter if it causes discomfort. No palette is prescribed for a medical condition.

## 4. Architecture

Separate GUI, application state, backend, persistence and recovery. No GUI code directly manipulates X11. Use a typed backend interface:

```python
class ColorBackend(Protocol):
    def probe(self) -> Capabilities: ...
    def enumerate_outputs(self) -> list[Output]: ...
    def capture(self, output: Output) -> GammaSnapshot: ...
    def apply(self, output: Output, ramp: GammaRamp) -> None: ...
    def restore(self, snapshot: GammaSnapshot) -> None: ...
```

Implement X11 using libX11 and libXrandr via ctypes or a verified maintained binding. Prefer direct XRRGetCrtcGamma/XRRSetCrtcGamma rather than shelling out to xrandr, because exact original ramps must be preserved. Query gamma size for each CRTC, validate returned pointers, free native allocations correctly, synchronize and check X errors. Keep X11 calls serialized; use one dedicated owner thread or process, and marshal results to Qt safely. Check DISPLAY, session type, extension availability, output connectivity and nonzero gamma sizes. Refuse unsupported sessions gracefully, including Wayland/Xwayland where physical output control cannot be verified.

CRTCs own gamma ramps; cloned outputs sharing a CRTC must share one filter. Identify display topology using output/CRTC IDs and available EDID identity, never assume IDs persist after logout or hotplug. Invalidate stale snapshots on topology changes; restore still-valid owned ramps, and require a new capture before applying to newly connected displays.

### Colour mathematics

For each original 16-bit channel ramp sample B_c[i], strength s in [0,1], preset gain g_c in [0,1], and dimming d in [0,1]:

```
R_c[i] = round(clamp(B_c[i] * ((1-s) + s*g_c) * d, 0, 65535))
```

Set d=1 by default. Normal UI software dimming range 50–100%; never permit a completely black output through this control. Validate gain bounds and ramp lengths. Limit custom gains to 0.10–1.00 (built-in Deep Red may use 0.05 blue). Strength zero with d=1 reproduces the captured baseline exactly. Always derive from the original baseline, not the previously filtered ramp. No cumulative drift. Preserve monotonicity when baseline is monotonic. RGB gains affect channel output but do not physically remove wavelengths; no calibrated spectral or medical claims.

Gamma ramps are independent channel lookups, not a full colour matrix. Defer true grayscale to a later verified compositor or colour-matrix backend. Screen captures and remote desktop streams may not reflect hardware gamma changes; document this limitation. Software dimming may reduce tonal precision and does not necessarily reduce LCD backlight power.

## 5. Safe recovery and coexistence

This is the highest-priority engineering requirement.

- Capture the actual existing ramps before any mutation, including existing calibration. Never use a generic 1:1 gamma ramp as the normal reset.
- Keep an atomic, user-private recovery journal in the XDG runtime directory, containing baseline ramps, session/topology identity, and last applied ramp fingerprint. Write before mutation. Clear only after verified restoration.
- Use a separate lightweight watchdog/helper process that owns the session and restores captured ramps if the GUI exits unexpectedly or its heartbeat expires. Handle normal quit, SIGTERM and SIGINT. Test process termination. No claim of guaranteed recovery if both processes are killed, X11 disappears, or hardware changes.
- On next startup, detect a stale journal. Restore only if session/topology and last-applied ramp match sufficiently; otherwise show a recovery warning and avoid overwriting unrelated calibration. Never blindly apply stale ramps after login or hotplug.
- Detect another colour controller (Cinnamon Night Light, Redshift, colord or similar) by available state and/or unexpected ramp changes. Warn and suspend rather than repeatedly fighting it. Do not disable other programs automatically. Explain that simultaneous gamma controllers may conflict.
- Provide an emergency tray Reset, an obvious keyboard shortcut in the app, and a documented terminal recovery command. A global shortcut is optional only if the desktop integration is verified. Recovery CLI should use the same validated journal and ownership checks.
- On apply failure across multiple CRTCs, roll back already changed owned CRTCs and report the failure. Never silently report success.
- No DDC/CI, backlight sysfs, monitor firmware manipulation or privileged commands.

## 6. Scheduling

Optional local-clock scheduling: user chooses morning and evening times, preset and strength. No location access required. Default off. Suggested initial schedule when explicitly enabled: Daylight at 08:00, Amber at 21:00; editable, not medical prescriptions. Re-evaluate on resume, clock changes and daylight-saving transitions. Manual override persists until the next scheduled transition or until user chooses Resume schedule. Reset pauses scheduling until explicit resume. Prevent duplicate transition events and define overnight intervals. Use a fake clock in automated tests.

## 7. Custom palettes and settings

Allow name, red/green/blue gains, strength, optional private notes, preview, duplicate, delete and reset. Built-ins are immutable. User notes are clearly labelled as personal notes, separate from reviewed educational copy. JSON import/export optional after core stability; validate all imported values, size and schema. No executable content.

Store settings under `$XDG_CONFIG_HOME/chroma/settings.json` (fallback `~/.config/chroma/settings.json`). Use versioned schema, atomic writes, safe defaults for corrupted files, no secrets. Logs are local, bounded and omit unnecessary identifiers. Recovery state belongs in `$XDG_RUNTIME_DIR/chroma/`, not permanent preferences.

Example settings:

```json
{
  "schema_version": 1,
  "last_preset": "amber",
  "strength": 0.35,
  "dimming": 1.0,
  "restore_last_filter_on_start": false,
  "tray_enabled": false,
  "schedule": {"enabled": false, "morning": "08:00", "evening": "21:00"},
  "custom_palettes": []
}
```

## 8. Proposed repository

```text
chroma/
  CHROMA_SDD.md
  README.md
  pyproject.toml
  src/chroma/
    __main__.py
    app.py
    models.py
    controller.py
    presets.py
    settings.py
    scheduler.py
    recovery.py
    cli.py
    backends/
      base.py
      x11.py
      mock.py
    ui/
      main_window.py
      palette_card.py
      tray.py
    resources/
      palette_info.json
  tests/
    test_ramps.py
    test_controller.py
    test_settings.py
    test_scheduler.py
    test_recovery.py
  packaging/
  docs/
```

Use Python virtual environment and pyproject dependency metadata. Keep PySide6 and pytest dependencies explicit, verify their compatibility with the actual installed Python. Development target: user's Linux Mint desktop (X11), with mock backend for container/CI. Do not grant a development container unrestricted host X11 access merely for testing. Run real display tests deliberately from the host, with user consent and reset instructions.

## 9. Development milestones

**0.1 — Safe foundation:** repository, mock backend, ramp mathematics, capability detection, capture/apply/reset, watchdog and recovery CLI, minimal UI. Real display mutation only after safety tests pass.

**0.2 — Palette experience:** seven functional RGB presets, optional information panels, accessible UI, intensity and dimming. Eighth grayscale tile explicitly unavailable unless a verified backend exists.

**0.3 — Personalization:** custom palettes, versioned persistence, monitor selection and topology handling.

**0.4 — Automation:** tray, opt-in scheduler, suspend/resume and coexistence handling.

**0.5 — Refinement:** accessibility review, resource profiling, verified grayscale feasibility, compatibility testing.

**1.0 — Distribution:** reproducible .deb package; optional AppImage after runtime compatibility is verified. Desktop launcher, icon, uninstall instructions, dependency documentation and release checklist. Choose a software licence with the project owner before distribution.

## 10. Acceptance tests

| ID | Test | Required result |
|---|---|---|
| A01 | Launch with mock backend | No real display changes; neutral default |
| A02 | Strength 0, dimming 100% | Exact original ramps |
| A03 | Repeated changes 100 times | No cumulative drift |
| A04 | Reset and normal quit | Byte-for-byte original ramp restoration |
| A05 | Kill GUI process | Watchdog restores valid owned ramps |
| A06 | Stale journal / changed topology | No blind restoration; clear warning |
| A07 | Partial multi-display apply failure | Rollback and actionable error |
| A08 | Unsupported Wayland / absent DISPLAY | No mutation; explanation |
| A09 | Concurrent external gamma change | Suspend, notify, do not fight |
| A10 | Open palette information | No filter activation |
| A11 | Corrupt settings / invalid gains | Safe defaults or validation error |
| A12 | Schedule across midnight, DST and resume | Correct deterministic transition |
| A13 | Reset during scheduled mode | Neutral output, schedule paused |
| A14 | Cloned monitors | Shared CRTC treated as one control |
| A15 | Monochrome without channel mixing | Explicitly unavailable |
| A16 | Offline operation | No network requests |
| A17 | Keyboard navigation and scaling | All core controls accessible |
| A18 | Long idle session | No busy loop or continuous ramp writes |
| A19 | External calibration before activation | Captured and preserved on reset |
| A20 | Missing or killed watchdog before apply | Refuse real mutation |

Performance targets (measure rather than promise): idle CPU below 1% on target desktop under normal conditions, no periodic writes except necessary health checks, UI response under 100 ms excluding display-server latency. Memory target below 150 MiB RSS for GUI and helper combined, subject to Qt measurement.

## 11. Educational content governance

Keep palette descriptions in separate local data with category, evidence limitations and optional source references. Before public release, verify references against authoritative reviews and primary research, including the Cochrane review *Blue-light filtering spectacle lenses for visual performance, sleep, and macular health in adults* (2023), CIE guidance on integrative lighting and controlled green-light studies in migraine. These are starting points, not a completed literature review; spectacle and clinical-light evidence must not be extrapolated directly to monitor filters. Avoid claiming prevention of retinal injury, treatment of depression, migraine relief, hormone normalization or guaranteed sleep improvements. No invented citations or diagnostic functionality.

## 12. Codex implementation directive

Read this SDD first. Inspect the repository and environment without assuming access to a physical display. Implement milestone 0.1 only, using the mock backend and automated tests first. Document any deviations and unresolved technical constraints in README or an architecture decision record. Do not implement later milestones prematurely. Never mutate the host display during automated tests; real X11 testing requires an explicit user-run command with recovery instructions. Prioritize baseline capture, exact restore and watchdog behavior before aesthetic refinement. Run tests and report actual results, commands and remaining limitations. Do not claim real hardware testing unless performed. Preserve this SDD unless the owner approves a design change.

## 13. Open decisions

The exact monitor model, active X11 session, installed Python/PySide6 versions, existing calibration utilities, final visual identity, software licence and feasibility of true grayscale remain to be verified. RGB presets, schedule defaults and UI layout are proposed design choices, not calibrated therapeutic prescriptions. No code or monitor testing has been performed as part of this design document.
