"""The right-click menus of a branch, a remote branch, a tag and a stash (spec §5.4,
RZG-83), in one place: the Branches and Stashes panels and History's ref labels
offer the same actions, so they can't drift apart. Each action asks ``ctx.actions``;
nothing runs here.

- A branch: Open in New Window (``add_open_window``, RZG-85), Switch to, New Branch
  from, New Worktree from, Rename, Delete, the Merge / Rebase submenu and Copy Name.
  What can't apply to the current branch is disabled and says so. A window shows a
  worktree, so Open in New Window opens (or raises) the window of the worktree the
  branch is checked out in, or asks for a New Worktree on it if none has it.
- A remote branch: its checkout entry (``add_checkout``, RZG-67) and Copy Name. The
  entry makes a local branch tracking it ("Switch to New Branch x"), or switches to
  the local branch that tracks it; it is disabled for the current branch, and for a
  local branch of its name that tracks something else. Then Delete from <remote>…
  (RZG-181), disabled for the remote's default branch and while a network command
  runs, saying which.
- A tag: Delete Tag… and Copy Name.
- A stash: Open in New Window, Apply and Pop (disabled until the working tree is
  clean), and Drop….
- Ref labels (``add_labels``): a submenu per ref they stand for, in their order,
  titled as their tooltip names it. A detached HEAD's label has none.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtGui import QAction, QGuiApplication
from PySide6.QtWidgets import QMenu

from rzgit.core.ref_labels import RefKind, RefLabel
from rzgit.core.remote_branch import Checkout, RemoteBranch
from rzgit.git.git_models import Stash
from rzgit.ui.app_actions import OPEN_WINDOW_TEXT, BranchOp, StashOp, WorktreeOp
from rzgit.ui.panels.panel import PanelContext
from rzgit.ui.widgets.context_menu import menu_text

CURRENT = " (current branch)"
TAKEN = " (local branch exists)"
NETWORK_BUSY = " (a network command is running)"
NOT_CLEAN = " (commit or stash your changes first)"
COPY_NAME = "Copy Name"


class RefMenus:
    """Fills menus with a ref's actions, for the panels of ``ctx``."""

    def __init__(self, ctx: PanelContext):
        self.ctx = ctx

    def add_branch(self, menu: QMenu, name: str) -> None:
        """Branch ``name``'s actions."""
        session = self.ctx.session
        is_current = any(b.name == name and b.is_current for b in session.branches)
        current = menu_text(session.head or "HEAD")
        label = menu_text(name)
        request = self.ctx.actions.request_branch

        def add(target: QMenu, text: str, op: BranchOp, not_current: bool = False) -> None:
            blocked = not_current and is_current
            action = target.addAction(text + (CURRENT if blocked else ""))
            action.setEnabled(not blocked)
            action.triggered.connect(lambda _=False: request(op, name))

        self.add_open_window(menu, name)
        menu.addSeparator()
        add(menu, f"Switch to {label}", BranchOp.SWITCH, not_current=True)
        add(menu, f"New Branch from {label}…", BranchOp.NEW)
        worktree = menu.addAction(f"New Worktree from {label}…")
        worktree.triggered.connect(
            lambda _=False: self.ctx.actions.request_worktree(WorktreeOp.NEW, name))
        add(menu, f"Rename {label}…", BranchOp.RENAME)
        add(menu, f"Delete {label}…", BranchOp.DELETE, not_current=True)
        integrate = menu.addMenu("Merge / Rebase")
        add(integrate, f"Merge {label} into {current}…", BranchOp.MERGE, not_current=True)
        add(integrate, f"Rebase {current} onto {label}…", BranchOp.REBASE, not_current=True)
        menu.addSeparator()
        _add_copy(menu, name)

    def add_open_window(self, menu: QMenu, name: str, text: str = OPEN_WINDOW_TEXT) -> QAction:
        """The entry that shows branch ``name`` in a window of its own (RZG-85): the
        window of the worktree it's checked out in, else New Worktree on it. Disabled,
        and saying so, for the current branch: it is this window's."""
        branch = next((b for b in self.ctx.session.branches if b.name == name), None)
        current = branch is not None and branch.is_current
        action = menu.addAction(text + (CURRENT if current else ""))
        action.setEnabled(not current)
        actions = self.ctx.actions

        if branch is not None and branch.worktree is not None:
            path = branch.worktree
            action.triggered.connect(lambda _=False: actions.request_open_worktree(path))
        else:
            action.triggered.connect(
                lambda _=False: actions.request_worktree(WorktreeOp.NEW, name))

        return action

    def add_remote(self, menu: QMenu, name: str) -> None:
        """Remote branch ``name``'s actions (``origin/main``); a remote that's no longer
        configured has no checkout entry."""
        branch = RemoteBranch.of(name, self.ctx.session.remotes)

        if branch is not None:
            self.add_checkout(menu, branch)
            self.add_delete_remote(menu, branch)
            menu.addSeparator()

        _add_copy(menu, name)

    def add_delete_remote(self, menu: QMenu, branch: RemoteBranch) -> QAction:
        """"Delete from origin…" for remote ``branch``, then why it's disabled, if it is."""
        session = self.ctx.session
        reason = (f" ({branch.remote}'s default branch)" if branch.is_default(session.refs)
                  else NETWORK_BUSY if session.network is not None else "")
        action = menu.addAction(f"Delete from {menu_text(branch.remote)}…{reason}")
        action.setEnabled(not reason)
        action.triggered.connect(lambda _=False: self.ctx.actions.request_delete_remote(branch))
        return action

    def add_checkout(self, menu: QMenu, branch: RemoteBranch, text: str | None = None) -> QAction:
        """The entry that checks out remote ``branch``: ``text``, by default
        "Switch to New Branch x" or "Switch to x", then why it's disabled, if it is."""
        how = branch.checkout(self.ctx.session.branches)
        actions = self.ctx.actions

        if text is None:
            new = how in (Checkout.NEW, Checkout.TAKEN)
            text = f"Switch to {'New Branch ' if new else ''}{branch.name}"

        action = menu.addAction(menu_text(text) + {Checkout.CURRENT: CURRENT,
                                                   Checkout.TAKEN: TAKEN}.get(how, ""))
        action.setEnabled(how in (Checkout.NEW, Checkout.LOCAL))

        if how is Checkout.NEW:
            action.triggered.connect(lambda _=False: actions.request_check_out_remote(branch))
        elif how is Checkout.LOCAL:
            action.triggered.connect(
                lambda _=False: actions.request_branch(BranchOp.SWITCH, branch.name))

        return action

    def add_tag(self, menu: QMenu, name: str) -> None:
        """Tag ``name``'s actions."""
        delete = menu.addAction(f"Delete Tag {menu_text(name)}…")
        delete.triggered.connect(lambda _=False: self.ctx.actions.request_delete_tag(name))
        menu.addSeparator()
        _add_copy(menu, name)

    def add_stash(self, menu: QMenu, stash: Stash) -> None:
        """``stash``'s actions."""
        clean = not self.ctx.session.status
        actions = self.ctx.actions

        def add(text: str, op: StashOp, needs_clean: bool) -> None:
            blocked = needs_clean and not clean
            action = menu.addAction(text + (NOT_CLEAN if blocked else ""))
            action.setEnabled(not blocked)
            action.triggered.connect(lambda _=False: actions.request_stash(op, stash))

        menu.addAction(OPEN_WINDOW_TEXT).triggered.connect(
            lambda _=False: actions.request_open_commit(stash))
        menu.addSeparator()
        add("Apply", StashOp.APPLY, needs_clean=True)
        add("Pop", StashOp.POP, needs_clean=True)
        menu.addSeparator()
        add("Drop…", StashOp.DROP, needs_clean=False)

    def add_labels(self, menu: QMenu, labels: Sequence[RefLabel]) -> None:
        """A submenu for each ref ``labels`` stand for, in their order, after a
        separator if ``menu`` has entries already."""
        stashes = {s.ref: s for s in self.ctx.session.stashes}
        separate = not menu.isEmpty()

        def submenu(title: str) -> QMenu:
            nonlocal separate

            if separate:
                menu.addSeparator()
                separate = False

            return menu.addMenu(menu_text(title))

        for label in labels:
            if label.kind is RefKind.BRANCH:
                branch, *remotes = label.names
                self.add_branch(submenu(f"Branch {branch}"), branch)

                for remote in remotes:
                    self.add_remote(submenu(f"Remote branch {remote}"), remote)
            elif label.kind is RefKind.REMOTE:
                self.add_remote(submenu(f"Remote branch {label.text}"), label.text)
            elif label.kind is RefKind.TAG:
                self.add_tag(submenu(f"Tag {label.text}"), label.text)
            elif label.kind is RefKind.STASH and (stash := stashes.get(label.text)) is not None:
                self.add_stash(submenu(f"Stash {label.text}"), stash)


def _add_copy(menu: QMenu, name: str) -> None:
    menu.addAction(COPY_NAME).triggered.connect(
        lambda _=False: QGuiApplication.clipboard().setText(name))
