"""Qt bootstrap. The GUI process never touches the display: every change goes through
the watchdog process (``chroma.watchdog``)."""

from __future__ import annotations

import signal
import socket
import sys
from pathlib import Path

from chroma.backends import BackendSpec
from chroma.controller import TRANSITION_SECONDS, Controller
from chroma.settings import SettingsStore, settings_path_for
from chroma.watchdog import DEFAULT_TOPOLOGY_INTERVAL, WatchdogClient, run_recovery_process


def _install_unix_signal_bridge(app) -> None:
    """SIGINT/SIGTERM/SIGHUP → orderly Qt quit (which restores via the watchdog).

    Python signal handlers cannot run while Qt's C++ event loop blocks, so the C-level
    handler writes to a wakeup socket that a QSocketNotifier watches.
    """
    from PySide6.QtCore import QSocketNotifier

    rsock, wsock = socket.socketpair()
    rsock.setblocking(False)
    wsock.setblocking(False)
    signal.set_wakeup_fd(wsock.fileno(), warn_on_full_buffer=False)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: None)
    notifier = QSocketNotifier(rsock.fileno(), QSocketNotifier.Type.Read)

    def on_signal() -> None:
        try:
            rsock.recv(64)
        except OSError:
            pass
        app.quit()

    notifier.activated.connect(on_signal)
    app._chroma_signal_bridge = (rsock, wsock, notifier)  # keep alive


def apply_dark_palette(app) -> None:
    from PySide6.QtGui import QColor, QPalette

    from chroma.ui import theme

    app.setStyle("Fusion")
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: theme.WINDOW,
        QPalette.ColorRole.WindowText: theme.TEXT,
        QPalette.ColorRole.Base: theme.BASE,
        QPalette.ColorRole.AlternateBase: theme.SURFACE,
        QPalette.ColorRole.Text: theme.TEXT,
        QPalette.ColorRole.Button: theme.BUTTON,
        QPalette.ColorRole.ButtonText: theme.TEXT,
        QPalette.ColorRole.Highlight: theme.HIGHLIGHT,
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.ToolTipBase: theme.BUTTON,
        QPalette.ColorRole.ToolTipText: theme.TEXT,
    }
    for role, colour in roles.items():
        pal.setColor(role, QColor(colour))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(theme.DISABLED_TEXT))
    app.setPalette(pal)


def build(
    spec: BackendSpec,
    journal_dir: Path,
    *,
    heartbeat_timeout: float = 15.0,
    transition_seconds: float = TRANSITION_SECONDS,
    topology_interval: float = DEFAULT_TOPOLOGY_INTERVAL,
    settings_store: SettingsStore | None = None,
    control_path: Path | None = None,
):
    """Create controller + window (no event loop). Used by run_gui and the UI tests."""
    from chroma.ui.main_window import MainWindow

    client = WatchdogClient(spec, journal_dir, heartbeat_timeout=heartbeat_timeout,
                            topology_interval=topology_interval)
    controller = Controller(
        client,
        start_session=client.start,
        recovery_runner=lambda: run_recovery_process(spec, journal_dir),
        transition_seconds=transition_seconds,
        settings_store=settings_store if settings_store is not None
        else SettingsStore(settings_path_for(spec.name)),
    )
    window = MainWindow(controller, backend_name=spec.name)
    from chroma import control
    from chroma.ui.remote import ControlServer

    # The menu icon reaches this window here: click = show, right-click = pause/reset/quit.
    window.control = ControlServer(
        control_path if control_path is not None else control.socket_path(journal_dir),
        {
            "show": window.bring_back,
            "pause": controller.toggle_pause,
            "reset": controller.reset,
            "quit": window.quit_app,
        },
        parent=window,
        details={"show": lambda: str(int(window.winId()))},
    )
    window.render(controller.view())
    return client, controller, window


def missing_xcb_runtime() -> str | None:
    """Qt ≥ 6.5's xcb platform plugin needs libxcb-cursor0; without it Qt aborts the
    process with a cryptic message. Check first and explain."""
    import ctypes.util
    import os

    platform = os.environ.get("QT_QPA_PLATFORM", "")
    if platform and not platform.startswith("xcb"):
        return None
    if ctypes.util.find_library("xcb-cursor") is None:
        return ("Qt's X11 plugin needs libxcb-cursor0, which is not installed.\n"
                "Install it with:  sudo apt install libxcb-cursor0")
    return None


def app_icon():
    """The owner's eye icon (made by packaging/make_icons.py)."""
    from importlib import resources

    from PySide6.QtGui import QIcon, QPixmap

    pix = QPixmap()
    pix.loadFromData(resources.files("chroma").joinpath("resources/chroma.png").read_bytes())
    return QIcon(pix)


def run_gui(spec: BackendSpec, journal_dir: Path, *, heartbeat_timeout: float = 15.0) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    problem = missing_xcb_runtime()
    if problem:
        print(f"chroma: {problem}", file=sys.stderr)
        return 1
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("CHROMA")
    app.setDesktopFileName("chroma")  # groups the window with the menu entry's icon
    app.setWindowIcon(app_icon())
    apply_dark_palette(app)
    _install_unix_signal_bridge(app)

    client, controller, window = build(spec, journal_dir, heartbeat_timeout=heartbeat_timeout)
    app.aboutToQuit.connect(window.control.close)
    app.aboutToQuit.connect(controller.shutdown)

    heartbeat = QTimer()
    heartbeat.setInterval(int(max(0.5, min(2.0, heartbeat_timeout / 4)) * 1000))
    heartbeat.timeout.connect(controller.heartbeat)
    heartbeat.start()

    window.show()
    QTimer.singleShot(0, controller.start)
    try:
        return app.exec()
    finally:
        controller.shutdown()
