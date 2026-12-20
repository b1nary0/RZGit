import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
import threading
from unittest import mock

from rzgit.core import git_commands
from rzgit.core.diff_patch import hunk_lines
from rzgit.core.git_commands import CommandKind
from rzgit.core.refresh import Refresh
from rzgit.core.remote_branch import RemoteBranch
from rzgit.core.repo_session import RepoSession
from rzgit.core.session_viewer import SessionViewer
from rzgit.core.selection import FileSelection, FileSource
from rzgit.git.git_models import Commit, DiffSource, FileStatus, HistoryOrder, Ref, SwitchCheck
from rzgit.git import repo as repo_module
from rzgit.git.repo import GitError, Repo, list_worktrees
from tests.support import (SignalRecorder, commit_file, git, make_branched_repo, make_repo, qt_app,
                           wait_idle)

DATA_SIGNALS = ("head_changed", "head_sha_changed", "branches_changed", "refs_changed",
                "history_changed", "status_changed",
                "stashes_changed", "commit_count_changed")
ALL_SIGNALS = ("repo_changed", *DATA_SIGNALS, "error_occurred")
BUSY = "busy_changed"
A_WORKTREE = FileSelection("a.txt", FileSource.WORKTREE)


class RepoSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.path = make_repo(self.tmp / "repo")
        commit_file(self.path, "a.txt", "1", "first")
        git(self.path, "branch", "feature")
        (self.path / "a.txt").write_text("changed")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.rec = SignalRecorder(self.session, *ALL_SIGNALS)

    def tearDown(self):
        self._tmp.cleanup()

    def open_and_clear(self, path=None):
        self.assertTrue(self.session.open(path or self.path))
        wait_idle(self.session)
        self.rec.clear()

    # ---- open -----------------------------------------------------------

    def test_open_emits_everything_in_order(self):
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["repo_changed", *DATA_SIGNALS])

        s = self.session
        self.assertEqual(s.repo.root.resolve(), self.path.resolve())
        self.assertEqual(s.head, "main")
        self.assertEqual({b.name for b in s.branches}, {"main", "feature"})
        self.assertEqual([c.subject for c in s.history], ["first"])
        self.assertEqual([f.path for f in s.status], ["a.txt"])

        # Values are tuples, and the signal carried the same object.
        for value in (s.branches, s.history, s.status):
            self.assertIsInstance(value, tuple)

        self.assertIs(self.rec.values("history_changed")[0], s.history)

    def test_a_quiet_open_does_not_report(self):
        self.open_and_clear()
        repo = self.session.repo
        self.assertFalse(self.session.open(self.tmp / "gone", report=False))
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), [])
        self.assertIs(self.session.repo, repo)

    def test_failed_open_keeps_current_repo(self):
        self.open_and_clear()
        repo = self.session.repo
        self.assertFalse(self.session.open(self.tmp))  # not a repository
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["error_occurred"])
        self.assertIs(self.session.repo, repo)

    def test_switching_to_equal_data_still_emits(self):
        empty_a = make_repo(self.tmp / "empty_a")
        empty_b = make_repo(self.tmp / "empty_b")
        self.open_and_clear(empty_a)
        # Both repos have identical data (main, nothing else); the second
        # one's must still reach the panels.
        self.assertTrue(self.session.open(empty_b))
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["repo_changed", *DATA_SIGNALS])

    def test_failed_load_during_open_leaves_parts_empty(self):
        self.open_and_clear()
        other = make_repo(self.tmp / "other")
        commit_file(other, "b.txt", "1", "other first")

        with mock.patch.object(Repo, "stream_log", side_effect=GitError("boom")):
            self.assertTrue(self.session.open(other))
            wait_idle(self.session)

        # Head and branches loaded; history failed, so loading stopped. The
        # parts never loaded must not keep the previous repo's data.
        self.assertEqual(
            self.rec.names(),
            ["repo_changed", "head_changed", "head_sha_changed", "branches_changed",
             "refs_changed", "error_occurred",
             "history_changed", "status_changed", "stashes_changed", "commit_count_changed"],
        )
        self.assertEqual(self.session.history, ())
        self.assertEqual(self.session.status, ())
        self.assertIsNone(self.session.commit_count)  # not the old repo's count

    # ---- HEAD: branch and sha (spec §4.1) -------------------------------

    def test_head_sha_is_heads_commit(self):
        self.open_and_clear()
        self.assertEqual(self.session.head_sha, git(self.path, "rev-parse", "HEAD").strip())

    def test_head_sha_is_none_before_the_first_commit(self):
        empty = make_repo(self.tmp / "empty")
        self.open_and_clear(empty)
        self.assertEqual(self.session.head, "main")
        self.assertIsNone(self.session.head_sha)

    def test_a_new_commit_fires_only_head_sha_changed_of_the_two(self):
        self.open_and_clear()
        commit_file(self.path, "b.txt", "1", "second")
        self.session.refresh(Refresh.HEAD)
        wait_idle(self.session)
        sha = git(self.path, "rev-parse", "HEAD").strip()
        self.assertEqual(self.rec.names(), ["head_sha_changed"])
        self.assertEqual(self.rec.values("head_sha_changed"), [sha])
        self.assertEqual(self.session.head_sha, sha)

    def test_switching_at_the_same_commit_fires_only_head_changed(self):
        self.open_and_clear()
        git(self.path, "switch", "-q", "feature")
        self.session.refresh(Refresh.HEAD)
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["head_changed"])
        self.assertEqual(self.session.head, "feature")

    def test_moving_a_detached_head_fires_head_sha_changed(self):
        commit_file(self.path, "b.txt", "1", "second")
        git(self.path, "checkout", "-q", "--detach")
        self.open_and_clear()
        self.assertIsNone(self.session.head)
        git(self.path, "checkout", "-q", "--detach", "HEAD~1")
        self.session.refresh(Refresh.HEAD)
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["head_sha_changed"])
        self.assertEqual(self.session.head_sha, git(self.path, "rev-parse", "HEAD").strip())

    # ---- refresh --------------------------------------------------------

    def test_unchanged_refresh_emits_nothing(self):
        self.open_and_clear()
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.rec.events, [])

    def test_refresh_only_the_parts_asked_for(self):
        self.open_and_clear()
        (self.path / "new.txt").write_text("x")
        git(self.path, "checkout", "-q", "feature")
        self.session.refresh(Refresh.STATUS)
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["status_changed"])
        self.assertEqual(self.session.head, "main")  # HEAD not reloaded

    def test_refresh_emits_only_what_changed(self):
        self.open_and_clear()
        (self.path / "a.txt").write_text("2")
        git(self.path, "add", "a.txt")
        # A later date than the first commit's, always: a commit in the same second would
        # leave the branch's date (Branch.date) as it was, and then the branches wouldn't change.
        env = {**os.environ, "GIT_COMMITTER_DATE": "2099-01-01T00:00:00Z"}
        subprocess.run(["git", "commit", "-q", "-m", "second"], cwd=self.path, check=True,
                       capture_output=True, env=env)
        self.session.refresh()
        wait_idle(self.session)
        # A new commit moves HEAD's sha, its branch's tip date and its ref, and changes
        # history, status and the count; the branch names and which is current stay.
        self.assertEqual(self.rec.names(), ["head_sha_changed", "branches_changed", "refs_changed",
                                            "history_changed", "status_changed",
                                            "commit_count_changed"])

    # ---- refs (RZG-77) ----------------------------------------------------

    def test_refs_are_loaded_with_their_commits(self):
        self.open_and_clear()
        head = self.session.head_sha
        self.assertEqual(self.session.refs, (Ref("refs/heads/feature", head),
                                             Ref("refs/heads/main", head)))

    def test_a_new_tag_is_read_though_head_has_not_moved(self):
        # History runs no git log while HEAD stays, so the refs are read by themselves.
        self.open_and_clear()
        git(self.path, "tag", "v1.0")
        self.session.refresh(Refresh.BRANCHES)
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["refs_changed"])
        self.assertIn(Ref("refs/tags/v1.0", self.session.head_sha), self.session.refs)

    def test_refs_come_with_history_and_not_with_status(self):
        self.open_and_clear()
        git(self.path, "tag", "v1.0")
        self.session.refresh(Refresh.STATUS)
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), [])
        self.session.refresh(Refresh.HISTORY)
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["refs_changed"])

    def test_workspace_files_are_a_part_of_everything(self):
        """RZG-96: the tracked *.code-workspace files, in any folder; not untracked ones."""
        (self.path / "tools").mkdir()
        (self.path / "tools" / "x.code-workspace").write_text("{}")
        (self.path / "loose.code-workspace").write_text("{}")
        git(self.path, "add", "tools/x.code-workspace")
        self.open_and_clear()
        self.assertEqual(self.session.workspace_files, ("tools/x.code-workspace",))
        self.assertIn(Refresh.WORKSPACE_FILES, Refresh.ALL)
        git(self.path, "add", "loose.code-workspace")
        self.session.refresh(Refresh.STATUS)  # not reloaded with the status
        wait_idle(self.session)
        self.assertEqual(self.session.workspace_files, ("tools/x.code-workspace",))
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.session.workspace_files,
                         ("loose.code-workspace", "tools/x.code-workspace"))
        other = make_repo(self.tmp / "other")
        commit_file(other, "b.txt", "1", "other first")
        self.session.open(other)
        wait_idle(self.session)
        self.assertEqual(self.session.workspace_files, ())

    def test_refresh_without_repo_does_nothing(self):
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.rec.events, [])

    def test_refresh_error_reports_once_and_keeps_values(self):
        self.open_and_clear()
        before = (self.session.head, self.session.branches, self.session.history)
        shutil.rmtree(self.path)
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.rec.names(), ["error_occurred"])
        self.assertEqual(
            (self.session.head, self.session.branches, self.session.history), before
        )


    # ---- background loading ----------------------------------------------

    def test_open_returns_before_the_data_arrives(self):
        self.assertTrue(self.session.open(self.path))
        self.assertEqual(self.rec.names(), ["repo_changed"])  # data not loaded yet
        self.assertEqual(self.session.history, ())
        self.assertTrue(self.session.busy)
        wait_idle(self.session)
        self.assertEqual([c.subject for c in self.session.history], ["first"])

    def test_git_runs_off_the_main_thread_and_signals_arrive_on_it(self):
        threads = []
        real_log = Repo.log

        def log(repo, *args, **kwargs):
            threads.append(threading.current_thread())
            return real_log(repo, *args, **kwargs)

        emitted_on = []
        self.session.history_changed.connect(lambda _: emitted_on.append(threading.current_thread()))

        with mock.patch.object(Repo, "log", log):
            self.session.open(self.path)
            wait_idle(self.session)

        self.assertNotEqual(threads, [threading.main_thread()])
        self.assertEqual(emitted_on, [threading.main_thread()])

    def test_refreshes_requested_while_busy_merge_into_one_job(self):
        self.open_and_clear()
        calls = []
        real_status = Repo.status_if_changed

        with mock.patch.object(Repo, "status_if_changed",
                               lambda r, known: calls.append(1) or real_status(r, known)):
            self.session.refresh(Refresh.STATUS)  # starts a job
            self.session.refresh(Refresh.HISTORY)  # these two wait,
            self.session.refresh(Refresh.STATUS)  # merged into one job
            wait_idle(self.session)

        self.assertEqual(len(calls), 2)

    def test_busy_changes_once_per_busy_period(self):
        rec = SignalRecorder(self.session, BUSY)
        self.session.open(self.path)
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(rec.events, [(BUSY, True), (BUSY, False)])

    def test_switching_repos_mid_load_drops_the_old_results(self):
        other = make_repo(self.tmp / "other")
        commit_file(other, "b.txt", "1", "other first")
        self.session.open(self.path)
        self.session.open(other)  # before the first repo's data arrived
        wait_idle(self.session)
        histories = self.rec.values("history_changed")
        self.assertEqual([[c.subject for c in h] for h in histories], [["other first"]])
        self.assertEqual(self.rec.names().count("repo_changed"), 2)

    def test_unexpected_exception_is_reported_and_not_left_busy(self):
        self.open_and_clear()

        with (mock.patch.object(Repo, "status_if_changed", side_effect=RuntimeError("bug")),
              self.assertLogs("rzgit.core.session_job", "ERROR")):
            self.session.refresh(Refresh.STATUS)
            wait_idle(self.session)

        self.assertEqual(self.rec.names(), ["error_occurred"])
        self.assertIn("bug", self.rec.values("error_occurred")[0])
        self.assertFalse(self.session.busy)

    def test_a_job_that_raises_past_its_catches_ends_and_fails_its_commands(self):
        """A bug outside the parts' catches still ends the job: an error, its
        commands failed, and the session free again (RZG-127)."""
        self.open_and_clear()
        (self.path / "new.txt").write_text("n")
        finished = SignalRecorder(self.session, "command_finished")

        with mock.patch("rzgit.core.repo_session.run_job", side_effect=RuntimeError("bug")), \
                self.assertLogs("rzgit.core.background_worker", "ERROR"):
            command = self.session.stage(["new.txt"])
            wait_idle(self.session)

        self.assertEqual(finished.args(), [(command, False)])
        self.assertEqual(self.rec.values("error_occurred"), ["Unexpected error: bug"])
        self.assertEqual(self.session.commands_in_flight, ())
        self.session.refresh(Refresh.STATUS)  # it goes on
        wait_idle(self.session)
        self.assertIn("new.txt", [f.path for f in self.session.status])

    def test_shutdown_drops_queued_work_and_waits(self):
        self.open_and_clear()
        self.session.refresh()
        self.session.shutdown()
        wait_idle(self.session, timeout=1)  # nothing left running
        self.assertEqual(self.rec.events, [])  # the result was dropped


    # ---- the commit count -----------------------------------------------

    def test_count_runs_in_its_own_job_after_history_is_out(self):
        seen_when_counting = []
        real_count = Repo.commit_count

        def count(repo, sha=None):
            seen_when_counting.append(list(self.rec.names()))
            return real_count(repo, sha)

        with mock.patch.object(Repo, "commit_count", count):
            self.session.open(self.path)
            wait_idle(self.session)

        # history and status were emitted before git was asked to count
        self.assertEqual(seen_when_counting, [["repo_changed", *DATA_SIGNALS[:-1]]])
        self.assertEqual(self.session.commit_count, 1)

    def test_count_is_none_until_counted(self):
        self.assertIsNone(self.session.commit_count)
        self.open_and_clear()
        self.assertEqual(self.session.commit_count, 1)

    def test_count_follows_new_commits(self):
        self.open_and_clear()
        commit_file(self.path, "b.txt", "1", "second")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.session.commit_count, 2)
        self.assertEqual(self.rec.values("commit_count_changed"), [2])

    def test_count_alone_runs_in_one_job(self):
        self.open_and_clear()
        jobs = SignalRecorder(self.session, BUSY)
        self.session.refresh(Refresh.COUNT)
        wait_idle(self.session)
        self.assertEqual(jobs.events, [(BUSY, True), (BUSY, False)])

    def test_a_failed_load_reports_once_not_again_for_the_count(self):
        with mock.patch.object(Repo, "stream_log", side_effect=GitError("log broke")):
            self.session.open(self.path)
            wait_idle(self.session)

        self.assertEqual(self.rec.values("error_occurred"), ["log broke"])
        self.assertIsNone(self.session.commit_count)


