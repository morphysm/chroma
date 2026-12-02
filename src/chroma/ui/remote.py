"""The running window's side of chroma.control: answers the menu icon.

Owner rule (2026-12-02): the eye is CHROMA's only icon. There is no tray icon;
clicking the eye brings a hidden window back, and its right-click entries pause,
reset or quit through this listener.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from chroma import control
from chroma.models import RecoveryUnavailable
from chroma.recovery import ensure_private_dir


class ControlServer(QObject):
    def __init__(
        self,
        path: Path,
        handlers: dict[str, Callable[[], None]],
        parent: QObject | None = None,
        *,
        details: dict[str, Callable[[], str]] | None = None,
    ):
        super().__init__(parent)
        self.path = Path(path)
        self.handlers = dict(handlers)
        self.details = dict(details or {})  # extra text after "ok", e.g. the window id
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._accept)
        self.listening = self._listen()

    def _listen(self) -> bool:
        if not control.usable(self.path):
            return False
        try:
            ensure_private_dir(self.path.parent)  # only this user may reach the window
        except RecoveryUnavailable:
            return False
        if control.send(self.path, "ping", timeout=1.0) is not None:
            return False  # another CHROMA answers here: never take its place
        QLocalServer.removeServer(str(self.path))  # left over from a crash
        return self.server.listen(str(self.path))

    def close(self) -> None:
        if self.listening:
            self.server.close()  # also removes the socket file
            self.listening = False

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            conn = self.server.nextPendingConnection()
            conn.readyRead.connect(lambda c=conn: self._read(c))
            conn.disconnected.connect(conn.deleteLater)

    def _read(self, conn: QLocalSocket) -> None:
        if not conn.canReadLine():
            if conn.bytesAvailable() > 64:
                conn.abort()
            return
        command = bytes(conn.readLine().data()).decode(errors="replace").strip()
        handler = self.handlers.get(command)
        ok = command == "ping" or handler is not None
        if ok and command in self.details:
            reply = f"ok {self.details[command]()}\n".encode()
        else:
            reply = b"ok\n" if ok else b"unknown\n"
        conn.write(reply)
        conn.flush()
        conn.disconnectFromServer()
        if handler is not None:
            QTimer.singleShot(0, handler)  # after answering, so "quit" still replies
