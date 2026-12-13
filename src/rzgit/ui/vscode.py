"""The window's VS Code service: Open with VS Code and Go to Definition (spec §8).

One per main window, made by AppWindows and passed in ``PanelContext.vscode``; a
commit window's context is its main window's with its own session, so it shares
this one (§8.1). It owns the window's VSCodeLauncher and VSCodeDefinition and makes
their menu entries. It shows boxes, so the widget that asks comes with each call
(the context is made before the window). It runs no git.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QWidget

from rzgit.core.preferences import Preferences
from rzgit.core.repo_session import RepoSession
from rzgit.ui.vscode_definition import VSCodeDefinition
from rzgit.ui.vscode_launcher import VSCodeLauncher
from rzgit.ui.widgets.message_box import Prompts
from rzgit.ui.widgets.plain_text import plain_tip

OPEN_IN_VSCODE_TEXT = "Open with &VS Code"  # a context menu entry (spec §8, RZG-96)
NO_FILE_TO_OPEN = "Select a file to open, not a folder."
GO_TO_DEFINITION_TEXT = "Go to &Definition in VS Code"  # the Diff panel's (spec §8, RZG-75)
NO_SYMBOL = "No symbol here."


class VSCode(QObject):
    def __init__(self, session: RepoSession, prefs: Preferences, prompts: Prompts,
                 env: Mapping[str, str] | None = None, parent: QObject | None = None):
        """``session``: the main window's (its worktree is the one VS Code opens);
        ``prefs``: the VS Code command setting's; ``prompts``: its boxes; ``env``:
        where the extension's sockets are (os.environ if None)."""
        super().__init__(parent)
        self.launcher = VSCodeLauncher(session, prefs, prompts, self)
        self.definition = VSCodeDefinition(self.launcher, prompts, env, self)

    # ---- Open with VS Code ------------------------------------------------------

    def problem(self, paths: Sequence[str]) -> str | None:
        """Why ``paths`` (relative to the root) can't be opened, or None."""
        paths = tuple(paths)
        return self.launcher.problem(paths) if paths else NO_FILE_TO_OPEN

    def open(self, paths: Sequence[str], line: int | None = None,
             parent: QWidget | None = None) -> None:
        self.launcher.open(tuple(paths), line, _owner(parent))

    def open_action(self, paths: Sequence[str], parent: QWidget,
                    line: int | None = None) -> QAction:
        """A context menu's Open with VS Code entry for ``paths`` (relative to the
        root): one per menu, as its files are the menu's. With ``line``, the first
        opens there. Disabled when ``problem`` says why, in its tooltip."""
        paths = tuple(paths)
        action = QAction(QIcon.fromTheme("vscode", QIcon.fromTheme("document-edit")),
                         OPEN_IN_VSCODE_TEXT, parent)
        _disable_for(action, self.problem(paths))
        action.triggered.connect(lambda: self.open(paths, line, parent))
        return action

    # ---- Go to Definition in VS Code ------------------------------------------------

    def definition_problem(self, symbol: str) -> str | None:
        """Why Go to Definition can't run for ``symbol``, or None."""
        return self.definition.problem() if symbol else NO_SYMBOL

    def go_to_definition(self, symbol: str, path: str | None, line: int | None,
                         parent: QWidget | None = None) -> bool:
        """F12's: go to ``symbol``'s definition, seen in ``path`` (relative to the
        root) at its new-side ``line``; False if ``definition_problem`` says no."""
        if self.definition_problem(symbol) is not None:
            return False

        self.definition.go(symbol, path, line, _owner(parent))
        return True

    def definition_action(self, symbol: str, path: str | None, line: int | None,
                          parent: QWidget) -> QAction:
        """The Diff panel's Go to Definition in VS Code entry. Disabled when
        ``definition_problem`` says why, in its tooltip."""
        action = QAction(QIcon.fromTheme("vscode", QIcon.fromTheme("go-jump")),
                         GO_TO_DEFINITION_TEXT + "\tF12", parent)  # the panel's QShortcut
        _disable_for(action, self.definition_problem(symbol))
        action.triggered.connect(lambda: self.go_to_definition(symbol, path, line, parent))
        return action


def _disable_for(action: QAction, why: str | None) -> None:
    action.setEnabled(why is None)

    if why is not None:
        action.setToolTip(plain_tip(why))


def _owner(widget: QWidget | None) -> QWidget | None:
    """The window a box belongs over: a context menu's widget's, not the menu's."""
    while isinstance(widget, QMenu) and widget.parentWidget() is not None:
        widget = widget.parentWidget()

    return widget.window() if widget is not None else None