class SessionQuestionsTests(unittest.TestCase):
    """What can run, asked of the session (spec §4.1, ARCH-12): the current branch,
    Pull, Push and what Amend replaces."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)

    def answers(self):
        s = self.session
        branch = s.current_branch
        return (branch.name if branch else None, s.can_pull, s.can_push, s.amend_target)

    def open(self, repo):
        self.session.open(repo)
        wait_idle(self.session)

    def test_with_no_repository_or_no_commit(self):
        self.assertEqual(self.answers(), (None, False, False, None))
        self.open(make_repo(self.tmp / "empty"))
        self.assertEqual(self.answers(), (None, False, False, None))

    def test_a_branch_without_and_with_an_upstream(self):
        repo = make_repo(self.tmp / "repo")
        commit_file(repo, "a.txt", "1\n", "first")
        self.open(repo)
        head = self.session.head_sha
        self.assertIsNotNone(head)
        self.assertEqual(self.answers(), ("main", False, False, head))  # no remote
        git(self.tmp, "init", "--bare", "-b", "main", "remote.git")
        git(repo, "remote", "add", "origin", str(self.tmp / "remote.git"))
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.answers(), ("main", False, True, head))  # to push and track
        git(repo, "push", "-u", "origin", "main")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.answers(), ("main", True, True, head))

    def test_detached_has_no_branch_but_can_amend(self):
        repo = make_repo(self.tmp / "repo")
        commit_file(repo, "a.txt", "1\n", "first")
        git(repo, "checkout", "--detach")
        self.open(repo)
        self.assertEqual(self.answers(), (None, False, False, self.session.head_sha))
        self.assertIsNotNone(self.session.amend_target)


class JobAppliedTests(unittest.TestCase):
    """One job_applied(parts) per job, after the parts' own signals (RZG-149)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1", "first")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)
        self.rec = SignalRecorder(self.session, *DATA_SIGNALS, "job_applied")

    def applied(self):
        return self.rec.values("job_applied")

    def test_the_first_jobs_after_open_name_every_part(self):
        self.session.open(self.path)
        wait_idle(self.session)
        # Every part is forced (the last commit is stored empty: not asked for); the count
        # walks history, so it follows in a job of its own.
        everything = Refresh.ALL | Refresh.LAST_COMMIT
        self.assertEqual(self.applied(), [everything & ~Refresh.COUNT, Refresh.COUNT])
        names = self.rec.names()
        self.assertEqual(names.index("job_applied"), len(names) - 3)  # after the first job's parts
        self.assertEqual(names[-2:], ["commit_count_changed", "job_applied"])

    def test_it_names_only_the_parts_that_changed(self):
        self.session.open(self.path)
        wait_idle(self.session)
        self.rec.clear()
        (self.path / "a.txt").write_text("changed")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.applied(), [Refresh.STATUS])
        self.assertEqual(self.rec.names(), ["status_changed", "job_applied"])

    def test_a_job_that_changed_nothing_emits_nothing(self):
        self.session.open(self.path)
        wait_idle(self.session)
        self.rec.clear()
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.rec.calls, [])

    def test_a_commit_is_one_job_applied_however_many_parts_moved(self):
        self.session.open(self.path)
        wait_idle(self.session)
        (self.path / "a.txt").write_text("2")
        self.session.stage(["a.txt"])
        wait_idle(self.session)
        self.rec.clear()
        self.session.commit("second")
        wait_idle(self.session)
        moved = Refresh.HEAD | Refresh.BRANCHES | Refresh.HISTORY | Refresh.STATUS | Refresh.REFS
        # The count grows with the history (RZG-171): its own job behind finds it made, so
        # one job_applied names everything.
        self.assertEqual(self.applied(), [moved | Refresh.COUNT])
        self.assertEqual(self.rec.names().count("job_applied"), 1)
        self.assertEqual(self.session.commit_count, 2)

    def test_a_failed_first_load_names_the_parts_it_left_empty(self):
        other = make_repo(Path(self._tmp.name) / "other")
        commit_file(other, "b.txt", "1", "other first")

        with mock.patch.object(Repo, "stream_log", side_effect=GitError("boom")):
            self.session.open(other)
            wait_idle(self.session)

        parts, = self.applied()  # one job: the count behind the failed load is dropped
        self.assertIn(Refresh.STATUS, parts)  # stored empty: the load failed before it
        self.assertEqual(self.session.status, ())


