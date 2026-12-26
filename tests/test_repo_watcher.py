import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from rzgit.core.refresh import Refresh
from rzgit.core.repo_session import RepoSession
from rzgit.core import repo_watcher
from rzgit.core.repo_watcher import REF_PARTS, RepoWatcher, _FolderTree
from tests.support import (SignalRecorder, commit_file, git, make_repo, not_on_windows, pump,
                           qt_app, remove_tree, wait_until)

SETTLE_MS = 80  # quiet time after which nothing more is on its way (delay is 30 ms)


class RepoWatcherTests(unittest.TestCase):
    """Real file changes in a temp repo (spec §4.3)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        (self.path / ".gitignore").write_text("build/\n*.o\n")
        (self.path / "src").mkdir()
        (self.path / "src" / "b.txt").write_text("b")
        (self.path / "build").mkdir()
        git(self.path, "add", ".")
        commit_file(self.path, "a.txt", "a", "first")
        self.session = RepoSession()
        self.watcher = self.make_watcher()
        self.rec = SignalRecorder(self.session, "head_changed", "branches_changed",
                                  "history_changed", "status_changed")
        self.open(self.path)

    def tearDown(self):
        self.watcher.shutdown()
        self.session.shutdown()
        self._tmp.cleanup()

    def make_watcher(self, **kwargs):
        options = {"delay_ms": 30, "max_delay_ms": 300, "max_folders": 10_000, **kwargs}
        watcher = RepoWatcher(self.session, **options)

        if not watcher._folder_watcher.available:
            self.skipTest("no folder watcher")

        return watcher

    def open(self, path):
        self.assertTrue(self.session.open(path))
        self.settle()
        self.rec.clear()
        self.calls = []
        self.recounts = []

        if "refresh" not in vars(self.session):
            real = self.session.refresh

            def spy(parts=Refresh.ALL, *, recount=False):
                # Only the watcher's calls: commands call refresh() themselves.
                if sys._getframe(1).f_code.co_filename == repo_watcher.__file__:
                    self.calls.append(parts)
                    self.recounts.append(recount)

                real(parts, recount=recount)

            self.session.refresh = spy

    def settle(self, timeout=10.0):
        """Wait until the watcher and the session have been idle a while."""
        deadline = time.monotonic() + timeout
        quiet_since = None

        while True:
            pump(5)

            if self.watcher.busy or self.session.busy:
                quiet_since = None
            elif quiet_since is None:
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since > SETTLE_MS / 1000:
                return

            if time.monotonic() > deadline:
                raise AssertionError("watcher still busy")

    def status_paths(self):
        return sorted(f.path for f in self.session.status)

    # ---- the working tree ------------------------------------------------------

    def test_watches_the_folders_git_doesnt_ignore(self):
        self.assertEqual(self.watcher.folder_count, 2)  # the root and src
        self.assertFalse(self.watcher.polling)

    def test_a_file_changed_in_place(self):
        with open(self.path / "a.txt", "a") as f:
            f.write("more")

        self.settle()
        self.assertEqual(self.calls, [Refresh.STATUS])
        self.assertEqual(self.status_paths(), ["a.txt"])

    def test_new_and_deleted_files(self):
        (self.path / "src" / "new.txt").write_text("n")
        self.settle()
        self.assertEqual(self.status_paths(), ["src/new.txt"])
        (self.path / "src" / "b.txt").unlink()
        self.settle()
        self.assertEqual(self.status_paths(), ["src/b.txt", "src/new.txt"])
        self.assertEqual(self.calls, [Refresh.STATUS, Refresh.STATUS])

    def test_ignored_files_cause_no_refresh(self):
        (self.path / "x.o").write_text("o")
        (self.path / "build" / "out").write_text("o")
        (self.path / "src" / "y.o").write_text("o")
        self.settle()
        self.assertEqual(self.calls, [])

    def test_a_burst_is_one_refresh(self):
        for i in range(300):
            (self.path / "src" / f"f{i}.txt").write_text(str(i))

        for i in range(20):
            with open(self.path / "a.txt", "a") as f:
                f.write(str(i))

        self.settle()
        self.assertEqual(self.calls, [Refresh.STATUS])
        self.assertEqual(len(self.session.status), 301)

    def test_a_long_burst_refreshes_at_most_every_max_delay(self):
        end = time.monotonic() + 0.9

        while time.monotonic() < end:
            with open(self.path / "a.txt", "a") as f:
                f.write("x")

            pump(10)

        self.settle()
        self.assertIn(len(self.calls), (2, 3, 4))

    def test_a_change_while_a_task_runs_is_sent_when_the_worker_is_idle(self):
        """The timer fires while a check runs: the change waits for it, then goes
        (spec §4.3, RZG-127)."""
        release = threading.Event()
        self.addCleanup(release.set)
        real = repo_watcher._check

        def held(*args):
            release.wait(10)
            return real(*args)

        with mock.patch.object(repo_watcher, "_check", held):
            (self.path / "new.txt").write_text("n")  # a name to check: a task
            wait_until(lambda: self.watcher._worker.busy, what="a check to start")

            git(self.path, "branch", "other")  # a ref change, while the check runs
            pump(SETTLE_MS * 3)  # its timer fired: it waits for the check
            self.assertTrue(self.watcher._flush_waiting)
            self.assertFalse(any(Refresh.BRANCHES in parts for parts in self.calls))
            release.set()
            self.settle()

        self.assertTrue(any(Refresh.BRANCHES in parts for parts in self.calls))
        self.assertFalse(self.watcher._flush_waiting)

    def test_a_task_that_raises_is_reported_and_the_watch_goes_on(self):
        """Any exception, a bug included, refreshes everything and frees the
        watcher, so later changes still show (RZG-120)."""
        with (mock.patch.object(repo_watcher, "_check", side_effect=RuntimeError("boom")),
              self.assertLogs("rzgit.core.background_worker", "ERROR"),
              self.assertLogs("rzgit.core.repo_watcher", "WARNING")):
            (self.path / "n").mkdir()
            self.settle()

        self.assertIn(Refresh.ALL, self.calls)
        self.assertFalse(self.watcher._worker.busy)
        (self.path / "src" / "new.txt").write_text("n")
        self.settle()
        self.assertEqual(self.status_paths(), ["src/new.txt"])

    def checked(self, call):
        """The names ``Repo.ignored`` (``check-ignore``) is asked about while ``call`` runs
        and the watcher settles."""
        asked = []
        real = repo_watcher.Repo.ignored

        def spy(repo, paths):
            asked.extend(paths)
            return real(repo, paths)

        with mock.patch.object(repo_watcher.Repo, "ignored", spy):
            call()
            self.settle()

        return asked

    def test_an_ignored_name_is_checked_once(self):
        # RZG-157: a swap file or a log written again and again.
        write = lambda text: (self.path / "src" / "x.o").write_text(text)
        self.assertEqual(self.checked(lambda: write("1")), ["src/x.o"])
        self.assertEqual(self.checked(lambda: write("2")), [])
        self.assertEqual(self.calls, [])

    def test_a_new_file_git_keeps_counts_every_time(self):
        for text in ("1", "2"):
            self.calls.clear()
            (self.path / "src" / "new.txt").write_text(text)
            self.settle()
            self.assertIn(Refresh.STATUS, self.calls, text)

    def test_a_forced_add_makes_it_count_again(self):
        (self.path / "src" / "x.o").write_text("1")
        self.settle()
        git(self.path, "add", "-f", "src/x.o")  # an index change
        self.settle()
        self.calls.clear()
        (self.path / "src" / "x.o").write_text("2")
        self.settle()
        self.assertIn(Refresh.STATUS, self.calls)

    def test_a_changed_gitignore_checks_it_again(self):
        (self.path / "src" / "x.o").write_text("1")
        self.settle()
        (self.path / ".gitignore").write_text("build/\n")  # *.o no longer ignored
        self.settle()
        self.calls.clear()
        (self.path / "src" / "x.o").write_text("2")
        self.settle()
        self.assertIn(Refresh.STATUS, self.calls)

    def test_a_config_change_forgets_them(self):
        (self.path / "src" / "x.o").write_text("1")
        self.settle()
        self.assertEqual(self.watcher._ignored, {"src/x.o"})
        git(self.path, "config", "core.excludesFile", str(self.path / "excludes"))
        self.settle()
        self.assertEqual(self.watcher._ignored, set())

    def test_a_check_that_ran_across_a_rule_change_isnt_remembered(self):
        clears = self.watcher._ignored_clears
        self.watcher._forget_ignored()  # e.g. a `git add -f` while it ran
        result = repo_watcher._CheckResult(frozenset(), (), None, frozenset({"src/x.o"}))
        self.watcher._apply_check(result, Refresh(0), False, clears)
        self.assertEqual(self.watcher._ignored, set())
        self.watcher._apply_check(result, Refresh(0), False, self.watcher._ignored_clears)
        self.assertEqual(self.watcher._ignored, {"src/x.o"})

    def test_at_most_so_many_ignored_names_are_remembered(self):
        with mock.patch.object(repo_watcher, "_MAX_IGNORED", 2):
            for n in range(5):
                (self.path / "src" / f"t{n}.o").write_text("x")
                self.settle()
                self.assertLessEqual(len(self.watcher._ignored), 2)

    def test_new_folders_are_watched(self):
        (self.path / "n" / "m").mkdir(parents=True)
        self.settle()
        self.assertEqual(self.watcher.folder_count, 4)
        (self.path / "n" / "m" / "f.txt").write_text("f")
        self.settle()
        self.assertEqual(self.status_paths(), ["n/m/f.txt"])

    def test_new_ignored_folders_arent(self):
        (self.path / "src" / "build" / "deep").mkdir(parents=True)
        self.settle()
        self.assertEqual(self.watcher.folder_count, 2)
        self.assertEqual(self.calls, [])

    def test_a_deleted_folder(self):
        (self.path / "src" / "b.txt").unlink()
        (self.path / "src").rmdir()
        self.settle()
        self.assertEqual(self.watcher.folder_count, 1)
        self.assertEqual(self.status_paths(), ["src/b.txt"])

    def watched(self):
        """The working tree folders watched, and the ones the system still watches."""
        rels = (self.watcher._rel(folder) for folder in self.watcher._folder_watcher.folders)
        in_system = sorted(r for r in rels
                            if r is not None and r != ".git" and not r.startswith(".git/"))
        return sorted(self.watcher._worktree), in_system

    def test_a_deleted_tree_of_two_thousand_folders(self):
        # rm -rf reports each folder bottom-up; each is unwatched in its own size (RZG-133).
        for i in range(40):
            for j in range(50):
                (self.path / "big" / f"d{i}" / f"e{j}").mkdir(parents=True)

        (self.path / "big" / "d0" / "e0" / "f.txt").write_text("f")
        (self.path / "big2").mkdir()  # a name that starts like it
        self.settle()
        self.assertEqual(self.watcher.folder_count, 2 + 1 + 40 + 2_000 + 1)
        remove_tree(self.path / "big")
        self.settle()
        self.assertEqual(self.watched(), (["", "big2", "src"],) * 2)

    def test_after_an_overflow_only_folders_still_there_are_counted(self):  # RZG-169
        for i in range(5):
            (self.path / "t" / f"d{i}").mkdir(parents=True)
            (self.path / "t" / f"d{i}" / "f.txt").write_text("f")

        git(self.path, "add", "t")
        git(self.path, "commit", "-q", "-m", "t")
        self.settle()
        self.assertEqual(self.watcher.folder_count, 2 + 6)
        # Fill the kernel's queue, then delete the tracked tree: its IN_IGNORED events
        # are dropped, and its folders are still in the index.
        limit = (15_000 if sys.platform == "win32"  # more than its buffer holds
                 else int(Path("/proc/sys/fs/inotify/max_queued_events").read_text()))

        for n in range(limit + 10):
            (self.path / f"flood{n}").touch()

        remove_tree(self.path / "t")
        self.settle(timeout=30)
        self.assertEqual(self.watched(), (["", "src"],) * 2)
        self.assertEqual(self.watcher.folder_count, 2)

    def test_a_tree_moved_away(self):
        # Only the moved folder reports it; the folders under it go with it.
        (self.path / "n" / "m" / "k").mkdir(parents=True)
        (self.path / "n2").mkdir()
        self.settle()
        self.assertEqual(self.watcher.folder_count, 6)
        (self.path / "n").rename(Path(self._tmp.name) / "away")
        self.settle()
        self.assertEqual(self.watched(), (["", "n2", "src"],) * 2)

    def test_a_changed_gitignore_rebuilds_the_watch_set(self):
        (self.path / "tmp").mkdir()
        self.settle()
        self.assertEqual(self.watcher.folder_count, 3)

        with open(self.path / ".gitignore", "a") as f:
            f.write("tmp/\n")

        self.settle()
        self.assertEqual(self.watcher.folder_count, 2)

    # ---- the git dir -------------------------------------------------------------

    def test_a_commit_outside_the_app(self):
        commit_file(self.path, "a.txt", "2", "second")
        self.settle()
        self.assertEqual([c.subject for c in self.session.history], ["second", "first"])
        self.assertEqual(self.session.commit_count, 2)
        self.assertTrue(all(part in REF_PARTS | Refresh.STATUS for part in self.calls))
        self.assertLessEqual(len(self.calls), 2)

    def test_a_remote_or_upstream_set_outside_the_app(self):
        git(self.path, "remote", "add", "origin", "https://example.invalid/x.git")
        self.settle()
        self.assertEqual(self.calls, [Refresh.BRANCHES | Refresh.REMOTES])
        self.assertEqual(self.session.remotes, ("origin",))

    def test_stashes_made_and_dropped_outside_the_app(self):
        """RZG-36: refs/stash changes, dropping an older stash too."""
        (self.path / "a.txt").write_text("older")
        git(self.path, "stash", "push", "-q", "-m", "older")
        (self.path / "a.txt").write_text("newer")
        git(self.path, "stash", "push", "-q", "-m", "newer")
        self.settle()
        self.assertEqual([s.message for s in self.session.stashes], ["newer", "older"])
        git(self.path, "stash", "drop", "-q", "stash@{1}")
        self.settle()
        self.assertEqual([s.message for s in self.session.stashes], ["newer"])

    def changed(self, *args):
        """Run git outside the app; what the watcher asked for, and whether to recount."""
        self.calls.clear()
        self.recounts.clear()
        git(self.path, *args)
        self.settle()
        return self.calls[:], any(self.recounts)

    def test_each_ref_namespace_reloads_only_what_it_affects(self):
        # RZG-154: a fetch, a tag or maintenance's prefetch can't move HEAD.
        head = self.session.head_sha
        remote = Refresh.BRANCHES | Refresh.REFS
        self.assertEqual(self.changed("update-ref", "refs/remotes/origin/main", head),
                         ([remote], False))
        self.assertEqual(self.changed("tag", "v1"), ([Refresh.REFS], False))
        self.assertEqual(self.changed("update-ref", "refs/prefetch/remotes/origin/main", head),
                         ([], False))
        self.assertEqual(self.changed("update-ref", "refs/notes/commits", head),
                         ([REF_PARTS], False))  # not on the list: it may move anything
        self.assertEqual(self.changed("branch", "side"), ([REF_PARTS], False))
        commit_file(self.path, "a.txt", "2", "second")
        self.settle()
        self.assertEqual(self.changed("update-ref", f"refs/replace/{self.session.head_sha}",
                                      head), ([REF_PARTS], True))  # same HEAD, fewer commits

    def test_a_stash_reloads_the_stashes_and_the_status_only(self):
        (self.path / "a.txt").write_text("changed")
        self.settle()
        calls, _ = self.changed("stash", "push", "-q")
        parts = Refresh(0)

        for p in calls:
            parts |= p

        self.assertEqual(parts, Refresh.STASHES | Refresh.STATUS)

    def test_a_shallow_clone_deepened_recounts(self):
        self.calls.clear()
        (self.path / ".git" / "shallow").write_text(self.session.head_sha + "\n")
        self.settle()
        self.assertEqual((self.calls, any(self.recounts)), ([REF_PARTS], True))

    def test_a_reftable_repositorys_ref_changes_reload_the_ref_parts(self):
        """RZG-152: its refs live in reftable/, not refs/ (git's default from 3.0)."""
        path = Path(self._tmp.name) / "reftable"

        try:
            git(self._tmp.name, "init", "-q", "--ref-format=reftable", "-b", "main", str(path))
        except subprocess.CalledProcessError:
            self.skipTest("this git has no reftable")

        commit_file(path, "a.txt", "1", "first")
        self.open(path)
        head = self.session.head_sha
        commit_file(path, "a.txt", "2", "second")  # outside the app: HEAD's branch moves
        self.settle()
        self.assertEqual(self.calls, [REF_PARTS | Refresh.STATUS])  # the index too
        self.assertNotEqual(self.session.head_sha, head)
        self.calls.clear()
        git(path, "branch", "other")  # a ref alone
        self.settle()
        self.assertEqual(self.calls, [REF_PARTS])

    def test_a_network_commands_remote_and_tag_changes_are_its_own(self):
        # RZG-154: the session refreshes BRANCHES when it ends; HEAD's moves still count.
        head = self.session.head_sha
        self.session.network_changed.emit(object())  # a fetch starts
        self.assertEqual(self.changed("update-ref", "refs/remotes/origin/main", head), ([], False))
        self.assertEqual(self.changed("tag", "v1"), ([], False))
        self.assertEqual(self.changed("branch", "side"), ([REF_PARTS], False))
        self.calls.clear()
        git(self.path, "update-ref", "refs/remotes/origin/side", head)  # still in the kernel's queue
        self.session.network_changed.emit(None)  # it ends: read first, so dropped too
        self.settle()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.changed("update-ref", "refs/remotes/origin/x", head),
                         ([Refresh.BRANCHES | Refresh.REFS], False))  # counts again

    def test_branches_and_checkout_outside_the_app(self):
        git(self.path, "branch", "feature/x")
        self.settle()
        self.assertEqual({b.name for b in self.session.branches}, {"main", "feature/x"})
        git(self.path, "checkout", "-q", "feature/x")
        self.settle()
        self.assertEqual(self.session.head, "feature/x")
        git(self.path, "branch", "feature/y")  # in the refs folder made meanwhile
        self.settle()
        self.assertIn("feature/y", {b.name for b in self.session.branches})

    def test_a_linked_worktree(self):
        other = Path(self._tmp.name) / "linked"
        git(self.path, "worktree", "add", "-q", "-b", "side", str(other))
        self.open(other)
        commit_file(other, "a.txt", "side", "on side")
        self.settle()
        self.assertEqual(self.session.history[0].subject, "on side")

    # ---- the app's own work ------------------------------------------------------

    def test_the_apps_own_commands_dont_refresh_again(self):
        (self.path / "a.txt").write_text("changed")
        (self.path / "new.txt").write_text("n")
        self.settle()
        self.calls.clear()
        self.session.stage(["a.txt"])
        self.settle()
        self.session.unstage(["a.txt"])
        self.settle()
        self.session.stage_all()
        self.settle()
        self.session.commit("second")
        self.settle()
        self.assertEqual(self.session.history[0].subject, "second")
        self.assertEqual(self.calls, [])

    def test_a_discard_doesnt_refresh_again(self):
        (self.path / "a.txt").write_text("changed")
        self.settle()
        self.calls.clear()
        self.session.discard(["a.txt"])
        self.settle()
        self.assertEqual(self.session.status, ())
        self.assertEqual(self.calls, [])

    def commit_unseen(self, branch, name):
        """Commit a new file ``name`` on ``branch`` without touching the working tree."""
        blob_file = Path(self._tmp.name) / "blob"  # outside the repository
        blob_file.write_text(name)
        blob = git(self.path, "hash-object", "-w", str(blob_file)).strip()
        env = {"GIT_INDEX_FILE": str(Path(self._tmp.name) / "index")}
        git(self.path, "read-tree", branch, env=env)
        git(self.path, "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", env=env)
        tree = git(self.path, "write-tree", env=env).strip()
        commit = git(self.path, "commit-tree", tree, "-p", branch, "-m", name).strip()
        git(self.path, "update-ref", f"refs/heads/{branch}", commit)

    def test_a_switch_s_own_writes_don_t_refresh_again_but_its_new_folders_are_watched(self):
        """RZG-166: the Switch reloads STATUS itself; a second one would queue behind it."""
        self.first_branch = self.session.head
        git(self.path, "switch", "-q", "-c", "other")
        (self.path / "lib" / "deep").mkdir(parents=True)
        (self.path / "lib" / "deep" / "x.txt").write_text("x")
        (self.path / "a.txt").write_text("on other")
        git(self.path, "add", ".")
        git(self.path, "commit", "-q", "-m", "other")
        git(self.path, "switch", "-q", "-")
        self.commit_unseen("other", "c.txt")  # a name the watcher has never seen
        self.settle()
        folders = self.watcher.folder_count
        self.calls.clear()
        self.session.switch_branch("other")
        self.settle()
        self.assertEqual(self.session.head, "other")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.watcher.folder_count, folders + 2)  # lib and lib/deep
        (self.path / "lib" / "deep" / "x.txt").write_text("edited")  # after it: counts
        self.settle()
        self.assertEqual(self.calls, [Refresh.STATUS])
        self.assertIn("lib/deep/x.txt", self.status_paths())
        git(self.path, "checkout", "-q", "--", ".")
        self.settle()
        self.calls.clear()
        self.session.switch_branch(self.first_branch)  # lib/ goes: unwatched, no refresh
        self.settle()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.watcher.folder_count, folders)

    def test_a_stash_push_and_pop_don_t_refresh_again(self):
        (self.path / "a.txt").write_text("changed")
        (self.path / "src" / "b.txt").write_text("changed too")
        self.settle()
        self.calls.clear()
        self.session.stash_changes("wip")
        self.settle()
        self.assertEqual(self.session.status, ())
        self.session.apply_stash(self.session.stashes[0].sha, pop=True)
        self.settle()
        self.assertEqual(sorted(self.status_paths()), ["a.txt", "src/b.txt"])
        self.assertEqual(self.calls, [])

    def test_a_refresh_causes_no_refresh(self):
        (self.path / "a.txt").write_text("a")  # same content: the index's stat info is stale
        self.settle()
        self.calls.clear()
        self.session.refresh()
        self.settle()
        self.assertEqual(self.calls, [])

    def test_an_edit_during_a_command_still_counts(self):
        (self.path / "a.txt").write_text("changed")
        self.settle()
        self.session.stage(["a.txt"])
        (self.path / "src" / "b.txt").write_text("edited")  # while the stage is in flight
        self.settle()
        self.assertIn("src/b.txt", self.status_paths())

    # ---- focus, the cap, closing ---------------------------------------------------

    def test_becoming_active_again_refreshes_everything(self):
        self.watcher.set_active(True)  # the first time: open() just loaded everything
        self.assertEqual(self.calls, [])
        self.watcher.set_active(False)
        self.watcher.set_active(True)
        self.assertEqual(self.calls, [Refresh.ALL])
        self.settle()

    def test_over_the_cap_the_status_is_polled_while_active(self):
        self.watcher.shutdown()
        self.watcher = self.make_watcher(max_folders=1, poll_ms=40)
        self.watcher._on_repo_changed(self.session.repo)
        self.settle()
        self.assertTrue(self.watcher.polling)
        self.assertEqual(self.watcher.folder_count, 0)
        pump(150)
        self.assertEqual(self.calls, [])  # not active yet
        self.watcher.set_active(True)
        (self.path / "a.txt").write_text("changed")
        pump(150)
        self.watcher.set_active(False)
        self.settle()
        self.assertIn(Refresh.STATUS, self.calls)
        self.assertEqual(self.status_paths(), ["a.txt"])



