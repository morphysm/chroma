"""Minimal 0.1 window: palette selector, strength slider, Reset, status.

The palette grid, information panels, dimming slider and 300 ms transitions are
milestone 0.2. This window only drives the controller; it has no X11 or ramp code.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from chroma.controller import ERROR, WARNING, Controller, ViewState
from chroma.presets import BUILTIN_PRESETS

RESET_SHORTCUT = "Ctrl+R"
_LEVEL_STYLE = {
    "info": "background:#23262b; color:#e6e6e6;",
    WARNING: "background:#4a3b12; color:#ffe7a3;",
    ERROR: "background:#5a1d1d; color:#ffd2d2;",
}


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, backend_name: str = "mock"):
        super().__init__()
        self.controller = controller
        self.setWindowTitle("CHROMA")
        self.setMinimumSize(420, 320)

        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.banner = QLabel("Starting…")
        self.banner.setWordWrap(True)
        self.banner.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.banner.setAccessibleName("Status message")
        self.banner.setMargin(8)
        layout.addWidget(self.banner)

        actions = QHBoxLayout()
        self.resume_btn = QPushButton("Resume")
        self.resume_btn.setAccessibleName("Resume filters with the current display state as baseline")
        self.retry_btn = QPushButton("Retry recovery")
        self.discard_btn = QPushButton("Discard recovery data")
        self.discard_btn.setAccessibleName("Discard recovery data and keep the current display state")
        for b in (self.resume_btn, self.retry_btn, self.discard_btn):
            b.hide()
            actions.addWidget(b)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.resume_btn.clicked.connect(controller.resume)
        self.retry_btn.clicked.connect(controller.retry_recovery)
        self.discard_btn.clicked.connect(controller.discard_recovery)

        backend_text = (
            "Backend: mock — simulated display, nothing on your screen changes"
            if backend_name == "mock"
            else "Backend: X11 — physical display (gamma ramps only; hardware brightness untouched)"
        )
        self.backend_label = QLabel(backend_text)
        self.backend_label.setWordWrap(True)
        self.backend_label.setAccessibleName("Display backend")
        layout.addWidget(self.backend_label)

        self.units_label = QLabel("Displays: —")
        self.units_label.setWordWrap(True)
        self.units_label.setAccessibleName("Controlled displays")
        layout.addWidget(self.units_label)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(line)

        preset_label = QLabel("&Palette")
        self.preset_box = QComboBox()
        self.preset_box.setAccessibleName("Palette")
        self.preset_box.addItem("Neutral (no filter)", None)
        for p in BUILTIN_PRESETS:
            text = p.name if p.available else f"{p.name} — unavailable (needs channel mixing)"
            self.preset_box.addItem(text, p.key)
            if not p.available:
                item = self.preset_box.model().item(self.preset_box.count() - 1)
                item.setEnabled(False)
        preset_label.setBuddy(self.preset_box)
        layout.addWidget(preset_label)
        layout.addWidget(self.preset_box)
        self.preset_box.activated.connect(self._on_preset)

        self.strength_label = QLabel("&Strength: 35%")
        self.strength = QSlider(Qt.Orientation.Horizontal)
        self.strength.setRange(0, 100)
        self.strength.setSingleStep(1)
        self.strength.setPageStep(5)
        self.strength.setAccessibleName("Filter strength")
        self.strength_label.setBuddy(self.strength)
        layout.addWidget(self.strength_label)
        layout.addWidget(self.strength)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(80)
        self._debounce.timeout.connect(self._commit_strength)
        self.strength.valueChanged.connect(self._on_strength_moved)
        self.strength.sliderReleased.connect(self._commit_strength)

        layout.addStretch(1)

        self.reset_btn = QPushButton(f"Reset  ({RESET_SHORTCUT})")
        self.reset_btn.setAccessibleName("Reset to original display settings")
        self.reset_btn.setMinimumHeight(40)
        self.reset_btn.setStyleSheet("font-weight:600;")
        self.reset_btn.clicked.connect(self._reset)
        layout.addWidget(self.reset_btn)
        self.reset_shortcut = QShortcut(QKeySequence(RESET_SHORTCUT), self)
        self.reset_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.reset_shortcut.activated.connect(self._reset)

        footer = QLabel(
            "Gamma-ramp colour filter. Screenshots and remote-desktop streams may not show it. "
            "Not a medical device."
        )
        footer.setWordWrap(True)
        footer.setStyleSheet("color:#9a9a9a; font-size:90%;")
        layout.addWidget(footer)

        self.setCentralWidget(root)
        self.setTabOrder(self.preset_box, self.strength)
        self.setTabOrder(self.strength, self.reset_btn)
        controller.subscribe(self.render)
        self.render(controller.view())

    # -- events --------------------------------------------------------------

    def _on_preset(self, index: int) -> None:
        key = self.preset_box.itemData(index)
        if key is None:
            self.controller.reset()
        else:
            self.controller.select_preset(key)

    def _on_strength_moved(self, value: int) -> None:
        self.strength_label.setText(f"&Strength: {value}%")
        self._debounce.start()

    def _commit_strength(self) -> None:
        self._debounce.stop()
        value = self.strength.value() / 100.0
        if abs(value - self.controller.strength) > 1e-9:
            self.controller.set_strength(value)

    def _reset(self) -> None:
        self._debounce.stop()  # a pending slider commit must not re-apply after Reset
        self.controller.reset()

    # -- rendering -------------------------------------------------------------

    def render(self, v: ViewState) -> None:
        self.banner.setText(v.message or v.session_state)
        self.banner.setStyleSheet(_LEVEL_STYLE.get(v.level, _LEVEL_STYLE["info"]))
        if v.units:
            self.units_label.setText(
                "Displays: " + "; ".join(f"{u.label} (CRTC {u.crtc_id})" for u in v.units)
            )
        else:
            self.units_label.setText("Displays: none controllable")
        self.preset_box.setEnabled(v.can_apply)
        self.strength.setEnabled(v.can_apply)
        self.preset_box.blockSignals(True)
        idx = self.preset_box.findData(v.preset_key) if v.preset_key else 0
        self.preset_box.setCurrentIndex(max(idx, 0))
        self.preset_box.blockSignals(False)
        pct = round(v.strength * 100)
        if not self.strength.isSliderDown() and not self._debounce.isActive():
            self.strength.blockSignals(True)
            self.strength.setValue(pct)
            self.strength.blockSignals(False)
            self.strength_label.setText(f"&Strength: {pct}%")
        self.resume_btn.setVisible("resume" in v.actions)
        self.retry_btn.setVisible("retry_recovery" in v.actions)
        self.discard_btn.setVisible("discard_recovery" in v.actions)
