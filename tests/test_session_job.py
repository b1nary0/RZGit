import dataclasses
"""The session's worker side: ``run_job`` with no QObject or event loop (spec §4.1,
RZG-137). A job is built by hand and run on this thread; git calls are counted on
the job's own ``Repo``, not patched on the class."""

import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.core.diff_request import DiffRequest
from rzgit.core.git_commands import CommandKind, GitCommand
from rzgit.core.refresh import Refresh
from rzgit.core.selection import FileSelection, FileSource
from rzgit.core.session_job import (
    HistoryGrowth,
    ReaderSlot,
    SessionJob,
    TargetReads,
    failed_job,
    run_job,
)
from rzgit.git.git_models import HistoryOrder
from rzgit.git import repo as repo_module
from rzgit.git.repo import GitError, Repo
from tests.support import commit_file, git, make_repo

# What a ref change loads (the watcher's REF_PARTS, with the REFS the session adds).
REF_CHANGE = (Refresh.HEAD | Refresh.BRANCHES | Refresh.REFS | Refresh.HISTORY
              | Refresh.STASHES | Refresh.COUNT)
NOTHING = Refresh(0)


_TARGET_FIELDS = {f.name for f in dataclasses.fields(TargetReads)}


class _JobTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)
        self.calls = []  # each git call's subcommand (and walks, by their flag)
        real = self.repo.git

        def spy(*args, **kwargs):
            self.calls.append(next(a for a in args if not a.startswith("-")))

            if "--count" in args:
                self.calls.append("walk:count")
            elif "--merged" in args:
                self.calls.append("walk:merged")

            return real(*args, **kwargs)

        patch = mock.patch.object(self.repo, "git", spy)
        patch.start()
        self.addCleanup(patch.stop)
        real_start = repo_module.start

        def start(cwd, args, **kwargs):  # a streamed read: History's pages (RZG-138)
            self.calls.append("stream:" + args[0])
            return real_start(cwd, args, **kwargs)

        self.enterContext(mock.patch.object(repo_module, "start", start))
        self.slot = ReaderSlot()  # the session's parked reader, shared by the jobs
        self.addCleanup(self.slot.close)

    def job(self, parts=NOTHING, **fields):
        """``fields``: the job's; a ``TargetReads`` field makes one viewer's targets."""
        reads = {name: fields.pop(name) for name in list(fields) if name in _TARGET_FIELDS}
        fields = {"repo": self.repo, "generation": 1, "parts": parts, "loaded": (),
                  "more": False, "status": (), "history": self.slot} | fields

        if reads:
            fields["targets"] = (TargetReads(**reads),)

        return SessionJob(**fields)

    def run_(self, parts=NOTHING, **fields):
        """``run_job``'s result, with ``self.calls`` holding only its git calls."""
        self.calls.clear()
        return run_job(self.job(parts, **fields))

    def walks(self):
        return sorted(c.removeprefix("walk:") for c in self.calls if c.startswith("walk:"))


