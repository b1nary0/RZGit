"""A commit or stash in a window of its own (RZG-84, spec §8.1)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt

from rzgit.core.app_settings import AppSettings
from rzgit.core.selection import FileSelection, FileSource
from rzgit.ui.app_actions import HunkHeaders, ViewToggles
from rzgit.ui.commit_window import DEFAULT_SIZE, GONE, CommitWindow, commit_window_title
from rzgit.ui.layout.layout_model import Area
from rzgit.ui.panels.diff_rows import TextPos
from tests.support import (commit_file, git, make_main_window, make_repo, qt_app,
                           request_signals, wait_idle)


class CommitWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)  # last: after every window is gone
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp / "repo")
        commit_file(self.repo, "a.txt", "1\n", "first")
        commit_file(self.repo, "b.txt", "2\n", "second")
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

    def open(self, commit):
        window = self.main.open_commit_window(commit)
        wait_idle(self.main.session)
        return window

    def test_it_views_the_main_session_with_its_own_targets_and_selection(self):
        """RZG-170: no session of its own; a viewer of the main window's."""
        window = self.open(self.second)
        self.assertIs(window.ctx.session, self.main.session)
        self.assertIsNot(window.viewer, self.main.ctx.viewer)
        self.assertEqual(window.selection.commit, self.second)
        self.assertIsNone(self.main.ctx.selection.commit)  # the main window's is untouched
        self.assertEqual(window.viewer.commit_files_sha, self.second.sha)
        self.assertEqual([f.path for f in window.viewer.commit_files], ["b.txt"])
        self.assertEqual(window.viewer.commit_details_sha, self.second.sha)
        self.assertIsNone(self.main.ctx.viewer.commit_details_sha)  # the main window's own
        file = FileSelection("b.txt", FileSource.COMMIT, self.second.sha)
        window.selection.select((file,), file)
        wait_idle(self.main.session)
        self.assertEqual(window.viewer.diff_file, file)
        self.assertIsNone(self.main.ctx.selection.file)
        self.assertIsNone(self.main.ctx.viewer.diff_file)

    def test_both_windows_ask_for_different_commits_at_once(self):
        window = self.main.open_commit_window(self.second)
        self.main.ctx.selection.commit = self.first  # before the window's answers came
        wait_idle(self.main.session)
        self.assertEqual((window.viewer.commit_details_sha, self.main.ctx.viewer.commit_details_sha),
                         (self.second.sha, self.first.sha))
        self.assertEqual(([f.path for f in window.viewer.commit_files],
                          [f.path for f in self.main.ctx.viewer.commit_files]),
                         (["b.txt"], ["a.txt"]))

    def test_its_commit_stays_and_its_parents_are_plain(self):
        """Its selection is pinned: History's being loaded makes no parent a link, and
        a history that no longer has the commit doesn't clear it."""
        window = self.open(self.second)
        details = window.layout_host.panels["commit_details"]
        (parent,) = details.parent_links
        self.assertEqual(parent.textFormat(), Qt.TextFormat.PlainText)  # first is loaded
        window.selection.commit = self.first
        self.assertEqual(window.selection.commit, self.second)
        main_details = self.main.layout_host.panels["commit_details"]
        self.main.ctx.selection.commit = self.second
        wait_idle(self.main.session)
        (link,) = main_details.parent_links
        self.assertEqual(link.textFormat(), Qt.TextFormat.RichText)  # the main window's is

    def test_a_closed_window_leaves_nothing_on_the_main_session(self):
        """Its objects are deleted before the main session: nothing of theirs may still
        be connected to it (a slot's error is only printed, so it's caught here)."""
        window = self.open(self.second)
        window.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # deleted
        errors = []
        self.enterContext(mock.patch("sys.excepthook", lambda *exc: errors.append(exc)))
        commit_file(self.repo, "c.txt", "3\n", "third")  # HEAD moves: every part changes
        self.main.session.refresh()
        wait_idle(self.main.session)
        self.assertEqual(errors, [])

    def test_its_read_errors_show_over_it_and_closing_drops_its_targets(self):
        window = self.open(self.second)
        window.viewer.error_occurred.emit("bad object")  # as a failed read sends it
        box = window.ctx.prompts.asked[-1]
        self.assertEqual((box.kind, box.parent), ("error", window))
        viewer = window.viewer
        window.close()
        self.assertIsNone(viewer.commit_details_sha)  # dropped, not read again
        self.main.ctx.selection.commit = self.first
        wait_idle(self.main.session)
        self.assertIsNone(viewer.commit_files_sha)

    def test_the_layout_is_fixed(self):
        window = self.open(self.second)
        host = window.layout_host
        self.assertEqual(set(host.panels), {"commit_files", "commit_details", "diff"})
        self.assertEqual(host.area_of("diff"), Area.MAIN)
        self.assertEqual(host.area_of("commit_files"), Area.SIDEBAR)
        self.assertIsNone(host.drop_target("diff", QPoint(10, 10)))

    def test_its_files_take_their_rows_and_the_details_the_rest(self):
        """RZG-175: Commit Details fills its split, so the message isn't squeezed
        below a short file list (RZG-90's fit gave the rest to the first pane)."""
        window = self.open(self.second)
        window.show()

        for _ in range(3):
            self.app.processEvents()

        host = window.layout_host
        files, details = (host.panels[p].parentWidget() for p in ("commit_files", "commit_details"))
        tree = host.panels["commit_files"].file_list.tree
        self.assertEqual(tree.verticalScrollBar().maximum(), 0)  # its one row, whole
        self.assertGreater(details.height(), files.height())

    def test_opening_it_again_raises_the_same_window(self):
        window = self.open(self.second)
        self.assertIs(self.main.open_commit_window(self.second), window)
        other = self.open(self.first)
        self.assertIsNot(other, window)
        self.assertEqual(self.main.commit_windows, (window, other))
        window.close()
        self.assertEqual(self.main.commit_windows, (other,))
        self.assertIsNot(self.open(self.second), window)  # closed: a new one

    def test_the_title(self):
        window = self.open(self.second)
        self.assertEqual(window.windowTitle(), f"{self.second.short_sha} second — repo")

    def test_a_commit_that_leaves_the_history_stays_and_says_so(self):
        window = self.open(self.second)
        git(self.repo, "commit", "-q", "--amend", "-m", "second, amended")
        self.main.session.refresh()
        wait_idle(self.main.session)
        self.assertTrue(window.gone)
        self.assertTrue(window.windowTitle().endswith(GONE))
        self.assertEqual(window.selection.commit, self.second)  # still shown
        git(self.repo, "reset", "-q", "--hard", self.second.sha)  # back again
        self.main.session.refresh()
        wait_idle(self.main.session)
        self.assertFalse(window.gone)

    def test_a_stash_its_title_and_dropping_it(self):
        (self.repo / "a.txt").write_text("changed\n")
        git(self.repo, "stash", "push", "-q", "-m", "work")
        (self.repo / "a.txt").write_text("again\n")
        git(self.repo, "stash", "push", "-q", "-m", "more")
        self.main.session.refresh()
        wait_idle(self.main.session)
        _more, work = self.main.session.stashes
        window = self.open(work)
        self.assertEqual(window.windowTitle(), "stash@{1} work — repo")
        self.assertEqual([f.path for f in window.viewer.commit_files], ["a.txt"])
        git(self.repo, "stash", "drop", "-q", "stash@{0}")  # `work` moves to stash@{0}
        self.main.session.refresh()
        wait_idle(self.main.session)
        self.assertEqual(window.windowTitle(), "stash@{0} work — repo")
        git(self.repo, "stash", "drop", "-q")
        self.main.session.refresh()
        wait_idle(self.main.session)
        self.assertEqual(window.windowTitle(), "stash@{0} work — repo" + GONE)

    def test_it_closes_with_its_main_window_and_on_a_repository_change(self):
        window = self.open(self.second)
        closed = []
        window.closed.connect(lambda: closed.append(True))
        other = make_repo(self.tmp / "other")
        commit_file(other, "c.txt", "3\n", "third")
        self.main.session.open(other)
        self.assertEqual(closed, [True])
        self.assertEqual(self.main.commit_windows, ())
        wait_idle(self.main.session)
        window = self.open(self.main.session.history[0])
        window.closed.connect(lambda: closed.append(True))
        self.main.close()
        self.assertEqual(closed, [True, True])

    def test_its_geometry_is_saved_and_restored(self):
        window = self.open(self.second)
        self.assertEqual((window.width(), window.height()), DEFAULT_SIZE)
        window.resize(700, 500)
        window.close()
        self.assertIsNotNone(self.settings.commit_window_geometry)
        again = self.open(self.second)
        self.assertEqual((again.width(), again.height()), (700, 500))

    def test_view_toggles_start_from_the_main_windows_and_stay_its_own(self):
        main = self.main.ctx.actions
        toggles = ViewToggles(side_by_side=True, whole_file=True,
                              hunk_headers=HunkHeaders.OFF, file_tree=False)
        toggles.apply(main)
        window = self.open(self.second)
        self.assertEqual(ViewToggles.of(window.ctx.actions), toggles)
        window.ctx.actions.side_by_side_diff.setChecked(False)
        self.assertTrue(main.side_by_side_diff.isChecked())

    def test_qwidget_actions_is_not_hidden(self):
        # RZG-116: an `actions` attribute hid QWidget.actions(), so calling it raised.
        window = self.open(self.second)
        self.assertIsInstance(window.actions(), list)
        self.assertIsNot(window.ctx.actions, self.main.ctx.actions)

    def vscode_found(self):
        """VS Code is found, and what it would start is recorded."""
        launcher = self.main.ctx.vscode.launcher
        started = []
        self.enterContext(mock.patch("rzgit.ui.vscode_launcher.shutil.which",
                                     return_value="/usr/bin/code"))
        self.enterContext(mock.patch.object(
            launcher, "start_detached", side_effect=lambda argv, folder: started.append(argv) or True))
        return started

    def test_open_with_vs_code_works_in_it(self):
        """RZG-128: its context shares the main window's VS Code service."""
        window = self.open(self.second)
        self.assertIs(window.ctx.vscode, self.main.ctx.vscode)
        started = self.vscode_found()
        files = window.layout_host.panels["commit_files"].file_list
        files.tree.setCurrentItem(files.tree.topLevelItem(0))  # b.txt
        menu = files.selection_menu()
        self.addCleanup(menu.deleteLater)
        entry = menu.actions()[-1]
        self.assertTrue(entry.isEnabled(), entry.toolTip())
        entry.trigger()
        self.assertEqual(started[-1][-1], str(self.main.session.repo.root / "b.txt"))

    def test_f12_works_in_it(self):
        commit_file(self.repo, "c.py", "def helper():\n    pass\n", "third")
        self.main.session.refresh()
        wait_idle(self.main.session)
        window = self.open(self.main.session.history[0])
        looked_up = []
        self.vscode_found()
        self.enterContext(mock.patch.object(
            self.main.ctx.vscode.definition, "go",
            side_effect=lambda symbol, path, line, parent=None: looked_up.append((symbol, path, line))))
        file = FileSelection("c.py", FileSource.COMMIT, window.commit.sha)
        window.selection.select((file,), file)
        wait_idle(self.main.session)
        diff = window.layout_host.panels["diff"]
        view = diff._unified
        n = next(n for n, r in enumerate(view.rows) if r.text == "def helper():")
        view.select_text(TextPos(n, 5), TextPos(n, 5))  # in "helper"
        self.assertTrue(diff.go_to_definition())
        self.assertEqual(looked_up, [("helper", "c.py", 1)])

    def test_a_stash_shows_its_untracked_files_and_diffs_them(self):
        """RZG-128: the request carries the Stash (and its untracked part)."""
        (self.repo / "b.txt").write_text("changed\n")
        (self.repo / "new.txt").write_text("new\n")
        git(self.repo, "stash", "push", "-q", "--include-untracked", "-m", "work")
        self.main.session.refresh()
        wait_idle(self.main.session)
        (stash,) = self.main.session.stashes
        window = self.open(stash)
        self.assertEqual(sorted((f.path, f.index) for f in window.viewer.commit_files),
                         [("b.txt", "M"), ("new.txt", "?")])
        file = FileSelection("new.txt", FileSource.COMMIT, stash.sha)
        window.selection.select((file,), file)
        wait_idle(self.main.session)
        diff = window.viewer.diff
        self.assertIsNotNone(diff)
        self.assertEqual([line.text for hunk in diff.hunks for line in hunk.lines], ["new"])

    def test_it_derives_its_context_and_makes_no_requests(self):
        """Its context is its main window's with its own viewer (spec §8.1), so it shares
        the find toggles. Its panels make no requests: the Diff panel discards only
        worktree lines, and it has no Branches, Stashes or Worktrees (ARCH-12)."""
        from rzgit.git.git_models import LastCommit

        window = self.open(self.second)

        self.assertIs(window.ctx.find, self.main.ctx.find)
        self.assertEqual(set(window.layout_host.panels),
                         {"commit_files", "commit_details", "diff"})
        requests = request_signals(window.ctx.actions)
        self.assertIn("discard_lines_requested", requests)
        # Only Open in New Window, which its main window answers (RZG-183).
        self.assertEqual([name for name, connected in requests.items() if connected],
                         ["open_diff_requested"])
        last = LastCommit("a" * 40, "m", True)
        self.assertFalse(window.ctx.actions.confirm_amend(last, window))
        [box] = window.ctx.prompts.asked  # the main window's prompts
        self.assertIs(window.ctx.prompts, self.main.ctx.prompts)
        self.assertEqual((box.kind, box.title, box.parent), ("confirm", "Amend", window))

    def test_a_commit_not_loaded_yet_isnt_gone(self):
        """RZG-88, RZG-128: one opened from History's filter may be older than the
        loaded pages; it isn't gone until it has been loaded once."""
        self.enterContext(mock.patch("rzgit.core.session_job.HISTORY_PAGE", 1))
        self.main.session.open(self.repo)  # one commit a page: only `second`
        wait_idle(self.main.session)
        self.assertEqual(self.main.session.history, (self.second,))
        window = self.open(self.first)
        commit_file(self.repo, "c.txt", "3\n", "third")  # the history changes
        self.main.session.refresh()
        wait_idle(self.main.session)
        self.assertNotIn(self.first, self.main.session.history)
        self.assertFalse(window.gone)
        self.assertFalse(window.windowTitle().endswith(GONE))
        self.main.session.load_more_history()  # loaded once, then really gone
        wait_idle(self.main.session)
        self.assertIn(self.first, self.main.session.history)
        git(self.repo, "reset", "-q", "--hard", self.first.sha)
        git(self.repo, "commit", "-q", "--amend", "-m", "first, amended")
        self.main.session.refresh()
        wait_idle(self.main.session)
        self.assertNotIn(self.first.sha, [c.sha for c in self.main.session.history])
        self.assertTrue(window.gone)

    def test_history_and_stashes_open_it_through_the_actions(self):
        self.main.ctx.actions.request_open_commit(self.first)
        (window,) = self.main.commit_windows
        self.assertIsInstance(window, CommitWindow)
        self.assertEqual(window.commit, self.first)
        wait_idle(self.main.session)

    def test_no_repository_no_window(self):
        empty = make_main_window(self)  # before its first repository
        self.addCleanup(empty.deleteLater)
        self.addCleanup(empty.session.shutdown)
        self.assertIsNone(empty.open_commit_window(self.first))


class TitleTests(unittest.TestCase):
    def test_commit_and_gone(self):
        from datetime import datetime, timezone

        from rzgit.git.git_models import Commit, Stash
        when = datetime(2026, 1, 1, tzinfo=timezone.utc)
        commit = Commit("0123456789abcdef", "A", when, "Fix it")
        self.assertEqual(commit_window_title(commit, "repo"), "01234567 Fix it — repo")
        self.assertEqual(commit_window_title(commit, "repo", gone=True),
                         "01234567 Fix it — repo" + GONE)
        stash = Stash("fedcba9876543210", "A", when, "WIP", index=2, branch="main",
                      message="half done", untracked=False)
        self.assertEqual(commit_window_title(stash, "wt"), "stash@{2} half done — wt")