class HistoryPagingTests(unittest.TestCase):
    """History in pages of two commits (spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")

        for n in range(1, 6):
            commit_file(self.path, "a.txt", str(n), f"c{n}")

        page = mock.patch("rzgit.core.session_job.HISTORY_PAGE", 2)
        page.start()
        self.addCleanup(page.stop)
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)
        self.rec = SignalRecorder(self.session, "history_changed", "error_occurred")

    def subjects(self):
        return [c.subject for c in self.session.history]

    def open(self):
        self.session.open(self.path)
        wait_idle(self.session)

    def more(self):
        self.session.load_more_history()
        wait_idle(self.session)

    def logs(self):
        """Every git log History started from now on (RZG-138), as a list that grows."""
        procs, real = [], repo_module.start

        def start(cwd, args, **kwargs):
            proc = real(cwd, args, **kwargs)

            if args[0] == "log":
                procs.append(proc)

            return proc

        self.enterContext(mock.patch.object(repo_module, "start", start))
        return procs

    @staticmethod
    def running(procs):
        return [proc for proc in procs if proc.poll() is None]

    def test_one_git_log_is_parked_between_pages_and_closed_on_quitting(self):
        logs = self.logs()
        self.open()
        reader = self.session._history_reader.reader
        self.assertFalse(reader.ended)  # parked: c3 is held back
        self.more()
        self.assertIs(self.session._history_reader.reader, reader)
        self.assertEqual(len(logs), 1)
        self.session.shutdown()
        self.assertTrue(reader.ended)
        self.assertEqual(self.running(logs), [])  # killed, or ended by itself and reaped

    def test_the_parked_git_log_ends_with_the_history(self):
        logs = self.logs()
        self.open()
        self.more()
        self.more()  # c1: the last
        self.assertTrue(self.session.history_complete)
        self.assertIsNone(self.session._history_reader.reader)
        self.assertEqual(self.running(logs), [])

    def test_another_repository_an_order_or_quitting_closes_it(self):
        other = make_repo(Path(self._tmp.name) / "other")

        for n in range(5):
            commit_file(other, "b.txt", str(n), f"o{n}")

        for change in (lambda: self.session.open(other),
                       lambda: self.session.set_history_order(HistoryOrder.TOPO),
                       self.session.shutdown):
            with self.subTest(change=change):
                self.open()
                reader = self.session._history_reader.reader
                self.assertFalse(reader.ended)
                change()
                self.assertTrue(reader.ended)  # at once: no job was running
                wait_idle(self.session)
                self.assertIsNot(self.session._history_reader.reader, reader)

    def test_the_session_leaves_a_reader_a_job_is_using_to_the_job(self):
        self.open()
        reader = self.session._history_reader.reader
        self.session.load_more_history()  # the job reads from it on the worker
        self.session.set_history_order(HistoryOrder.TOPO)  # while it runs
        self.assertFalse(reader.ended)  # not closed under the job's feet
        wait_idle(self.session)
        self.assertTrue(reader.ended)  # the order's reload replaced it
        self.assertEqual(self.session._history_reader.reader.order, HistoryOrder.TOPO)

    def test_a_reader_read_for_the_repository_open_before_is_closed_when_its_job_ends(self):
        other = make_repo(Path(self._tmp.name) / "other")
        commit_file(other, "b.txt", "1", "o1")
        logs = self.logs()
        self.open()
        self.session._history_reader.close()  # the next page starts a new git log
        self.session.load_more_history()
        self.assertTrue(self.session.busy)
        # While the job runs, and with no history load after it (a commit window's open):
        self.session.open(other, load=Refresh(0))
        wait_idle(self.session)
        self.assertIsNone(self.session._history_reader.reader)
        self.assertEqual(self.running(logs), [])

    def test_a_commit_on_top_reads_only_it_and_keeps_the_parked_reader(self):
        self.open()
        self.more()  # c5 … c2
        reader = self.session._history_reader.reader
        logs = self.logs()
        commit_file(self.path, "a.txt", "6", "c6")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(logs, [])  # O..H through git(), no streamed reload
        self.assertIs(self.session._history_reader.reader, reader)
        self.more()
        self.assertEqual(self.subjects(), ["c6", "c5", "c4", "c3", "c2", "c1"])
        self.assertTrue(self.session.history_complete)
        self.assertEqual(logs, [])  # the page came from the same reader, moved down by one

    def test_complete_with_no_repo_or_no_commits(self):
        self.assertTrue(self.session.history_complete)
        self.session.load_more_history()  # nothing to load from
        self.assertFalse(self.session.busy)
        self.session.open(make_repo(Path(self._tmp.name) / "empty"))
        wait_idle(self.session)
        self.assertTrue(self.session.history_complete)

    def test_pages_append_until_complete(self):
        self.open()
        self.assertEqual(self.subjects(), ["c5", "c4"])
        self.assertFalse(self.session.history_complete)
        first = self.session.history

        self.more()
        self.assertEqual(self.subjects(), ["c5", "c4", "c3", "c2"])
        # The loaded part is the very same objects, so a listener can tell it's an append.
        self.assertTrue(all(a is b for a, b in zip(first, self.session.history)))
        self.more()
        self.assertEqual(self.subjects(), ["c5", "c4", "c3", "c2", "c1"])
        self.assertTrue(self.session.history_complete)

        self.rec.clear()
        self.session.load_more_history()  # complete: does nothing
        self.assertFalse(self.session.busy)
        self.assertEqual(self.rec.events, [])

    def test_a_page_already_on_its_way_is_not_asked_for_twice(self):
        self.open()
        self.session.load_more_history()  # starts a job
        self.session.load_more_history()  # loading already
        self.session.refresh(Refresh.STATUS)
        self.session.load_more_history()  # still the same page
        wait_idle(self.session)
        self.assertEqual(len(self.session.history), 4)

    def test_refresh_of_complete_history_stays_complete(self):
        self.open()
        self.more()
        self.more()
        commit_file(self.path, "a.txt", "6", "c6")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.subjects(), ["c6", "c5", "c4", "c3", "c2", "c1"])
        self.assertTrue(self.session.history_complete)

    def test_a_listener_asking_for_more_while_handling_a_result(self):
        # The view does this: laying out new rows can call fetchMore at once.
        busy = SignalRecorder(self.session, BUSY)
        asked = []

        def on_history(history):
            if len(history) < 4:
                asked.append(len(history))
                self.session.load_more_history()
                self.assertTrue(self.session.busy)

        self.session.history_changed.connect(on_history)
        self.open()
        self.assertEqual(asked, [2])
        self.assertEqual(len(self.session.history), 4)  # the page asked for mid-signal loaded
        self.assertEqual(busy.events, [(BUSY, True), (BUSY, False)])  # one busy period

    def test_a_page_asked_for_with_a_refresh_joins_it(self):
        self.open()
        self.session.refresh(Refresh.STATUS)  # running, so the next two wait together
        self.session.refresh(Refresh.HISTORY)
        self.session.load_more_history()
        wait_idle(self.session)
        self.assertEqual(self.subjects(), ["c5", "c4", "c3", "c2"])

    def test_the_history_index_follows_pages_and_reloads(self):
        # RZG-153: a loaded commit is found by sha, never by walking the history.
        self.open()
        index = self.session.history_index
        seen = []
        self.session.history_changed.connect(
            lambda history: seen.append(self.session.history_index.commits is history))
        self.assertIs(index.commits, self.session.history)
        c4 = self.session.history[1]
        self.assertIs(self.session.history_commit(c4.sha), c4)
        self.more()
        c2 = self.session.history[3]
        self.assertEqual(index.position(c2.sha), 3)
        commit_file(self.path, "a.txt", "6", "c6")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.subjects()[0], "c6")
        self.assertIs(self.session.history_index, index)  # the same object, up to date
        self.assertEqual(index.position(c4.sha), 2)
        self.assertIs(self.session.history_commit(c4.sha), c4)  # prepended: kept (RZG-138)
        git(self.path, "commit", "-q", "--amend", "-m", "c6 amended")  # a rewrite reloads
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(index.position(c4.sha), 2)
        self.assertIsNot(self.session.history_commit(c4.sha), c4)  # reloaded: new objects
        self.assertIsNone(self.session.history_commit("0" * 40))
        self.assertEqual(seen, [True, True, True])  # up to date before history_changed

    def test_switching_repos_starts_from_the_first_page(self):
        self.open()
        self.more()
        other = make_repo(Path(self._tmp.name) / "other")

        for n in range(1, 6):
            commit_file(other, "b.txt", str(n), f"o{n}")

        self.session.open(other)
        self.assertTrue(self.session.history_complete)  # until the new repo loads
        wait_idle(self.session)
        self.assertEqual(self.subjects(), ["o5", "o4"])
        self.assertFalse(self.session.history_complete)


class HistoryDownToTests(unittest.TestCase):
    """RZG-165: load_history_to. Twelve commits on main, c12 newest, in pages of two;
    ``side`` is a branch from c6 that HEAD doesn't reach."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")

        for n in range(1, 13):
            commit_file(self.path, "a.txt", str(n), f"c{n}")

            if n == 6:
                git(self.path, "switch", "-q", "-c", "side")
                commit_file(self.path, "b.txt", "side", "side")
                self.side = git(self.path, "rev-parse", "HEAD").strip()
                git(self.path, "switch", "-q", "-")

        self.sha = {s: git(self.path, "rev-parse", f"main~{12 - int(s[1:])}").strip()
                    for s in ("c5",)}
        page = mock.patch("rzgit.core.session_job.HISTORY_PAGE", 2)
        page.start()
        self.addCleanup(page.stop)
        self.session = RepoSession()
        self.addCleanup(self.session.shutdown)
        self.session.open(self.path)
        wait_idle(self.session)
        self.assertEqual(len(self.session.history), 2)
        self.rec = SignalRecorder(self.session, "history_changed")
        self.ancestor = self.enterContext(
            mock.patch.object(Repo, "is_ancestor", autospec=True, side_effect=Repo.is_ancestor))

    def load_to(self, sha, index):
        self.session.load_history_to(sha, index)
        self.assertEqual(self.session.history_loading_to, sha)
        wait_idle(self.session)
        self.assertIsNone(self.session.history_loading_to)
        return [c.subject for c in self.session.history]

    def test_one_read_down_to_where_the_search_found_it(self):
        subjects = self.load_to(self.sha["c5"], 7)  # c12 … c5: whole pages, then the next
        self.assertEqual(subjects, [f"c{n}" for n in range(12, 4, -1)])
        self.assertEqual(len(self.rec.values("history_changed")), 1)  # one append
        self.ancestor.assert_not_called()
        self.assertFalse(self.session.history_complete)

    def test_elsewhere_it_goes_on_down_to_it_if_head_still_reaches_it(self):
        subjects = self.load_to(self.sha["c5"], 3)  # HEAD moved since the search, say
        self.assertEqual(subjects[-1], "c5")
        self.assertEqual(len(self.rec.values("history_changed")), 1)
        self.ancestor.assert_called_once()

    def test_a_commit_head_doesn_t_reach_reads_no_further(self):
        subjects = self.load_to(self.side, 5)
        self.assertEqual(subjects, [f"c{n}" for n in range(12, 6, -1)])  # down to index 5
        self.assertNotIn("side", subjects)
        self.assertFalse(self.session.history_complete)

    def test_down_to_whole_pages(self):
        c6 = git(self.path, "rev-parse", "main~6").strip()
        subjects = self.load_to(c6, 6)  # five more: three pages
        self.assertEqual(len(subjects), 8)
        self.assertEqual(subjects[6], "c6")
        self.ancestor.assert_not_called()  # found where the read ended up

    def test_asked_while_a_job_runs_it_comes_with_the_next(self):
        self.session.load_more_history()  # a page alone: nothing else follows it
        self.assertTrue(self.session.busy)
        self.session.load_history_to(self.sha["c5"], 7)
        self.assertEqual(self.session.history_loading_to, self.sha["c5"])
        wait_idle(self.session)
        self.assertEqual(self.session.history[-1].subject, "c5")

    def test_an_unknown_place_goes_on_down_to_it(self):
        self.assertEqual(self.load_to(self.sha["c5"], -1)[-1], "c5")

    def test_nothing_once_history_is_complete(self):
        while not self.session.history_complete:
            self.session.load_more_history()
            wait_idle(self.session)

        self.session.load_history_to(self.sha["c5"], 7)
        self.assertIsNone(self.session.history_loading_to)
        self.assertFalse(self.session.busy)


