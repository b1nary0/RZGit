"""The confirmations and name boxes of branch and tag operations (spec §8).

The Branches panel and History ask ``actions.request_branch(op, name)``, History
``actions.request_delete_tag(name)``, the branch button and History
``actions.request_check_out_remote(branch)``; BranchDialogs asks the user, then calls
the session. MainWindow makes it, to stay thin.

**Switching** (RZG-180): a branch checked out in another worktree can't be switched to
here, so the box says where it is and offers to open that worktree's window. With no
changes, it asks only whether to switch. With changes, it first asks the session
whether git would carry them (``check_switch``, a dry run), then asks: when git can,
Bring Changes is the default and the box says so; when it can't, the box lists the
files in the way, Bring Changes is disabled and Stash and Switch is the default.
Stash and Switch stashes every change, new files too, and leaves the stash for later.

**Deleting** (RZG-181): a branch whose upstream is on a remote and still there gets a
checkbox, unticked, to delete that copy too (not its remote's default branch); the
session deletes it once the local delete has succeeded. An upstream that's gone is
named as gone. An unmerged branch's second box says where its commits are: still on
the upstream that's kept, or lost here and on the remote. **Delete from <remote>…**
asks first and names the local branches that track it, which stay.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget

from rzgit.core.git_commands import GitCommand, stash_message
from rzgit.core.remote_branch import RemoteBranch
from rzgit.core.repo_session import RepoSession
from rzgit.git.git_models import Branch, SwitchCheck
from rzgit.ui.app_actions import AppActions, BranchOp
from rzgit.ui.display_text import count_phrase
from rzgit.ui.widgets.message_box import ButtonRole, Prompts

STASH, BRING, OPEN_WINDOW = "Stash and Switch", "Bring Changes", "Open in New Window"
FILES_LISTED = 10  # files in the way named in the box; then how many more


class _Asked:
    """A switch waiting for its dry run (``check_switch``): what to ask, and the
    switch to run with the answer (``stash``)."""

    def __init__(self, name: str, text: str, info: str, run: Callable[[bool], object]):
        self.name, self.text, self.info, self.run = name, text, info, run


class BranchDialogs(QObject):
    def __init__(self, window: QWidget, session: RepoSession, actions: AppActions,
                 prompts: Prompts):
        super().__init__(window)
        self._window, self._session, self._prompts = window, session, prompts
        self._actions = actions
        self._checking: dict[GitCommand, _Asked] = {}  # switches waiting for their dry run
        session.switch_checked.connect(self._on_checked)
        session.command_finished.connect(self._on_finished)
        actions.branch_requested.connect(self.handle)
        actions.tag_delete_requested.connect(self.delete_tag)
        actions.remote_checkout_requested.connect(self.check_out_remote)
        actions.remote_delete_requested.connect(self.delete_remote)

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
        if self._checked_out_elsewhere(name):
            return

        self._ask_switch(_Asked(name, f"Switch to {name}?", "",
                                lambda stash: self._session.switch_branch(name, stash=stash)))

    def check_out_remote(self, branch: RemoteBranch) -> None:
        self._ask_switch(_Asked(branch.name, f"Switch to a new branch {branch.name}?",
                                f"It tracks {branch.short}.",
                                lambda stash: self._session.check_out_remote(branch, stash=stash)),
                         track=branch.ref)

    def _checked_out_elsewhere(self, name: str) -> bool:
        """If branch ``name`` is checked out in another worktree, git won't switch to it
        here: say where, offer that worktree's window, and return True."""
        branch = next((b for b in self._session.branches if b.name == name), None)

        if branch is None or branch.worktree is None or branch.is_current:
            return False

        path = branch.worktree

        if self._prompts.ask(
                self._window, "Switch Branch", f"{name} is checked out in another worktree.",
                f"git can't switch to it here while it's checked out in {path}. "
                f"{OPEN_WINDOW} shows that worktree in its window.",
                [(OPEN_WINDOW, ButtonRole.AcceptRole)], default=OPEN_WINDOW) == OPEN_WINDOW:
            self._actions.request_open_worktree(path)

        return True

    def _ask_switch(self, asked: _Asked, track: str = "") -> None:
        """With no changes, ask whether to switch. With changes, ask the session
        whether git would carry them first; ``_on_checked`` asks the rest."""
        if self._session.status:
            command = self._session.check_switch(asked.name, track)

            if command is not None:
                self._checking[command] = asked

            return

        if self._prompts.ask(self._window, "Switch Branch", asked.text, asked.info,
                             [("Switch", ButtonRole.AcceptRole)], default="Switch") == "Switch":
            asked.run(False)

    def _on_checked(self, command: GitCommand, check: SwitchCheck) -> None:
        asked = self._checking.pop(command, None)

        if asked is None:
            return  # another window's, or one dropped

        name = asked.name
        files = count_phrase(len(self._session.status), "changed file", "changed files")
        stash = (f"{STASH} puts all of them in a stash named “{stash_message(name)}”; "
                 "get them back later from the Stashes panel.")

        disabled: tuple[str, ...]

        if check.blocked:
            body = (f"git can't take them to {name}: these differ there, so they're in "
                    f"the way:\n\n{_listed(check)}\n\n{stash} {BRING} isn't possible "
                    "while they're in the way.")
            buttons, default, disabled = [STASH, BRING], STASH, (BRING,)
        else:
            body = (f"git can take them to {name} as they are: none of them differ there."
                    f"\n\n{BRING} switches and keeps them in your working tree. {stash}")
            buttons, default, disabled = [BRING, STASH], BRING, ()

        choice = self._prompts.ask(
            self._window, "Switch Branch", asked.text,
            (f"{asked.info}\n\n" if asked.info else "")
            + f"You have uncommitted changes ({files}, counting new ones). {body}",
            [(b, ButtonRole.AcceptRole) for b in buttons], default=default, disabled=disabled)

        if choice in (STASH, BRING):
            asked.run(choice == STASH)

    def _on_finished(self, command: GitCommand, ok: bool) -> None:
        if not ok:  # its error is shown; there is nothing to ask
            self._checking.pop(command, None)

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
        branch = next((b for b in self._session.branches if b.name == name), None)
        upstream, info = self._remote_copy(branch)
        text = f"Delete branch {name}?"

        if upstream is not None:
            yes, too = self._prompts.confirm_checked(
                self._window, "Delete Branch", text, info, yes="Delete",
                check=f"Also delete {upstream.short} on {upstream.remote}")
        else:
            yes, too = self._prompts.confirm(self._window, "Delete Branch", text, info,
                                             yes="Delete"), False

        if not yes:
            return

        remote = upstream if too else None

        if branch is not None and branch.merged:
            self._session.delete_branch(name, remote=remote)
            return

        current = self._current()

        if remote is not None:
            where = f"will be lost, here and on {remote.remote}"
        elif upstream is not None and branch is not None and branch.ahead == 0:
            where = f"are still on {upstream.short}"
        else:
            where = "will be lost"

        if self._prompts.confirm(self._window, "Delete Branch",
                                 f"{name} isn't merged into {current}.",
                                 f"Its commits that aren't in {current} {where}. "
                                 "Delete it anyway?", yes="Delete Anyway"):
            self._session.delete_branch(name, force=True, remote=remote)

    def _remote_copy(self, branch: Branch | None) -> tuple[RemoteBranch | None, str]:
        """The copy of ``branch`` its Delete box offers to delete: its upstream on a
        remote, if it's still there and isn't the remote's default branch; and what
        the box says about it otherwise."""
        if branch is None or not branch.upstream or branch.remote in (None, "."):
            return None, ""
        if branch.ahead is None:
            return None, f"Its upstream {branch.upstream} is already gone from {branch.remote}."

        upstream = RemoteBranch.of(branch.upstream, self._session.remotes)

        if upstream is None:
            return None, ""
        if upstream.is_default(self._session.refs):
            return None, (f"{upstream.short} stays: it's {upstream.remote}'s default branch.")

        return upstream, ""

    def delete_remote(self, branch: RemoteBranch) -> None:
        tracking = [b.name for b in self._session.branches if b.upstream == branch.short]
        info = f"It goes for everyone who uses {branch.remote}."

        if tracking:
            names = ", ".join(tracking)
            verbs = "tracks it and stays" if len(tracking) == 1 else "track it and stay"
            info += f" {names} {verbs} here."

        if self._prompts.confirm(self._window, "Delete Remote Branch",
                                 f"Delete {branch.name} from {branch.remote}?", info,
                                 yes=f"Delete from {branch.remote}"):
            self._session.delete_remote_branch(branch)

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


def _listed(check: SwitchCheck) -> str:
    """The files in the way, one a line, new ones marked, up to FILES_LISTED."""
    lines = [*check.tracked, *(f"{path} (new file)" for path in check.untracked)]
    more = len(lines) - FILES_LISTED

    if more > 0:
        lines = [*lines[:FILES_LISTED], f"…and {more} more"]

    return "\n".join(lines)