class ExactHistoryTests(_JobTestCase):
    """Every result equals a full git log (RZG-138): a HEAD move that only added
    commits prepends them, any other reloads, and pages go on from the parked reader.
    Committer dates are skewed, so --date-order interleaves branches."""

    PAGE = 3

    def setUp(self):
        super().setUp()
        self.rng = random.Random(138)
        self.enterContext(mock.patch("rzgit.core.session_job.HISTORY_PAGE", self.PAGE))

        for n in range(4):
            self.commit(f"m{n}")

        git(self.path, "switch", "-q", "-c", "side")
        self.commit("s0")
        self.commit("s1")
        git(self.path, "switch", "-q", "main")

        for n in range(4, 9):
            self.commit(f"m{n}")

        self.merge("side", "merge side")
        self.commit("m9")

    def skewed(self):
        """A committer date in any order: --date-order interleaves branches."""
        return {"GIT_COMMITTER_DATE": f"{self.rng.randint(1_600_000_000, 1_700_000_000)} +0000"}

    def commit(self, message, *extra):
        Path(self.path, "f.txt").write_text(message)
        git(self.path, "add", "f.txt")
        git(self.path, "commit", "-q", "-m", message, *extra, env=self.skewed())

    def merge(self, branch, message):
        git(self.path, "merge", "-q", "--no-ff", "-X", "theirs", "-m", message, branch,
            env=self.skewed())

    def load(self, order, loaded=(), more=False):
        parts = NOTHING if more else Refresh.HISTORY
        result = self.run_(parts, loaded=loaded, more=more, history_order=order)
        (_, commits), = result.values
        return commits, result.history_complete

    def assertExact(self, commits, order):
        full = self.repo.log(limit=1000, order=order)
        self.assertEqual([c.subject for c in commits], [c.subject for c in full[:len(commits)]])

    def loaded(self, order, pages=3):
        commits, _ = self.load(order)

        for _ in range(pages - 1):
            commits, _ = self.load(order, commits, more=True)

        self.assertEqual(len(commits), pages * self.PAGE)
        return commits

    def check_move(self, move, prepends):
        for order in HistoryOrder:
            with self.subTest(order=order):
                head = git(self.path, "rev-parse", "HEAD").strip()
                loaded = self.loaded(order)
                parked = self.slot.reader
                move()
                commits, _ = self.load(order, loaded)
                self.assertEqual(parked.ended, not prepends)  # a reload closes it at once
                self.assertExact(commits, order)
                kept = loaded[0] in commits and commits[commits.index(loaded[0])] is loaded[0]
                self.assertEqual(kept, prepends)
                self.assertEqual(self.calls.count("stream:log"), 0 if prepends else 1)

                while True:  # page on to the end: the reader is where the next page starts
                    commits, complete = self.load(order, commits, more=True)
                    self.assertExact(commits, order)
                    self.assertNotIn("stream:log", self.calls)  # from the parked reader

                    if complete:
                        break

                self.assertEqual(len(commits), len(self.repo.log(limit=1000, order=order)))
                git(self.path, "reset", "-q", "--hard", head)  # the next order starts alike
                self.slot.close()

    def test_a_commit_on_top_prepends(self):
        self.check_move(lambda: (self.commit("n1"), self.commit("n2")), prepends=True)

    def test_a_prepend_reports_its_growth_for_the_count_with_or_without_a_page(self):
        """RZG-171: the count grows by what History prepended, also when the job loads a
        page too; a reload reports none."""
        for more in (False, True):
            with self.subTest(more=more):
                loaded = self.loaded(HistoryOrder.DATE, pages=1)
                self.commit(f"g1 {more}")
                self.commit(f"g2 {more}")
                head = git(self.path, "rev-parse", "HEAD").strip()
                parts = NOTHING if more else Refresh.HISTORY
                result = self.run_(parts, loaded=loaded, more=more)
                self.assertEqual(result.history_growth, HistoryGrowth(loaded[0].sha, head, 2))
                git(self.path, "reset", "-q", "--hard", loaded[1].sha)
                result = self.run_(Refresh.HISTORY, loaded=loaded)
                self.assertIsNone(result.history_growth)  # below loaded[0]: a reload
                git(self.path, "reset", "-q", "--hard", loaded[0].sha)
                self.slot.close()

    def test_a_fast_forward_onto_a_merge_of_new_commits_prepends(self):
        def move():  # main: t0 and n0 forked from HEAD and merged; then a fast-forward
            git(self.path, "switch", "-q", "-c", "topic")
            self.commit("t0")
            git(self.path, "switch", "-q", "main")
            self.commit("n0")
            self.merge("topic", "merge topic")
            git(self.path, "branch", "-q", "-D", "topic")

        self.check_move(move, prepends=True)

    def test_a_merge_that_brings_in_an_older_side_branch_reloads(self):
        def move():
            git(self.path, "switch", "-q", "-c", "late", "HEAD~6")
            self.commit("l0")
            git(self.path, "switch", "-q", "main")
            self.merge("late", "merge late")
            git(self.path, "branch", "-q", "-D", "late")

        self.check_move(move, prepends=False)

    def test_a_new_merge_of_an_old_commit_reloads(self):
        # Its second parent is neither O nor new: the issue's proven condition says no.
        def move():
            tree = git(self.path, "rev-parse", "HEAD^{tree}").strip()
            sha = git(self.path, "commit-tree", tree, "-p", "HEAD", "-p", "HEAD~5",
                      "-m", "merge old", env=self.skewed()).strip()
            git(self.path, "reset", "-q", "--hard", sha)

        self.check_move(move, prepends=False)

    def test_an_amend_reloads(self):
        self.check_move(lambda: self.commit("m9 amended", "--amend"), prepends=False)

    def test_a_reset_to_an_older_commit_reloads(self):
        self.check_move(lambda: git(self.path, "reset", "-q", "--hard", "HEAD~2"), prepends=False)

    def test_a_new_root_commit_reloads(self):
        def move():  # O..H is the orphan alone: no parent at all, so not O's descendant
            git(self.path, "switch", "-q", "--orphan", "fresh")
            self.commit("root")

        for order in HistoryOrder:
            with self.subTest(order=order):
                loaded = self.loaded(order)
                move()
                commits, complete = self.load(order, loaded)
                self.assertEqual(([c.subject for c in commits], complete), (["root"], True))
                git(self.path, "switch", "-q", "-f", "main")
                git(self.path, "branch", "-q", "-D", "fresh")
                self.slot.close()

    def test_a_reload_that_reads_everything_parks_no_git(self):
        commits, complete = self.load(HistoryOrder.DATE)

        while not complete:
            commits, complete = self.load(HistoryOrder.DATE, commits, more=True)

        git(self.path, "commit", "-q", "--amend", "-m", "m9 amended")  # a reload, of all of it
        commits, complete = self.load(HistoryOrder.DATE, commits)
        self.assertTrue(complete)
        self.assertExact(commits, HistoryOrder.DATE)
        self.assertIsNone(self.slot.reader)

    def test_a_checkout_of_a_branch_reloads(self):
        def move():
            git(self.path, "branch", "-q", "-f", "side", "side")
            git(self.path, "switch", "-q", "side")

        for order in HistoryOrder:
            with self.subTest(order=order):
                loaded = self.loaded(order)
                move()
                commits, _ = self.load(order, loaded)
                self.assertExact(commits, order)
                self.assertNotIn(loaded[0], commits)
                git(self.path, "switch", "-q", "main")
                self.slot.close()

    def test_pages_stream_from_one_git_log_with_no_skip(self):
        commits, _ = self.load(HistoryOrder.DATE)
        starts = [c for c in self.calls if c.startswith("stream:")]

        for _ in range(3):
            commits, _ = self.load(HistoryOrder.DATE, commits, more=True)
            starts += [c for c in self.calls if c.startswith("stream:")]
            self.assertNotIn("log", self.calls)  # no git log --skip

        self.assertEqual(starts, ["stream:log"])  # the first load's, parked since
        self.assertExact(commits, HistoryOrder.DATE)

    def test_a_reader_lost_meanwhile_starts_again_where_the_pages_are(self):
        commits = self.loaded(HistoryOrder.TOPO, pages=2)
        self.slot.close()  # the session closed it: another order, say, and back
        commits, _ = self.load(HistoryOrder.TOPO, commits, more=True)
        self.assertEqual(self.calls.count("stream:log"), 1)
        self.assertExact(commits, HistoryOrder.TOPO)
        self.assertEqual(len(commits), 9)

    def test_complete_history_parks_no_git(self):
        commits, complete = self.load(HistoryOrder.DATE)

        while not complete:
            commits, complete = self.load(HistoryOrder.DATE, commits, more=True)

        self.assertIsNone(self.slot.reader)


