"""Open in Terminal (spec §8, §8.2): the terminal command setting, finding a
terminal, and starting it in a worktree's folder. It runs no git."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping

from PySide6.QtCore import QObject
from PySide6.QtWidgets import (
    QWidget,
)

from rzgit.core.preferences import Preferences, Setting, declare
from rzgit.git.program_path import find_program
from rzgit.ui.detached_launcher import DetachedLauncher, found_command
from rzgit.ui.widgets.message_box import Prompts

if sys.platform == "win32":  # Windows Terminal, PowerShell 7, Windows PowerShell, cmd
    TERMINALS = ("wt", "pwsh", "powershell", "cmd")
else:
    TERMINALS = ("konsole", "gnome-terminal", "xfce4-terminal", "x-terminal-emulator")


# The Tools page of the Settings window (spec §8.2).
TERMINAL_COMMAND = declare(Setting(
    "tools/terminal", "", "Terminal command", page="Tools", special="Automatic",
    help="What Open in Terminal starts, e.g. \"kitty --single-instance\". Empty: $TERMINAL, "
         "else the first of " + ", ".join(TERMINALS) + "."))


def find_terminal(env: Mapping[str, str] | None = None,
                  which: Callable[[str], str | None] = find_program,
                  command: str = "") -> list[str] | None:
    """The command line of a terminal to start: ``command`` (the setting), else
    ``$TERMINAL``, each split as a shell would and used if its program is found;
    else the first of TERMINALS on the PATH."""
    env = os.environ if env is None else env

    for line in (command, env.get("TERMINAL", "")):
        if argv := found_command(line, which):
            return argv

    for name in TERMINALS:
        if found := which(name):
            return [found]

    return None


def windows_argv(argv: list[str]) -> list[str]:
    """How Windows starts the terminal ``argv`` in the folder it is started in. Windows
    Terminal on its own opens its profile's folder; a console program gets its window from
    ``start`` (RZGit has no console to give it)."""
    if os.path.basename(argv[0]).lower() in ("wt", "wt.exe"):
        return [*argv, "-d", "."] if len(argv) == 1 else argv

    # Its whole path: "start" would look in the folder first, which may be a repository.
    program = find_program(argv[0]) or argv[0]
    return ["cmd.exe", "/d", "/c", "start", "", program, *argv[1:]]


class TerminalLauncher(DetachedLauncher):
    def __init__(self, prefs: Preferences, prompts: Prompts, parent: QObject | None = None):
        """``prefs``: the terminal command setting's (§8.2); ``prompts``: its boxes."""
        super().__init__(parent)
        self._prefs, self._prompts = prefs, prompts

    def command(self) -> list[str] | None:
        """The terminal to start (``find_terminal``); None if none is found."""
        return find_terminal(command=self._prefs.value(TERMINAL_COMMAND))

    def open(self, parent: QWidget, path: str) -> None:
        """Start the terminal in ``path``, or say why it couldn't start."""
        argv = self.command()

        if argv is None:
            self._prompts.tell(parent, "Open Terminal", "No terminal found.",
                               "Set the terminal command in Settings (Tools), or $TERMINAL, "
                               "or install one of " + ", ".join(TERMINALS) + ".", warn=True)
            return

        if not self.start_detached(windows_argv(argv) if sys.platform == "win32" else argv, path):
            self._prompts.tell(parent, "Open Terminal", f"Couldn't start {argv[0]} in {path}.",
                               warn=True)
