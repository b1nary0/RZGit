"""Go to Definition in VS Code, through the RZGit extension's socket (spec §8, RZG-75).

The Diff panel asks with ``ctx.vscode.definition_action`` / ``go_to_definition``
(``ui/vscode.py``); this does it: the request goes to the extension of this
worktree's window (``core/vscode_socket.py``), which looks the symbol up with VS
Code's language support. Without the extension, the file opens at the symbol
instead, and the first time a box offers to install it. The window's ``VSCode``
makes it, with its VSCodeLauncher. It runs no git.

**One request starts VS Code once** (RZG-189), so a window the user closes isn't
opened again. The socket is tried first. If a window listens, ``code <target>``
raises it. If none does, ``code <target> --goto`` opens it with the file at the
symbol, and its extension is asked once it listens. The file opens later only in a
window that listened from the start and is still open, but gave no usable answer. A
new request drops one that is still waiting for a window.

The position sent is the line in the working-tree file, else the nearest line
within 20 that has the symbol as a whole word (the file may have moved on since
the diff's commit); not found, no column, so the extension searches by name. The
extension always goes to one definition, never a list of a declaration and its
definition: the definition provider less the declaration provider (and less
headers when something else is left), else the workspace symbols of that name,
each resolved the same way; different symbols get a pick list. Both retry about
5 s while a language server starts. The socket is tried every 250 ms for up to
10 s (a window that is opening), each time only if its folder is safe
(``unsafe_folder``): else the file opens at the symbol, with a warning in the log.
A reply over ``MAX_REPLY`` bytes counts as none. On KDE Wayland KWin won't raise the window
without an activation token and only marks it as wanting attention; that is
accepted (decided 2026-11-18).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QElapsedTimer, QObject, QProcess, QTimer
from PySide6.QtWidgets import QWidget

from rzgit.core.symbol_at import find_symbol_near
from rzgit.core.vscode_socket import (
    EXTENSION_ID,
    MAX_REPLY,
    Reply,
    definition_request,
    parse_reply,
    server_name,
    socket_path,
    unsafe_folder,
)
from rzgit.git.program_path import find_program
from rzgit.ui.vscode_extension_installer import VSCodeExtensionInstaller
from rzgit.ui.vscode_launcher import NO_COMMAND, NO_REPO, VSCodeLauncher
from rzgit.ui.widgets.message_box import ButtonRole, Prompts

if TYPE_CHECKING:  # imported where the socket is made
    from PySide6.QtNetwork import QLocalSocket

log = logging.getLogger(__name__)

CONNECT_MS = 10_000  # how long a window that is opening may take to listen
RETRY_MS = 250
REPLY_MS = 20_000  # the extension retries for a while (a language server starting)
LIST_MS = 10_000  # code --list-extensions
MAX_FILE = 8 * 1024 * 1024  # larger working-tree files aren't read for the position
OFFER = "Install the RZGit extension in VS Code?"
INSTALL = "Install"
OFFER_INFO = ("With it, F12 goes straight to the definition. Without it, VS Code opens "
              "the file at the symbol, and F12 there goes to its definition.")


@dataclass(frozen=True)
class DefinitionRequest:
    """What goes to the extension, and where the file opens without it."""

    symbol: str
    file: Path | None  # absolute, in the working tree; None: by name only
    line: int | None  # 1-based
    col: int | None  # 1-based, UTF-16 units; None: the symbol isn't on the line

    def data(self) -> bytes:
        return definition_request(self.symbol, self.file, self.line, self.col)


def read_lines(file: Path) -> list[str]:
    """The working-tree file's lines; none if it can't be read, or is too large."""
    try:
        if file.stat().st_size > MAX_FILE:
            return []

        return file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


class VSCodeDefinition(QObject):

    def __init__(self, launcher: VSCodeLauncher, prompts: Prompts,
                 env: Mapping[str, str] | None = None, parent: QObject | None = None):
        """``prompts``: its boxes; ``env``: where the sockets are (``$XDG_RUNTIME_DIR``);
        os.environ if None."""
        super().__init__(parent)
        self._launcher, self._prompts, self._env = launcher, prompts, env
        self._window: QWidget | None = None  # the last caller's, for the install box
        self._installed = False  # found once: not asked again
        self._offered = False  # the install box, once per session
        self._installer: VSCodeExtensionInstaller | None = None

    def problem(self) -> str | None:
        """Why Go to Definition in VS Code can't run, or None."""
        if self._launcher.target() is None:
            return NO_REPO

        return NO_COMMAND if self._launcher.command() is None else None

    def request(self, symbol: str, path: str | None, line: int | None) -> DefinitionRequest:
        """The request for ``symbol``, seen in ``path`` (relative to the root) at
        the diff's ``line``: where it is in the working-tree file near that line."""
        target = self._launcher.target()
        file = target.root / path if target is not None and path else None

        if file is None or not file.is_file():
            return DefinitionRequest(symbol, None, None, None)

        found = find_symbol_near(read_lines(file), line, symbol)

        if found is None:
            return DefinitionRequest(symbol, file, line, None)

        return DefinitionRequest(symbol, file, *found)

    def go(self, symbol: str, path: str | None, line: int | None,
           parent: QWidget | None = None) -> None:
        """Go to ``symbol``'s definition; the install box, if it comes, is over
        ``parent``'s window."""
        if self.problem() is not None:
            return

        self._window = parent.window() if parent is not None else None

        request = self.request(symbol, path, line)

        if self._installed:
            self._send(request)
        else:
            self.list_extensions(lambda installed: self._after_list(request, installed))

    def _after_list(self, request: DefinitionRequest, installed: bool | None) -> None:
        """``installed``: None if it couldn't be told (then the socket is tried)."""
        if installed is False:
            self._open_at(request)
            self._offer_install()
            return

        self._installed = bool(installed)
        self._send(request)

    # ---- the extension ---------------------------------------------------------

    def _send(self, request: DefinitionRequest) -> None:
        target, argv = self._launcher.target(), self._launcher.command()

        if target is None or argv is None:
            return

        for older in self.findChildren(_Exchange):
            older.drop_if_waiting()

        def on_first_try(listens: bool) -> None:
            if listens:
                self._launcher.start_detached(target.argv(argv), str(target.root))  # raise it
            else:
                self._open_at(request)

        def on_done(end: _End, reply: Reply | None) -> None:
            if end is _End.SILENT:
                self._open_at(request)
            elif reply is not None and not reply.ok:
                log.warning("VS Code extension: %s", reply.message)

        _Exchange(self, socket_path(target.target, self._env), request,
                  on_first_try, on_done).start()

    # ---- without it --------------------------------------------------------------

    def _open_at(self, request: DefinitionRequest) -> None:
        """The file at the symbol (``--goto``), so F12 in VS Code finds it."""
        target, argv = self._launcher.target(), self._launcher.command()

        if target is None or argv is None:
            return

        if request.file is None:
            self._launcher.start_detached(target.argv(argv), str(target.root))
            return

        relative = str(request.file.relative_to(target.root))
        self._launcher.start_detached(
            target.argv(argv, (relative,), request.line or 1, request.col), str(target.root))

    def _offer_install(self) -> None:
        if self._offered:
            return

        self._offered = True

        if self.ask_install():
            self._installer = VSCodeExtensionInstaller(self._window, self._launcher.command(),
                                                       self._prompts)
            self._installer.finished.connect(self._on_install_finished)
            self._installer.install()

    def _on_install_finished(self, ok: bool) -> None:
        if ok:
            self._installed = True

    def ask_install(self) -> bool:
        return self._prompts.ask(self._window, "Go to Definition in VS Code", OFFER, OFFER_INFO,
                                 [(INSTALL, ButtonRole.AcceptRole)], default=INSTALL) == INSTALL

    def list_extensions(self, done: Callable[[bool | None], None]) -> None:
        """``done(installed)``, from ``code --list-extensions`` in the background:
        True or False, or None if it couldn't run."""
        argv = self._launcher.command()

        if argv is None:
            done(None)
            return

        process = QProcess(self)
        timer = QTimer(process)
        timer.setSingleShot(True)
        answered: list[bool | None] = []

        def answer(installed: bool | None) -> None:
            if answered:
                return

            answered.append(installed)
            timer.stop()

            if process.state() is not QProcess.ProcessState.NotRunning:
                process.kill()

            process.deleteLater()
            done(installed)

        def on_finished(code: int, status: QProcess.ExitStatus) -> None:
            if code != 0 or status is not QProcess.ExitStatus.NormalExit:
                answer(None)
                return

            out = bytes(process.readAllStandardOutput().data()).decode("utf-8", "replace")
            answer(EXTENSION_ID in out.lower().split())

        def on_error(error: QProcess.ProcessError) -> None:
            if error is QProcess.ProcessError.FailedToStart:
                answer(None)

        process.finished.connect(on_finished)
        process.errorOccurred.connect(on_error)
        timer.timeout.connect(lambda: answer(None))
        timer.start(LIST_MS)
        process.start(find_program(argv[0]) or argv[0], [*argv[1:], "--list-extensions"])