class HistoryTests(_JobTestCase):
    """History in pages of two commits (spec §4.1)."""

    def setUp(self):
        super().setUp()

        for n in range(1, 6):
            commit_file(self.path, "a.txt", str(n), f"c{n}")

        self.enterContext(mock.patch("rzgit.core.session_job.HISTORY_PAGE", 2))

    def history(self, loaded=(), more=False):
        result = self.run_(Refresh.HISTORY if not more else NOTHING, loaded=loaded, more=more)
        (part, commits), = result.values
        self.assertIs(part, Refresh.HISTORY)
        return commits, result.history_complete

    @staticmethod
    def subjects(commits):
        return [c.subject for c in commits]

    def test_pages_append_the_very_same_commits_until_a_full_last_page(self):
        commit_file(self.path, "a.txt", "6", "c6")  # six commits: exactly three pages
        first, complete = self.history()
        self.assertEqual((self.subjects(first), complete), (["c6", "c5"], False))
        more, complete = self.history(first, more=True)
        self.assertEqual((self.subjects(more), complete), (["c6", "c5", "c4", "c3"], False))
        # The loaded part is the very same objects, so a listener can tell it's an append.
        self.assertTrue(all(a is b for a, b in zip(first, more, strict=False)))
        last, complete = self.history(more, more=True)
        self.assertEqual((len(last), complete), (6, True))  # no empty fourth page needed

    def test_new_commits_on_top_go_before_the_very_same_loaded_commits(self):
        loaded, _ = self.history(self.history()[0], more=True)  # c5 … c2
        commit_file(self.path, "a.txt", "6", "c6")
        commit_file(self.path, "a.txt", "7", "c7")
        commits, complete = self.history(loaded)
        self.assertEqual(self.subjects(commits), ["c7", "c6", "c5", "c4", "c3", "c2"])
        self.assertIs(commits[2], loaded[0])
        self.assertIsNone(complete)  # as it was: only the new commits were read
        self.assertEqual(self.calls, ["rev-parse", "log"])  # HEAD, then c5..c7

    def test_a_rewrite_reloads_down_to_the_oldest_loaded_commit(self):
        loaded, _ = self.history(self.history()[0], more=True)  # c5 … c2
        git(self.path, "commit", "-q", "--amend", "-m", "c5 amended")
        commits, complete = self.history(loaded)
        self.assertEqual((self.subjects(commits), complete),
                         (["c5 amended", "c4", "c3", "c2"], False))
        self.assertIsNot(commits[1], loaded[1])  # all read again

    def test_a_reload_with_head_unchanged_runs_no_log(self):
        loaded, _ = self.history(self.history()[0], more=True)
        commits, complete = self.history(loaded)
        self.assertIs(commits, loaded)
        self.assertIsNone(complete)  # unknown: not read
        self.assertNotIn("log", self.calls)

    def test_head_moved_outside_the_app_reloads_instead_of_skipping(self):
        loaded, _ = self.history()  # c5, c4
        commit_file(self.path, "a.txt", "6", "c6")  # e.g. in a terminal
        # --skip=2 from the new HEAD would repeat c5; a reload gets it right:
        # what was loaded, the new commit, and the page asked for.
        commits, _ = self.history(loaded, more=True)
        self.assertEqual(self.subjects(commits), ["c6", "c5", "c4", "c3", "c2"])

    def test_no_commits_is_complete(self):
        self.path = make_repo(Path(self._tmp.name) / "empty")
        self.repo = Repo(self.path)
        result = self.run_(Refresh.HISTORY | Refresh.COUNT)
        self.assertEqual((dict(result.values), result.history_complete),
                         ({Refresh.HISTORY: (), Refresh.COUNT: 0}, True))


