"""Optional tray icon (SDD §2, §5): Show, Pause filters, Reset, Quit.

Off by default. Owner rule: closing the window ends CHROMA completely unless the user
turns the tray on in Options. When it is on *and* the desktop has a system tray,
closing the window only hides it; Quit (here) ends CHROMA and restores the original
colours. Without a system tray the option has no effect: closing always quits.

The menu only calls the controller; it never touches the display itself.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from chroma.controller import READY, Controller, ViewState
from chroma.presets import PRESETS

NEUTRAL_COLOUR = "#9AA3AD"


def tray_available() -> bool:
    return QSystemTrayIcon.isSystemTrayAvailable()


def palette_icon(colour: str) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QColor("#1B1F24"))
    p.setBrush(QColor(colour))
    p.drawEllipse(6, 6, 52, 52)
    p.end()
    return QIcon(pm)


class Tray(QObject):
    def __init__(
        self,
        controller: Controller,
        window: QWidget,
        *,
        available: bool | None = None,
        quit_app: Callable[[], None] | None = None,
    ):
        super().__init__(window)
        self.controller = controller
        self.window = window
        self.available = tray_available() if available is None else available
        self._quit_app = quit_app or (lambda: QApplication.instance().quit())
        self._told_hidden = False

        self.menu = QMenu(window)
        self.show_action = QAction("Show CHROMA", self.menu)
        self.pause_action = QAction("Pause filters", self.menu)
        self.reset_action = QAction("Reset to original colours", self.menu)
        self.quit_action = QAction("Quit CHROMA", self.menu)
        for a in (self.show_action, self.pause_action, self.reset_action):
            self.menu.addAction(a)
        self.menu.addSeparator()
        self.menu.addAction(self.quit_action)
        self.show_action.triggered.connect(self.show_window)
        self.pause_action.triggered.connect(self._toggle_pause)
        self.reset_action.triggered.connect(controller.reset)
        self.quit_action.triggered.connect(lambda: self._quit_app())

        self.icon: QSystemTrayIcon | None = None
        self._icon_colour = ""
        controller.subscribe(self.render)
        self.render(controller.view())

    # -- state --------------------------------------------------------------------

    @property
    def active(self) -> bool:
        """True when closing the window should only hide it."""
        return self.icon is not None and self.icon.isVisible()

    def _set_active(self, on: bool) -> None:
        on = on and self.available
        if on and self.icon is None:
            self.icon = QSystemTrayIcon(palette_icon(NEUTRAL_COLOUR), self)
            self._icon_colour = NEUTRAL_COLOUR
            self.icon.setContextMenu(self.menu)
            self.icon.activated.connect(self._on_activated)
        if self.icon is not None:
            self.icon.setVisible(on)
        app = QApplication.instance()
        if app is not None:
            # With the tray on, closing the window (or a menu) must not end the app.
            app.setQuitOnLastWindowClosed(not self.active)

    def render(self, v: ViewState) -> None:
        self._set_active(v.tray_enabled)
        has_filter = v.preset_key is not None or v.dimming < 1.0
        self.pause_action.setText("Resume filters" if v.filters_paused else "Pause filters")
        self.pause_action.setEnabled(v.session_state == READY and (v.filters_paused or has_filter))
        if v.filters_paused:
            tip, colour = "filters paused", NEUTRAL_COLOUR
        elif v.preset_key:
            p = PRESETS[v.preset_key]
            tip, colour = f"{p.name} at {round(v.strength * 100)}%", p.swatch
        else:
            tip, colour = "original colours", NEUTRAL_COLOUR
        if self.icon is not None:
            self.icon.setToolTip(f"CHROMA: {tip}")
            if colour != self._icon_colour:
                self.icon.setIcon(palette_icon(colour))
                self._icon_colour = colour

    # -- actions ------------------------------------------------------------------

    def show_window(self) -> None:
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _toggle_pause(self) -> None:
        if self.controller.filters_paused:
            self.controller.resume_filters()
        else:
            self.controller.pause_filters()

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.window.isVisible():
                self.window.hide()
            else:
                self.show_window()

    def window_hidden(self) -> None:
        """Say once per run where CHROMA went."""
        if self._told_hidden or self.icon is None:
            return
        self._told_hidden = True
        self.icon.showMessage(
            "CHROMA is still running",
            "Its filter stays on. Use this icon to open CHROMA, or choose Quit to stop it.",
            QSystemTrayIcon.MessageIcon.Information,
            5000,
        )