class ProcessCountTests(unittest.TestCase):
    """The git processes a refresh runs (RZG-156)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1", "first")
        commit_file(self.path, "a.txt", "2", "second")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)
        self.calls = []
        real, calls = Repo.git, self.calls

        def spy(repo, *args, **kwargs):
            calls.append(next(a for a in args if not a.startswith("-")))
            return real(repo, *args, **kwargs)

        patch = mock.patch.object(Repo, "git", spy)
        patch.start()
        self.addCleanup(patch.stop)
        self.session.open(self.path)
        wait_idle(self.session)

    def run_(self, call):
        self.calls.clear()
        call()
        wait_idle(self.session)
        return sorted(self.calls)

    def test_the_focus_refresh(self):
        calls = self.run_(lambda: self.session.refresh(Refresh.ALL))
        self.assertEqual(calls, sorted(["rev-parse", "for-each-ref", "for-each-ref", "status",
                                        "stash", "rev-parse", "config", "ls-files"]))



class RefWalkTests(unittest.TestCase):
    """The count and --merged walk the history: only when HEAD or a tip moved (RZG-154)."""

    REFS = Refresh.HEAD | Refresh.BRANCHES | Refresh.HISTORY | Refresh.STASHES | Refresh.COUNT

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1", "first")
        git(self.path, "branch", "old")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)
        self.walks = []
        real = Repo.git
        walks = self.walks

        def spy(repo, *args, **kwargs):
            if "--count" in args:
                walks.append("count")
            elif "--merged" in args:
                walks.append("merged")

            return real(repo, *args, **kwargs)

        patch = mock.patch.object(Repo, "git", spy)
        patch.start()
        self.addCleanup(patch.stop)
        self.session.open(self.path)
        wait_idle(self.session)

    def refresh(self, parts, **kwargs):
        self.walks.clear()
        self.session.refresh(parts, **kwargs)
        wait_idle(self.session)
        return sorted(self.walks)

    def test_the_first_load_walks_both(self):
        self.assertEqual(sorted(self.walks), ["count", "merged"])
        self.assertEqual(self.session.commit_count, 1)

    def test_recount_walks_both_even_in_a_later_job(self):
        # REF_PARTS loads HISTORY, so its count waits for the next job: the recount waits too.
        self.assertEqual(self.refresh(self.REFS, recount=True), ["count", "merged"])
        self.assertEqual(self.refresh(self.REFS), [])  # once

    # ---- RZG-171: a HEAD move that only added commits grows the count, no walk ----

    def test_commits_on_top_grow_the_count_without_a_walk(self):
        commit_file(self.path, "a.txt", "2", "second")
        self.assertNotIn("count", self.refresh(self.REFS))
        self.assertEqual(self.session.commit_count, 2)

        for n in range(3):  # several at once
            commit_file(self.path, "a.txt", f"x{n}", f"more {n}")

        self.assertNotIn("count", self.refresh(self.REFS))
        self.assertEqual(self.session.commit_count, 5)
        self.assertEqual(self.session.commit_count, Repo(self.path).commit_count())

    def test_a_commit_after_a_recount_grows_the_count(self):
        self.refresh(self.REFS, recount=True)
        commit_file(self.path, "a.txt", "2", "second")
        self.assertNotIn("count", self.refresh(self.REFS))
        self.assertEqual(self.session.commit_count, 2)

    def test_a_commit_with_a_recount_walks(self):
        commit_file(self.path, "a.txt", "2", "second")
        self.assertIn("count", self.refresh(self.REFS, recount=True))
        self.assertEqual(self.session.commit_count, 2)

    def test_a_reset_walks(self):
        commit_file(self.path, "a.txt", "2", "second")
        self.refresh(self.REFS)
        git(self.path, "reset", "-q", "--hard", "HEAD~1")
        self.assertIn("count", self.refresh(self.REFS))
        self.assertEqual(self.session.commit_count, 1)

    def test_a_count_made_elsewhere_never_grows(self):
        """A count made at another commit than History's top (here, a reset reloaded
        History without counting) isn't grown: it walks."""
        commit_file(self.path, "a.txt", "2", "second")
        self.refresh(self.REFS)
        git(self.path, "reset", "-q", "--hard", "HEAD~1")
        self.refresh(Refresh.HEAD | Refresh.HISTORY)  # no COUNT: still the old commit's 2
        self.assertEqual(self.session.commit_count, 2)
        commit_file(self.path, "a.txt", "3", "third")  # on top of History's new top
        self.assertIn("count", self.refresh(self.REFS))
        self.assertEqual(self.session.commit_count, 2)

    def test_a_commit_while_a_recount_is_due_walks_without_growing(self):
        """A recount that reloaded History but hasn't counted yet: the count it walks
        replaces the old one; growing the old one would show a wrong count first."""
        commit_file(self.path, "a.txt", "2", "second")
        commit_file(self.path, "a.txt", "3", "third")
        self.refresh(self.REFS)
        self.assertEqual(self.session.commit_count, 3)
        git(self.path, "replace", "--graft", "HEAD")  # third becomes a root: 1 commit
        self.refresh(Refresh.HEAD | Refresh.HISTORY, recount=True)  # the count isn't read
        commit_file(self.path, "a.txt", "4", "fourth")
        counts = SignalRecorder(self.session, "commit_count_changed")
        self.assertIn("count", self.refresh(self.REFS))
        self.assertEqual(counts.values("commit_count_changed"), [2])  # fourth, grafted third

    def test_reopening_counts_even_if_a_commit_grows_history_meanwhile(self):
        """A forced count (just opened) walks: a commit on top during the first load
        doesn't grow the count it had before."""
        commit_file(self.path, "a.txt", "2", "second")
        self.refresh(self.REFS)
        release = threading.Event()
        real = Repo.stashes

        def stashes(repo, *args, **kwargs):  # the first load waits here, HEAD already read
            release.wait(10)
            return real(repo, *args, **kwargs)

        self.walks.clear()

        with mock.patch.object(Repo, "stashes", stashes):
            self.session.open(self.path)
            commit_file(self.path, "a.txt", "3", "third")
            self.session.refresh(self.REFS)  # queued behind the first load
            release.set()
            wait_idle(self.session)

        self.assertIn("count", self.walks)
        self.assertEqual(self.session.commit_count, 3)

    def test_a_merge_of_a_side_branch_walks(self):
        git(self.path, "switch", "-q", "-c", "side")
        commit_file(self.path, "b.txt", "1", "on side")
        git(self.path, "switch", "-q", "main")
        commit_file(self.path, "a.txt", "2", "on main")
        self.refresh(self.REFS)
        git(self.path, "merge", "-q", "--no-edit", "side")  # brings in a commit not on top
        self.assertIn("count", self.refresh(self.REFS))
        self.assertEqual(self.session.commit_count, 4)

    def test_a_reopened_repository_counts_again(self):
        self.walks.clear()
        self.session.open(self.path)
        wait_idle(self.session)
        self.assertEqual(sorted(self.walks), ["count", "merged"])
        self.assertEqual(self.session.commit_count, 1)

    def test_a_new_tag_reads_the_shown_commits_refs_again(self):
        sha = self.session.head_sha
        self.viewer.request_commit_details(sha)
        wait_idle(self.session)
        self.assertNotIn("tag: v1", self.viewer.commit_details.refs)
        git(self.path, "tag", "v1")
        self.session.refresh(Refresh.REFS)  # what the watcher asks for a tag
        wait_idle(self.session)
        self.assertIn("tag: v1", self.viewer.commit_details.refs)


