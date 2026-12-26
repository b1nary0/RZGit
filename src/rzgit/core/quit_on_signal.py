"""SIGTERM and SIGHUP end the app as Quit does (spec §8.1).

By default either signal kills the process at once: a session logout or
``systemctl stop`` would then lose what the app writes as it quits (the commit
drafts still waiting, RZG-166). Python runs a signal's handler only between
bytecodes, which the Qt event loop may not reach for a while, so the signal is
also written to a socket (``signal.set_wakeup_fd``) that a QSocketNotifier
watches: ``received`` comes on the main thread as soon as the loop runs.
"""

from __future__ import annotations

import signal
import socket
import sys

from PySide6.QtCore import QCoreApplication, QObject, QSocketNotifier, QThread, Signal

# Windows has no SIGHUP; Ctrl+Break in the console RZGit was started from is a SIGBREAK. A
# logout there comes to Qt as a window message, and Qt quits the app.
if sys.platform == "win32":
    SIGNALS = (signal.SIGTERM, signal.SIGBREAK)
else:
    SIGNALS = (signal.SIGTERM, signal.SIGHUP)


class QuitOnSignal(QObject):
    received = Signal(int)  # the signal's number

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._reader, self._writer = socket.socketpair()
        self._reader.setblocking(False)
        self._writer.setblocking(False)
        self._notifier = QSocketNotifier(self._reader.fileno(), QSocketNotifier.Type.Read, self)
        self._notifier.activated.connect(self._read)
        signal.set_wakeup_fd(self._writer.fileno(), warn_on_full_buffer=False)

        for number in SIGNALS:
            signal.signal(number, _ignore)

    @classmethod
    def install(cls, app: QCoreApplication) -> QuitOnSignal:
        """The app's one handler, made on its first call (on the main thread): either
        signal quits ``app``."""
        if QThread.currentThread() is not app.thread():
            raise RuntimeError("QuitOnSignal must be installed on the main thread")
        if (existing := app.findChild(cls)) is not None:
            return existing

        handler = cls(app)
        handler.received.connect(app.quit)  # a bound method (§8.1)
        return handler

    def _read(self) -> None:
        try:
            data = self._reader.recv(64)
        except BlockingIOError:
            return

        for number in data:  # any signal with a Python handler is written (SIGINT too)
            if number in SIGNALS:
                self.received.emit(number)


def _ignore(number: int, frame: object) -> None:
    """The Python-level handler: the work is done from the wakeup socket."""
