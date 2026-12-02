"""Options dialog: the schedule and the tray (both off by default).

Kept out of the main window so a user who never needs them never sees them (owner
rule: minimalist). Nothing changes until OK; the controller validates again.
"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QLabel,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from chroma.controller import Controller
from chroma.models import ValidationError
from chroma.presets import BUILTIN_PRESETS
from chroma.settings import ScheduleSettings, parse_hhmm
from chroma.ui import theme


class OptionsDialog(QDialog):
    def __init__(self, controller: Controller, *, tray_available: bool, parent: QWidget | None = None):
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle("CHROMA options")
        self.setModal(True)
        lay = QVBoxLayout(self)
        sched = controller.schedule

        # schedule -------------------------------------------------------------------
        box = QGroupBox("Schedule")
        g = QGridLayout(box)
        self.schedule_on = QCheckBox("Change the palette &automatically at set times")
        self.schedule_on.setChecked(sched.enabled)
        g.addWidget(self.schedule_on, 0, 0, 1, 4)
        self.rows: dict[str, tuple[QTimeEdit, QComboBox, QSpinBox]] = {}
        for r, (name, label) in enumerate((("morning", "&Morning"), ("evening", "&Evening")), start=1):
            time_edit = QTimeEdit()
            time_edit.setDisplayFormat("HH:mm")
            h, m = parse_hhmm(getattr(sched, name))
            time_edit.setTime(QTime(h, m))
            time_edit.setAccessibleName(f"{name.capitalize()} time")
            preset = QComboBox()
            preset.setAccessibleName(f"{name.capitalize()} palette")
            for p in BUILTIN_PRESETS:
                if p.available:
                    preset.addItem(p.name, p.key)
            preset.setCurrentIndex(max(0, preset.findData(getattr(sched, f"{name}_preset"))))
            strength = QSpinBox()
            strength.setRange(0, 100)
            strength.setSuffix(" %")
            strength.setValue(round(getattr(sched, f"{name}_strength") * 100))
            strength.setAccessibleName(f"{name.capitalize()} intensity")
            lab = QLabel(label)
            lab.setBuddy(time_edit)
            g.addWidget(lab, r, 0)
            g.addWidget(time_edit, r, 1)
            g.addWidget(preset, r, 2)
            g.addWidget(strength, r, 3)
            self.rows[name] = (time_edit, preset, strength)
        note = QLabel(
            "Uses your computer's clock; no location is needed. The schedule works while "
            "CHROMA is running. Reset pauses it; choosing a palette yourself lasts until the "
            "next scheduled change."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUTED}; font-size:90%;")
        g.addWidget(note, 3, 0, 1, 4)
        lay.addWidget(box)

        # tray -----------------------------------------------------------------------
        tray_box = QGroupBox("When the window is closed")
        t = QVBoxLayout(tray_box)
        self.tray_on = QCheckBox("Keep CHROMA running in the &tray")
        self.tray_on.setChecked(controller.tray_enabled and tray_available)
        self.tray_on.setEnabled(tray_available)
        t.addWidget(self.tray_on)
        tray_note = QLabel(
            "Off: closing the window quits CHROMA and brings back the original colours.\n"
            "On: closing only hides the window; quit from the tray icon."
            if tray_available
            else "Your desktop has no system tray, so closing the window always quits CHROMA."
        )
        tray_note.setWordWrap(True)
        tray_note.setStyleSheet(f"color:{theme.MUTED}; font-size:90%;")
        t.addWidget(tray_note)
        lay.addWidget(tray_box)

        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet(theme.banner_style("error"))
        self.error.hide()
        lay.addWidget(self.error)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.buttons = buttons

        self.schedule_on.toggled.connect(self._enable_rows)
        self._enable_rows(sched.enabled)

    def _enable_rows(self, on: bool) -> None:
        for widgets in self.rows.values():
            for w in widgets:
                w.setEnabled(on)

    def chosen_schedule(self) -> ScheduleSettings:
        values = {"enabled": self.schedule_on.isChecked()}
        for name, (time_edit, preset, strength) in self.rows.items():
            values[name] = time_edit.time().toString("HH:mm")
            values[f"{name}_preset"] = preset.currentData()
            values[f"{name}_strength"] = strength.value() / 100.0
        return replace(self.controller.schedule, **values)

    def accept(self) -> None:
        sched = self.chosen_schedule()
        if sched.enabled and sched.morning == sched.evening:
            self.error.setText("Morning and evening need different times.")
            self.error.show()
            return
        try:
            self.controller.set_schedule(sched)
        except ValidationError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        if self.tray_on.isEnabled() and self.tray_on.isChecked() != self.controller.tray_enabled:
            self.controller.set_tray_enabled(self.tray_on.isChecked())
        super().accept()
