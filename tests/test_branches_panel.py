import tempfile
import unittest
from pathlib import Path
from unittest import mock

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QMenu

from rzgit.core.sort_options import SortOrder
from rzgit.ui.app_actions import BranchOp, WorktreeOp
from rzgit.ui.panels.branches_panel import BranchesPanel
from tests.support import (commit_file, git, make_panel_context, make_repo, not_on_windows, qt_app,
                           wait_idle)


class BranchesPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        self.ctx = make_panel_context(self)
        self.panel = BranchesPanel(self.ctx)
        self.list = self.panel.item_view

    def tearDown(self):
        self.ctx.session.shutdown()
        self._tmp.cleanup()

    def rows(self):
        return [self.list.topLevelItem(i).text(0) for i in range(self.list.topLevelItemCount())]

    def tree(self):
        """[(heading, [its rows])], or a row's text when it is at the top."""
        result = []

        for i in range(self.list.topLevelItemCount()):
            top = self.list.topLevelItem(i)

            if top.childCount():
                result.append((top.text(0), [top.child(j).text(0)
                                             for j in range(top.childCount())]))
            else:
                result.append(top.text(0))

        return result

    def test_empty_state(self):
        self.assertEqual(self.rows(), [])

    def test_fresh_repo_shows_placeholder(self):
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.assertEqual(self.rows(), ["main (no commits)"])

    def test_a_switch_renders_once(self):
        # RZG-149: the branches and HEAD both change, in one job_applied.
        commit_file(self.repo, "a.txt", "1", "first")
        git(self.repo, "branch", "feature")
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)

        with mock.patch.object(self.panel, "_render", wraps=self.panel._render) as render:
            self.ctx.session.switch_branch("feature")
            wait_idle(self.ctx.session)

        self.assertEqual(render.call_count, 1)
        bold = [self.list.topLevelItem(i).text(0) for i in range(self.list.topLevelItemCount())
                if self.list.topLevelItem(i).font(0).bold()]
        self.assertEqual(bold, ["feature"])
        (self.repo / "a.txt").write_text("changed")  # only the status changes

        with mock.patch.object(self.panel, "_render", wraps=self.panel._render) as render:
            self.ctx.session.refresh()
            wait_idle(self.ctx.session)

        self.assertEqual(render.call_count, 0)

    def test_a_detached_head_that_moves_renders_its_sha(self):
        commit_file(self.repo, "a.txt", "1", "first")
        commit_file(self.repo, "a.txt", "2", "second")
        git(self.repo, "switch", "-q", "--detach", "HEAD~1")
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        git(self.repo, "switch", "-q", "--detach", "main")  # only HEAD's sha changes
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        sha = git(self.repo, "rev-parse", "--short", "HEAD").strip()
        self.assertIn(sha, self.rows()[0])

    def test_lists_branches_with_current_in_bold(self):
        commit_file(self.repo, "a.txt", "1", "first")
        git(self.repo, "branch", "feature")
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.assertEqual(self.rows(), ["main", "feature"])  # the current branch first (RZG-99)
        bold = {self.list.topLevelItem(i).text(0): self.list.topLevelItem(i).font(0).bold()
                for i in range(2)}
        self.assertEqual(bold, {"feature": False, "main": True})

    def commit_dated(self, name: str, when: str) -> None:
        (self.repo / f"{name}.txt").write_text(name)
        git(self.repo, "add", f"{name}.txt")
        git(self.repo, "commit", "-q", "-m", name, env={"GIT_COMMITTER_DATE": when})

    def test_sort_by_name_or_last_commit(self):
        """RZG-43: newest first; the selection stays."""
        self.commit_dated("first", "2026-01-01T00:00:00+00:00")
        git(self.repo, "branch", "old")
        self.commit_dated("second", "2026-03-01T00:00:00+00:00")
        git(self.repo, "switch", "-q", "-c", "zed")
        self.commit_dated("third", "2026-02-01T00:00:00+00:00")
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "reset", "-q", "--hard", "HEAD")
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.assertEqual(self.rows(), ["main", "old", "zed"])
        self.list.setCurrentItem(self.item("old"))
        self.panel.sort.choose("last_commit")
        self.assertEqual(self.rows(), ["main", "zed", "old"])  # Mar, Feb, Jan
        self.assertEqual(self.list.currentItem().text(0), "old")
        self.panel.sort.set_reversed(True)
        self.assertEqual(self.rows(), ["main", "old", "zed"])  # the current branch stays first
        self.assertTrue(self.list.topLevelItem(0).font(0).bold())  # and bold
        self.assertEqual(self.ctx.sorts.order("branches").key, "last_commit")

    def test_selection_survives_refresh(self):
        commit_file(self.repo, "a.txt", "1", "first")
        git(self.repo, "branch", "feature")
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.list.setCurrentItem(self.item("feature"))
        git(self.repo, "branch", "another")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        self.assertEqual(self.rows(), ["main", "another", "feature"])
        self.assertEqual(self.list.currentItem().text(0), "feature")

    # ---- Group By (RZG-53) -------------------------------------------------

    def test_header_menu_is_group_by_then_sort_by(self):
        self.assertEqual(self.panel.header_actions, (self.panel.sort.group_menu.menuAction(),
                                                     self.panel.sort.menuAction()))
        self.assertEqual([a.text() for a in self.panel.sort.group_menu.actions()
                          if not a.isSeparator()], ["&None", "Prefix", "Merged"])

    @not_on_windows("Fix/c and fix/b are one folder of refs there")
    def test_group_by_prefix_puts_others_last(self):
        self.open_with_branches("fix/b", "feature/x", "feature/a", "zed", "Fix/c")
        self.panel.sort.set_group("prefix")
        self.assertEqual(self.tree(), [
            "main",  # the current branch, above the groups and in none (RZG-99)
            ("feature/ (2)", ["feature/a", "feature/x"]),
            ("Fix/ (1)", ["Fix/c"]),
            ("fix/ (1)", ["fix/b"]),
            ("Other (1)", ["zed"]),
        ])
        self.assertTrue(self.list.isHeaderHidden())
        self.assertTrue(self.list.rootIsDecorated())
        self.assertEqual(self.ctx.sorts.order("branches").group, "prefix")
        self.panel.sort.set_group(None)
        self.assertEqual(self.rows(), ["main", "Fix/c", "feature/a", "feature/x", "fix/b", "zed"])
        self.assertFalse(self.list.rootIsDecorated())

    def test_group_by_merged_sorts_inside_each_group(self):
        commit_file(self.repo, "a.txt", "1", "first")
        git(self.repo, "branch", "done")
        git(self.repo, "switch", "-q", "-c", "ahead")
        commit_file(self.repo, "b.txt", "2", "second")
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "branch", "also")
        git(self.repo, "switch", "-q", "also")
        commit_file(self.repo, "c.txt", "3", "third")
        git(self.repo, "switch", "-q", "main")
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.panel.sort.set_group("merged")
        self.assertEqual(self.tree(), ["main", ("Not merged (2)", ["ahead", "also"]),
                                       ("Merged (1)", ["done"])])
        self.panel.sort.set_reversed(True)  # only inside the groups
        self.assertEqual(self.tree(), ["main", ("Not merged (2)", ["also", "ahead"]),
                                       ("Merged (1)", ["done"])])
        self.assertEqual(self.panel.sort.order.group, "merged")  # the sort kept the grouping

    def test_headings_fold_and_stay_folded_through_refresh(self):
        self.open_with_branches("feature/x", "zed")
        self.panel.sort.set_group("prefix")
        heading = self.list.topLevelItem(1)  # below the current branch
        self.assertTrue(heading.isExpanded())
        heading.setExpanded(False)
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        self.assertFalse(self.list.topLevelItem(1).isExpanded())
        self.assertTrue(self.list.topLevelItem(2).isExpanded())
        self.ctx.session.open(self.repo)  # another repository: open again
        wait_idle(self.ctx.session)
        self.assertTrue(self.list.topLevelItem(1).isExpanded())

    def test_headings_are_not_selected_or_given_a_menu(self):
        self.open_with_branches("feature/x", "zed")
        self.panel.sort.set_group("prefix")
        self.list.setCurrentItem(self.item("feature/x"))
        heading = self.list.topLevelItem(2)  # Other, after main and feature/
        self.assertFalse(heading.flags() & Qt.ItemFlag.ItemIsSelectable)
        rect = self.list.visualItemRect(heading)

        with mock.patch.object(self.panel, "menu_for") as menu_for:
            self.list.customContextMenuRequested.emit(rect.center())

        menu_for.assert_not_called()
        seen = self.requests()
        self.list.itemDoubleClicked.emit(heading, 0)
        self.assertEqual(seen, [])
        # Down from feature/x skips the Other heading, to zed; up skips feature/, to main.
        self.list.setFocus()
        key = lambda k: QApplication.sendEvent(
            self.list, QKeyEvent(QKeyEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier))
        key(Qt.Key.Key_Down)
        self.assertEqual(self.list.currentItem().text(0), "zed")
        key(Qt.Key.Key_Up)
        self.assertEqual(self.list.currentItem().text(0), "feature/x")
        key(Qt.Key.Key_Up)
        self.assertEqual(self.list.currentItem().text(0), "main")

    def test_grouping_is_read_when_built(self):
        self.ctx.sorts.set_order("branches", SortOrder("name", group="prefix"))
        panel = BranchesPanel(self.ctx)
        self.open_with_branches("feature/x")
        self.assertEqual(panel.item_view.topLevelItem(1).text(0), "feature/ (1)")  # after main
        self.assertTrue(panel.sort.group_menu.actions()[2].isChecked())  # None, ---, Prefix

    # ---- the current branch first (RZG-99) ------------------------------------

    def every_order(self):
        """Each sort order, reversed or not, with each grouping or none."""
        for group in (None, "prefix", "merged"):
            for key in ("name", "last_commit"):
                for reverse in (False, True):
                    self.panel.sort.set_group(group)
                    self.panel.sort.choose(key)
                    self.panel.sort.set_reversed(reverse)
                    yield (group, key, reverse)

    def texts(self):
        """Every row's text that isn't a heading, in tree order."""
        return [item.text(0) for item in self.list.rows()]

    def test_the_current_branch_is_first_once_in_every_order(self):
        self.open_with_branches("aa/x", "feature/x", "zed")
        git(self.repo, "switch", "-q", "feature/x")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)

        for case in self.every_order():
            self.assertEqual(self.list.topLevelItem(0).text(0), "feature/x", case)
            self.assertTrue(self.list.topLevelItem(0).font(0).bold(), case)
            self.assertEqual(self.texts().count("feature/x"), 1, case)
            self.assertEqual(sorted(self.texts()), ["aa/x", "feature/x", "main", "zed"], case)

        self.panel.sort.set_group("prefix")
        self.panel.sort.choose("name")
        self.assertEqual(self.tree(), ["feature/x", ("aa/ (1)", ["aa/x"]),
                                       ("Other (2)", ["main", "zed"])])  # no empty feature/

    def test_the_pinned_branch_selects_and_has_its_menu(self):
        self.open_with_branches("feature/x", "zed")
        self.panel.sort.set_group("prefix")
        pinned = self.list.topLevelItem(0)
        self.list.setCurrentItem(pinned)
        self.panel.sort.choose("last_commit")
        self.assertEqual(self.list.currentItem().text(0), "main")  # kept through a re-sort
        rect = self.list.visualItemRect(self.list.topLevelItem(0))

        with mock.patch.object(self.panel, "menu_for") as menu_for:
            self.list.customContextMenuRequested.emit(rect.center())

        menu_for.assert_called_once_with("main")
        seen = self.requests()
        self.list.itemDoubleClicked.emit(self.list.topLevelItem(0), 0)
        self.assertEqual(seen, [])  # the current branch: nothing to switch to

    def test_a_detached_head_is_first_in_every_order(self):
        self.open_with_branches("feature/x", "zed")
        git(self.repo, "switch", "-q", "--detach")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        sha = git(self.repo, "rev-parse", "HEAD").strip()

        for case in self.every_order():
            first = self.list.topLevelItem(0)
            self.assertEqual(first.text(0), f"HEAD (detached at {sha[:8]})", case)
            self.assertTrue(first.font(0).bold(), case)
            self.assertEqual(sorted(self.texts()[1:]), ["feature/x", "main", "zed"], case)
            self.assertFalse(any(item.font(0).bold() for item in self.list.rows()[1:]), case)

        # No menu, and a double-click does nothing.
        self.panel.sort.set_group(None)
        rect = self.list.visualItemRect(self.list.topLevelItem(0))

        with mock.patch.object(self.panel, "menu_for") as menu_for:
            self.list.customContextMenuRequested.emit(rect.center())

        menu_for.assert_not_called()
        seen = self.requests()
        self.list.itemDoubleClicked.emit(self.list.topLevelItem(0), 0)
        self.assertEqual(seen, [])
        # A commit while detached: the row shows the new sha.
        commit_file(self.repo, "b.txt", "2", "second")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.assertEqual(self.list.topLevelItem(0).text(0), f"HEAD (detached at {sha[:8]})")
        # Back on a branch: the branch is first again.
        git(self.repo, "switch", "-q", "zed")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        self.assertEqual(self.rows(), ["zed", "feature/x", "main"])

    def test_selection_is_kept_through_regrouping(self):
        self.open_with_branches("feature/x", "zed")
        self.list.setCurrentItem(self.item("zed"))
        self.panel.sort.set_group("prefix")
        self.assertEqual(self.list.currentItem().text(0), "zed")
        self.panel.sort.set_group(None)
        self.assertEqual(self.list.currentItem().text(0), "zed")


    # ---- operations (spec §5.4) ------------------------------------------

    def open_with_branches(self, *names):
        commit_file(self.repo, "a.txt", "1", "first")

        for name in names:
            git(self.repo, "branch", name)

        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)

    def item(self, text):
        return next(i for i in self.list.rows() if i.text(0) == text)

    def entries(self, menu):
        """[(text, enabled)], a submenu as (title, [its entries])."""
        result = []

        for action in menu.actions():
            if action.isSeparator():
                result.append("---")
            elif action.menu() is not None:
                result.append((action.text(), self.entries(action.menu())))
            else:
                result.append((action.text(), action.isEnabled()))

        return result

    def requests(self):
        seen = []
        self.ctx.actions.branch_requested.connect(lambda op, name: seen.append((op, name)))
        return seen

    def test_double_click_asks_to_switch_except_on_the_current_branch(self):
        self.open_with_branches("feature")
        seen = self.requests()
        self.list.itemDoubleClicked.emit(self.item("main"), 0)
        self.assertEqual(seen, [])
        self.list.itemDoubleClicked.emit(self.item("feature"), 0)
        self.assertEqual(seen, [(BranchOp.SWITCH, "feature")])

    def test_double_click_on_a_fresh_repo_s_row_does_nothing(self):
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        seen = self.requests()
        self.list.itemDoubleClicked.emit(self.list.topLevelItem(0), 0)
        self.assertEqual(seen, [])

    def test_menu_of_another_branch(self):
        self.open_with_branches("feature")
        self.assertEqual(self.entries(self.panel.menu_for("feature")), [
            ("Open in &New Window", True),
            "---",
            ("Switch to feature", True),
            ("New Branch from feature…", True),
            ("New Worktree from feature…", True),
            ("Rename feature…", True),
            ("Delete feature…", True),
            ("Merge / Rebase", [("Merge feature into main…", True),
                                ("Rebase main onto feature…", True)]),
            "---",
            ("Copy Name", True),
        ])

    def test_menu_of_the_current_branch_disables_what_does_not_apply(self):
        self.open_with_branches("feature")
        self.assertEqual(self.entries(self.panel.menu_for("main")), [
            ("Open in &New Window (current branch)", False),
            "---",
            ("Switch to main (current branch)", False),
            ("New Branch from main…", True),
            ("New Worktree from main…", True),
            ("Rename main…", True),
            ("Delete main… (current branch)", False),
            ("Merge / Rebase", [("Merge main into main… (current branch)", False),
                                ("Rebase main onto main… (current branch)", False)]),
            "---",
            ("Copy Name", True),
        ])

    def test_menu_entries_request_their_operation(self):
        self.open_with_branches("feature")
        seen = self.requests()
        menu = self.panel.menu_for("feature")
        actions = [a for a in menu.actions() if not a.isSeparator()]
        submenu = next(a.menu() for a in actions if a.menu() is not None)
        worktree_seen = []
        self.ctx.actions.worktree_requested.connect(
            lambda op, target: worktree_seen.append((op, target)))

        for action in [*actions[:6], *submenu.actions()]:
            action.trigger()

        self.assertEqual(seen, [(op, "feature") for op in (
            BranchOp.SWITCH, BranchOp.NEW, BranchOp.RENAME, BranchOp.DELETE,
            BranchOp.MERGE, BranchOp.REBASE)])
        # Open in New Window, with no worktree on X, and New Worktree from X… both ask
        # for a worktree on X (spec §5.4, RZG-85).
        self.assertEqual(worktree_seen, [(WorktreeOp.NEW, "feature")] * 2)

    def test_copy_name(self):
        self.open_with_branches("feature/x")
        menu = self.panel.menu_for("feature/x")
        next(a for a in menu.actions() if a.text() == "Copy Name").trigger()
        self.assertEqual(QApplication.clipboard().text(), "feature/x")

    def test_detached_head_is_named_head_and_every_branch_applies(self):
        self.open_with_branches("feature")
        git(self.repo, "switch", "-q", "--detach")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        entries = self.entries(self.panel.menu_for("main"))
        self.assertEqual(entries[7], ("Merge / Rebase", [("Merge main into HEAD…", True),
                                                         ("Rebase HEAD onto main…", True)]))
        self.assertTrue(entries[0][1])  # Open in New Window: no branch is current
        self.assertTrue(entries[2][1])

    def test_an_ampersand_in_a_name_is_shown_not_a_shortcut(self):
        self.open_with_branches("a&b")
        self.assertEqual(self.panel.menu_for("a&b").actions()[2].text(), "Switch to a&&b")

    def test_a_right_click_menu_is_freed_after_it_closes(self):
        # Not kept on the panel until it goes (spec §5.2, RZG-134).
        self.open_with_branches("feature")
        before = set(self.panel.findChildren(QMenu))
        shown = []

        def close():
            menu = next(m for m in self.panel.findChildren(QMenu) if m not in before)
            shown.append(menu)
            menu.close()

        QTimer.singleShot(0, close)
        self.list.customContextMenuRequested.emit(self.list.visualItemRect(self.item("feature")).center())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(len(shown), 1)
        self.assertFalse(shiboken6.isValid(shown[0]))
        self.assertEqual(set(self.panel.findChildren(QMenu)), before)

    def test_right_click_on_empty_space_shows_no_menu(self):
        self.open_with_branches("feature")

        with mock.patch.object(self.panel, "menu_for") as menu_for:
            self.list.customContextMenuRequested.emit(self.list.viewport().rect().bottomLeft())

        menu_for.assert_not_called()
