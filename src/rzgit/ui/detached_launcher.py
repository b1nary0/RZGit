"""What the VS Code and terminal launchers share (spec §8): a command line from a
setting, and starting it detached in a folder. Neither runs git.

**On Windows** a program is found on the PATH only (``find_program``). VS Code's command is a
batch file, and cmd would read a repository's file name in its arguments as commands
(``a&calc.txt``): so the program beside it is started instead, and any other batch file gets
every argument quoted, or doesn't start if one can't be (``batch_command``).
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QObject, QProcess

from rzgit.git.program_path import find_program

_BATCH = (".cmd", ".bat")
# The programs VS Code and its variants install beside bin/<command>.cmd.
_VSCODE_PROGRAMS = ("Code.exe", "Code - Insiders.exe", "VSCodium.exe")


def found_command(line: str, which: Callable[[str], str | None] = find_program) -> list[str] | None:
    """``line`` split as a shell would, if its program is found; None if it isn't,
    if ``line`` is empty or if a quote is unbalanced. On Windows "\\" is part of a path,
    and a line that is a program's whole path needs no quotes for its spaces."""
    try:
        if sys.platform == "win32":
            if line.strip() and which(line.strip()):
                return [line.strip()]

            words = shlex.shlex(line, posix=True)
            words.whitespace_split, words.commenters, words.escape = True, "", ""
            argv = list(words)
        else:
            argv = shlex.split(line)
    except ValueError:  # an unbalanced quote
        return None

    return argv if argv and which(argv[0]) else None


def batch_command(program: str, args: Sequence[str]) -> str | None:
    """What cmd.exe is given to run the batch file ``program``: each argument in quotes, so
    none is read as a command. None if one can't be: quotes don't stop "%"."""
    if any(c in word for word in (program, *args) for c in '"%\r\n'):
        return None

    return '/d /v:off /s /c "' + " ".join(f'"{word}"' for word in (program, *args)) + '"'


def _start_windows(argv: list[str], folder: str) -> bool:
    program = find_program(argv[0])

    if program is None:
        return False

    process = QProcess()
    process.setWorkingDirectory(folder)

    if program.lower().endswith(_BATCH):
        install = Path(program).parent.parent
        real = next((p for n in _VSCODE_PROGRAMS if (p := install / n).is_file()), None)

        if real is not None:
            program = str(real)
        else:
            command = batch_command(program, argv[1:])
            shell = find_program("cmd.exe")

            if command is None or shell is None:
                return False

            process.setProgram(shell)
            # Only PySide's Windows stubs have it.
            process.setNativeArguments(command)  # type: ignore[attr-defined, unused-ignore]
            return _started(process.startDetached())

    process.setProgram(program)
    process.setArguments(argv[1:])
    return _started(process.startDetached())


def _started(result: object) -> bool:
    """PySide gives ``(started, pid)``."""
    return bool(result[0]) if isinstance(result, tuple) else bool(result)


class DetachedLauncher(QObject):
    def start_detached(self, argv: list[str], folder: str) -> bool:
        """Start ``argv`` in ``folder``, on its own (it outlives the app); False if
        it couldn't start. Tests replace this."""
        if sys.platform == "win32":
            return _start_windows(argv, folder)

        return _started(QProcess.startDetached(argv[0], argv[1:], folder))
