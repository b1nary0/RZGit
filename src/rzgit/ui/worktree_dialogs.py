"""New Worktree…, the Remove and Prune confirmations, Open Folder and Open
Terminal (spec §8). The dialog is ``new_worktree_dialog``'s, the terminal
``terminal_launcher``'s.

The Worktrees and Branches panels ask ``actions.request_worktree(op, target)``;
WorktreeDialogs asks the user, then calls the session, and refreshes the
window's worktree reader when a worktree command finishes. MainWindow makes it,
to stay thin. Opening a folder or a terminal runs no git.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QWidget,
)

from rzgit.core.git_commands import WORKTREE_COMMANDS, CommandKind, GitCommand
from rzgit.core.preferences import Preferences
from rzgit.core.repo_session import RepoSession
from rzgit.core.worktree_reader import WorktreeReader
from rzgit.git.git_models import Branch, Worktree
from rzgit.ui.app_actions import AppActions, WorktreeOp
from rzgit.ui.display_text import count_phrase
from rzgit.ui.new_worktree_dialog import NewWorktree, NewWorktreeDialog
from rzgit.ui.terminal_launcher import TerminalLauncher
from rzgit.ui.widgets.message_box import Prompts

REMOVE, REMOVE_ANYWAY, PRUNE = "Remove", "Remove Anyway", "Prune"
_LISTED = 10  # worktrees named in the prune confirmation

class WorktreeDialogs(QObject):
    def __init__(self, window: QWidget, session: RepoSession, actions: AppActions,
                 reader: WorktreeReader, *,
                 open_in_window: Callable[[str], object],
                 window_for: Callable[[str], QWidget | None],
                 prefs: Preferences, prompts: Prompts):
        """``open_in_window``: show a worktree in a window of its own (§8.1).
        ``window_for``: the window showing a worktree, if any. ``prefs``: the
        terminal command setting's (§8.2, ``TerminalLauncher``)."""
        super().__init__(window)
        self._prompts = prompts
        self._window, self._session, self._reader = window, session, reader
        self._open_in_window, self._window_for = open_in_window, window_for
        self._open_after: dict[GitCommand, str] = {}  # add commands, and what to open
        self.terminal_launcher = TerminalLauncher(prefs, prompts, self)
        actions.worktree_requested.connect(self.handle)
        session.command_finished.connect(self._on_command_finished)

    def handle(self, op: WorktreeOp, target: str) -> None:
        {
            WorktreeOp.NEW: self.new_worktree,
            WorktreeOp.REMOVE: self.remove,
            WorktreeOp.PRUNE: lambda _target: self.prune(),
            WorktreeOp.OPEN_FOLDER: self.open_folder,
            WorktreeOp.OPEN_TERMINAL: self.open_terminal,
        }[op](target)

    @property
    def worktrees(self) -> tuple[Worktree, ...]:
        return self._reader.worktrees

    def _worktree(self, path: str) -> Worktree | None:
        return next((w for w in self.worktrees if w.path == path), None)

    def _own_path(self) -> str | None:
        repo = self._session.repo
        return str(repo.root) if repo is not None else None

    # ---- operations ----------------------------------------------------

    def new_worktree(self, start: str = "") -> None:
        repo = self._session.repo

        if repo is None:
            return

        used = {w.branch: w.name for w in self.worktrees if w.branch is not None}
        answer = self.ask_new(self._session.branches, used, repo.main_root,
                              self._session.head, start)

        if answer is None:
            return

        command = self._session.add_worktree(answer.path, answer.branch, answer.start)

        if command is not None and answer.open:
            self._open_after[command] = answer.path

    def remove(self, path: str) -> None:
        worktree = self._worktree(path)

        if worktree is None or worktree.main or worktree.locked or path == self._own_path():
            return  # the menu refuses these too (spec §5.4)

        if worktree.missing:
            info = (f"Its folder {path} is already gone: only git's record of it is "
                    "removed.")
        else:
            info = f"Its folder {path} is deleted, with any ignored files in it."

        if worktree.branch is not None:
            info += f" The branch {worktree.branch} is kept."

        if not self._prompts.confirm(self._window, "Remove Worktree",
                                     f"Remove worktree {worktree.name}?", info, yes=REMOVE):
            return

        state = self._reader.state(path)
        force = False

        if state is not None and state.changed and not worktree.missing:
            files = ("1 changed file" if state.changed == 1
                     else f"{state.changed:,} changed files")

            if not self._prompts.confirm(self._window, "Remove Worktree",
                                         f"{worktree.name} has {files}.",
                                         "Its uncommitted changes, new files included, will be "
                                         "lost. Remove it anyway?", yes=REMOVE_ANYWAY):
                return

            force = True

        if (other := self._window_for(path)) is not None:  # never this one: refused above
            other.close()  # it saves and shuts down first (§8.1)

        self._session.remove_worktree(path, force=force)

    def prune(self) -> None:
        missing = [w for w in self.worktrees if w.missing]
        gone = [w for w in missing if not w.locked]

        if not gone:
            return

        kept = [w for w in missing if w.locked]
        count = count_phrase(len(gone), "missing worktree", "missing worktrees")
        info = _listed(gone)
        info += ("\n\nTheir folders are gone: this removes git's records of them. "
                 "Their branches are kept.")

        if kept:
            info += f"\n\nLocked, so kept:\n{_listed(kept)}"

        if self._prompts.confirm(self._window, "Prune Worktrees", f"Prune {count}?", info,
                                 yes=PRUNE):
            self._session.prune_worktrees()

    def open_folder(self, path: str) -> None:
        if not self.open_url(QUrl.fromLocalFile(path)):
            self._prompts.tell(self._window, "Open Folder", f"Couldn't open {path}.",
                               "No file manager is set up to open folders.", warn=True)

    def open_terminal(self, path: str) -> None:
        self.terminal_launcher.open(self._window, path)

    def _on_command_finished(self, command: GitCommand, ok: bool) -> None:
        if command.kind not in WORKTREE_COMMANDS:
            return

        self._reader.refresh()  # even without inotify (spec §4.4)

        path = self._open_after.pop(command, None)

        if ok and path is not None and command.kind is CommandKind.WORKTREE_ADD:
            self._open_in_window(path)

    # ---- the outside world (tests replace these) -------------------------

    def ask_new(self, branches: Sequence[Branch], used: Mapping[str, str],
                main_root: str | Path, head: str | None, start: str) -> NewWorktree | None:
        dialog = NewWorktreeDialog(self._window, branches, used, main_root, head, start)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        answer = dialog.result_value()
        dialog.deleteLater()
        return answer if accepted else None

    def open_url(self, url: QUrl) -> bool:
        return QDesktopServices.openUrl(url)


def _listed(worktrees: Sequence[Worktree]) -> str:
    shown = "\n".join(f"{w.name}  ({w.path})" for w in worktrees[:_LISTED])

    if len(worktrees) > _LISTED:
        shown += f"\n… and {len(worktrees) - _LISTED:,} more"

    return shown
