"""Stash Changes… and the Drop confirmation (spec §8).

The Stash panel asks ``actions.request_stash(op, stash)``; StashDialogs runs Apply
and Pop at once (they need a clean tree and roll back on a conflict) and asks
before Drop. MainWindow makes it, to stay thin.
"""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget

from rzgit.core.repo_session import RepoSession
from rzgit.git.git_models import Stash
from rzgit.ui.app_actions import AppActions, StashOp
from rzgit.ui.widgets.message_box import Prompts

DROP = "Drop"
UNTRACKED = "Include untracked files"


class StashDialogs(QObject):
    def __init__(self, window: QWidget, session: RepoSession, actions: AppActions,
                 prompts: Prompts):
        super().__init__(window)
        self._window, self._session, self._prompts = window, session, prompts
        actions.stash_requested.connect(self.handle)
        actions.stash_changes.triggered.connect(lambda _checked=False: self.stash_changes())

    def handle(self, op: StashOp, stash: Stash) -> None:
        if op is StashOp.DROP:
            made = f", made on {stash.branch}" if stash.branch else ""

            if self._prompts.confirm(self._window, "Drop Stash", f"Drop stash “{stash.message}”?",
                                     f"{stash.ref}{made}. Its changes are lost: this can't be "
                                     "undone.", yes=DROP):
                self._session.drop_stash(stash.sha)
        else:
            self._session.apply_stash(stash.sha, pop=op is StashOp.POP)

    def stash_changes(self) -> None:
        # The message is optional (stripped; may be empty).
        answer = self._prompts.ask_line(self._window, "Stash Changes", "Message (optional):",
                                        check=(UNTRACKED, True), ok="Stash", required=False)

        if answer is not None:
            message, untracked = answer
            self._session.stash_changes(message, untracked)
