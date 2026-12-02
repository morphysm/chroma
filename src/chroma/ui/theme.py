"""Colours and style sheets for the dark UI (SDD §2: "readable contrast is mandatory").

Every text/background pair the UI uses is listed in ``TEXT_PAIRS``; a test checks
each against WCAG 2.x contrast (≥ 4.5:1 for normal text). Sizes are given in
relative units or logical pixels, so Qt's high-DPI scaling applies.
"""

from __future__ import annotations

WINDOW = "#1e1f22"
SURFACE = "#26282c"  # cards, info panel
SURFACE_SELECTED = "#30333a"
BUTTON = "#2b2d31"
BASE = "#141517"
TEXT = "#e6e6e6"
MUTED = "#a9abb0"  # secondary text: categories, footer
BORDER = "#4a4d55"
FOCUS = "#8ab4ff"
SELECTED = "#f2f2f2"
DISABLED_TEXT = "#9a9a9a"  # still readable: "Unavailable" must be legible
RESET_BG = "#e6e6e6"
RESET_TEXT = "#111214"
HIGHLIGHT = "#5b8def"

LEVELS = {
    "info": ("#23262b", "#e6e6e6"),
    "warning": ("#4a3b12", "#ffe7a3"),
    "error": ("#5a1d1d", "#ffd2d2"),
}

# (foreground, background, where it is used)
TEXT_PAIRS: tuple[tuple[str, str, str], ...] = (
    (TEXT, WINDOW, "window text"),
    (MUTED, WINDOW, "footer, backend label"),
    (TEXT, SURFACE, "card name, info text"),
    (MUTED, SURFACE, "card category"),
    (TEXT, SURFACE_SELECTED, "selected card name"),
    (MUTED, SURFACE_SELECTED, "selected card category"),
    (DISABLED_TEXT, SURFACE, "unavailable card"),
    (TEXT, BUTTON, "buttons"),
    (RESET_TEXT, RESET_BG, "Reset button"),
    (FOCUS, WINDOW, "focus outline"),
    (FOCUS, SURFACE, "focus outline on cards"),
    *((fg, bg, f"{name} banner") for name, (bg, fg) in LEVELS.items()),
)


def _channel(c: int) -> float:
    x = c / 255.0
    return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4


def luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(fg: str, bg: str) -> float:
    a, b = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def banner_style(level: str) -> str:
    bg, fg = LEVELS.get(level, LEVELS["info"])
    return f"background:{bg}; color:{fg}; border-radius:6px;"


CARD_STYLE = f"""
QPushButton#paletteCard {{
    background:{SURFACE}; color:{TEXT};
    border:2px solid {BORDER}; border-radius:10px; padding:0px;
}}
QPushButton#paletteCard:hover {{ border-color:#6a6e78; }}
QPushButton#paletteCard:focus {{ border:2px dashed {FOCUS}; }}
QPushButton#paletteCard:checked {{
    background:{SURFACE_SELECTED}; border:3px solid {SELECTED};
}}
QPushButton#paletteCard:checked:focus {{ border:3px dashed {FOCUS}; }}
QPushButton#paletteCard:disabled {{ background:{SURFACE}; border:2px dotted {BORDER}; }}
QLabel#cardName {{ color:{TEXT}; font-weight:600; }}
QLabel#cardCategory {{ color:{MUTED}; font-size:90%; }}
QLabel#cardState {{ color:{TEXT}; font-weight:600; font-size:90%; }}
QLabel#cardStateUnavailable {{ color:{DISABLED_TEXT}; font-size:90%; }}
QToolButton#infoButton {{
    background:{BUTTON}; color:{TEXT}; border:1px solid {BORDER};
    border-radius:12px; min-width:24px; min-height:24px; font-weight:700;
}}
QToolButton#infoButton:checked {{ background:{SELECTED}; color:{RESET_TEXT}; }}
QToolButton#infoButton:focus {{ border:2px solid {FOCUS}; }}
"""

INFO_PANEL_STYLE = f"""
QFrame#infoPanel {{ background:{SURFACE}; border:1px solid {BORDER}; border-radius:8px; }}
QLabel#infoTitle {{ color:{TEXT}; font-weight:700; font-size:110%; }}
QLabel#infoCategory {{ color:{MUTED}; }}
QLabel#infoHeading {{ color:{TEXT}; font-weight:600; }}
QLabel#infoText {{ color:{TEXT}; }}
"""

RESET_STYLE = f"""
QPushButton#resetButton {{
    background:{RESET_BG}; color:{RESET_TEXT}; font-weight:700; font-size:105%;
    border:2px solid {RESET_BG}; border-radius:8px; padding:8px 16px;
}}
QPushButton#resetButton:focus {{ border:3px dashed {HIGHLIGHT}; }}
QPushButton#resetButton:pressed {{ background:#c8c8c8; }}
"""
