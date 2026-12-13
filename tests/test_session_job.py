"""The session's worker side: ``run_job`` with no QObject or event loop (spec §4.1,
RZG-137). A job is built by hand and run on this thread; git calls are counted on
the job's own ``Repo``, not patched on the class."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.core.diff_request import DiffRequest
from rzgit.core.git_commands import CommandKind, GitCommand
from rzgit.core.refresh import Refresh
from rzgit.core.selection import FileSelection, FileSource
from rzgit.core.session_job import SessionJob, failed_job, run_job
from rzgit.git.repo import GitError, Repo
from tests.support import commit_file, git, make_repo

# What a ref change loads (the watcher's REF_PARTS, with the REFS the session adds).
REF_CHANGE = (Refresh.HEAD | Refresh.BRANCHES | Refresh.REFS | Refresh.HISTORY
              | Refresh.STASHES | Refresh.COUNT)
NOTHING = Refresh(0)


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

    def job(self, parts=NOTHING, **fields):
        fields = {"repo": self.repo, "generation": 1, "parts": parts, "loaded": (),
                  "more": False, "diff": None, "diff_generation": 0, "status": ()} | fields
        return SessionJob(**fields)

    def run_(self, parts=NOTHING, **fields):
        """``run_job``'s result, with ``self.calls`` holding only its git calls."""
        self.calls.clear()
        return run_job(self.job(parts, **fields))

    def walks(self):
        return sorted(c.removeprefix("walk:") for c in self.calls if c.startswith("walk:"))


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

    def test_a_reload_keeps_the_loaded_pages_and_adds_new_commits(self):
        loaded, _ = self.history(self.history()[0], more=True)  # c5 … c2
        commit_file(self.path, "a.txt", "6", "c6")
        commits, complete = self.history(loaded)
        self.assertEqual((self.subjects(commits), complete), (["c6", "c5", "c4", "c3", "c2"], False))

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
        self.assertEqual(([f.path for f in result.files.value], result.files.generation),
                         (["a.txt"], 3))
        self.assertEqual((result.details.value.sha, result.details.generation), (sha, 4))
        self.assertTrue(result.files.read and result.details.read)

    def test_the_details_are_read_again_only_when_refs_or_head_changed(self):
        sha = self.repo.head_sha()

        def refs_job():
            return self.run_(Refresh.HEAD | Refresh.REFS, details_sha=sha,
                             details_if_refs_changed=True, refs=refs, head=head)

        refs, head = tuple(self.repo.refs()), self.repo.head()
        result = refs_job()
        self.assertNotIn("show", self.calls)
        self.assertFalse(result.details.wanted)  # nothing to send, nothing to read again
        git(self.path, "branch", "other")
        result = refs_job()
        self.assertIn("show", self.calls)
        self.assertIn("other", result.details.value.refs)
        refs = tuple(self.repo.refs())
        git(self.path, "switch", "-q", "other")  # same refs, HEAD names another branch
        result = refs_job()
        self.assertIn("show", self.calls)
        self.assertIn("HEAD -> other", result.details.value.refs)

    def test_a_stashs_files_include_its_untracked_part(self):
        (self.path / "new.txt").write_text("n")
        git(self.path, "stash", "push", "-q", "--include-untracked")
        stash, = self.repo.stashes()
        result = self.run_(files_sha=stash.sha, files_stash=stash)
        self.assertEqual([f.path for f in result.files.value], ["new.txt"])


class RefWalkTests(_JobTestCase):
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

        with mock.patch.object(self.repo, "status", side_effect=GitError("status broke")):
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

        with mock.patch.object(self.repo, "status", side_effect=GitError("status broke")):
            result = self.run_(Refresh.HEAD | Refresh.STATUS | Refresh.STASHES, diff=diff,
                               files_sha=sha, details_sha=sha)

        self.assertEqual([part for part, _ in result.values], [Refresh.HEAD])
        self.assertEqual(result.error, "status broke")
        self.assertFalse(result.command_failed)

        for answer in (result.diff, result.files, result.details):
            self.assertEqual((answer.wanted, answer.read), (True, False))  # the next job's

    def test_a_failing_target_is_read_with_no_value(self):
        with mock.patch.object(self.repo, "commit_files", side_effect=GitError("gone")):
            result = self.run_(files_sha="0" * 40, files_generation=2)

        self.assertEqual((result.files.read, result.files.value, result.error),
                         (True, None, "gone"))

    def test_a_bug_in_a_part_is_logged_and_reported(self):
        with (mock.patch.object(self.repo, "status", side_effect=RuntimeError("bug")),
              self.assertLogs("rzgit.core.session_job", "ERROR")):
            result = self.run_(Refresh.STATUS)

        self.assertEqual(result.error, "Unexpected error: bug")

    def test_the_diff_reads_the_status_the_job_loaded(self):
        # The job's status is from before new.txt: only the status it loads says
        # new.txt is untracked, and so a diff of its lines rather than of nothing.
        (self.path / "new.txt").write_text("one\ntwo\n")
        diff = DiffRequest(FileSelection("new.txt", FileSource.WORKTREE))
        result = self.run_(Refresh.STATUS, diff=diff, diff_generation=5, status=())
        self.assertEqual((result.diff.read, result.diff.generation), (True, 5))
        lines = [line.text for hunk in result.diff.value.hunks for line in hunk.lines]
        self.assertEqual(lines, ["one", "two"])

    def test_a_job_that_raised_fails_its_commands(self):
        commands = (GitCommand(CommandKind.STAGE_ALL),)
        result = failed_job(self.job(commands=commands, generation=7), RuntimeError("bug"))
        self.assertEqual((result.generation, result.error, result.command_failed,
                          result.commands, result.commands_ok),
                         (7, "Unexpected error: bug", True, commands, 0))


if __name__ == "__main__":
    unittest.main()
