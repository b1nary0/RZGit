"""Discard Changes and Discard Lines (spec §8): each asks first, through Prompts,
then calls the session. Untracked files go to the trash; nothing else can be
undone, and the confirmations say so."""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget

from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import FileSource
from rzgit.git.git_models import FileDiff
from rzgit.ui.app_actions import AppActions
from rzgit.ui.display_text import count_phrase
from rzgit.ui.widgets.message_box import Prompts

_LISTED = 10  # files named in the discard confirmation


class DiscardDialogs(QObject):
    def __init__(self, window: QWidget, session: RepoSession, actions: AppActions,
                 prompts: Prompts):
        super().__init__(window)
        self._window, self._session, self._actions, self._prompts = (
            window, session, actions, prompts)
        actions.discard.triggered.connect(self.discard_selected)
        actions.discard_lines_requested.connect(self.discard_lines)

    def discard_selected(self) -> None:
        """Discard the unstaged changes of the selected files, once confirmed."""
        paths = self._actions.selected(FileSource.WORKTREE)

        if paths and self.confirm_discard(paths):
            self._session.discard(paths)

    def discard_lines(self, diff: FileDiff, lines: frozenset[tuple[int, int]]) -> None:
        """Discard chosen lines of a diff from the working tree, once confirmed."""
        if lines and self.confirm_discard_lines(diff.path, len(lines)):
            self._session.discard_lines(diff, lines)

    def confirm_discard_lines(self, path: str, count: int) -> bool:
        lines = count_phrase(count, "changed line", "changed lines")
        return self._prompts.confirm(
            self._window, "Discard Lines", f"Discard {lines} of {path}?",
            "They are removed from the file in the working tree. This can't be undone.",
            yes="Discard")

    def confirm_discard(self, paths: tuple[str, ...]) -> bool:
        shown = "\n".join(paths[:_LISTED])

        if len(paths) > _LISTED:
            shown += f"\n… and {len(paths) - _LISTED:,} more"

        files = count_phrase(len(paths), "file", "files")
        return self._prompts.confirm(
            self._window, "Discard Changes", f"Discard the unstaged changes to {files}?",
            f"{shown}\n\nThis can't be undone. Staged changes are kept, and new "
            "(untracked) files are moved to the trash.", yes="Discard")