class ShallowCloneTests(unittest.TestCase):
    """A shallow clone deepened gains history without moving HEAD (RZG-152)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        origin = make_repo(Path(self._tmp.name) / "origin")

        for i in range(3):
            commit_file(origin, "a.txt", str(i), f"commit {i}")

        self.path = Path(self._tmp.name) / "clone"
        git(self._tmp.name, "clone", "-q", "--depth", "1", origin.as_uri(), str(self.path))
        self.session = RepoSession()
        self.addCleanup(self.session.shutdown)
        self.session.open(self.path)
        wait_idle(self.session)

    def test_unshallow_shows_the_new_commits(self):
        self.assertEqual(len(self.session.history), 1)
        head = self.session.head_sha
        git(self.path, "fetch", "-q", "--unshallow")
        self.assertEqual(git(self.path, "rev-parse", "HEAD").strip(), head)  # HEAD stays
        # What the watcher sends for `shallow` (spec §4.3).
        self.session.refresh(Refresh.HEAD | Refresh.HISTORY | Refresh.COUNT, recount=True)
        wait_idle(self.session)
        self.assertEqual([c.subject for c in self.session.history],
                         ["commit 2", "commit 1", "commit 0"])
        self.assertTrue(self.session.history_complete)
        self.assertEqual(self.session.commit_count, 3)

    def test_without_recount_an_unmoved_head_reads_no_history(self):
        git(self.path, "fetch", "-q", "--unshallow")
        self.session.refresh(Refresh.HISTORY)
        wait_idle(self.session)
        self.assertEqual(len(self.session.history), 1)  # RZG-138: nothing read


class HistoryOrderTests(unittest.TestCase):
    """History in date or topological order (RZG-58), in pages of three commits: the
    first three differ between the two."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_branched_repo(Path(self._tmp.name) / "repo")
        page = mock.patch("rzgit.core.session_job.HISTORY_PAGE", 3)
        page.start()
        self.addCleanup(page.stop)
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)
        self.repo = Repo(self.path)
        self.assertNotEqual(self.expected(HistoryOrder.DATE, 3), self.expected(HistoryOrder.TOPO, 3))

    def subjects(self):
        return [c.subject for c in self.session.history]

    def expected(self, order, n):
        return [c.subject for c in self.repo.log(n, order=order)]

    def more(self):
        self.session.load_more_history()
        wait_idle(self.session)

    def test_date_order_by_default_with_parents(self):
        self.assertIs(self.session.history_order, HistoryOrder.DATE)
        self.session.open(self.path)
        wait_idle(self.session)
        self.more()
        self.assertEqual(self.subjects(), ["merge", "s2", "m1", "s1", "a"])
        self.assertEqual(len(self.session.history[0].parents), 2)

    def test_another_order_reloads_from_the_top_and_pages_in_it(self):
        self.session.open(self.path)
        wait_idle(self.session)
        self.more()  # all five, by date
        rec = SignalRecorder(self.session, "history_changed")
        self.session.set_history_order(HistoryOrder.TOPO)
        self.assertIs(self.session.history_order, HistoryOrder.TOPO)
        wait_idle(self.session)
        self.assertEqual(self.subjects(), self.expected(HistoryOrder.TOPO, 3))  # not paged on
        self.assertEqual(len(rec.events), 1)
        self.assertFalse(self.session.history_complete)
        self.more()
        self.assertEqual(self.subjects(), self.expected(HistoryOrder.TOPO, 5))
        self.session.refresh()  # HEAD hasn't moved: kept as it is
        wait_idle(self.session)
        self.assertEqual(self.subjects(), self.expected(HistoryOrder.TOPO, 5))

    def test_the_same_order_does_nothing(self):
        self.session.open(self.path)
        wait_idle(self.session)
        self.session.set_history_order(HistoryOrder.DATE)
        self.assertFalse(self.session.busy)

    def test_the_order_set_before_opening_is_the_first_loads(self):
        self.session.set_history_order(HistoryOrder.TOPO)  # no repo: nothing to load
        self.assertFalse(self.session.busy)
        self.session.open(self.path)
        wait_idle(self.session)
        self.assertEqual(self.subjects(), self.expected(HistoryOrder.TOPO, 3))


class RepoSessionDiffTests(unittest.TestCase):
    """Diffs are asked for (spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        commit_file(self.path, "b.txt", "1\n", "second")
        (self.path / "a.txt").write_text("2\n")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.diffs = SignalRecorder(self.viewer, "diff_changed")
        self.errors = []  # the session's and the viewer's, in order
        self.viewer_errors = []  # a target's own (RZG-170)
        self.session.error_occurred.connect(self.errors.append)
        self.viewer.error_occurred.connect(self.errors.append)
        self.viewer.error_occurred.connect(self.viewer_errors.append)
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.diffs.clear()

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def added(self, diff):
        return [l.text for h in diff.hunks for l in h.lines if l.kind.value == "+"]

    def test_request_reads_the_diff_off_the_ui_thread(self):
        a = FileSelection("a.txt", FileSource.WORKTREE)
        self.viewer.request_diff(a)
        self.assertEqual(self.diffs.args(), [])  # not yet: it runs on the worker
        self.assertTrue(self.session.busy)
        wait_idle(self.session)
        ((file, diff),) = self.diffs.args()
        self.assertEqual(file, a)
        self.assertEqual(self.added(diff), ["2"])
        self.assertEqual((self.viewer.diff_file, self.viewer.diff), (a, diff))

    def test_a_newer_request_drops_the_older_result(self):
        a = FileSelection("a.txt", FileSource.WORKTREE)
        b = FileSelection("b.txt", FileSource.WORKTREE)
        self.viewer.request_diff(a)
        self.viewer.request_diff(b)
        wait_idle(self.session)
        self.assertEqual([f for f, _ in self.diffs.args()], [b])

    def test_none_clears_the_target_at_once(self):
        a = FileSelection("a.txt", FileSource.WORKTREE)
        self.viewer.request_diff(a)
        wait_idle(self.session)
        self.viewer.request_diff(None)
        self.assertEqual(self.diffs.args()[-1], (None, None))
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.diffs.args()[-1], (None, None))  # nothing read for no target

    def test_a_refresh_reads_the_diff_again_and_sends_only_changes(self):
        a = FileSelection("a.txt", FileSource.WORKTREE)
        self.viewer.request_diff(a)
        wait_idle(self.session)
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(len(self.diffs.args()), 1)  # the same diff: not sent again
        (self.path / "a.txt").write_text("3\n")  # still "modified": status doesn't change
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(len(self.diffs.args()), 2)
        self.assertEqual(self.added(self.diffs.args()[-1][1]), ["3"])

    def test_a_refresh_without_status_leaves_the_diff(self):
        self.viewer.request_diff(FileSelection("a.txt", FileSource.WORKTREE))
        wait_idle(self.session)
        (self.path / "a.txt").write_text("3\n")
        self.session.refresh(Refresh.BRANCHES)
        wait_idle(self.session)
        self.assertEqual(len(self.diffs.args()), 1)

    def test_a_listener_of_status_can_change_the_target_first(self):
        # The Files panel does this when the selected file disappears.
        self.viewer.request_diff(FileSelection("a.txt", FileSource.WORKTREE))
        wait_idle(self.session)
        self.session.status_changed.connect(lambda _s: self.viewer.request_diff(None))
        git(self.path, "checkout", "--", "a.txt")
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.diffs.args()[-1], (None, None))
        self.assertEqual(self.viewer.diff_file, None)

    def test_full_reads_a_diff_over_the_limit(self):
        a = FileSelection("a.txt", FileSource.WORKTREE)
        (self.path / "a.txt").write_text("".join(f"{n}\n" for n in range(40)))

        with mock.patch("rzgit.core.diff_request.DIFF_MAX_LINES", 10):
            self.viewer.request_diff(a)
            wait_idle(self.session)
            self.assertTrue(self.diffs.args()[-1][1].too_large)
            self.viewer.request_diff(a, full=True)
            wait_idle(self.session)
            self.assertFalse(self.diffs.args()[-1][1].too_large)
            self.session.refresh()  # stays full
            wait_idle(self.session)
            self.assertFalse(self.viewer.diff.too_large)

    def test_whole_reads_the_whole_file_and_says_so(self):
        """RZG-60: toggling whole sends a result even when the diff is the same."""
        a = FileSelection("a.txt", FileSource.WORKTREE)
        self.viewer.request_diff(a)
        wait_idle(self.session)
        self.assertFalse(self.viewer.diff_whole)
        self.viewer.request_diff(a, whole=True)  # a one-line file: the same diff
        wait_idle(self.session)
        self.assertEqual(len(self.diffs.args()), 2)
        self.assertTrue(self.viewer.diff_whole)
        (self.path / "a.txt").write_text("".join(f"{n}\n" for n in range(30)))
        self.session.refresh()  # stays whole
        wait_idle(self.session)
        self.assertTrue(self.viewer.diff_whole)
        new = [l.new_no for h in self.viewer.diff.hunks for l in h.lines if l.new_no]
        self.assertEqual(new, list(range(1, 31)))
        self.viewer.request_diff(None)
        self.assertFalse(self.viewer.diff_whole)

    def test_context_reads_wider_and_says_so(self):
        """RZG-97: a new context count sends a result even when the diff is the same."""
        a = FileSelection("a.txt", FileSource.WORKTREE)
        self.viewer.request_diff(a)
        wait_idle(self.session)
        self.assertEqual(self.viewer.diff_context, 3)
        self.viewer.request_diff(a, context=10)  # a one-line file: the same diff
        wait_idle(self.session)
        self.assertEqual(len(self.diffs.args()), 2)
        self.assertEqual(self.viewer.diff_context, 10)
        commit_file(self.path, "a.txt", "".join(f"{n}\n" for n in range(30)), "long")
        (self.path / "a.txt").write_text("".join(f"{n}\n" for n in range(29)))
        self.session.refresh()  # keeps the count
        wait_idle(self.session)
        self.assertEqual(self.viewer.diff_context, 10)
        self.assertEqual(len(self.viewer.diff.hunks[0].lines), 11)  # 10 above the removed line
        self.viewer.request_diff(a, whole=True, context=10)
        wait_idle(self.session)
        self.assertIsNone(self.viewer.diff_context)
        self.viewer.request_diff(None)
        self.assertIsNone(self.viewer.diff_context)

    def test_a_failed_diff_is_an_error_and_none(self):
        gone = FileSelection("gone.txt", FileSource.WORKTREE)
        (self.path / "gone.txt").write_text("x")
        self.session.refresh()
        wait_idle(self.session)
        (self.path / "gone.txt").unlink()  # status still says untracked
        self.viewer.request_diff(gone)
        wait_idle(self.session)
        self.assertEqual(self.diffs.args()[-1], (gone, None))
        self.assertEqual((len(self.errors), self.viewer_errors), (1, self.errors))

    def test_a_part_failing_queues_the_diff_by_itself(self):
        a = FileSelection("a.txt", FileSource.WORKTREE)
        self.viewer.request_diff(a)
        wait_idle(self.session)
        (self.path / "a.txt").write_text("3\n")

        with mock.patch.object(Repo, "branches", side_effect=GitError("boom")):
            self.session.refresh()
            wait_idle(self.session)

        self.assertEqual(self.errors, ["boom"])
        self.assertEqual(self.added(self.viewer.diff), ["3"])

    def test_open_forgets_every_target_at_once(self):
        commit = self.session.history[0]
        self.viewer.request_diff(FileSelection("a.txt", FileSource.WORKTREE))
        self.viewer.request_commit_files(commit)
        self.viewer.request_commit_details(commit.sha)
        wait_idle(self.session)
        self.assertIsNotNone(self.viewer.commit_details)
        self.assertTrue(self.session.open(self.path))  # before anything loads:
        self.assertEqual((self.viewer.diff_file, self.viewer.diff), (None, None))
        self.assertEqual((self.viewer.commit_files_sha, self.viewer.commit_files),
                         (None, None))
        self.assertEqual((self.viewer.commit_details_sha, self.viewer.commit_details),
                         (None, None))
        self.assertEqual(self.diffs.args()[-1], (None, None))
        wait_idle(self.session)
        self.assertIsNone(self.viewer.commit_details)  # and nothing reads them again

    def test_open_forgets_the_diff_and_without_a_repository_none_is_read(self):
        self.viewer.request_diff(FileSelection("a.txt", FileSource.WORKTREE))
        wait_idle(self.session)
        self.session.open(self.path)
        self.assertEqual(self.diffs.args()[-1], (None, None))
        session = RepoSession()  # before its first repository
        self.addCleanup(session.shutdown)
        SessionViewer(session).request_diff(FileSelection("a.txt", FileSource.WORKTREE))
        self.assertFalse(session.busy)


class SessionUnchangedOutputTests(unittest.TestCase):
    """The same git output again is neither parsed nor compared nor sent (RZG-160)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        (self.path / "a.txt").write_text("2\n")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)
        self.assertTrue(self.session.open(self.path))
        self.viewer.request_diff(A_WORKTREE)
        wait_idle(self.session)
        self.rec = SignalRecorder(self.session, "status_changed").listen(
            self.viewer, "diff_changed")
        self.parsed = []

        for name in ("parse_diff", "_parse_status"):
            real = getattr(repo_module, name)
            patch = mock.patch.object(
                repo_module, name, lambda *a, real=real, name=name, **k:
                self.parsed.append(name) or real(*a, **k))
            patch.start()
            self.addCleanup(patch.stop)

    def refresh(self):
        self.session.refresh(Refresh.STATUS)
        wait_idle(self.session)

    def test_an_unchanged_status_and_diff_are_skipped(self):
        self.refresh()
        self.assertEqual((self.parsed, self.rec.names()), ([], []))

    def test_a_changed_diff_is_read_while_its_status_stands(self):
        (self.path / "a.txt").write_text("3\n")  # still " M": the status output is the same
        self.refresh()
        self.assertEqual(self.parsed, ["parse_diff"])
        self.assertEqual(self.rec.names(), ["diff_changed"])

    def test_a_reopened_repository_sends_its_status_again(self):
        self.session.open(self.path)  # a forced load sends whatever it reads
        wait_idle(self.session)
        self.assertIn("status_changed", self.rec.names())
        self.assertIn("_parse_status", self.parsed)

    def test_a_cleared_target_asked_for_again_is_read_again(self):
        self.viewer.clear_diff()
        self.viewer.request_diff(A_WORKTREE)  # as a new Diff panel does
        wait_idle(self.session)
        self.assertEqual(self.parsed, ["parse_diff"])
        self.assertEqual(self.rec.values("diff_changed"), [None, A_WORKTREE])


