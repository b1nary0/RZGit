"""Pull's boxes: uncommitted changes first, then a diverged branch (spec §8).

``actions.pull`` asks for a pull (``pull_requested``); PullDialogs asks about the
changes, then calls ``session.pull``. If the branch has diverged from its
upstream, the session says so (``pull_diverged``) and PullDialogs asks how to
integrate. MainWindow makes it, to stay thin.
"""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget

from rzgit.core.git_commands import GitCommand, PullDiverged, PullMode, pull_stash_message
from rzgit.core.repo_session import RepoSession
from rzgit.ui.app_actions import AppActions
from rzgit.ui.display_text import count_phrase
from rzgit.ui.widgets.message_box import ButtonRole, Prompts

STASH, WITH_CHANGES = "Stash and Pull", "Pull with Changes"
REBASE, MERGE = "Rebase", "Merge"


class PullDialogs(QObject):
    def __init__(self, window: QWidget, session: RepoSession, actions: AppActions,
                 prompts: Prompts):
        super().__init__(window)
        self._window, self._session, self._prompts = window, session, prompts
        actions.pull_requested.connect(self.pull)
        session.pull_diverged.connect(self.diverged)

    def pull(self) -> None:
        """Pull into the current branch, asking first if there are changes."""
        session = self._session
        changes = len(session.status)

        if not changes or session.head is None:
            session.pull()
            return

        branch = session.head
        files = count_phrase(changes, "changed file", "changed files")
        choice = self._prompts.ask(
            self._window, "Pull", f"Pull into {branch} with uncommitted changes?",
            f"There {'is' if changes == 1 else 'are'} {files}. {STASH} puts them in a stash "
            f"named “{pull_stash_message(branch)}” while pulling, then puts them back. "
            f"{WITH_CHANGES} leaves them where they are, if git can do that without losing "
            "any.",
            [(STASH, ButtonRole.AcceptRole), (WITH_CHANGES, ButtonRole.AcceptRole)], default=STASH)

        if choice in (STASH, WITH_CHANGES):
            session.pull(stash=choice == STASH)

    def diverged(self, command: GitCommand, diverged: PullDiverged) -> None:
        """The branch and its upstream have diverged: Rebase, Merge or Cancel."""
        session = self._session
        branch = command.branch

        if branch != session.head:
            return  # switched meanwhile: nothing to integrate into

        current = next((b for b in session.branches if b.name == branch), None)
        upstream = current.upstream if current is not None and current.upstream else "its upstream"
        ahead = count_phrase(diverged.ahead, "commit", "commits")
        behind = count_phrase(diverged.behind, "commit", "commits")
        choice = self._prompts.ask(
            self._window, "Pull", f"{branch} and {upstream} have diverged.",
            f"{branch} has {ahead} that {upstream} doesn't, and {upstream} "
            f"has {behind} that {branch} doesn't. {REBASE} replays the "
            f"commits of {branch} on top of {upstream}, so their hashes change; {MERGE} "
            "joins them with a merge commit. If there are conflicts, it is aborted and "
            "nothing changes.",
            [(REBASE, ButtonRole.AcceptRole), (MERGE, ButtonRole.AcceptRole)],
            default=REBASE if diverged.rebase else MERGE)

        if choice in (REBASE, MERGE):
            session.pull_integrate(PullMode.REBASE if choice == REBASE else PullMode.MERGE,
                                   stash=command.stash)
