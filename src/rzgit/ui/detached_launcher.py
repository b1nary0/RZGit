"""What the VS Code and terminal launchers share (spec §8): a command line from a
setting, and starting it detached in a folder. Neither runs git."""

from __future__ import annotations

import shlex
import shutil
from collections.abc import Callable

from PySide6.QtCore import QObject, QProcess


def found_command(line: str, which: Callable[[str], str | None] = shutil.which) -> list[str] | None:
    """``line`` split as a shell would, if its program is found; None if it isn't,
    if ``line`` is empty or if a quote is unbalanced."""
    try:
        argv = shlex.split(line)
    except ValueError:  # an unbalanced quote
        return None

    return argv if argv and which(argv[0]) else None


class DetachedLauncher(QObject):
    def start_detached(self, argv: list[str], folder: str) -> bool:
        """Start ``argv`` in ``folder``, on its own (it outlives the app); False if
        it couldn't start. Tests replace this."""
        started = QProcess.startDetached(argv[0], argv[1:], folder)
        return started[0] if isinstance(started, tuple) else bool(started)
