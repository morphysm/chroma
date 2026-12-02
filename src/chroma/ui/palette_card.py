"""One palette tile in the 2×4 grid, plus its information button.

The card shows a representative swatch (not a calibrated light sample), the name, a
short subtitle saying when to use it and, as text, whether it is active or unavailable. Selection is
shown with an outline *and* a "✓ Active" label, never by colour alone (SDD §2).

The information button only opens the shared information panel. It never applies a
filter (A10); it is a separate widget with no connection to the controller.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chroma.presets import Preset


class PaletteCard(QWidget):
    activated = Signal(str)  # preset key
    info_toggled = Signal(str, bool)  # preset key, open?

    def __init__(self, preset: Preset, parent: QWidget | None = None):
        super().__init__(parent)
        self.preset = preset
        self.key = preset.key

        self.button = QPushButton(self)
        self.button.setObjectName("paletteCard")
        self.button.setCheckable(True)
        self.button.setAutoDefault(False)
        self.button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.button.setAccessibleName(f"{preset.name} palette")
        self.button.clicked.connect(lambda: self.activated.emit(self.key))

        inner = QVBoxLayout(self.button)
        inner.setContentsMargins(12, 12, 12, 10)
        inner.setSpacing(4)
        self.swatch = QFrame()
        self.swatch.setMinimumHeight(34)
        self.swatch.setStyleSheet(
            f"background:{preset.swatch}; border:1px solid rgba(255,255,255,48); border-radius:6px;"
        )
        self.name_label = QLabel(preset.name)
        self.name_label.setObjectName("cardName")
        self.category_label = QLabel(preset.category)
        self.category_label.setObjectName("cardCategory")
        self.category_label.setWordWrap(True)
        self.state_label = QLabel("")
        self.state_label.setObjectName("cardState")
        for w in (self.swatch, self.name_label, self.category_label, self.state_label):
            # clicks anywhere on the card reach the button
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        swatch_row = QHBoxLayout()
        swatch_row.setContentsMargins(0, 0, 0, 0)
        swatch_row.addWidget(self.swatch, 1)
        swatch_row.addSpacing(26)  # room for the info button that floats in the corner
        inner.addLayout(swatch_row)
        for w in (self.name_label, self.category_label, self.state_label):
            inner.addWidget(w)

        self.info_btn = QToolButton(self)
        self.info_btn.setObjectName("infoButton")
        self.info_btn.setText("i")
        self.info_btn.setCheckable(True)
        self.info_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.info_btn.setAccessibleName(f"About {preset.name}")
        self.info_btn.setAccessibleDescription("Shows information. Does not apply the palette.")
        self.info_btn.setToolTip(f"About {preset.name} — shows information, does not apply it")
        self.info_btn.toggled.connect(lambda on: self.info_toggled.emit(self.key, on))

        # The info button floats over the card's top-right corner, as a sibling (not a
        # child) of the card button, so its clicks never reach the card.
        corner = QHBoxLayout()
        corner.setContentsMargins(0, 6, 6, 0)
        corner.addStretch(1)
        corner.addWidget(self.info_btn, 0, Qt.AlignmentFlag.AlignTop)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(self.button, 0, 0)
        grid.addLayout(corner, 0, 0, Qt.AlignmentFlag.AlignTop)

        self.set_state(active=False, can_apply=False)

    def set_state(self, *, active: bool, can_apply: bool) -> None:
        available = self.preset.available
        self.button.blockSignals(True)
        self.button.setChecked(active and available)
        self.button.blockSignals(False)
        self.button.setEnabled(available and can_apply)
        if not available:
            text, name = "Unavailable", "cardStateUnavailable"
            desc = f"{self.preset.category}. Unavailable: needs channel mixing."
        elif active:
            text, name = "✓ Active", "cardState"
            desc = f"{self.preset.category}. Active."
        else:
            text, name = "", "cardState"
            desc = self.preset.category
        if self.state_label.objectName() != name:
            self.state_label.setObjectName(name)
            self.state_label.style().unpolish(self.state_label)
            self.state_label.style().polish(self.state_label)
        self.state_label.setText(text)
        self.button.setAccessibleDescription(desc)

    def set_info_open(self, on: bool) -> None:
        self.info_btn.blockSignals(True)
        self.info_btn.setChecked(on)
        self.info_btn.blockSignals(False)
