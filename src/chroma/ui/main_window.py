"""Main window (milestone 0.2): palette grid, information panel, intensity and software
dimming, Reset.

The window only drives the controller; it has no X11 or ramp code. The information
panel is pure presentation: it is never connected to the controller, so opening it
cannot apply a filter (A10).
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from chroma import info as info_mod
from chroma.controller import Controller, ViewState
from chroma.presets import BUILTIN_PRESETS, PRESETS, Preset
from chroma.settings import ALL_DISPLAYS
from chroma.ui import theme
from chroma.ui.palette_card import PaletteCard

RESET_SHORTCUT = "Ctrl+R"
QUIT_SHORTCUT = "Ctrl+Q"
GRID_COLUMNS = 4  # SDD §2: two-by-four palette grid (2 rows × 4 columns)
DEBOUNCE_MS = 80
FRAME_MS = 20  # fade frame interval; the fade itself is time-based (~300 ms)


class InfoPanel(QFrame):
    """Collapsible panel with a palette's educational text. Never applies anything."""

    closed = Signal()

    def __init__(self, bundle: info_mod.InfoBundle | None, error: str | None, parent=None):
        super().__init__(parent)
        self.setObjectName("infoPanel")
        self.setStyleSheet(theme.INFO_PANEL_STYLE)
        self.bundle = bundle
        self.error = error
        self.key: str | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        head = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("infoTitle")
        head.addWidget(self.title, 1)
        self.close_btn = QPushButton("Close")
        self.close_btn.setAutoDefault(False)
        self.close_btn.setAccessibleName("Close palette information")
        self.close_btn.clicked.connect(self.closed.emit)
        head.addWidget(self.close_btn)
        lay.addLayout(head)

        def part(heading: str) -> tuple[QLabel, QLabel]:
            h = QLabel(heading)
            h.setObjectName("infoHeading")
            t = QLabel()
            t.setObjectName("infoText")
            return h, t

        self.what_heading, self.what = part("What it does")
        self.why_heading, self.why = part("Why people choose it")
        self.tip_heading, self.tip = part("Tip")
        self.availability_heading, self.availability = part("Not available yet")
        self.note = QLabel("Opening this panel does not apply the palette.")
        self.note.setObjectName("infoCategory")
        self._optional = (self.why_heading, self.why, self.tip_heading, self.tip,
                          self.availability_heading, self.availability)
        for w in (self.what_heading, self.what, self.why_heading, self.why,
                  self.tip_heading, self.tip, self.availability_heading, self.availability,
                  self.note):
            w.setWordWrap(True)
            w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(w)
        self.hide()

    def show_for(self, preset: Preset) -> None:
        self.key = preset.key
        self.title.setText(f"About {preset.name}")
        entry = self.bundle.palettes.get(preset.key) if self.bundle else None
        self.what_heading.setText("What it does" if preset.available else "What it would do")
        for w in self._optional:
            w.hide()
        if entry is None:
            self.what.setText(self.error or "No information is available for this palette.")
        else:
            self.what.setText(entry.what)
            for heading, label, text in ((self.why_heading, self.why, entry.why),
                                         (self.tip_heading, self.tip, entry.tip),
                                         (self.availability_heading, self.availability,
                                          entry.availability)):
                label.setText(text or "")
                heading.setVisible(bool(text))
                label.setVisible(bool(text))
        self.setAccessibleName(f"Information about {preset.name}")
        self.show()

    def hide_panel(self) -> None:
        self.key = None
        self.hide()


