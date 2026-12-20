"""The menus of a branch, a remote branch, a tag and a stash, in History's row menu
(spec §5.4, RZG-83; the Branches and Stashes panels' own menus are tested there)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtWidgets import QApplication, QMenu

from rzgit.ui.app_actions import OPEN_WINDOW_TEXT, StashOp, WorktreeOp
from rzgit.ui.panels.history_panel import HistoryPanel
from rzgit.ui.panels.ref_menus import RefMenus
from tests.support import commit_file, git, make_panel_context, make_repo, qt_app, wait_idle

TAG = "v1&2"  # "&" is a shortcut mark in menu text


def entries(menu):
    """[(text, enabled)], a submenu as (title, [its entries])."""
    result = []

    for action in menu.actions():
        if action.isSeparator():
            result.append("---")
        elif action.menu() is not None:
            result.append((action.text(), entries(action.menu())))
        else:
            result.append((action.text(), action.isEnabled()))

    return result


def submenu(menu, title):
    return next(a.menu() for a in menu.actions() if a.text() == title)


def trigger(menu, text):
    next(a for a in menu.actions() if a.text() == text).trigger()


class HistoryRefMenuTests(unittest.TestCase):
    """HEAD's commit has ``main ⇄ origin``, ``feature``, a tag and a stash."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.repo, "a.txt", "1", "first")
        commit_file(self.repo, "a.txt", "2", "second")
        git(self.repo, "branch", "feature")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "tag", TAG)
        (self.repo / "a.txt").write_text("3")
        git(self.repo, "stash", "push", "-q", "-m", "wip")
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.second, self.first = self.ctx.session.history
        self.menu = self.panel.menu_for(self.second)

    def test_a_submenu_per_ref_in_label_order(self):
        self.assertEqual([e if e == "---" else e[0] for e in entries(self.menu)], [
            OPEN_WINDOW_TEXT, "---", "Branch main", "Remote branch origin/main",
            "Branch feature", "Tag v1&&2", "Stash stash@{0}"])

    def test_a_commit_without_labels_has_only_open(self):
        self.assertEqual(entries(self.panel.menu_for(self.first)), [(OPEN_WINDOW_TEXT, True)])

    def test_a_branch_has_the_branches_panel_s_menu(self):
        main = entries(submenu(self.menu, "Branch main"))
        self.assertEqual(main[2], ("Switch to main (current branch)", False))
        self.assertEqual(main[-1], ("Copy Name", True))
        seen = []
        self.ctx.actions.branch_requested.connect(lambda op, name: seen.append(name))
        trigger(submenu(self.menu, "Branch feature"), "Switch to feature")
        self.assertEqual(seen, ["feature"])

    def test_a_remote_branch_copies_its_name(self):
        remote = submenu(self.menu, "Remote branch origin/main")
        self.assertEqual(entries(remote), [("Copy Name", True)])
        trigger(remote, "Copy Name")
        self.assertEqual(QApplication.clipboard().text(), "origin/main")

    def test_a_configured_remote_s_branch_is_checked_out_first(self):
        git(self.repo, "remote", "add", "origin", "https://example.invalid/x.git")
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        git(self.repo, "update-ref", "refs/remotes/origin/new", "HEAD")
        git(self.repo, "config", "branch.feature.remote", "origin")
        git(self.repo, "config", "branch.feature.merge", "refs/heads/feature")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        menu = self.panel.menu_for(self.second)
        self.assertEqual(entries(submenu(menu, "Remote branch origin/main")), [
            ("Switch to New Branch main (local branch exists)", False),
            ("Delete from origin…", True), "---", ("Copy Name", True)])
        self.assertEqual(entries(submenu(menu, "Remote branch origin/feature"))[0],
                         ("Switch to feature", True))
        new = submenu(menu, "Remote branch origin/new")
        self.assertEqual(entries(new)[0], ("Switch to New Branch new", True))
        seen, switched = [], []
        self.ctx.actions.remote_checkout_requested.connect(lambda b: seen.append(b.short))
        self.ctx.actions.branch_requested.connect(lambda op, name: switched.append(name))
        trigger(new, "Switch to New Branch new")
        trigger(submenu(menu, "Remote branch origin/feature"), "Switch to feature")
        self.assertEqual((seen, switched), (["origin/new"], ["feature"]))

    def test_a_remote_branch_is_deleted_from_its_remote_but_not_the_default(self):  # RZG-181
        git(self.repo, "remote", "add", "origin", "https://example.invalid/x.git")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "update-ref", "refs/remotes/origin/old", "HEAD")
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        menu = self.panel.menu_for(self.second)
        self.assertIn(("Delete from origin… (origin's default branch)", False),
                      entries(submenu(menu, "Remote branch origin/main")))
        old = submenu(menu, "Remote branch origin/old")
        self.assertIn(("Delete from origin…", True), entries(old))
        seen = []
        self.ctx.actions.remote_delete_requested.connect(lambda b: seen.append(b.short))
        trigger(old, "Delete from origin…")
        self.assertEqual(seen, ["origin/old"])

        with mock.patch.object(type(self.ctx.session), "network", new_callable=mock.PropertyMock,
                               return_value=object()):
            menu = self.panel.menu_for(self.second)

        self.assertIn(("Delete from origin… (a network command is running)", False),
                      entries(submenu(menu, "Remote branch origin/old")))

    def test_a_tag_is_deleted_or_its_name_copied(self):
        tag = submenu(self.menu, "Tag v1&&2")
        self.assertEqual(entries(tag), [("Delete Tag v1&&2…", True), "---", ("Copy Name", True)])
        deleted = []
        self.ctx.actions.tag_delete_requested.connect(deleted.append)
        trigger(tag, "Delete Tag v1&&2…")
        self.assertEqual(deleted, [TAG])
        trigger(tag, "Copy Name")
        self.assertEqual(QApplication.clipboard().text(), TAG)

    def test_a_stash_has_the_stashes_panel_s_menu(self):
        stash = submenu(self.menu, "Stash stash@{0}")
        self.assertEqual(entries(stash), [(OPEN_WINDOW_TEXT, True), "---", ("Apply", True),
                                          ("Pop", True), "---", ("Drop…", True)])
        seen, opened = [], []
        self.ctx.actions.stash_requested.connect(lambda op, s: seen.append((op, s.message)))
        self.ctx.actions.open_commit_requested.connect(lambda c: opened.append(c.sha))
        trigger(stash, "Drop…")
        trigger(stash, OPEN_WINDOW_TEXT)
        self.assertEqual(seen, [(StashOp.DROP, "wip")])
        self.assertEqual(opened, [self.ctx.session.stashes[0].sha])

    def test_a_detached_head_s_label_has_no_submenu(self):
        git(self.repo, "switch", "-q", "--detach", self.first.sha)
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        first = next(c for c in self.ctx.session.history if c.sha == self.first.sha)
        self.assertEqual(entries(self.panel.menu_for(first)), [(OPEN_WINDOW_TEXT, True)])


