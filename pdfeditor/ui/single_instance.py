"""One running app per user: a second launch (e.g. double-clicking another PDF in
Explorer) hands its files to the first instance's window and exits."""

from __future__ import annotations

import getpass
import json
import sys

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from pdfeditor import APP_NAME

TIMEOUT_MS = 1000


def server_name() -> str:
    try:
        user = getpass.getuser()
    except Exception:  # no user name available (rare); one shared name is fine
        user = "user"
    return f"{APP_NAME}-{user}"


def send_to_running(paths: list[str], name: str | None = None) -> bool:
    """If an instance is listening, give it `paths` (may be empty: it just comes to the
    front) and return True. False means we are the first instance."""
    sock = QLocalSocket()
    sock.connectToServer(name or server_name())
    if not sock.waitForConnected(TIMEOUT_MS):
        return False
    if sys.platform == "win32":
        # Let the running instance bring its window to the front (Windows only lets the
        # foreground process do that, and right now that is us).
        import ctypes

        try:
            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
        except (AttributeError, OSError):
            pass
    sock.write(json.dumps(paths).encode() + b"\n")
    sock.flush()
    sock.waitForBytesWritten(TIMEOUT_MS)
    sock.disconnectFromServer()
    return True


class InstanceServer(QObject):
    """Listens for later launches; emits the files they were asked to open."""

    files_received = Signal(list)

    def __init__(self, name: str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._name = name or server_name()
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)

    def listen(self) -> bool:
        if self._server.listen(self._name):
            return True
        # A crashed instance can leave a stale socket file behind on Linux/macOS.
        QLocalServer.removeServer(self._name)
        return self._server.listen(self._name)

    def close(self) -> None:
        self._server.close()

    def _on_connection(self) -> None:
        while (sock := self._server.nextPendingConnection()) is not None:
            # The client writes one short line right after connecting, so a brief
            # blocking read is simpler (and safer with PySide object lifetimes) than
            # per-socket signal handlers.
            buf = bytearray()
            while not buf.endswith(b"\n") and (sock.bytesAvailable() or sock.waitForReadyRead(TIMEOUT_MS)):
                buf.extend(bytes(sock.readAll()))
            sock.disconnectFromServer()
            sock.deleteLater()
            try:
                paths = json.loads(buf.decode())
            except ValueError:
                continue
            if isinstance(paths, list):
                self.files_received.emit([str(p) for p in paths])
