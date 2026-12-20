"""One file's diff alone, in a window of its own (RZG-183, spec §8.1)."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QPoint

from rzgit.core.app_settings import AppSettings
from rzgit.core.selection import FileSelection, FileSource, Selection
from rzgit.git.git_models import Stash
from rzgit.ui.app_actions import HunkHeaders, ViewToggles
from rzgit.ui.diff_window import DEFAULT_SIZE, DiffWindow, diff_window_title
from rzgit.ui.layout.area_pane import AreaPane
from rzgit.ui.layout.layout_model import Area
from rzgit.ui.panels.diff_panel import NO_CHANGES
from tests.support import (commit_file, git, make_main_window, make_repo, qt_app, wait_idle,
                           wait_until)

UNSTAGED = FileSelection("a.txt", FileSource.WORKTREE)
STAGED = FileSelection("a.txt", FileSource.INDEX)


class DiffWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)  # last: after every window is gone
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp / "repo")
        commit_file(self.repo, "a.txt", "1\n2\n3\n", "first")
        commit_file(self.repo, "b.txt", "b\n", "second")
        (self.repo / "a.txt").write_text("1\nTWO\n3\n")
        self.settings = AppSettings(self.tmp / "settings.ini")
        self.main = make_main_window(self, self.settings)
        self.addCleanup(self.main.deleteLater)
        self.addCleanup(self.main.session.shutdown)
        self.addCleanup(self.main.close_commit_windows)  # runs first
        self.main.session.open(self.repo)
        wait_idle(self.main.session)
        self.second, self.first = self.main.session.history

    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def select(self, file, selection=None):
        selection = selection or self.main.ctx.selection
        selection.select((file,), file)
        wait_idle(self.main.session)

    def open(self, file=UNSTAGED, commit=None):
        window = self.main.open_diff_window(file, commit)
        wait_idle(self.main.session)
        return window

    def diff_panel(self, window):
        return window.layout_host.panels["diff"]

    # ---- what it shows ----------------------------------------------------------

    def test_the_button_opens_the_shown_files_diff_with_its_own_reads(self):
        actions = self.main.ctx.actions
        self.assertFalse(actions.open_diff_window.isEnabled())  # no file shown
        self.select(UNSTAGED)
        self.assertTrue(actions.open_diff_window.isEnabled())
        actions.open_diff_window.trigger()
        wait_idle(self.main.session)
        [window] = self.main.diff_windows
        self.assertIs(window.ctx.session, self.main.session)
        self.assertIsNot(window.viewer, self.main.ctx.viewer)
        self.assertEqual(window.viewer.diff_file, UNSTAGED)
        self.assertIn("TWO", "".join(line.text for hunk in window.viewer.diff.hunks
                                     for line in hunk.lines))
        self.select(FileSelection("b.txt", FileSource.COMMIT, self.second.sha))  # main moves on
        self.assertEqual(window.selection.file, UNSTAGED)  # the window doesn't follow
        self.assertEqual(window.viewer.diff_file, UNSTAGED)

    def test_a_diff_panel_and_nothing_else(self):
        window = self.open()
        self.assertEqual(set(window.layout_host.panels), {"diff"})
        self.assertIsNone(window.layout_host.state().tree(Area.SIDEBAR))
        # No empty Sidebar beside it: nothing is dropped in a fixed layout.
        self.assertEqual([pane.area for pane in window.layout_host.findChildren(AreaPane)],
                         [Area.MAIN])

    def test_it_follows_its_file_to_staged_and_stays_with_no_changes(self):
        window = self.open()
        self.assertEqual(window.windowTitle(), "a.txt (Unstaged) — repo")
        self.main.session.stage(["a.txt"])
        wait_until(lambda: window.selection.file == STAGED, 10, "the file to move")
        self.assertEqual(window.windowTitle(), "a.txt (Staged) — repo")
        self.main.session.commit("third")
        wait_idle(self.main.session)
        self.assertEqual(window.selection.file, STAGED)  # stays, with no changes
        self.assertIn(window, self.main.diff_windows)
        wait_idle(self.main.session)
        self.assertEqual(window.viewer.diff.hunks, ())
        self.assertEqual(self.diff_panel(window).message, NO_CHANGES)  # the panel says so

    def test_a_commits_file_with_its_commit(self):
        file = FileSelection("b.txt", FileSource.COMMIT, self.second.sha)
        window = self.open(file, self.second)
        self.assertEqual(window.selection.commit, self.second)
        self.assertEqual(window.viewer.diff_file, file)
        self.assertEqual(window.windowTitle(), f"b.txt ({self.second.short_sha}) — repo")

        with self.assertRaises(ValueError):
            DiffWindow(file, None, self.main.ctx, self.settings, ViewToggles())

    # ---- how many, how long -------------------------------------------------------

    def test_one_per_diff_raised_again_even_after_it_moved_sides(self):
        window = self.open()
        self.assertIs(self.open(), window)
        self.main.session.stage(["a.txt"])
        wait_until(lambda: window.selection.file == STAGED, 10, "the file to move")
        self.assertIs(self.open(STAGED), window)
        other = self.open(FileSelection("b.txt", FileSource.COMMIT, self.second.sha),
                          self.second)
        self.assertIsNot(other, window)
        self.assertEqual(self.main.diff_windows, (window, other))

    def test_they_close_with_the_main_window_and_on_another_repository(self):
        window = self.open()
        closed = []
        window.closed.connect(lambda: closed.append(1))
        other = make_repo(self.tmp / "other")
        commit_file(other, "x.txt", "x\n", "x")
        self.main.session.open(other)
        wait_idle(self.main.session)
        self.assertEqual((closed, self.main.diff_windows), ([1], ()))
        self.open(FileSelection("x.txt", FileSource.COMMIT,
                                self.main.session.history[0].sha), self.main.session.history[0])
        self.main.close()
        self.assertEqual(self.main.diff_windows, ())

    def test_its_geometry_is_kept(self):
        window = self.open()
        self.assertEqual(window.size().toTuple(), DEFAULT_SIZE)
        window.resize(700, 400)
        window.close()
        self.assertIsNotNone(self.settings.diff_window_geometry)
        self.assertEqual(self.open().size().toTuple(), (700, 400))

    # ---- the button ---------------------------------------------------------------

    def test_its_own_button_is_hidden_and_the_main_windows_shown(self):
        self.select(UNSTAGED)
        window = self.open()
        main_button = self.diff_panel(self.main)._open_window
        own = self.diff_panel(window)._open_window
        self.assertFalse(main_button.isHidden())
        self.assertTrue(own.isHidden())
        self.assertFalse(window.ctx.actions.open_diff_window.isVisible())

    def test_the_menu_ends_with_it_except_in_a_diff_window(self):
        self.select(UNSTAGED)
        window = self.open()

        def last(panel):
            menu = panel.menu_for(panel.unified_view, QPoint(30, 5))
            self.addCleanup(menu.deleteLater)
            return [a for a in menu.actions() if not a.isSeparator()][-1]

        self.assertIs(last(self.diff_panel(self.main)), self.main.ctx.actions.open_diff_window)
        self.assertIsNot(last(self.diff_panel(window)), window.ctx.actions.open_diff_window)

    def test_its_toggles_start_from_the_window_it_came_from_then_are_its_own(self):
        actions = self.main.ctx.actions
        actions.side_by_side_diff.setChecked(True)
        actions.hunk_headers[HunkHeaders.FULL].setChecked(True)
        self.select(UNSTAGED)
        actions.open_diff_window.trigger()
        [window] = self.main.diff_windows
        own = window.ctx.actions
        self.assertTrue(own.side_by_side_diff.isChecked())
        self.assertIs(own.hunk_headers_mode(), HunkHeaders.FULL)
        own.side_by_side_diff.setChecked(False)
        self.assertTrue(actions.side_by_side_diff.isChecked())

    def test_a_commit_windows_diff_opens_one_of_the_main_window(self):
        commit_window = self.main.open_commit_window(self.second)
        wait_idle(self.main.session)
        commit_window.ctx.actions.whole_file_diff.setChecked(True)
        file = FileSelection("b.txt", FileSource.COMMIT, self.second.sha)
        self.select(file, commit_window.selection)
        self.assertFalse(self.diff_panel(commit_window)._open_window.isHidden())
        commit_window.ctx.actions.open_diff_window.trigger()
        wait_idle(self.main.session)
        [window] = self.main.diff_windows
        self.assertEqual((window.selection.file, window.selection.commit), (file, self.second))
        self.assertTrue(window.ctx.actions.whole_file_diff.isChecked())  # the commit window's
        self.assertFalse(self.main.ctx.actions.whole_file_diff.isChecked())


class PinnedFileTests(unittest.TestCase):
    """Selection(pinned_file=…): the one file, for good (RZG-183)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.repo, "a.txt", "1\n", "first")
        (self.repo / "a.txt").write_text("2\n")
        from rzgit.core.repo_session import RepoSession
        self.session = RepoSession()
        self.addCleanup(self.session.shutdown)
        self.selection = Selection(self.session, pinned_file=UNSTAGED)
        self.session.open(self.repo)
        wait_idle(self.session)

    def test_the_panels_cannot_change_it(self):
        self.assertEqual((self.selection.file, self.selection.files), (UNSTAGED, (UNSTAGED,)))
        other = FileSelection("b.txt", FileSource.WORKTREE)
        self.selection.select((other,), other)
        self.selection.clear()
        self.assertEqual(self.selection.file, UNSTAGED)

    def test_it_moves_with_its_changes_and_stays_without(self):
        git(self.repo, "add", "a.txt")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual((self.selection.file, self.selection.files), (STAGED, (STAGED,)))
        git(self.repo, "commit", "-qm", "second")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.selection.file, STAGED)


class TitleTests(unittest.TestCase):
    def test_each_side_names_itself(self):
        self.assertEqual(diff_window_title(UNSTAGED, None, "repo"), "a.txt (Unstaged) — repo")
        self.assertEqual(diff_window_title(STAGED, None, "repo"), "a.txt (Staged) — repo")
        stash = Stash("fedcba9876543210", "A", datetime(2026, 1, 1), "WIP", index=1,
                      branch="main", message="WIP", untracked=False)
        file = FileSelection("a.txt", FileSource.COMMIT, stash.sha)
        self.assertEqual(diff_window_title(file, stash, "repo"), "a.txt (stash@{1}) — repo")


if __name__ == "__main__":
    unittest.main()