class FolderTreeTests(unittest.TestCase):
    """The watched folders, indexed by parent (RZG-133)."""

    def tree(self, *folders):
        tree = _FolderTree()

        for rel in folders:
            tree.add(rel)

        return tree

    def test_a_subtree_goes_and_a_name_that_starts_like_it_stays(self):
        tree = self.tree("", "src", "src/a", "src/a/b", "src2", "src2/c")
        self.assertEqual(sorted(tree.discard_tree("src")), ["src", "src/a", "src/a/b"])
        self.assertEqual(sorted(tree), ["", "src2", "src2/c"])
        self.assertEqual(len(tree), 3)
        self.assertNotIn("src/a", tree)

    def test_folders_under_an_unwatched_folder_are_found_through_it(self):
        tree = self.tree("x/y/z", "x/w")  # x and x/y aren't watched
        self.assertEqual(sorted(tree.discard_tree("x")), ["x/w", "x/y/z"])
        self.assertEqual(len(tree), 0)

    def test_one_folder_goes_and_the_ones_under_it_stay(self):
        tree = self.tree("a", "a/b", "a/b/c")
        tree.discard("a")
        self.assertEqual(sorted(tree), ["a/b", "a/b/c"])
        self.assertEqual(sorted(tree.discard_tree("a")), ["a/b", "a/b/c"])

    def test_bottom_up_one_at_a_time_as_rm_reports_them(self):
        tree = self.tree("", "big", *(f"big/d{i}" for i in range(3)),
                         *(f"big/d{i}/e" for i in range(3)))

        for rel in [*(f"big/d{i}/e" for i in range(3)), *(f"big/d{i}" for i in range(3)), "big"]:
            self.assertEqual(tree.discard_tree(rel), [rel])

        self.assertEqual(sorted(tree), [""])

    def test_no_links_are_left_once_their_folders_are_gone(self):
        tree = self.tree("a/b/c", "a/d", "e")
        tree.discard_tree("a/b")
        tree.discard("a/d")
        tree.discard_tree("e")
        self.assertFalse(any(tree._children.values()))
        self.assertLessEqual(set(tree._children), {""})  # at most the root's, empty

    def test_clear(self):
        tree = self.tree("", "a", "a/b")
        tree.clear()
        self.assertEqual((len(tree), tree.discard_tree("a")), (0, []))


@not_on_windows("no such limit")
class WatchCapTests(unittest.TestCase):
    """The folder cap comes from the system's inotify watches (RZG-162)."""

    def cap(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "max_user_watches"

            if text is not None:
                path.write_text(text)

            with mock.patch.object(repo_watcher, "WATCHES_FILE", str(path)):
                return repo_watcher.watch_cap()

    def test_half_the_watches_at_most_100k(self):
        self.assertEqual(self.cap("8192\n"), 4096)  # the default before Linux 5.11
        self.assertEqual(self.cap("124983\n"), 62491)
        self.assertEqual(self.cap("559380\n"), 100_000)

    def test_an_unreadable_limit_keeps_the_old_cap(self):
        self.assertEqual(self.cap(None), 10_000)  # no such file
        self.assertEqual(self.cap("lots\n"), 10_000)
