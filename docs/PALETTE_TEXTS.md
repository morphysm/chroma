# Palette texts — approved by the owner (2026-12-02)

Status: **approved by the owner; this is the app's text.** It replaces SDD §3's
educational copy (DECISIONS DC-3). `src/chroma/resources/palette_info.json` must match
this file word for word; `tests/test_info.py` enforces that, so change the wording
here first. Sources are not yet verified (see the end).

Why: the owner found the current texts read as if the app were useless (every panel is
mostly a disclaimer, and positive facts sit under a heading called "Limits").

Rules kept from SDD §11: no claims that a palette prevents, treats or cures anything;
no hormone or "better sleep" promises; no Kelvin values; no invented citations. The
medical cautions stay in the footer, once, unchanged.

"What it does" matches the real channel gains in `presets.py` (at full Intensity).

---

## Daylight
Card subtitle: **Your normal screen** (was: Neutral reference)
- **What it does:** Leaves the colours exactly as your screen normally shows them.
- **Why people choose it:** It is the reference point. Switch between Daylight and any other palette to see exactly what that palette changes.
- **Tip:** Combine it with Software dimming to darken the screen without adding any tint.

## Warm Ivory
Card subtitle: **Reading and writing** (was: Visual comfort)
- **What it does:** Lowers the blue a little and the green slightly, like the warm white of paper under a lamp.
- **Why people choose it:** A cold, blue-white screen can feel harsh during long reading or writing. Many people find a gentle warmth more pleasant, and colours still look close to normal.
- **Tip:** A good all-day choice. Raise Intensity if you want it warmer.

## Amber
Card subtitle: **Evening** (was: Circadian research)
- **What it does:** Takes out much of the blue and some of the green, keeping reds and yellows, like lamplight. At full Intensity, most of the blue is gone.
- **Why people choose it:** In the evening, bright blue-rich light tells the body clock it is still daytime. Removing that blue from the screen is the main reason people use warm filters after dark.
- **Tip:** For the strongest effect, also lower the screen brightness and the room lights: the total amount of light matters as much as its colour.

## Deep Red
Card subtitle: **Night, in the dark** (was: Visual physiology)
- **What it does:** Keeps the red and, at full Intensity, removes almost all green and blue.
- **Why people choose it:** Dim red light disturbs the eye's night vision the least, which is why astronomers and ship crews use red light in the dark. It is also the strongest way to take blue off the screen.
- **Tip:** Use high Intensity with low monitor brightness. Colours look very different, so it suits reading at night, not photo or colour work.

## Forest Green
Card subtitle: **Calm, restful** (was: Experimental research)
- **What it does:** Lowers red and blue and keeps green, giving the screen a soft green cast.
- **Why people choose it:** The eye is most sensitive to green, so text stays clear even with red and blue turned down. Many people also find green restful: the colour of leaves and open landscape. Researchers are studying narrow-band green light for migraine and pain; those studies use special lamps, not screen filters.
- **Tip:** Worth trying if warm palettes feel too yellow to you.

## Ocean Blue
Card subtitle: **Daytime, cool** (was: Light physiology / subjective associations)
- **What it does:** Lowers red and some green and leaves blue unchanged, so the screen looks cooler. It never adds blue light.
- **Why people choose it:** Many people find cool tones crisp and fresh, like clear daylight: a good match for daytime work.
- **Tip:** Use it during the day. In the evening, switch to a warm palette such as Amber.

## Violet
Card subtitle: **Calm, reflective** (was: Traditional associations)
- **What it does:** Lowers green strongly and red a little, keeping blue, for a soft purple tone.
- **Why people choose it:** Violet has long been linked with calm and reflection in art and tradition. Lowering green, the colour the eye sees as brightest, also makes the screen feel softer.
- **Tip:** It keeps the blue, so for late evening choose Amber or Deep Red instead.

## Monochrome (not available yet)
Card subtitle: **Focus** (was: Personal preference)
- **What it would do:** Show everything in shades of grey.
- **Why people choose it:** Without colour, apps and pages grab less attention, so some people use greyscale to concentrate.
- **Not available yet:** True grey needs a kind of colour control CHROMA does not have. CHROMA will not fake it with dimming.

---

## Footer (unchanged)

Ordinary screen blue light has not been shown to cause retinal damage under normal use.
Filters do not replace eye examinations, breaks, ergonomic adjustments or medical
treatment. Stop using a filter if it causes discomfort. No palette is prescribed for a
medical condition.

## Removed from the panels

- "Limits" heading and the category line in the panel.
- Sentences that only said what a palette is not: "not a red-light photobiomodulation
  device", "has not been shown to prevent eye disease", "does not guarantee better
  sleep", "specific medical benefits … have not been established". The footer covers these.
- Forest Green's two sentences on migraine and pain studies became one neutral sentence
  (owner decision).

## To verify before a public release (SDD §11)

Textbook facts, but no sources are cited yet: blue-rich evening light and the body
clock (Amber); red light and night vision (Deep Red); the eye's peak sensitivity to
green (Forest Green, Violet); green-light migraine and pain studies using lamps
(Forest Green).