class _GridKeys(QObject):
    """Arrow keys move between palette cards; Return/Enter activates the focused card."""

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.window = window

    def eventFilter(self, obj, event):  # noqa: N802 (Qt API)
        if event.type() != QEvent.Type.KeyPress:
            return False
        key = event.key()
        moves = {
            Qt.Key.Key_Left: (0, -1),
            Qt.Key.Key_Right: (0, 1),
            Qt.Key.Key_Up: (-1, 0),
            Qt.Key.Key_Down: (1, 0),
        }
        if key in moves:
            return self.window._move_focus(obj, *moves[key])
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            obj.click()
            return True
        return False


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, backend_name: str = "mock"):
        super().__init__()
        self.controller = controller
        self.setWindowTitle("CHROMA")
        self.setMinimumSize(460, 380)
        self.resize(760, 820)

        try:
            bundle, info_error = info_mod.load(), None
        except info_mod.InfoUnavailable as exc:
            bundle, info_error = None, f"Palette information could not be loaded: {exc}"

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        # status ---------------------------------------------------------------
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
        self.resume_filters_btn = QPushButton("Resume filters")
        self.resume_filters_btn.setAccessibleName("Resume the paused filters")
        self.resume_filters_btn.clicked.connect(controller.resume_filters)
        for b in (self.resume_filters_btn, self.resume_btn, self.retry_btn, self.discard_btn):
            b.setAutoDefault(False)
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
        self.backend_label.setStyleSheet(f"color:{theme.MUTED};")
        top = QHBoxLayout()
        top.addWidget(self.backend_label, 1)
        # The schedule lives behind this one button (owner rule: minimalist).
        self.options_btn = QPushButton("&Options…")
        self.options_btn.setAutoDefault(False)
        self.options_btn.setAccessibleName("Options: schedule")
        self.options_btn.clicked.connect(self.open_options)
        top.addWidget(self.options_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        self.control = None  # set by app.build(); see ui/remote.py
        self._quit_app = lambda: QApplication.instance().quit()
        self.quit_shortcut = QShortcut(QKeySequence(QUIT_SHORTCUT), self)
        self.quit_shortcut.activated.connect(self.quit_app)

        self.units_label = QLabel("Applies to: —")
        self.units_label.setWordWrap(True)
        self.units_label.setAccessibleName("Controlled displays")
        self.units_label.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(self.units_label)

        # Display choice: only shown when two or more displays can be adjusted, so a
        # single-monitor desktop sees nothing new (owner rule: stay minimalist).
        self.display_row = QWidget()
        display_layout = QHBoxLayout(self.display_row)
        display_layout.setContentsMargins(0, 0, 0, 0)
        display_label = QLabel("&Apply to")
        self.display_box = QComboBox()
        self.display_box.setAccessibleName("Apply the filter to")
        self.display_box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        display_label.setBuddy(self.display_box)
        display_layout.addWidget(display_label)
        display_layout.addWidget(self.display_box, 1)
        self.display_row.hide()
        self.display_box.activated.connect(self._on_display)
        layout.addWidget(self.display_row)
        self._display_items: list[tuple[str, str]] = []

        # palette grid ---------------------------------------------------------
        grid_host = QWidget()
        grid_host.setStyleSheet(theme.CARD_STYLE)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 4, 0, 4)
        grid.setSpacing(10)
        self.cards: dict[str, PaletteCard] = {}
        self._positions: dict[str, tuple[int, int]] = {}
        self._grid_keys = _GridKeys(self)
        for i, preset in enumerate(BUILTIN_PRESETS):
            card = PaletteCard(preset)
            r, c = divmod(i, GRID_COLUMNS)
            grid.addWidget(card, r, c)
            self.cards[preset.key] = card
            self._positions[preset.key] = (r, c)
            card.activated.connect(self._on_card)
            card.info_toggled.connect(self._on_info)
            card.button.installEventFilter(self._grid_keys)
        for c in range(GRID_COLUMNS):
            grid.setColumnStretch(c, 1)
        layout.addWidget(grid_host)

        self.info_panel = InfoPanel(bundle, info_error)
        self.info_panel.closed.connect(self._close_info)
        layout.addWidget(self.info_panel)

        # selection and sliders --------------------------------------------------
        self.active_label = QLabel()
        self.active_label.setAccessibleName("Active palette")
        self.active_label.setStyleSheet("font-weight:600; font-size:105%;")
        layout.addWidget(self.active_label)

        # Only visible when the schedule is on.
        self.schedule_row = QWidget()
        sched_layout = QHBoxLayout(self.schedule_row)
        sched_layout.setContentsMargins(0, 0, 0, 0)
        self.schedule_label = QLabel()
        self.schedule_label.setAccessibleName("Schedule")
        self.schedule_label.setWordWrap(True)
        self.schedule_label.setStyleSheet(f"color:{theme.MUTED};")
        self.resume_schedule_btn = QPushButton("Resume schedule")
        self.resume_schedule_btn.setAutoDefault(False)
        self.resume_schedule_btn.clicked.connect(controller.resume_schedule)
        sched_layout.addWidget(self.schedule_label, 1)
        sched_layout.addWidget(self.resume_schedule_btn)
        self.schedule_row.hide()
        layout.addWidget(self.schedule_row)

        self.strength, self.strength_value, strength_row = self._slider_row(
            "&Intensity", "Filter intensity", 0, 100,
        )
        layout.addLayout(strength_row)
        self.dimming, self.dimming_value, dimming_row = self._slider_row(
            "Software &dimming", "Software dimming", 50, 100,
        )
        layout.addLayout(dimming_row)
        self.dimming_hint = QLabel(
            "Dimming lowers the colour signal only: 100% means no dimming. "
            "Your monitor's own brightness and backlight are not changed."
        )
        self.dimming_hint.setWordWrap(True)
        self.dimming_hint.setStyleSheet(f"color:{theme.MUTED}; font-size:90%;")
        layout.addWidget(self.dimming_hint)

        self._strength_debounce = self._debouncer(self._commit_strength)
        self._dimming_debounce = self._debouncer(self._commit_dimming)
        self.strength.valueChanged.connect(self._on_strength_moved)
        self.strength.sliderReleased.connect(self._commit_strength)
        self.dimming.valueChanged.connect(self._on_dimming_moved)
        self.dimming.sliderReleased.connect(self._commit_dimming)

        # reset ------------------------------------------------------------------
        self.reset_btn = QPushButton(f"Reset to original colours   ({RESET_SHORTCUT})")
        self.reset_btn.setObjectName("resetButton")
        self.reset_btn.setAutoDefault(False)
        self.reset_btn.setAccessibleName("Reset to original display settings")
        self.reset_btn.setMinimumHeight(46)
        self.reset_btn.setStyleSheet(theme.RESET_STYLE)
        self.reset_btn.clicked.connect(self._reset)
        layout.addWidget(self.reset_btn)
        self.reset_shortcut = QShortcut(QKeySequence(RESET_SHORTCUT), self)
        self.reset_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.reset_shortcut.activated.connect(self._reset)

        # footer -----------------------------------------------------------------
        layout.addStretch(1)
        footer_text = bundle.footer if bundle else ""
        self.footer = QLabel(
            (footer_text + "\n\n" if footer_text else "")
            + "CHROMA changes gamma ramps. Screenshots and remote-desktop streams may not "
            "show the filter. Swatches are representative, not calibrated light samples. "
            "Not a medical device."
        )
        self.footer.setWordWrap(True)
        self.footer.setAccessibleName("Information footer")
        self.footer.setStyleSheet(f"color:{theme.MUTED}; font-size:90%;")
        layout.addWidget(self.footer)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(root)
        self.setCentralWidget(scroll)

        self._frame_timer = QTimer(self)
        self._frame_timer.setInterval(FRAME_MS)
        self._frame_timer.timeout.connect(self._on_frame)

        self._set_tab_order()
        controller.subscribe(self.render)
        self.render(controller.view())

    # -- construction helpers ------------------------------------------------------

    def _slider_row(self, text: str, name: str, lo: int, hi: int):
        row = QHBoxLayout()
        label = QLabel(text)
        label.setMinimumWidth(130)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(lo, hi)
        slider.setSingleStep(1)
        slider.setPageStep(5)
        slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        slider.setAccessibleName(name)
        label.setBuddy(slider)
        value = QLabel()
        value.setMinimumWidth(48)
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(label)
        row.addWidget(slider, 1)
        row.addWidget(value)
        return slider, value, row

    def _debouncer(self, fn) -> QTimer:
        t = QTimer(self)
        t.setSingleShot(True)
        t.setInterval(DEBOUNCE_MS)
        t.timeout.connect(fn)
        return t

    def _set_tab_order(self) -> None:
        chain: list[QWidget] = [self.display_box]
        for preset in BUILTIN_PRESETS:
            card = self.cards[preset.key]
            chain += [card.button, card.info_btn]
        chain += [self.info_panel.close_btn, self.resume_schedule_btn, self.strength, self.dimming,
                  self.reset_btn, self.options_btn, self.resume_filters_btn, self.resume_btn,
                  self.retry_btn, self.discard_btn]
        for a, b in zip(chain, chain[1:]):
            self.setTabOrder(a, b)

    # -- events ----------------------------------------------------------------------

    def open_options(self) -> None:
        from chroma.ui.options import OptionsDialog

        self.options_dialog = OptionsDialog(self.controller, parent=self)
        self.options_dialog.open()

    # Owner rule (2026-12-02): closing the window (X) always ends CHROMA and brings back
    # the original colours. To keep a palette on, minimise: the eye stays in the panel.

    def bring_back(self) -> None:
        """The menu icon was clicked while CHROMA runs (for example minimised)."""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_app(self) -> None:
        self._quit_app()

    def _on_card(self, key: str) -> None:
        self.controller.select_preset(key)

    def _on_display(self, index: int) -> None:
        key = self.display_box.itemData(index)
        if key is not None and key != self.controller.display:
            self.controller.set_display(key)

    def _on_info(self, key: str, on: bool) -> None:
        if on:
            for k, card in self.cards.items():
                if k != key:
                    card.set_info_open(False)
            self.info_panel.show_for(PRESETS[key])
        elif self.info_panel.key == key:
            self.info_panel.hide_panel()

    def _close_info(self) -> None:
        key = self.info_panel.key
        self.info_panel.hide_panel()
        if key in self.cards:
            self.cards[key].set_info_open(False)
            self.cards[key].info_btn.setFocus()

    def _move_focus(self, source, dr: int, dc: int) -> bool:
        key = next((k for k, c in self.cards.items() if c.button is source), None)
        if key is None:
            return False
        r, c = self._positions[key]
        rows = (len(BUILTIN_PRESETS) + GRID_COLUMNS - 1) // GRID_COLUMNS
        nr, nc = r + dr, c + dc
        if not (0 <= nr < rows and 0 <= nc < GRID_COLUMNS):
            return True  # stay on the edge; do not leave the grid by arrow key
        target_key = next((k for k, pos in self._positions.items() if pos == (nr, nc)), None)
        if target_key is None:
            return True
        card = self.cards[target_key]
        # An unavailable card cannot take focus; its information button still can.
        (card.button if card.button.isEnabled() else card.info_btn).setFocus(Qt.FocusReason.TabFocusReason)
        return True

    def _on_strength_moved(self, value: int) -> None:
        self.strength_value.setText(f"{value}%")
        self._strength_debounce.start()

    def _on_dimming_moved(self, value: int) -> None:
        self.dimming_value.setText(f"{value}%")
        self._dimming_debounce.start()

    def _commit_strength(self) -> None:
        self._strength_debounce.stop()
        value = self.strength.value() / 100.0
        if abs(value - self.controller.strength) > 1e-9:
            self.controller.set_strength(value)

    def _commit_dimming(self) -> None:
        self._dimming_debounce.stop()
        value = self.dimming.value() / 100.0
        if abs(value - self.controller.dimming) > 1e-9:
            self.controller.set_dimming(value)

    def _reset(self) -> None:
        # Pending slider commits must not re-apply a filter after Reset.
        self._strength_debounce.stop()
        self._dimming_debounce.stop()
        self.controller.reset()

    def _on_frame(self) -> None:
        if not self.controller.tick():
            self._frame_timer.stop()

    # -- rendering -------------------------------------------------------------------

    def render(self, v: ViewState) -> None:
        self.banner.setText(v.message or v.session_state)
        self.banner.setStyleSheet(theme.banner_style(v.level))
        if v.units:
            self.units_label.setText(
                "Applies to: " + "; ".join(f"{u.label} (CRTC {u.crtc_id})" for u in v.units)
            )
        else:
            self.units_label.setText("Applies to: no controllable display")
        self._render_displays(v)

        for key, card in self.cards.items():
            card.set_state(active=v.preset_key == key, can_apply=v.can_apply)
        name = PRESETS[v.preset_key].name if v.preset_key else "none — original colours"
        self.active_label.setText(f"Active palette: {name}")

        self.strength.setEnabled(v.can_apply)
        self.dimming.setEnabled(v.can_apply)
        self._sync_slider(self.strength, self.strength_value, self._strength_debounce, v.strength)
        self._sync_slider(self.dimming, self.dimming_value, self._dimming_debounce, v.dimming)

        self.schedule_row.setVisible(bool(v.schedule_line))
        self.schedule_label.setText(v.schedule_line)
        self.resume_schedule_btn.setVisible("resume_schedule" in v.actions)
        self.resume_filters_btn.setVisible("resume_filters" in v.actions)
        self.resume_btn.setVisible("resume" in v.actions)
        self.retry_btn.setVisible("retry_recovery" in v.actions)
        self.discard_btn.setVisible("discard_recovery" in v.actions)

        if v.animating and not self._frame_timer.isActive():
            self._frame_timer.start()
        elif not v.animating:
            self._frame_timer.stop()

    def _render_displays(self, v: ViewState) -> None:
        several = len(v.displays) >= 2
        self.display_row.setVisible(several)
        self.units_label.setVisible(not several)
        if not several:
            return
        items = [(ALL_DISPLAYS, "All displays")] + list(v.displays)
        if items != self._display_items:
            self.display_box.blockSignals(True)
            self.display_box.clear()
            for key, label in items:
                self.display_box.addItem(label, key)
            self.display_box.blockSignals(False)
            self._display_items = items
        idx = self.display_box.findData(v.display)
        self.display_box.blockSignals(True)
        self.display_box.setCurrentIndex(max(idx, 0))
        self.display_box.blockSignals(False)
        self.display_box.setEnabled(v.can_apply)

    @staticmethod
    def _sync_slider(slider: QSlider, label: QLabel, debounce: QTimer, value: float) -> None:
        if slider.isSliderDown() or debounce.isActive():
            return  # the user is moving it; do not fight the hand
        pct = round(value * 100)
        slider.blockSignals(True)
        slider.setValue(pct)
        slider.blockSignals(False)
        label.setText(f"{pct}%")