class OpenBranchWindowTests(unittest.TestCase):
    """A branch's Open in New Window (RZG-85): a window shows a worktree. ``main`` is
    current, ``feature`` is checked out in a linked worktree, ``free`` in none."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.repo, "a.txt", "1", "first")
        git(self.repo, "branch", "free")
        self.linked = Path(self._tmp.name) / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "feature", str(self.linked))
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.menus = RefMenus(self.ctx)
        self.opened, self.asked = [], []
        self.ctx.actions.open_worktree_requested.connect(self.opened.append)
        self.ctx.actions.worktree_requested.connect(
            lambda op, target: self.asked.append((op, target)))

    def entry(self, name):
        menu = QMenu()
        self.addCleanup(menu.deleteLater)
        return self.menus.add_open_window(menu, name)

    def test_each_branch_knows_its_worktree(self):
        worktrees = {b.name: b.worktree for b in self.ctx.session.branches}
        self.assertEqual(Path(worktrees["main"]).resolve(), self.repo.resolve())
        self.assertEqual(Path(worktrees["feature"]).resolve(), self.linked.resolve())
        self.assertIsNone(worktrees["free"])

    def test_the_current_branch_is_this_window_s(self):
        action = self.entry("main")
        self.assertEqual((action.text(), action.isEnabled()),
                         ("Open in &New Window (current branch)", False))

    def test_a_branch_in_a_worktree_opens_its_window(self):
        action = self.entry("feature")
        self.assertEqual((action.text(), action.isEnabled()), ("Open in &New Window", True))
        action.trigger()
        self.assertEqual([Path(p).resolve() for p in self.opened], [self.linked.resolve()])
        self.assertEqual(self.asked, [])

    def test_a_branch_in_no_worktree_asks_for_one_on_it(self):
        self.entry("free").trigger()
        self.assertEqual(self.asked, [(WorktreeOp.NEW, "free")])
        self.assertEqual(self.opened, [])

    def test_in_a_linked_worktree_the_main_one_s_branch_opens_its_window(self):
        self.ctx.session.open(self.linked)
        wait_idle(self.ctx.session)
        self.assertFalse(self.entry("feature").isEnabled())  # this window's now
        self.entry("main").trigger()
        self.assertEqual([Path(p).resolve() for p in self.opened], [self.repo.resolve()])