class RepoSessionCommitFilesTests(unittest.TestCase):
    """A commit's files are asked for (spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        commit_file(self.path, "b.txt", "1\n", "second")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.events = SignalRecorder(self.viewer, "commit_files_changed")
        self.errors = []  # the session's and the viewer's, in order
        self.viewer_errors = []  # a target's own (RZG-170)
        self.session.error_occurred.connect(self.errors.append)
        self.viewer.error_occurred.connect(self.errors.append)
        self.viewer.error_occurred.connect(self.viewer_errors.append)
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.commits = {c.sha: c for c in self.session.history}
        self.first, self.second = (c.sha for c in reversed(self.session.history))

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def test_request_reads_them_off_the_ui_thread(self):
        self.viewer.request_commit_files(self.commits[self.second])
        self.assertEqual(self.events.args(), [])  # not yet: it runs on the worker
        wait_idle(self.session)
        files = (FileStatus("A", " ", "b.txt"),)
        self.assertEqual(self.events.args(), [(self.second, files)])
        self.assertEqual((self.viewer.commit_files_sha, self.viewer.commit_files),
                         (self.second, files))

    def test_a_newer_request_drops_the_older_result(self):
        self.viewer.request_commit_files(self.commits[self.second])
        self.viewer.request_commit_files(self.commits[self.first])
        wait_idle(self.session)
        self.assertEqual(self.events.args(), [(self.first, (FileStatus("A", " ", "a.txt"),))])

    def test_the_same_target_again_reads_nothing(self):
        self.viewer.request_commit_files(self.commits[self.second])
        wait_idle(self.session)
        self.viewer.request_commit_files(self.commits[self.second])
        self.assertFalse(self.session.busy)

    def test_none_clears_the_target_at_once_and_refreshes_leave_it(self):
        self.viewer.request_commit_files(self.commits[self.second])
        wait_idle(self.session)
        self.viewer.request_commit_files(None)
        self.assertEqual(self.events.args()[-1], (None, None))
        self.events.clear()
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(self.events.args(), [])

    def test_a_failure_is_an_error_and_none(self):
        with mock.patch.object(Repo, "commit_files", side_effect=GitError("bad commit")):
            self.viewer.request_commit_files(self.commits[self.second])
            wait_idle(self.session)

        self.assertEqual((self.errors, self.viewer_errors), (["bad commit"], ["bad commit"]))
        self.assertEqual(self.events.args(), [(self.second, None)])

    def test_a_stash_of_the_same_sha_is_read_again(self):
        # History shows a stash's commit too: the same sha as a Commit, then as the
        # Stash, whose files include its untracked part (spec §4.1).
        (self.path / "a.txt").write_text("2\n")
        (self.path / "new.txt").write_text("n\n")
        git(self.path, "stash", "push", "-q", "--include-untracked")
        self.session.refresh(Refresh.STASHES)
        wait_idle(self.session)
        stash, = self.session.stashes
        plain = Commit(sha=stash.sha, author=stash.author, date=stash.date,
                       subject=stash.subject, parents=stash.parents)
        self.viewer.request_commit_files(plain)
        wait_idle(self.session)
        self.assertNotIn("new.txt", [f.path for f in self.viewer.commit_files])
        self.viewer.request_commit_files(stash)
        wait_idle(self.session)
        self.assertIn("new.txt", [f.path for f in self.viewer.commit_files])

    def test_open_forgets_them_and_without_a_repository_none_are_read(self):
        self.viewer.request_commit_files(self.commits[self.second])
        wait_idle(self.session)
        self.session.open(self.path)
        self.assertEqual(self.events.args()[-1], (None, None))
        session = RepoSession()  # before its first repository
        self.addCleanup(session.shutdown)
        SessionViewer(session).request_commit_files(self.commits[self.first])
        self.assertFalse(session.busy)


class RepoSessionCommitDetailsTests(unittest.TestCase):
    """A commit's details are asked for, and follow its refs (RZG-26, spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        commit_file(self.path, "b.txt", "1\n", "second\n\nwith a body")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.events = SignalRecorder(self.viewer, "commit_details_changed")
        self.errors = []  # the session's and the viewer's, in order
        self.viewer_errors = []  # a target's own (RZG-170)
        self.session.error_occurred.connect(self.errors.append)
        self.viewer.error_occurred.connect(self.errors.append)
        self.viewer.error_occurred.connect(self.viewer_errors.append)
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.commits = {c.sha: c for c in self.session.history}
        self.first, self.second = (c.sha for c in reversed(self.session.history))

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def test_request_reads_it_off_the_ui_thread(self):
        self.viewer.request_commit_details(self.second)
        self.assertEqual(self.events.args(), [])  # not yet: it runs on the worker
        wait_idle(self.session)
        [(sha, details)] = self.events.args()
        self.assertEqual((sha, details.sha, details.parents), (self.second, self.second,
                                                               (self.first,)))
        self.assertEqual(details.body, "with a body")
        self.assertEqual((self.viewer.commit_details_sha, self.viewer.commit_details),
                         (self.second, details))

    def test_with_the_commit_files_in_one_job(self):
        files = []
        self.viewer.commit_files_changed.connect(lambda sha, f: files.append(sha))
        self.viewer.request_commit_files(self.commits[self.first])
        self.viewer.request_commit_details(self.first)
        wait_idle(self.session)
        self.assertEqual(files, [self.first])
        self.assertEqual([sha for sha, _ in self.events.args()], [self.first])

    def test_a_newer_request_drops_the_older_result(self):
        self.viewer.request_commit_details(self.second)
        self.viewer.request_commit_details(self.first)
        wait_idle(self.session)
        self.assertEqual([sha for sha, _ in self.events.args()], [self.first])

    def test_a_branch_change_reads_the_refs_again(self):
        self.viewer.request_commit_details(self.first)
        wait_idle(self.session)
        self.assertEqual(self.events.args()[-1][1].refs, ())
        git(self.path, "tag", "v1", self.first)
        self.session.refresh(Refresh.BRANCHES)
        wait_idle(self.session)
        self.assertEqual(self.events.args()[-1][1].refs, ("tag: v1",))
        self.events.clear()
        self.session.refresh(Refresh.STATUS)  # refs can't change: not read
        wait_idle(self.session)
        self.session.refresh(Refresh.HISTORY)  # read, but the same: not sent
        wait_idle(self.session)
        self.assertEqual(self.events.args(), [])

    def test_a_failure_is_an_error_and_none(self):
        with mock.patch.object(Repo, "commit_details", side_effect=GitError("bad commit")):
            self.viewer.request_commit_details(self.second)
            wait_idle(self.session)

        self.assertEqual((self.errors, self.viewer_errors), (["bad commit"], ["bad commit"]))
        self.assertEqual(self.events.args(), [(self.second, None)])

    def test_after_an_earlier_part_fails_it_is_read_by_itself(self):
        self.viewer.request_commit_details(self.first)
        wait_idle(self.session)
        self.events.clear()
        git(self.path, "tag", "v2", self.first)

        with mock.patch.object(Repo, "branches", side_effect=GitError("no branches")):
            self.session.refresh(Refresh.BRANCHES)
            wait_idle(self.session)

        self.assertEqual(self.errors, ["no branches"])
        self.assertEqual(self.events.args()[-1][1].refs, ("tag: v2",))

    def test_none_clears_the_target_and_open_forgets_it(self):
        self.viewer.request_commit_details(self.second)
        wait_idle(self.session)
        self.viewer.request_commit_details(None)
        self.assertEqual(self.events.args()[-1], (None, None))
        self.viewer.request_commit_details(self.second)
        wait_idle(self.session)
        self.session.open(self.path)
        self.assertEqual(self.events.args()[-1], (None, None))
        session = RepoSession()  # before its first repository: none is read
        self.addCleanup(session.shutdown)
        SessionViewer(session).request_commit_details(self.first)
        self.assertFalse(session.busy)