class GitCallTests(_JobTestCase):
    """The git processes one job runs (RZG-154, RZG-156)."""

    def setUp(self):
        super().setUp()
        commit_file(self.path, "a.txt", "1", "first")
        commit_file(self.path, "a.txt", "2", "second")
        git(self.path, "branch", "old", "HEAD~1")

    def test_a_ref_change_resolves_head_once(self):
        result = self.run_(REF_CHANGE)
        self.assertEqual(self.calls.count("rev-parse"), 1)  # HEAD, HISTORY and COUNT share it
        self.assertNotIn("symbolic-ref", self.calls)
        self.assertEqual(dict(result.values)[Refresh.COUNT], 2)
        self.assertEqual(result.count_sha, self.repo.head_sha())

    def test_a_commits_files_and_details_are_one_show(self):
        sha = self.repo.head_sha()
        result = self.run_(files_sha=sha, files_generation=3, details_sha=sha,
                           details_generation=4)
        self.assertEqual(self.calls, ["show"])
        answers = result.targets[0]
        self.assertEqual(([f.path for f in answers.files.value], answers.files.generation),
                         (["a.txt"], 3))
        self.assertEqual((answers.details.value.sha, answers.details.generation), (sha, 4))
        self.assertTrue(answers.files.read and answers.details.read)

    def test_each_viewer_gets_its_own_answers(self):
        """Two viewers ask for different commits in one job: each gets its own (RZG-170)."""
        head, old = self.repo.head_sha(), git(self.path, "rev-parse", "old").strip()
        self.calls.clear()
        result = run_job(self.job(targets=(
            TargetReads(files_sha=head, files_generation=1, details_sha=head,
                        details_generation=1),
            TargetReads(files_sha=old, files_generation=5, details_sha=old,
                        details_generation=6))))
        main, window = result.targets
        self.assertEqual((main.details.value.sha, window.details.value.sha), (head, old))
        self.assertEqual((window.files.generation, window.details.generation), (5, 6))
        self.assertEqual(self.calls, ["show", "show"])  # one per viewer's commit

    def test_the_details_are_read_again_only_when_refs_or_head_changed(self):
        sha = self.repo.head_sha()

        def refs_job():
            return self.run_(Refresh.HEAD | Refresh.REFS, details_sha=sha,
                             details_if_refs_changed=True, refs=refs, head=head)

        refs, head = tuple(self.repo.refs()), self.repo.head()
        result = refs_job()
        self.assertNotIn("show", self.calls)
        self.assertFalse(result.targets[0].details.wanted)  # nothing to send, nothing to read again
        git(self.path, "branch", "other")
        result = refs_job()
        self.assertIn("show", self.calls)
        self.assertIn("other", result.targets[0].details.value.refs)
        refs = tuple(self.repo.refs())
        git(self.path, "switch", "-q", "other")  # same refs, HEAD names another branch
        result = refs_job()
        self.assertIn("show", self.calls)
        self.assertIn("HEAD -> other", result.targets[0].details.value.refs)

    def test_a_stashs_files_include_its_untracked_part(self):
        (self.path / "new.txt").write_text("n")
        git(self.path, "stash", "push", "-q", "--include-untracked")
        stash, = self.repo.stashes()
        result = self.run_(files_sha=stash.sha, files_stash=stash)
        self.assertEqual([f.path for f in result.targets[0].files.value], ["new.txt"])


