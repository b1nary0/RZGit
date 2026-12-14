"""The confirmations and name boxes of branch and tag operations (spec §8).

The Branches panel and History ask ``actions.request_branch(op, name)``, History
``actions.request_delete_tag(name)``, the branch button and History
``actions.request_check_out_remote(branch)``; BranchDialogs asks the user, then calls
the session. MainWindow makes it, to stay thin.
"""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget

from rzgit.core.git_commands import stash_message
from rzgit.core.remote_branch import RemoteBranch
from rzgit.core.repo_session import RepoSession
from rzgit.ui.app_actions import AppActions, BranchOp
from rzgit.ui.display_text import count_phrase
from rzgit.ui.widgets.message_box import ButtonRole, Prompts

STASH, BRING = "Stash and Switch", "Bring Changes"


class BranchDialogs(QObject):
    def __init__(self, window: QWidget, session: RepoSession, actions: AppActions,
                 prompts: Prompts):
        super().__init__(window)
        self._window, self._session, self._prompts = window, session, prompts
        actions.branch_requested.connect(self.handle)
        actions.tag_delete_requested.connect(self.delete_tag)
        actions.remote_checkout_requested.connect(self.check_out_remote)

    def handle(self, op: BranchOp, name: str) -> None:
        {
            BranchOp.SWITCH: self.switch,
            BranchOp.NEW: self.new_branch,
            BranchOp.RENAME: self.rename,
            BranchOp.DELETE: self.delete,
            BranchOp.MERGE: self.merge,
            BranchOp.REBASE: self.rebase,
        }[op](name)

    # ---- operations ----------------------------------------------------

    def switch(self, name: str) -> None:
        if name == self._session.head:
            return

        stash = self._ask_switch(name, f"Switch to {name}?")

        if stash is not None:
            self._session.switch_branch(name, stash=stash)

    def check_out_remote(self, branch: RemoteBranch) -> None:
        stash = self._ask_switch(branch.name, f"Switch to a new branch {branch.name}?",
                                 f"It tracks {branch.short}.")

        if stash is not None:
            self._session.check_out_remote(branch, stash=stash)

    def _ask_switch(self, name: str, text: str, info: str = "") -> bool | None:
        """Ask before switching to branch ``name``: whether to stash the changes
        first, or None if cancelled. With no changes, just whether to switch."""
        changes = len(self._session.status)

        if not changes:
            if self._prompts.ask(self._window, "Switch Branch", text, info,
                                 [("Switch", ButtonRole.AcceptRole)], default="Switch") == "Switch":
                return False

            return None

        files = count_phrase(changes, "changed file", "changed files")
        choice = self._prompts.ask(
            self._window, "Switch Branch", text,
            (f"{info}\n\n" if info else "")
            + f"You have uncommitted changes ({files}, counting new ones).\n\n"
            f"{STASH} puts all of them in a stash named “{stash_message(name)}”; "
            f"get them back later from the Stashes panel. {BRING} takes them to {name}, "
            "if git can do that without losing any.",
            [(STASH, ButtonRole.AcceptRole), (BRING, ButtonRole.AcceptRole)], default=STASH)
        return choice == STASH if choice in (STASH, BRING) else None

    def new_branch(self, start: str) -> None:
        answer = self._prompts.ask_line(self._window, "New Branch", f"New branch from {start}:",
                                        check=("Switch to it", True))

        if answer is not None:
            new, switch = answer
            self._session.create_branch(new, start, switch=switch)

    def rename(self, name: str) -> None:
        answer = self._prompts.ask_line(self._window, "Rename Branch", f"New name for {name}:",
                                        name)

        if answer is not None and answer[0] != name:
            self._session.rename_branch(name, answer[0])

    def delete(self, name: str) -> None:
        if not self._prompts.confirm(self._window, "Delete Branch", f"Delete branch {name}?",
                                     yes="Delete"):
            return

        branch = next((b for b in self._session.branches if b.name == name), None)

        if branch is not None and branch.merged:
            self._session.delete_branch(name)
            return

        if self._prompts.confirm(self._window, "Delete Branch",
                                 f"{name} isn't merged into {self._current()}.",
                                 f"Its commits that aren't in {self._current()} will be lost. "
                                 "Delete it anyway?", yes="Delete Anyway"):
            self._session.delete_branch(name, force=True)

    def delete_tag(self, name: str) -> None:
        if self._prompts.confirm(self._window, "Delete Tag", f"Delete tag {name}?",
                                 "The commit it points at stays. A copy of the tag on a "
                                 "remote stays too.", yes="Delete"):
            self._session.delete_tag(name)

    def merge(self, name: str) -> None:
        current = self._current()

        if self._prompts.ask(self._window, "Merge", f"Merge {name} into {current}?",
                             "If there are conflicts, the merge is aborted and nothing changes.",
                             [("Merge", ButtonRole.AcceptRole)], default="Merge") == "Merge":
            self._session.merge(name)

    def rebase(self, onto: str) -> None:
        current = self._current()

        if self._prompts.confirm(self._window, "Rebase", f"Rebase {current} onto {onto}?",
                                 f"This rewrites the commits of {current} that aren't in "
                                 f"{onto}, so their hashes change. If there are conflicts, "
                                 "the rebase is aborted and nothing changes.", yes="Rebase"):
            self._session.rebase(onto)

    def _current(self) -> str:
        return self._session.head or "HEAD"
