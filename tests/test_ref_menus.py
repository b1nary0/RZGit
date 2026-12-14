"""The menus of a branch, a remote branch, a tag and a stash, in History's row menu
(spec §5.4, RZG-83; the Branches and Stashes panels' own menus are tested there)."""

import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from rzgit.ui.app_actions import OPEN_COMMIT_TEXT, StashOp
from rzgit.ui.panels.history_panel import HistoryPanel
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
            OPEN_COMMIT_TEXT, "---", "Branch main", "Remote branch origin/main",
            "Branch feature", "Tag v1&&2", "Stash stash@{0}"])

    def test_a_commit_without_labels_has_only_open(self):
        self.assertEqual(entries(self.panel.menu_for(self.first)), [(OPEN_COMMIT_TEXT, True)])

    def test_a_branch_has_the_branches_panel_s_menu(self):
        main = entries(submenu(self.menu, "Branch main"))
        self.assertEqual(main[0], ("Switch to main (current branch)", False))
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
            ("Switch to New Branch main (local branch exists)", False), "---",
            ("Copy Name", True)])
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
        self.assertEqual(entries(stash), [(OPEN_COMMIT_TEXT, True), "---", ("Apply", True),
                                          ("Pop", True), "---", ("Drop…", True)])
        seen, opened = [], []
        self.ctx.actions.stash_requested.connect(lambda op, s: seen.append((op, s.message)))
        self.ctx.actions.open_commit_requested.connect(lambda c: opened.append(c.sha))
        trigger(stash, "Drop…")
        trigger(stash, OPEN_COMMIT_TEXT)
        self.assertEqual(seen, [(StashOp.DROP, "wip")])
        self.assertEqual(opened, [self.ctx.session.stashes[0].sha])

    def test_a_detached_head_s_label_has_no_submenu(self):
        git(self.repo, "switch", "-q", "--detach", self.first.sha)
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        first = next(c for c in self.ctx.session.history if c.sha == self.first.sha)
        self.assertEqual(entries(self.panel.menu_for(first)), [(OPEN_COMMIT_TEXT, True)])