class JobRefWalkTests(_JobTestCase):
    """The count and --merged walk the history only when HEAD or a tip moved (RZG-154)."""

    def setUp(self):
        super().setUp()
        commit_file(self.path, "a.txt", "1", "first")
        git(self.path, "branch", "old")

    def known(self):
        """What the session holds after a load: the count's sha, and the branches."""
        return {"count_at": self.repo.head_sha(), "known_branches": tuple(self.repo.branches())}

    def test_unknown_walks_both(self):
        result = self.run_(Refresh.BRANCHES | Refresh.COUNT)
        self.assertEqual(self.walks(), ["count", "merged"])
        self.assertEqual(dict(result.values)[Refresh.COUNT], 1)

    def test_nothing_moved_walks_nothing(self):
        result = self.run_(Refresh.BRANCHES | Refresh.COUNT, **self.known())
        self.assertEqual(self.walks(), [])
        values = dict(result.values)
        self.assertNotIn(Refresh.COUNT, values)  # counted at this commit: the value stands
        self.assertEqual({b.name: b.merged for b in values[Refresh.BRANCHES]},
                         {"main": True, "old": True})

    def test_a_new_commit_walks_both_and_a_new_tip_only_merged(self):
        known = self.known()
        commit_file(self.path, "a.txt", "2", "second")
        result = self.run_(Refresh.BRANCHES | Refresh.COUNT, **known)
        self.assertEqual(self.walks(), ["count", "merged"])
        self.assertEqual(dict(result.values)[Refresh.COUNT], 2)
        known = self.known()
        git(self.path, "branch", "-f", "old", "HEAD")
        self.run_(Refresh.BRANCHES | Refresh.COUNT, **known)
        self.assertEqual(self.walks(), ["merged"])


