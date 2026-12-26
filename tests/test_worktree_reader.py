import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


from rzgit.core import worktree_reader
from rzgit.core.repo_session import RepoSession
from rzgit.core.inotify_watcher import IN_CLOSE_WRITE, IN_CREATE, InotifyEvent
from rzgit.core.worktree_reader import ALL, WorktreeReader, own_state
from rzgit.git.git_models import Branch, FileStatus, WorktreeState
from rzgit.git.repo import canonical_path, worktree_state
from tests.support import (clone_repo, commit_file, git, make_repo, pump, qt_app, remove_tree,
                           wait_idle, wait_until)


WATCHED = sys.platform in ("linux", "win32")


class WorktreeReaderTests(unittest.TestCase):
    """The Worktrees window's reader (RZG-48, spec §4.4)."""

    def test_a_job_that_raises_reports_and_ends(self):
        """Any exception, a bug included, is the listing's error, and the reader
        is free again (RZG-120)."""
        with mock.patch.object(worktree_reader, "_watch_folders", side_effect=RuntimeError("boom")), \
                self.assertLogs("rzgit.core.background_worker", "ERROR"):
            self.reader.refresh()
            wait_until(lambda: not self.reader.busy)

        self.assertEqual(self.errors, ["Unexpected error: boom"])
        self.reader.refresh()
        wait_until(lambda: not self.reader.busy)
        self.assertEqual(len(self.reader.worktrees), 2)

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = canonical_path(self._tmp.name)
        self.main = make_repo(self.tmp / "main")
        commit_file(self.main, "a.txt", "1\n", "first")
        self.linked = self.add("linked", "-b", "linked")
        self.reader = self.make_reader()

    def make_reader(self, attach=True, **kwargs):
        """A reader on a session showing ``self.main``; attached and read, unless not."""
        self.session = RepoSession()
        self.addCleanup(self.session.shutdown)
        self.session.open(self.main)
        wait_idle(self.session)
        reader = WorktreeReader(self.session, delay_ms=kwargs.pop("delay_ms", 20), **kwargs)
        self.addCleanup(reader.shutdown)

        if attach:
            reader.attach()
            wait_until(lambda: not reader.busy)

        self.lists, self.states, self.errors = [], [], []
        reader.worktrees_changed.connect(self.lists.append)
        reader.state_changed.connect(lambda path, state: self.states.append((path, state)))
        reader.error_occurred.connect(self.errors.append)
        return reader

    def add(self, name, *args):
        git(self.main, "worktree", "add", "-q", *args, str(self.tmp / name))
        return self.tmp / name

    def settle(self):
        wait_until(lambda: not self.reader.busy)

    def names(self):
        return [w.name for w in self.reader.worktrees]

    # ---- reading ---------------------------------------------------------------

    def test_attaching_lists_the_worktrees_then_reads_each_state(self):
        self.reader = self.make_reader(attach=False)
        self.reader.refresh()  # detached: nothing
        self.assertFalse(self.reader.busy)
        self.assertEqual(self.reader.worktrees, ())
        self.reader.attach()
        self.assertTrue(self.reader.attached)
        self.assertTrue(self.reader.busy)
        self.settle()
        self.assertEqual(self.names(), ["main", "linked"])
        self.assertEqual(len(self.lists), 1)
        self.assertEqual(self.reader.state(str(self.main)), WorktreeState(0))
        self.assertEqual(sorted(p for p, _ in self.states), sorted([str(self.main),
                                                                    str(self.linked)]))

    def test_only_what_changed_is_emitted(self):
        self.reader.refresh()
        self.settle()
        self.lists.clear()
        self.states.clear()
        (self.linked / "new.txt").write_text("n\n")
        self.reader.refresh()
        self.settle()
        self.assertEqual(self.lists, [])  # the same worktrees
        self.assertEqual(self.states, [(str(self.linked), WorktreeState(1))])

    def test_a_missing_worktree_s_state_isn_t_read(self):
        gone = self.add("gone", "-b", "gone")
        remove_tree(gone)

        with mock.patch.object(worktree_reader, "worktree_state",
                               wraps=worktree_reader.worktree_state) as read:
            self.reader.refresh()
            self.settle()

        self.assertGreater(read.call_count, 0)
        self.assertEqual({c.args[0] for c in read.call_args_list},
                         {str(self.linked)})  # never the missing one (nor this window's)
        self.assertTrue(next(w for w in self.reader.worktrees if w.name == "gone").missing)
        self.assertIsNone(self.reader.state(str(gone)))

    def test_refreshes_asked_for_while_one_runs_merge_into_one_more(self):
        with mock.patch.object(worktree_reader, "worktree_state",
                               wraps=worktree_reader.worktree_state) as read:
            for _ in range(3):
                self.reader.refresh()

            self.settle()

        self.assertEqual(read.call_count, 2)  # two jobs of one worktree (main is the session's)

    def test_a_failed_listing_empties_the_list_and_says_why(self):
        self.reader.refresh()
        self.settle()
        remove_tree(self.main / ".git")
        self.reader.refresh()
        self.settle()
        self.assertEqual(self.reader.worktrees, ())
        self.assertEqual(len(self.errors), 1)
        self.assertEqual(self.reader.error, self.errors[0])
        self.assertIsNone(self.reader.state(str(self.main)))

    def test_detaching_stops_and_forgets(self):
        self.reader.attach()  # a second panel
        self.reader.detach()
        self.assertTrue(self.reader.attached)
        self.assertEqual(self.names(), ["main", "linked"])
        self.reader.refresh()
        self.reader.detach()  # the last one
        self.assertFalse(self.reader.attached)
        self.assertEqual(self.reader.worktrees, ())
        self.assertEqual(self.reader.watched, set())
        self.assertIsNone(self.reader.state(str(self.main)))
        self.settle()  # the read already running finishes; its results are dropped
        self.assertEqual(self.lists, [])
        self.assertEqual(self.states, [])
        self.reader.refresh()
        self.assertFalse(self.reader.busy)  # detached: nothing

    def test_it_follows_the_session_s_repository(self):
        other = make_repo(self.tmp / "other")
        commit_file(other, "a.txt", "1\n", "first")
        self.session.open(other)
        self.assertEqual(self.lists[0], ())  # the old list goes at once
        self.settle()
        self.assertEqual(self.names(), ["other"])
        self.assertIn(str(other / ".git"), self.reader.watched)
        self.assertNotIn(str(self.main / ".git"), self.reader.watched)

    def test_another_repository_while_a_read_runs(self):
        other = make_repo(self.tmp / "other")
        commit_file(other, "a.txt", "1\n", "first")
        self.reader.refresh()
        self.assertTrue(self.reader.busy)
        self.session.open(other)  # the running read's results are dropped
        self.settle()
        self.assertEqual(self.names(), ["other"])

    def test_the_same_repository_from_a_linked_worktree_is_the_same_list(self):
        before = self.reader.worktrees
        self.session.open(self.linked)
        wait_idle(self.session)
        self.settle()
        self.assertEqual(self.reader.worktrees, before)

    def test_results_after_shutdown_are_dropped(self):
        self.reader.refresh()
        self.reader.shutdown()
        pump(50)
        self.assertEqual(self.lists, [])
        self.assertFalse(self.reader.busy)

    # ---- activation --------------------------------------------------------------

    def test_becoming_active_again_reads_everything(self):
        self.reader.refresh()
        self.settle()
        self.reader.set_active(True)  # the first activation: just opened
        self.assertFalse(self.reader.busy)
        (self.linked / "a.txt").write_text("edited\n")  # no git dir changes
        self.reader.set_active(False)
        self.reader.set_active(True)
        self.settle()
        self.assertEqual(self.reader.state(str(self.linked)), WorktreeState(1))

    # ---- watching ------------------------------------------------------------------

    def test_watches_the_git_dirs_and_refs(self):
        self.reader.refresh()
        self.settle()
        common = str(self.main / ".git")
        watched = self.reader.watched

        for folder in (common, os.path.join(common, "worktrees"), os.path.join(common, "worktrees", "linked"),
                       os.path.join(common, "refs"), os.path.join(common, "refs", "heads")):
            self.assertIn(folder, watched)

        self.assertNotIn(os.path.join(common, "objects"), watched)
        self.assertNotIn(str(self.main), watched)  # never the files

    def test_what_a_change_reads_again(self):
        self.reader.refresh()
        self.settle()
        common = str(self.main / ".git")

        def affected(folder, name):
            return self.reader.affected(InotifyEvent(folder, name, IN_CLOSE_WRITE))

        nothing = (set(), False)
        self.assertEqual(affected(os.path.join(common, "worktrees", "linked"), "index"),
                         ({str(self.linked)}, False))
        self.assertEqual(affected(os.path.join(common, "worktrees", "linked"), "HEAD"),
                         ({str(self.linked)}, False))
        self.assertEqual(affected(os.path.join(common, "worktrees", "linked"), "index.lock"), nothing)
        self.assertEqual(affected(os.path.join(common, "worktrees", "linked"), "ORIG_HEAD"), nothing)
        self.assertEqual(affected(common, "index"), ({str(self.main)}, False))
        self.assertEqual(affected(common, "FETCH_HEAD"), nothing)
        self.assertEqual(affected(common, "packed-refs"), (ALL, False))
        self.assertEqual(affected(os.path.join(common, "worktrees"), "new"), (ALL, False))
        self.assertEqual(affected(os.path.join(common, "refs", "heads"), "main.lock"), nothing)
        self.assertEqual(affected(common, "index.lock"), nothing)
        # A ref: the worktrees on it read their status, and everyone's upstream counts.
        self.assertEqual(affected(os.path.join(common, "refs", "heads"), "main"), ({str(self.main)}, True))
        self.assertEqual(affected(os.path.join(common, "refs", "heads"), "linked"), ({str(self.linked)}, True))
        self.assertEqual(affected(os.path.join(common, "refs", "heads"), "other"), (set(), True))
        self.assertEqual(affected(os.path.join(common, "refs", "remotes", "origin"), "main"), (set(), True))
        self.assertEqual(affected(os.path.join(common, "refs", "tags"), "v1"), (set(), True))
        topic = self.add("topic", "-b", "topic/one")
        self.reader.refresh()
        self.settle()
        # A ref folder made or removed: the worktrees on a branch under it.
        self.assertEqual(affected(os.path.join(common, "refs", "heads"), "topic"), ({str(topic)}, True))
        self.assertEqual(affected(os.path.join(common, "refs", "heads", "topic"), "one"), ({str(topic)}, True))

    @unittest.skipUnless(WATCHED, "nothing watches folders here")
    def test_a_worktree_added_outside_the_app_shows_up(self):
        self.reader.refresh()
        self.settle()
        self.add("later", "-b", "later")
        wait_until(lambda: "later" in self.names())
        self.settle()
        self.assertEqual(self.reader.state(str(self.tmp / "later")), WorktreeState(0))

    @unittest.skipUnless(WATCHED, "nothing watches folders here")
    def test_a_worktree_removed_outside_the_app_goes(self):
        self.reader.refresh()
        self.settle()
        git(self.main, "worktree", "remove", str(self.linked))
        wait_until(lambda: self.names() == ["main"])
        self.assertIsNone(self.reader.state(str(self.linked)))

    @unittest.skipUnless(WATCHED, "nothing watches folders here")
    def test_staging_in_a_worktree_reads_only_its_state(self):
        self.reader.refresh()
        self.settle()
        (self.linked / "b.txt").write_text("b\n")

        with mock.patch.object(worktree_reader, "worktree_state",
                               wraps=worktree_reader.worktree_state) as read:
            git(self.linked, "add", "b.txt")
            wait_until(lambda: self.reader.state(str(self.linked)) == WorktreeState(1))
            self.settle()

        self.assertEqual({c.args[0] for c in read.call_args_list}, {str(self.linked)})

    def test_this_window_s_worktree_follows_the_session(self):
        clone = clone_repo(self.main, self.tmp / "clone")
        self.reader.shutdown()
        self.main = clone
        self.reader = self.make_reader()
        self.assertEqual(self.reader.state(str(clone)), WorktreeState(0, "origin/main", 0, 0))
        commit_file(clone, "b.txt", "b", "ahead")
        self.session.refresh()  # as the window's watcher does
        wait_until(lambda: self.reader.state(str(clone)) == WorktreeState(0, "origin/main",
                                                                          1, 0))

    # ---- this window's worktree, from the session (RZG-161) ---------------------------

    def own_matches_git(self):
        """This window's state, once the session and the reader have read it, and git's."""
        self.session.refresh()
        wait_idle(self.session)
        self.settle()
        return self.reader.state(str(self.main)), worktree_state(self.main)

    def test_this_window_s_worktree_is_never_read(self):
        with mock.patch.object(worktree_reader, "worktree_state",
                               wraps=worktree_reader.worktree_state) as read:
            self.reader.refresh()
            self.settle()

        self.assertNotIn(str(self.main), {c.args[0] for c in read.call_args_list})
        self.assertEqual(self.reader.state(str(self.main)), WorktreeState(0))

    def test_its_count_takes_a_wholly_untracked_folder_once_as_git_does(self):
        (self.main / "src").mkdir()
        commit_file(self.main, "src/t.txt", "t\n", "a tracked folder")
        files = {"a.txt": "edited\n", "u.txt": "u", "new/x.txt": "x", "new/deep/y.txt": "y",
                 "src/u1.txt": "1", "src/u2.txt": "2", "staged/a.txt": "a", "staged/b.txt": "b",
                 "staged/c.txt": "c"}

        for name, text in files.items():
            (self.main / name).parent.mkdir(parents=True, exist_ok=True)
            (self.main / name).write_text(text)

        git(self.main, "add", "staged/a.txt")  # a folder new in the index, not in HEAD
        own, real = self.own_matches_git()
        # a.txt; staged/a.txt, b.txt and c.txt; u.txt; new/ once; src/u1.txt and src/u2.txt.
        self.assertEqual((own, real.changed), (real, 8))

    def test_a_commit_reads_head_s_folders_again(self):
        (self.main / "new").mkdir()
        (self.main / "new" / "x.txt").write_text("x")
        self.own_matches_git()
        commit_file(self.main, "new/y.txt", "y", "new is tracked now")  # x.txt stays untracked
        (self.main / "new" / "z.txt").write_text("z")
        own, real = self.own_matches_git()
        self.assertEqual((own, real.changed), (real, 2))  # new/x.txt and new/z.txt, each

    def test_its_state_is_the_session_s_upstream_counts(self):
        branch = Branch("main", True, upstream="origin/main", ahead=2, behind=1)
        self.assertEqual(own_state((), branch, frozenset()), WorktreeState(0, "origin/main", 2, 1))
        self.assertEqual(own_state((), None, frozenset()), WorktreeState(0))  # detached

    def test_a_rename_s_old_folder_and_a_nested_repository_count_as_git_s(self):
        status = (FileStatus("R", " ", "b/f.txt", "a/f.txt"),
                  FileStatus("?", "?", "a/u.txt"), FileStatus("?", "?", "a/v.txt"),
                  FileStatus("?", "?", "x/sub/"), FileStatus("?", "?", "x/y.txt"),
                  FileStatus("?", "?", "top/"))
        # a/ holds a staged entry (the rename's source), so a/u.txt and a/v.txt count
        # each; x/ once; a nested repository at the top, once.
        self.assertEqual(own_state(status, None, frozenset()).changed, 5)

    def test_the_session_s_changes_reach_its_row_with_no_git_dir_change(self):
        (self.main / "a.txt").write_text("edited\n")  # the reader sees nothing of this
        self.session.refresh()
        wait_until(lambda: self.reader.state(str(self.main)) == WorktreeState(1))

    def test_a_new_upstream_reaches_its_row_with_no_status_change(self):
        clone = clone_repo(self.main, self.tmp / "clone")
        self.reader.shutdown()
        self.main = clone
        self.reader = self.make_reader()
        git(clone, "branch", "--unset-upstream")  # config only: no status or ref changes
        self.session.refresh()
        wait_until(lambda: self.reader.state(str(clone)) == WorktreeState(0))

    # ---- ref changes (RZG-161) ----------------------------------------------------------

    @unittest.skipUnless(WATCHED, "nothing watches folders here")
    def test_a_branch_move_reads_only_the_worktrees_on_it(self):
        commit_file(self.main, "b.txt", "b\n", "second")

        with mock.patch.object(worktree_reader, "worktree_state",
                               wraps=worktree_reader.worktree_state) as read:
            git(self.main, "update-ref", "refs/heads/linked", "main")  # its index stays
            wait_until(lambda: self.reader.state(str(self.linked)) == WorktreeState(1))
            self.settle()

        self.assertEqual({c.args[0] for c in read.call_args_list}, {str(self.linked)})

    @unittest.skipUnless(WATCHED, "nothing watches folders here")
    def test_a_reftable_repositorys_ref_move_is_seen(self):
        """RZG-152: its refs live in reftable/; tables.list doesn't say which moved."""
        main = self.tmp / "reftable"

        try:
            git(self.tmp, "init", "-q", "--ref-format=reftable", "-b", "main", str(main))
        except subprocess.CalledProcessError:
            self.skipTest("this git has no reftable")

        commit_file(main, "a.txt", "1\n", "first")
        linked = self.tmp / "rt-linked"
        git(main, "worktree", "add", "-q", "-b", "linked", str(linked))
        self.reader.shutdown()
        self.main = main
        self.reader = self.make_reader()
        self.assertIn(str(main / ".git" / "reftable"), self.reader.watched)
        self.assertIn(str(main / ".git" / "worktrees" / "rt-linked" / "reftable"),
                      self.reader.watched)
        commit_file(main, "b.txt", "b\n", "second")
        git(main, "update-ref", "refs/heads/linked", "main")  # linked's index stays: 1 staged
        wait_until(lambda: self.reader.state(str(linked)) == WorktreeState(1))

    @unittest.skipUnless(WATCHED, "nothing watches folders here")
    def test_a_remote_ref_move_reads_only_the_upstream_counts(self):
        clone = clone_repo(self.main, self.tmp / "clone")
        feature = self.tmp / "feature"
        git(clone, "worktree", "add", "-q", "-b", "feature", "--track", str(feature), "origin/main")
        self.reader.shutdown()
        self.main = clone
        self.reader = self.make_reader()
        self.assertEqual(self.reader.state(str(feature)), WorktreeState(0, "origin/main", 0, 0))
        commit_file(clone, "b.txt", "b", "on main")

        with mock.patch.object(worktree_reader, "worktree_state",
                               wraps=worktree_reader.worktree_state) as read:
            git(clone, "update-ref", "refs/remotes/origin/main", "main")
            wait_until(lambda: self.reader.state(str(feature)) == WorktreeState(0, "origin/main",
                                                                                0, 1))
            self.settle()

        read.assert_not_called()
        self.assertEqual(worktree_state(feature), WorktreeState(0, "origin/main", 0, 1))

    def test_changes_are_merged(self):
        reader = self.make_reader(delay_ms=50, max_delay_ms=1000)
        self.reader = reader
        common = str(self.main / ".git")

        with mock.patch.object(reader, "_request") as request:
            for _ in range(3):
                reader._on_events((InotifyEvent(os.path.join(common, "worktrees", "linked"), "index",
                                                IN_CREATE),))
                pump(10)

            self.assertEqual(request.call_count, 0)
            wait_until(lambda: request.call_count == 1)

        request.assert_called_once_with({str(self.linked)}, False)
