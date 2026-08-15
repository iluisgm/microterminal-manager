"""MicroTerminal Manager -- one window (and one tray icon) for local services.

    pythonw microterminal.pyw            open the window
    pythonw microterminal.pyw --tray     start hidden in the tray (used at login)

The .pyw extension keeps Windows from attaching a console, so launching this
never adds a sixth black window to the taskbar.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from mtm.config import Config
from mtm.mainwindow import MainWindow, app_icon, claim_taskbar_identity, icon_file

SERVER_NAME = "MicroTerminalManager.singleinstance"

_DEBUG = "--debug-handoff" in sys.argv


def _trace(message: str) -> None:
    if not _DEBUG:
        return
    from datetime import datetime

    with open(Path.home() / "mtm-handoff.log", "a", encoding="utf-8") as handle:
        handle.write(f"{datetime.now():%H:%M:%S.%f} [{os.getpid()}] {message}\n")


def _hand_off_to_running_instance() -> bool:
    """If MTM is already running, raise that window instead of starting a second one.

    Without this, autostart plus a manual launch would give you two supervisors
    fighting over the same ports.
    """
    socket = QLocalSocket()
    socket.connectToServer(SERVER_NAME)
    if socket.waitForConnected(300):
        socket.write(b"show")
        socket.flush()
        socket.waitForBytesWritten(300)
        # Wait for the running instance to close the pipe. Exiting immediately
        # can tear the connection down before its event loop accepts it.
        socket.waitForDisconnected(2000)
        _trace("handoff: connected and delivered")
        return True
    _trace(f"handoff: no running instance ({socket.errorString()})")
    return False


def main() -> int:
    start_hidden = "--tray" in sys.argv

    # Must happen before any window exists, or the shell has already filed this
    # process under "Python" and will keep showing that icon on the taskbar.
    claim_taskbar_identity()

    app = QApplication(sys.argv)
    app.setApplicationName("MicroTerminal Manager")
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)  # closing the window must not kill the tray

    if _hand_off_to_running_instance():
        return 0
    QLocalServer.removeServer(SERVER_NAME)  # clear a stale socket from a crash
    server = QLocalServer()
    listening = server.listen(SERVER_NAME)
    _trace(f"server.listen({SERVER_NAME}) -> {listening} ({server.errorString()})")

    icon_file()  # keep the .ico on disk fresh for the Startup shortcut
    config = Config.load()
    window = MainWindow(config)

    connections = []  # keep sockets alive; a GC'd socket drops the request

    def on_new_connection() -> None:
        connection = server.nextPendingConnection()
        if connection is None:
            return
        connections.append(connection)
        connection.disconnected.connect(lambda c=connection: connections.remove(c)
                                        if c in connections else None)
        _trace("newConnection received -> showing window")
        window._show_window()
        _trace(f"window.isVisible() = {window.isVisible()}")

    server.newConnection.connect(on_new_connection)

    if not start_hidden:
        window.show()

    return app.exec()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback

        # No console when launched via pythonw, so surface crashes somewhere visible.
        detail = traceback.format_exc()
        try:
            (Path.home() / "microterminal-crash.log").write_text(detail, encoding="utf-8")
            app = QApplication.instance() or QApplication(sys.argv)
            QMessageBox.critical(None, "MicroTerminal Manager crashed", detail[-2000:])
        except Exception:
            pass
        raise