class CommandTests(_JobTestCase):
    """A job's commands run first, in order; then its parts load (spec §4.1)."""

    def setUp(self):
        super().setUp()
        commit_file(self.path, "a.txt", "1", "first")
        (self.path / "a.txt").write_text("2")
        (self.path / "b.txt").write_text("new")

    def codes(self, result):
        return {f.path: f.index + f.worktree for f in dict(result.values)[Refresh.STATUS]}

    def test_commands_run_in_order_then_the_parts_load(self):
        kinds = (CommandKind.STAGE, CommandKind.UNSTAGE, CommandKind.STAGE_ALL,
                 CommandKind.UNSTAGE_ALL, CommandKind.STAGE)
        paths = (("a.txt", "b.txt"), ("b.txt",), (), (), ("b.txt",))
        commands = tuple(GitCommand(k, p) for k, p in zip(kinds, paths, strict=True))
        result = self.run_(Refresh.STATUS, commands=commands)
        self.assertEqual(self.codes(result), {"a.txt": " M", "b.txt": "A "})
        self.assertEqual((result.commands, result.commands_ok, result.error),
                         (commands, 5, None))

    def test_a_failed_command_skips_the_rest_and_the_parts_still_load(self):
        git(self.path, "add", "a.txt")  # outside the app
        commands = (GitCommand(CommandKind.STAGE, ("a.txt",)),
                    GitCommand(CommandKind.STAGE, ("missing.txt",)),
                    GitCommand(CommandKind.COMMIT, message="Skipped"))
        result = self.run_(Refresh.STATUS | Refresh.COUNT, commands=commands)
        self.assertEqual((result.commands_ok, result.command_failed), (1, True))
        self.assertIn("missing.txt", result.error)
        self.assertEqual(self.codes(result), {"a.txt": "M ", "b.txt": "??"})
        self.assertEqual(dict(result.values)[Refresh.COUNT], 1)  # the commit didn't run

    def test_a_command_s_error_comes_before_a_part_s(self):
        commands = (GitCommand(CommandKind.STAGE, ("missing.txt",)),)

        with mock.patch.object(self.repo, "status_if_changed", side_effect=GitError("status broke")):
            result = self.run_(Refresh.STATUS, commands=commands)

        self.assertIn("missing.txt", result.error)  # it happened first