class RepoSessionCommandTests(unittest.TestCase):
    """Commands change the repository (spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1", "first")
        (self.path / "a.txt").write_text("2")
        (self.path / "b.txt").write_text("new")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.rec = SignalRecorder(self.session, *ALL_SIGNALS)
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.rec.clear()

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def codes(self):
        return {f.path: f.index + f.worktree for f in self.session.status}

    def test_check_switch_answers_with_its_command_and_reloads_nothing(self):  # RZG-180
        git(self.path, "branch", "other")
        rec = SignalRecorder(self.session, "switch_checked", "command_finished")
        command = self.session.check_switch("other")
        self.assertEqual((command.kind, command.branch, command.track),
                         (CommandKind.CHECK_SWITCH, "other", ""))
        wait_idle(self.session)
        self.assertEqual(rec.calls, [("switch_checked", (command, SwitchCheck())),
                                      ("command_finished", (command, True))])
        self.assertEqual(self.rec.names(), [])  # no data signal: nothing changed

    def test_a_command_runs_in_the_background_then_the_status_reloads(self):
        self.session.stage(["a.txt"])
        self.assertTrue(self.session.busy)
        self.assertEqual(self.codes(), {"a.txt": " M", "b.txt": "??"})  # not yet
        wait_idle(self.session)
        self.assertEqual(self.codes(), {"a.txt": "M ", "b.txt": "??"})
        self.assertEqual(self.rec.names(), ["status_changed"])  # only what it changed

    def test_stage_lines_reloads_the_status_and_the_diff(self):
        target = FileSelection("a.txt", FileSource.WORKTREE)
        self.viewer.request_diff(target)
        wait_idle(self.session)
        diff = self.viewer.diff
        self.rec.clear()
        command = self.session.stage_lines(diff, hunk_lines(diff, 0))
        self.assertEqual(command.kind, CommandKind.STAGE_LINES)
        self.assertEqual(command.paths, ("a.txt",))
        wait_idle(self.session)
        self.assertEqual(self.codes(), {"a.txt": "M ", "b.txt": "??"})
        self.assertEqual(self.rec.names(), ["status_changed"])  # only what it changed
        self.assertEqual(self.viewer.diff.hunks, ())  # nothing left unstaged

    def test_unstage_and_discard_lines(self):
        git(self.path, "add", "a.txt")
        self.session.refresh()
        wait_idle(self.session)
        index = Repo(self.path).diff("a.txt", DiffSource.INDEX)
        self.session.unstage_lines(index, hunk_lines(index, 0))
        wait_idle(self.session)
        self.assertEqual(self.codes(), {"a.txt": " M", "b.txt": "??"})
        worktree = Repo(self.path).diff("a.txt", DiffSource.WORKTREE)
        self.session.discard_lines(worktree, hunk_lines(worktree, 0))
        wait_idle(self.session)
        self.assertEqual(self.codes(), {"b.txt": "??"})

    def test_commands_are_in_flight_until_command_finished_has_gone_out(self):
        self.assertEqual(self.session.commands_in_flight, ())
        first = self.session.stage(["a.txt"])
        second = self.session.stage(["b.txt"])
        self.assertEqual(self.session.commands_in_flight, (first, second))
        seen = []
        self.session.command_finished.connect(
            lambda command, ok: seen.append(command in self.session.commands_in_flight))
        wait_idle(self.session)
        self.assertEqual(seen, [True, True])
        self.assertEqual(self.session.commands_in_flight, ())

    def test_the_diff_target_is_read_again_after_a_command(self):
        target = FileSelection("a.txt", FileSource.INDEX)
        diffs = []
        self.viewer.diff_changed.connect(lambda f, d: diffs.append(d))
        self.viewer.request_diff(target)
        wait_idle(self.session)
        self.assertEqual(diffs[-1].hunks, ())  # nothing staged yet
        self.session.stage(["a.txt"])
        wait_idle(self.session)
        self.assertEqual(len(diffs[-1].hunks), 1)

    def test_open_drops_commands_that_have_not_run(self):
        with mock.patch("rzgit.core.session_job.run_command") as run:
            self.session.refresh()  # keeps the worker busy, so the command waits
            self.session.stage(["a.txt"])
            self.session.open(self.path)  # it was for the repository that was open
            wait_idle(self.session)

        run.assert_not_called()
        session = RepoSession()  # before its first repository: nothing happens
        self.addCleanup(session.shutdown)
        session.stage(["a.txt"])
        self.assertFalse(session.busy)


class RepoSessionCommitTests(unittest.TestCase):
    """Committing, and how commands report back (spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.finished = []  # (command, ok)
        self.session.command_finished.connect(lambda c, ok: self.finished.append((c, ok)))

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def open(self):
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.finished.clear()

    def test_the_first_commit_updates_head_branches_history_status_and_count(self):
        (self.path / "a.txt").write_text("a")
        git(self.path, "add", "a.txt")
        self.open()
        self.assertEqual(self.session.branches, ())
        rec = SignalRecorder(self.session, *ALL_SIGNALS)
        command = self.session.commit("First")
        wait_idle(self.session)
        self.assertEqual([c.subject for c in self.session.history], ["First"])
        self.assertEqual([b.name for b in self.session.branches], ["main"])
        self.assertEqual(self.session.status, ())
        self.assertEqual(self.session.commit_count, 1)
        self.assertNotIn("error_occurred", rec.names())
        self.assertEqual(self.finished, [(command, True)])

    def test_a_failed_commit_reports_its_error_and_not_ok(self):
        commit_file(self.path, "a.txt", "1", "first")
        self.open()
        rec = SignalRecorder(self.session, "error_occurred")
        command = self.session.commit("Nothing staged")
        wait_idle(self.session)
        self.assertEqual(len(rec.events), 1)
        self.assertEqual(self.finished, [(command, False)])
        self.assertEqual(self.session.commit_count, 1)

    def test_commit_with_no_repo_does_nothing(self):
        self.assertIsNone(self.session.commit("Nowhere"))
        self.assertFalse(self.session.busy)

    def test_a_command_of_the_repository_that_was_open_reports_nothing(self):
        (self.path / "a.txt").write_text("a")
        git(self.path, "add", "a.txt")
        self.open()
        self.session.commit("First")
        self.session.open(self.path)  # a new open, before the commit ran
        wait_idle(self.session)
        self.assertEqual(self.finished, [])


class RepoSessionBranchTests(unittest.TestCase):
    """Branch commands and what they reload (spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        git(self.path, "switch", "-q", "-c", "side")
        commit_file(self.path, "a.txt", "side\n", "side")
        git(self.path, "switch", "-q", "main")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.finished = []
        self.session.command_finished.connect(lambda c, ok: self.finished.append((c.kind, ok)))
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def branches(self):
        return {b.name: (b.is_current, b.merged) for b in self.session.branches}

    def subjects(self):
        return [c.subject for c in self.session.history]

    def test_switch_updates_head_branches_history_status_and_count(self):
        (self.path / "new.txt").write_text("new")
        self.session.refresh()
        wait_idle(self.session)
        self.session.switch_branch("side", stash=True)
        wait_idle(self.session)
        self.assertEqual(self.session.head, "side")
        self.assertEqual(self.branches(), {"main": (False, True), "side": (True, True)})
        self.assertEqual(self.subjects(), ["side", "first"])
        self.assertEqual(self.session.status, ())
        self.assertEqual(self.session.commit_count, 2)
        self.assertEqual(self.finished, [(CommandKind.SWITCH, True)])

    def test_create_rename_delete(self):
        self.session.create_branch("topic", "side")
        wait_idle(self.session)
        self.assertEqual(self.session.head, "main")
        self.assertIn("topic", self.branches())
        self.session.create_branch("now", "main", switch=True)
        wait_idle(self.session)
        self.assertEqual(self.session.head, "now")
        self.session.rename_branch("now", "renamed")
        wait_idle(self.session)
        self.assertEqual(self.session.head, "renamed")
        self.session.delete_branch("topic", force=True)
        wait_idle(self.session)
        self.assertEqual(set(self.branches()), {"main", "renamed", "side"})

    def test_check_out_remote_makes_a_tracking_branch(self):
        """Explicitly: not by git's guess (two remotes have ``feature``), nor by
        branch.autoSetupMerge (off), and by full refname (a tag ``origin/feature``)."""
        for remote in ("origin", "upstream"):
            git(self.path, "remote", "add", remote, f"https://example.invalid/{remote}.git")
            git(self.path, "update-ref", f"refs/remotes/{remote}/feature", "side")

        git(self.path, "config", "branch.autoSetupMerge", "false")
        git(self.path, "tag", "origin/feature", "main")
        self.session.refresh()
        wait_idle(self.session)
        self.session.check_out_remote(RemoteBranch("origin", "feature"))
        wait_idle(self.session)
        self.assertEqual(self.session.head, "feature")
        feature = next(b for b in self.session.branches if b.name == "feature")
        self.assertEqual(feature.upstream, "origin/feature")
        self.assertEqual(self.subjects(), ["side", "first"])

    def test_delete_tag_reloads_the_refs(self):
        git(self.path, "tag", "v1", "side")
        self.session.refresh()
        wait_idle(self.session)
        self.assertIn("refs/tags/v1", {r.name for r in self.session.refs})
        changed = SignalRecorder(self.session, "refs_changed")
        self.session.delete_tag("v1")
        wait_idle(self.session)
        self.assertNotIn("refs/tags/v1", {r.name for r in self.session.refs})
        self.assertEqual(len(changed.events), 1)
        self.assertEqual(self.finished, [(CommandKind.DELETE_TAG, True)])

    def test_a_refused_delete_reports_its_error_and_keeps_the_branch(self):
        rec = SignalRecorder(self.session, "error_occurred")
        self.session.delete_branch("side")  # not merged into main
        wait_idle(self.session)
        self.assertEqual(len(rec.events), 1)
        self.assertIn("side", self.branches())
        self.assertEqual(self.finished, [(CommandKind.DELETE_BRANCH, False)])

    def test_merge_and_rebase_reload_history(self):
        git(self.path, "switch", "-q", "-c", "other", "main")
        commit_file(self.path, "b.txt", "b", "other")
        git(self.path, "switch", "-q", "main")
        self.session.merge("side")  # a fast-forward
        wait_idle(self.session)
        self.assertEqual(self.subjects(), ["side", "first"])
        self.session.switch_branch("other")
        self.session.rebase("main")
        wait_idle(self.session)
        self.assertEqual(self.session.head, "other")
        self.assertEqual(self.subjects(), ["other", "side", "first"])
        self.assertEqual(self.session.commit_count, 3)

    def test_a_conflicting_merge_shows_the_error_and_changes_nothing(self):
        commit_file(self.path, "a.txt", "main\n", "main")
        self.session.refresh()
        wait_idle(self.session)
        rec = SignalRecorder(self.session, "error_occurred")
        self.session.merge("side")
        wait_idle(self.session)
        self.assertEqual(len(rec.events), 1)
        self.assertIn("aborted", rec.values("error_occurred")[0])
        self.assertEqual(self.session.status, ())
        self.assertEqual(self.subjects(), ["main", "first"])

    def test_branch_commands_with_no_repo_do_nothing(self):
        self.session = RepoSession()  # before its first repository
        self.addCleanup(self.session.shutdown)

        for call in (lambda: self.session.switch_branch("side"),
                     lambda: self.session.create_branch("x", "main"),
                     lambda: self.session.rename_branch("a", "b"),
                     lambda: self.session.delete_branch("side"),
                     lambda: self.session.merge("side"),
                     lambda: self.session.rebase("side")):
            self.assertIsNone(call())

        self.assertFalse(self.session.busy)


class RepoSessionWorktreeTests(unittest.TestCase):
    """Worktree commands, and what they reload (RZG-49, spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.path = make_repo(self.tmp / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.addCleanup(self.session.shutdown)
        self.finished = SignalRecorder(self.session, "command_finished")
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)

    def test_add_reloads_the_branches_and_reports_its_command(self):
        command = self.session.add_worktree(str(self.tmp / "wt"), "topic", "main")
        self.assertEqual((command.path, command.branch, command.start),
                         (str(self.tmp / "wt"), "topic", "main"))
        wait_idle(self.session)
        self.assertEqual(self.finished.args(), [(command, True)])
        self.assertIn("topic", [b.name for b in self.session.branches])
        self.assertTrue((self.tmp / "wt" / "a.txt").is_file())

    def test_remove_and_prune(self):
        git(self.path, "worktree", "add", "-q", "-b", "a", str(self.tmp / "a"))
        git(self.path, "worktree", "add", "-q", "-b", "b", str(self.tmp / "b"))
        (self.tmp / "a" / "x").write_text("x")
        refused = self.session.remove_worktree(str(self.tmp / "a"))
        forced = self.session.remove_worktree(str(self.tmp / "a"), force=True)
        wait_idle(self.session)
        self.assertEqual(self.finished.args(), [(refused, False), (forced, True)])
        self.assertFalse((self.tmp / "a").exists())
        shutil.rmtree(self.tmp / "b")
        pruned = self.session.prune_worktrees()
        wait_idle(self.session)
        self.assertEqual(self.finished.args()[-1], (pruned, True))
        self.assertEqual(len(list_worktrees(Repo(self.path).common_dir)), 1)

    def test_no_repository_no_command(self):
        self.session = RepoSession()  # before its first repository
        self.addCleanup(self.session.shutdown)
        self.assertIsNone(self.session.add_worktree("/x", "b"))
        self.assertIsNone(self.session.remove_worktree("/x"))
        self.assertIsNone(self.session.prune_worktrees())


class RepoSessionLastCommitTests(unittest.TestCase):
    """Refresh.LAST_COMMIT and amend (spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1", "First\n\nBody")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def test_read_only_when_asked_for(self):
        rec = SignalRecorder(self.session, "last_commit_changed")
        self.session.refresh()
        wait_idle(self.session)
        self.assertIsNone(self.session.last_commit)
        self.assertEqual(rec.events, [])
        self.session.refresh(Refresh.LAST_COMMIT)
        wait_idle(self.session)
        last = self.session.last_commit
        self.assertEqual((last.message, last.pushed), ("First\n\nBody", False))
        self.assertEqual(rec.values("last_commit_changed"), [last])
        self.session.refresh(Refresh.LAST_COMMIT)  # unchanged: not emitted again
        wait_idle(self.session)
        self.assertEqual(len(rec.events), 1)

    def test_open_resets_it(self):
        self.session.refresh(Refresh.LAST_COMMIT)
        wait_idle(self.session)
        rec = SignalRecorder(self.session, "last_commit_changed")
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.assertIsNone(self.session.last_commit)
        self.assertEqual(rec.values("last_commit_changed"), [None])

    def test_none_before_the_first_commit(self):
        self.assertTrue(self.session.open(make_repo(Path(self._tmp.name) / "empty")))
        self.session.refresh(Refresh.LAST_COMMIT)
        wait_idle(self.session)
        self.assertIsNone(self.session.last_commit)

    def test_amend_reloads_history_and_status(self):
        (self.path / "b.txt").write_text("b")
        git(self.path, "add", "b.txt")
        self.session.refresh()
        wait_idle(self.session)
        command = self.session.amend("First, amended")
        finished = SignalRecorder(self.session, "command_finished")
        wait_idle(self.session)
        self.assertEqual([c.subject for c in self.session.history], ["First, amended"])
        self.assertEqual(self.session.status, ())
        self.assertEqual(self.session.commit_count, 1)
        self.assertEqual(finished.args(), [(command, True)])


class RepoSessionStashTests(unittest.TestCase):
    """Stashes: the part, their files and diffs, and the commands (RZG-36, spec §4.1)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        (self.path / "a.txt").write_text("2\n")
        (self.path / "new.txt").write_text("new\n")
        self.session = RepoSession()
        self.viewer = SessionViewer(self.session)  # a window's targets (RZG-170)
        self.finished = []
        self.session.command_finished.connect(lambda c, ok: self.finished.append((c.kind, ok)))
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def test_stash_changes_reloads_status_and_stashes(self):
        rec = SignalRecorder(self.session, "stashes_changed", "status_changed")
        self.session.stash_changes("saved")
        wait_idle(self.session)
        [stash] = self.session.stashes
        self.assertEqual((stash.message, stash.branch, stash.untracked), ("saved", "main", True))
        self.assertEqual(self.session.status, ())
        self.assertEqual(rec.names(), ["status_changed", "stashes_changed"])
        self.assertEqual(self.finished, [(CommandKind.STASH_PUSH, True)])

    def test_a_stash_s_files_and_the_diff_of_its_untracked_file(self):
        self.session.stash_changes("saved")
        wait_idle(self.session)
        [stash] = self.session.stashes
        self.viewer.request_commit_files(stash)
        wait_idle(self.session)
        self.assertEqual([(f.index, f.path) for f in self.viewer.commit_files],
                         [("M", "a.txt"), ("?", "new.txt")])
        self.viewer.request_diff(FileSelection("new.txt", FileSource.COMMIT, stash.sha))
        wait_idle(self.session)
        self.assertEqual([line.text for h in self.viewer.diff.hunks for line in h.lines],
                         ["new"])

    def test_apply_pop_and_drop(self):
        self.session.stash_changes("saved")
        wait_idle(self.session)
        [stash] = self.session.stashes
        self.session.apply_stash(stash.sha)
        wait_idle(self.session)
        self.assertEqual({f.path for f in self.session.status}, {"a.txt", "new.txt"})
        self.assertEqual(self.session.stashes, (stash,))
        self.session.stash_changes("again")
        wait_idle(self.session)
        again = self.session.stashes[0]
        self.session.drop_stash(stash.sha)  # stash@{1} now
        wait_idle(self.session)
        self.assertEqual(self.session.stashes, (again,))  # still stash@{0}
        self.session.apply_stash(again.sha, pop=True)
        wait_idle(self.session)
        self.assertEqual(self.session.stashes, ())
        self.assertEqual(len(self.session.status), 2)

    def test_a_notice_comes_before_its_command_finished(self):
        (self.path / "a.txt").write_text("1\n")  # only new.txt is left: untracked
        self.session.refresh()
        wait_idle(self.session)
        events = []
        self.session.notice_occurred.connect(lambda text: events.append(text))
        self.session.command_finished.connect(lambda c, ok: events.append(ok))
        self.session.stash_changes("m", untracked=False)
        wait_idle(self.session)
        self.assertEqual(events, [git_commands.NOTHING_TO_STASH, True])
        self.assertEqual(self.session.stashes, ())

    def test_a_refused_apply_is_an_error_and_keeps_the_stash(self):
        self.session.stash_changes("saved")
        wait_idle(self.session)
        (self.path / "a.txt").write_text("dirty\n")
        self.session.refresh()
        wait_idle(self.session)
        rec = SignalRecorder(self.session, "error_occurred")
        self.session.apply_stash(self.session.stashes[0].sha, pop=True)
        wait_idle(self.session)
        self.assertEqual(rec.values("error_occurred"), [git_commands.NOT_CLEAN])
        self.assertEqual(len(self.session.stashes), 1)
        self.assertEqual(self.finished[-1], (CommandKind.STASH_APPLY, False))