class _End(Enum):
    """How an exchange ended."""

    ANSWERED = auto()
    SILENT = auto()  # the window listened from the start and is open, but gave no usable answer
    NOTHING_TO_DO = auto()  # the window is gone, or the file was opened at the first try


class _Exchange(QObject):
    """One request to a window's extension: connect (retrying while the window
    opens), send the line, read the reply line. ``on_first_try(listens)`` once, when
    the first try to connect ends; then ``on_done(end, reply)`` once, unless dropped."""

    def __init__(self, parent: QObject, path: Path, request: DefinitionRequest,
                 on_first_try: Callable[[bool], None],
                 on_done: Callable[[_End, Reply | None], None]):
        super().__init__(parent)
        self._path, self._data = path, request.data()
        self._on_first_try = on_first_try
        self._on_done: Callable[[_End, Reply | None], None] | None = on_done  # None once ended
        self._listened: bool | None = None  # at the first try; None before it ends
        self._connect_ms, self._buffer = CONNECT_MS, b""
        # QtNetwork loads only when a definition is asked for, not at every start (RZG-166).
        from PySide6.QtNetwork import QLocalSocket

        self._socket = QLocalSocket(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.errorOccurred.connect(self._on_error)
        self._socket.readyRead.connect(self._on_ready_read)
        self._socket.disconnected.connect(self._on_disconnected)
        self._clock = QElapsedTimer()
        self._sent = False
        self._reply_timer = QTimer(self)
        self._reply_timer.setSingleShot(True)
        self._reply_timer.setInterval(REPLY_MS)
        self._reply_timer.timeout.connect(self._no_answer)

    def start(self) -> None:
        self._clock.start()
        self._connect()

    def drop_if_waiting(self) -> None:
        """End it, with no ``on_done``, if no window has the request yet."""
        if not self._sent:
            self._close()

    def _connect(self) -> None:
        if self._on_done is None:
            return

        problem = unsafe_folder(self._path.parent)

        if problem is not None:  # another user may be listening there
            log.warning("VS Code extension not used: %s", problem)
            self._first_try_ended(False)
            self._finish(_End.NOTHING_TO_DO)
            return

        self._socket.abort()
        name = server_name(self._path)

        if name is None:  # no window has opened yet
            self._retry()
        else:
            self._socket.connectToServer(name)

    def _first_try_ended(self, listens: bool) -> None:
        if self._listened is None:
            self._listened = listens
            self._on_first_try(listens)

    def _on_error(self, _error: QLocalSocket.LocalSocketError) -> None:
        if self._sent:
            self._window_gone()
        else:
            self._retry()

    def _retry(self) -> None:
        self._first_try_ended(False)

        if self._clock.elapsed() + RETRY_MS < self._connect_ms:
            QTimer.singleShot(RETRY_MS, self, self._connect)
        else:
            self._finish(_End.NOTHING_TO_DO)

    def _on_connected(self) -> None:
        self._sent = True
        self._first_try_ended(True)
        self._socket.write(self._data)
        self._socket.flush()
        self._reply_timer.start()

    def _on_ready_read(self) -> None:
        self._buffer += bytes(self._socket.readAll().data())

        if len(self._buffer) > MAX_REPLY:
            self._no_answer()
        elif b"\n" in self._buffer:
            self._answer()

    def _on_disconnected(self) -> None:
        if self._sent:
            self._window_gone()

    def _answer(self) -> None:
        reply = parse_reply(self._buffer)

        if reply is None:
            self._no_answer()
        else:
            self._finish(_End.ANSWERED, reply)

    def _no_answer(self) -> None:
        """The window is open, but its answer didn't come or can't be used."""
        self._finish(_End.SILENT if self._listened else _End.NOTHING_TO_DO)

    def _window_gone(self) -> None:
        """The connection ended before an answer: the window closed or reloaded."""
        self._finish(_End.NOTHING_TO_DO)

    def _finish(self, end: _End, reply: Reply | None = None) -> None:
        on_done = self._on_done
        self._close()

        if on_done is not None:
            on_done(end, reply)

    def _close(self) -> None:
        if self._on_done is None:
            return

        self._on_done = None
        self._reply_timer.stop()
        self._socket.abort()
        self.deleteLater()