class FailureTests(_JobTestCase):
    """A failing part ends the loads with one error (spec §4.1)."""

    def setUp(self):
        super().setUp()
        commit_file(self.path, "a.txt", "1", "first")
        (self.path / "a.txt").write_text("2")

    def test_a_failing_part_leaves_the_targets_wanted_and_unread(self):
        sha = self.repo.head_sha()
        diff = DiffRequest(FileSelection("a.txt", FileSource.WORKTREE))

        with mock.patch.object(self.repo, "status_if_changed", side_effect=GitError("status broke")):
            result = self.run_(Refresh.HEAD | Refresh.STATUS | Refresh.STASHES, diff=diff,
                               files_sha=sha, details_sha=sha)

        self.assertEqual([part for part, _ in result.values], [Refresh.HEAD])
        self.assertEqual(result.error, "status broke")
        self.assertFalse(result.command_failed)

        for answer in (result.targets[0].diff, result.targets[0].files, result.targets[0].details):
            self.assertEqual((answer.wanted, answer.read), (True, False))  # the next job's

    def test_a_failing_viewer_leaves_the_next_for_the_next_job(self):
        sha = self.repo.head_sha()

        with mock.patch.object(self.repo, "commit_files", side_effect=GitError("gone")):
            result = run_job(self.job(targets=(TargetReads(files_sha="0" * 40),
                                               TargetReads(details_sha=sha))))

        failed, waiting = result.targets
        self.assertEqual((failed.files.read, failed.error), (True, "gone"))
        self.assertEqual((waiting.details.wanted, waiting.details.read, waiting.error),
                         (True, False, None))  # asked again: its viewer reads it next job

    def test_a_failing_target_is_read_with_no_value(self):
        with mock.patch.object(self.repo, "commit_files", side_effect=GitError("gone")):
            result = self.run_(files_sha="0" * 40, files_generation=2)

        answers = result.targets[0]
        self.assertEqual((answers.files.read, answers.files.value, answers.error, result.error),
                         (True, None, "gone", None))  # the viewer's error, not the job's

    def test_a_bug_in_a_part_is_logged_and_reported(self):
        with (mock.patch.object(self.repo, "status_if_changed", side_effect=RuntimeError("bug")),
              self.assertLogs("rzgit.core.session_job", "ERROR")):
            result = self.run_(Refresh.STATUS)

        self.assertEqual(result.error, "Unexpected error: bug")

    def test_the_diff_reads_the_status_the_job_loaded(self):
        # The job's status is from before new.txt: only the status it loads says
        # new.txt is untracked, and so a diff of its lines rather than of nothing.
        (self.path / "new.txt").write_text("one\ntwo\n")
        diff = DiffRequest(FileSelection("new.txt", FileSource.WORKTREE))
        result = self.run_(Refresh.STATUS, diff=diff, diff_generation=5, status=())
        self.assertEqual((result.targets[0].diff.read, result.targets[0].diff.generation), (True, 5))
        lines = [line.text for hunk in result.targets[0].diff.value.hunks for line in hunk.lines]
        self.assertEqual(lines, ["one", "two"])

    def test_a_job_that_raised_fails_its_commands(self):
        commands = (GitCommand(CommandKind.STAGE_ALL),)
        result = failed_job(self.job(commands=commands, generation=7), RuntimeError("bug"))
        self.assertEqual((result.generation, result.error, result.command_failed,
                          result.commands, result.commands_ok),
                         (7, "Unexpected error: bug", True, commands, 0))


class UnchangedOutputJobTests(_JobTestCase):
    """A job given the digest of the output it would read sends nothing for it (RZG-160)."""

    def setUp(self):
        super().setUp()
        commit_file(self.path, "a.txt", "1\n", "first")
        (self.path / "a.txt").write_text("2\n")

    def test_an_unchanged_status_is_left_out_with_its_digest(self):
        first = self.run_(Refresh.STATUS)
        self.assertIn(Refresh.STATUS, dict(first.values))
        again = self.run_(Refresh.STATUS, status_digest=first.status_digest)
        self.assertEqual((again.values, again.status_digest), ((), first.status_digest))

    def test_an_unchanged_diff_is_answered_as_unchanged(self):
        diff = DiffRequest(FileSelection("a.txt", FileSource.WORKTREE))
        first = self.run_(diff=diff, diff_generation=3)
        again = self.run_(diff=diff, diff_generation=3, diff_digest=first.targets[0].diff.value.digest)
        self.assertEqual((again.targets[0].diff.read, again.targets[0].diff.unchanged, again.targets[0].diff.value),
                         (True, True, None))
