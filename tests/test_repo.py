import dataclasses
import os
import pkgutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.git import repo as repo_module
from rzgit.git.git_env import network_env
from rzgit.git.git_runner import StopHandle
from rzgit.git.git_models import (Commit, DiffLine, DiffSource, FileStatus, HistoryOrder,
                                        LineKind, Ref)
from rzgit.git.git_models import Outgoing, Remotes, Worktree, WorktreeState
from rzgit.git.diff_parser import parse_diff
from rzgit.git.repo import (GitError, Repo, canonical_path, list_worktrees, parse_worktree_status,
                            parse_worktrees, run_git, run_git_bytes, worktree_state)
from tests.support import (POPEN, add_hook, clone_repo, commit_file, git, make_branched_repo,
                           make_repo, remove_tree)


class CanonicalPathTests(unittest.TestCase):
    """One path per folder, whichever way it was reached (spec §6.3, RZG-29)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def test_symlinks_are_resolved(self):
        real = self.tmp / "real"
        real.mkdir()
        (self.tmp / "link").symlink_to(real)
        self.assertEqual(canonical_path(self.tmp / "link"), real)
        self.assertEqual(canonical_path(str(self.tmp / "link" / ".." / "real")), real)

    def test_home_and_relative_paths_become_absolute(self):
        self.assertEqual(canonical_path("~"), Path.home().resolve())
        self.assertEqual(canonical_path("."), Path.cwd().resolve())

    def test_a_missing_folder_still_has_one(self):
        self.assertEqual(canonical_path(self.tmp / "gone" / "x"), self.tmp / "gone" / "x")

    def test_a_repo_reached_through_a_link_has_its_real_root(self):
        real = make_repo(self.tmp / "repo")
        (self.tmp / "link").symlink_to(real)
        self.assertEqual(Repo(self.tmp / "link").root, real)
        self.assertEqual(Repo(self.tmp / "link").root, Repo(real).root)

    def test_a_non_ascii_folder_name(self):
        real = make_repo(self.tmp / "café 日本")
        commit_file(real, "a.txt", "1", "first")
        repo = Repo(real)
        self.assertEqual(repo.root, real)
        self.assertEqual(repo.name, "café 日本")
        self.assertEqual(len(repo.log()), 1)


class RepoWorktreeNameTests(unittest.TestCase):
    """A window's title and the last repository, for linked worktrees (spec §6.3, RZG-47)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.main = make_repo(self.tmp / "main-repo")
        commit_file(self.main, "a.txt", "1\n", "first")

    def test_the_main_worktree_is_its_own_main_root(self):
        repo = Repo(self.main)
        self.assertEqual(repo.worktree_name, "main-repo")
        self.assertEqual(repo.main_root, self.main)
        sub = self.main / "sub"
        sub.mkdir()
        self.assertEqual(Repo(sub).main_root, self.main)  # opened from a subfolder

    def test_a_linked_worktree_has_gits_name_and_the_main_root(self):
        git(self.main, "worktree", "add", "-b", "lane", str(self.tmp / "lanes" / "lane-1"))
        # git names it after its folder, made unique: a second "lane-1" folder is "lane-11".
        git(self.main, "worktree", "add", "-b", "lane2", str(self.tmp / "other" / "lane-1"))
        first, second = Repo(self.tmp / "lanes" / "lane-1"), Repo(self.tmp / "other" / "lane-1")
        self.assertEqual(first.root, self.tmp / "lanes" / "lane-1")
        self.assertEqual(first.worktree_name, "lane-1")
        self.assertEqual(second.worktree_name, "lane-11")
        self.assertEqual(first.main_root, self.main)
        self.assertEqual(second.main_root, self.main)

    def test_a_linked_worktree_reached_through_a_link(self):
        git(self.main, "worktree", "add", "-b", "lane", str(self.tmp / "lane"))
        (self.tmp / "link").symlink_to(self.main)
        (self.tmp / "wt-link").symlink_to(self.tmp / "lane")
        self.assertEqual(Repo(self.tmp / "wt-link").main_root, self.main)
        self.assertEqual(Repo(self.tmp / "link").main_root, self.main)


class RepoTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")

    def tearDown(self):
        self._tmp.cleanup()

    def test_not_a_repo(self):
        with tempfile.TemporaryDirectory() as other, self.assertRaises(GitError):
            Repo(other)

    def test_is_ancestor(self):
        """RZG-165: whether HEAD still reaches a match History's filter found."""
        commit_file(self.path, "a.txt", "1", "first")
        first = git(self.path, "rev-parse", "HEAD").strip()
        commit_file(self.path, "a.txt", "2", "second")
        second = git(self.path, "rev-parse", "HEAD").strip()
        repo = Repo(self.path)
        self.assertTrue(repo.is_ancestor(first, second))
        self.assertTrue(repo.is_ancestor(second, second))
        self.assertFalse(repo.is_ancestor(second, first))

        with self.assertRaises(GitError):  # not a commit at all: an error, not "gone"
            repo.is_ancestor("0" * 40, second)

    def test_empty_repo(self):
        repo = Repo(self.path)
        self.assertFalse(repo.has_commits())
        self.assertIsNone(repo.head_sha())
        self.assertEqual(repo.commit_count(), 0)
        self.assertEqual(repo.log(), [])
        self.assertEqual(repo.branches(), [])
        self.assertEqual(repo.current_branch(), "main")

    def test_opens_from_subdirectory(self):
        sub = self.path / "a" / "b"
        sub.mkdir(parents=True)
        self.assertEqual(Repo(sub).root.resolve(), self.path.resolve())

    def test_log_and_branches(self):
        commit_file(self.path, "a.txt", "1", "first")
        commit_file(self.path, "a.txt", "2", "second: with | odd chars")
        git(self.path, "branch", "feature")
        repo = Repo(self.path)

        log = repo.log()
        self.assertEqual([c.subject for c in log], ["second: with | odd chars", "first"])
        self.assertEqual(log[0].author, "Test User")
        self.assertEqual(len(log[0].sha), 40)

        branches = {b.name: b.is_current for b in repo.branches()}
        self.assertEqual(branches, {"main": True, "feature": False})

    def test_log_pages_and_head_sha(self):
        for n in range(1, 6):
            commit_file(self.path, "a.txt", str(n), f"c{n}")

        repo = Repo(self.path)
        self.assertEqual([c.subject for c in repo.log(2)], ["c5", "c4"])
        self.assertEqual([c.subject for c in repo.log(2, skip=2)], ["c3", "c2"])
        self.assertEqual([c.subject for c in repo.log(2, skip=4)], ["c1"])
        self.assertEqual(repo.log(2, skip=5), [])
        self.assertEqual(repo.head_sha(), repo.log(1)[0].sha)
        self.assertEqual(repo.commit_count(), 5)

    def test_log_reads_parents_first_parent_first(self):
        repo = Repo(make_branched_repo(Path(self._tmp.name) / "branched"))
        log = {c.subject: c for c in repo.log()}
        self.assertEqual(log["merge"].parents, (log["m1"].sha, log["s2"].sha))
        self.assertEqual(log["s1"].parents, (log["a"].sha,))
        self.assertEqual(log["a"].parents, ())

    def test_log_in_date_or_topological_order(self):
        repo = Repo(make_branched_repo(Path(self._tmp.name) / "branched"))
        date = [c.subject for c in repo.log()]
        self.assertEqual(date, ["merge", "s2", "m1", "s1", "a"])  # the default
        self.assertEqual([c.subject for c in repo.log(order=HistoryOrder.DATE)], date)
        topo = [c.subject for c in repo.log(order=HistoryOrder.TOPO)]
        self.assertNotEqual(topo, date)
        self.assertEqual(abs(topo.index("s1") - topo.index("s2")), 1)  # a branch kept together
        self.assertEqual([c.subject for c in repo.log(2, skip=2, order=HistoryOrder.TOPO)],
                         topo[2:4])

    def test_detached_head(self):
        commit_file(self.path, "a.txt", "1", "first")
        git(self.path, "checkout", "-q", "--detach")
        self.assertIsNone(Repo(self.path).current_branch())

    def test_deleted_folder_raises_git_error(self):
        commit_file(self.path, "a.txt", "1", "first")
        repo = Repo(self.path)
        remove_tree(self.path)

        # Every call fails with GitError, never an OSError and never a
        # silent "detached"/"no commits" answer.
        for call in (repo.current_branch, repo.has_commits, repo.head_sha,
                     repo.branches, repo.log, repo.status, repo.commit_count):
            with self.subTest(call.__name__), self.assertRaises(GitError) as ctx:
                call()

            self.assertIsNone(ctx.exception.returncode)

    def test_status(self):
        commit_file(self.path, "tracked.txt", "x", "init")
        commit_file(self.path, "old.txt", "rename me", "add old")
        (self.path / "tracked.txt").write_text("changed")
        (self.path / "new file.txt").write_text("hi")
        git(self.path, "mv", "old.txt", "renamed.txt")

        status = {f.path: f for f in Repo(self.path).status()}

        self.assertTrue(status["tracked.txt"].has_unstaged)
        self.assertFalse(status["tracked.txt"].is_staged)
        self.assertTrue(status["new file.txt"].is_untracked)
        self.assertEqual(status["renamed.txt"].index, "R")
        self.assertEqual(status["renamed.txt"].orig_path, "old.txt")

    def test_status_with_fewer_untracked_files(self):
        # RZG-155: "normal" lists an untracked folder once, "no" leaves untracked files out.
        commit_file(self.path, "old.txt", "rename me", "add old")
        git(self.path, "mv", "old.txt", "renamed.txt")
        (self.path / "new").mkdir()
        (self.path / "new" / "a.txt").write_text("a")
        (self.path / "new" / "b.txt").write_text("b")
        repo = Repo(self.path)

        def paths(untracked):
            return sorted(f.path for f in repo.status(untracked=untracked))

        self.assertEqual(paths("all"), ["new/a.txt", "new/b.txt", "renamed.txt"])
        self.assertEqual(paths("normal"), ["new/", "renamed.txt"])
        self.assertEqual(paths("no"), ["renamed.txt"])
        self.assertEqual([f.orig_path for f in repo.status(untracked="no")], ["old.txt"])

    def test_untracked_among_walks_only_the_paths_asked_for(self):
        commit_file(self.path, "tracked.txt", "x", "init")
        (self.path / ".gitignore").write_text("*.log\n")

        for name in ("new.txt", ":odd*.txt", "debug.log", "other.txt"):
            (self.path / name).write_text(name)

        repo = Repo(self.path)
        asked = ["new.txt", ":odd*.txt", "debug.log", "tracked.txt", "gone.txt"]
        self.assertEqual(repo.untracked_among(asked), {"new.txt", ":odd*.txt"})
        self.assertEqual(repo.untracked_among([]), set())


class RepoDiffTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "one\ntwo\nthree\n", "first")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, data):
        target = self.path / name

        if isinstance(data, bytes):
            target.write_bytes(data)
        else:
            target.write_text(data)

    def test_unstaged_change_with_line_numbers(self):
        self.write("a.txt", "one\n2\nthree\nfour\n")
        diff = self.repo.diff("a.txt", DiffSource.WORKTREE)
        self.assertEqual(diff.path, "a.txt")
        self.assertFalse(diff.binary or diff.too_large)
        (hunk,) = diff.hunks
        self.assertEqual((hunk.old_start, hunk.new_start), (1, 1))
        self.assertTrue(hunk.header.startswith("@@ -1,3 +1,4 @@"))
        self.assertEqual(hunk.lines, (
            DiffLine(LineKind.CONTEXT, 1, 1, "one"),
            DiffLine(LineKind.REMOVED, 2, None, "two"),
            DiffLine(LineKind.ADDED, None, 2, "2"),
            DiffLine(LineKind.CONTEXT, 3, 3, "three"),
            DiffLine(LineKind.ADDED, None, 4, "four"),
        ))

    def test_staged_and_unstaged_are_separate(self):
        self.write("a.txt", "one\ntwo\nthree\nstaged\n")
        git(self.path, "add", "a.txt")
        self.write("a.txt", "one\ntwo\nthree\nstaged\nunstaged\n")
        staged = self.repo.diff("a.txt", DiffSource.INDEX)
        unstaged = self.repo.diff("a.txt", DiffSource.WORKTREE)
        self.assertEqual([l.text for l in staged.hunks[0].lines if l.kind is LineKind.ADDED],
                         ["staged"])
        self.assertEqual([l.text for l in unstaged.hunks[0].lines if l.kind is LineKind.ADDED],
                         ["unstaged"])

    def test_no_changes_gives_no_hunks(self):
        diff = self.repo.diff("a.txt", DiffSource.WORKTREE)
        self.assertEqual(diff.hunks, ())
        self.assertFalse(diff.binary)

    def test_untracked_file_is_all_added(self):
        self.write("new.txt", "x\ny\n")
        diff = self.repo.diff("new.txt", DiffSource.UNTRACKED)  # git exits 1: not an error
        (hunk,) = diff.hunks
        self.assertEqual(hunk.lines, (DiffLine(LineKind.ADDED, None, 1, "x"),
                                      DiffLine(LineKind.ADDED, None, 2, "y")))

    def test_staged_rename(self):
        commit_file(self.path, "old.txt", "a\nb\nc\nd\ne\n", "add old")
        git(self.path, "mv", "old.txt", "new.txt")
        self.write("new.txt", "a\nb\nc\nd\nE\n")
        git(self.path, "add", "new.txt")
        diff = self.repo.diff("new.txt", DiffSource.INDEX, old_path="old.txt")
        self.assertEqual(diff.old_path, "old.txt")
        self.assertEqual(len(diff.hunks), 1)

    def test_binary_file(self):
        commit_file(self.path, "b.bin", "x", "add binary")
        self.write("b.bin", b"\x00\x01\x02 binary")
        diff = self.repo.diff("b.bin", DiffSource.WORKTREE)
        self.assertTrue(diff.binary)
        self.assertEqual(diff.hunks, ())

    def test_no_newline_at_end_of_file(self):
        self.write("a.txt", "one\ntwo\nthree")
        lines = self.repo.diff("a.txt", DiffSource.WORKTREE).hunks[0].lines
        self.assertEqual(lines[-2], DiffLine(LineKind.REMOVED, 3, None, "three"))
        self.assertEqual(lines[-1], DiffLine(LineKind.ADDED, None, 3, "three", no_newline=True))

    def test_crlf_line_ends_are_kept(self):
        self.write("a.txt", b"one\r\ntwo\nthree\n")
        lines = self.repo.diff("a.txt", DiffSource.WORKTREE).hunks[0].lines
        self.assertIn(DiffLine(LineKind.ADDED, None, 1, "one\r"), lines)
        self.assertIn(DiffLine(LineKind.REMOVED, 1, None, "one"), lines)

    def test_removed_lines_that_look_like_headers(self):
        commit_file(self.path, "h.txt", "-- x\n++ y\nkeep\n", "dashes")
        self.write("h.txt", "keep\n")
        lines = self.repo.diff("h.txt", DiffSource.WORKTREE).hunks[0].lines
        self.assertEqual([(l.kind, l.text) for l in lines], [
            (LineKind.REMOVED, "-- x"), (LineKind.REMOVED, "++ y"), (LineKind.CONTEXT, "keep")])

    def test_commit_diff_including_the_root_commit(self):
        commit_file(self.path, "a.txt", "one\ntwo\n", "second")
        root = git(self.path, "rev-list", "--max-parents=0", "HEAD").strip()
        first = self.repo.diff("a.txt", DiffSource.COMMIT, commit=root)
        self.assertEqual([l.kind for l in first.hunks[0].lines], [LineKind.ADDED] * 3)
        second = self.repo.diff("a.txt", DiffSource.COMMIT, commit="HEAD")
        self.assertEqual([l.text for l in second.hunks[0].lines if l.kind is LineKind.REMOVED],
                         ["three"])

        with self.assertRaises(ValueError):
            self.repo.diff("a.txt", DiffSource.COMMIT)

    def test_limits_skip_parsing(self):
        self.write("a.txt", "".join(f"{n}\n" for n in range(100)))
        diff = self.repo.diff("a.txt", DiffSource.WORKTREE, max_lines=50)
        self.assertTrue(diff.too_large)
        self.assertEqual(diff.hunks, ())
        self.assertGreater(diff.line_count, 100)  # read whole: counted
        over_size = self.repo.diff("a.txt", DiffSource.WORKTREE, max_bytes=100)
        self.assertEqual((over_size.too_large, over_size.line_count), (True, None))  # stopped
        self.assertFalse(self.repo.diff("a.txt", DiffSource.WORKTREE, max_lines=1000).too_large)

    def test_reading_stops_at_the_size_limit(self):
        # A large text file isn't read whole before "too large" (RZG-125).
        self.write("big.txt", "line\n" * 1_000_000)  # 5 MB, untracked

        with mock.patch.object(repo_module, "run_git_limited",
                               wraps=repo_module.run_git_limited) as limited:
            diff = self.repo.diff("big.txt", DiffSource.UNTRACKED, max_bytes=1_000_000)

        self.assertEqual((diff.too_large, diff.line_count, diff.hunks), (True, None, ()))
        self.assertEqual(limited.call_args.kwargs["limit"], 1_000_000)
        self.assertGreater(len(self.repo.diff("big.txt", DiffSource.UNTRACKED).hunks), 0)

    def test_the_size_limit_holds_when_the_diff_is_compared(self):
        # RZG-160 skips the parse when git's output is unchanged: the limit comes first.
        self.write("big.txt", "line\n")
        first = self.repo.diff("big.txt", DiffSource.UNTRACKED, max_bytes=1_000_000)
        self.write("big.txt", "line\n" * 1_000_000)
        again = self.repo.diff("big.txt", DiffSource.UNTRACKED, max_bytes=1_000_000,
                               unchanged_if=first.digest)
        self.assertEqual((again.too_large, again.line_count), (True, None))
        third = self.repo.diff("big.txt", DiffSource.UNTRACKED, max_bytes=1_000_000,
                               unchanged_if=again.digest)  # a stopped read has no digest
        self.assertEqual((third.too_large, third.line_count), (True, None))

    def test_git_failure_raises(self):
        with self.assertRaises(GitError):
            self.repo.diff("missing.txt", DiffSource.UNTRACKED)


    def test_the_same_output_comes_back_unparsed(self):
        """RZG-160: the digest of git's output; the same digest again skips the parse."""
        self.write("a.txt", "one\n2\nthree\n")
        first = self.repo.diff("a.txt", DiffSource.WORKTREE)
        self.assertEqual(len(first.digest), 16)

        with mock.patch.object(repo_module, "parse_diff") as parse:
            self.assertIsNone(self.repo.diff("a.txt", DiffSource.WORKTREE,
                                             unchanged_if=first.digest))

        parse.assert_not_called()
        self.write("a.txt", "one\n3\nthree\n")
        changed = self.repo.diff("a.txt", DiffSource.WORKTREE, unchanged_if=first.digest)
        self.assertNotEqual(changed.digest, first.digest)
        # The digest isn't part of equality: equal diffs from other output stay equal.
        self.assertEqual(dataclasses.replace(changed, digest=b""), changed)

    def test_an_unchanged_status_comes_back_as_none(self):
        self.write("a.txt", "one\n2\nthree\n")
        digest, status = self.repo.status_if_changed(None)
        self.assertEqual(status, self.repo.status())
        self.assertEqual(self.repo.status_if_changed(digest), (digest, None))
        self.write("b.txt", "new\n")
        other, status = self.repo.status_if_changed(digest)
        self.assertNotEqual(other, digest)
        self.assertEqual([f.path for f in status], ["a.txt", "b.txt"])


class BranchUpstreamsTests(unittest.TestCase):
    """One ``for-each-ref`` gives what each worktree's status says of its upstream (RZG-161)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        origin = make_repo(tmp / "origin")
        commit_file(origin, "a.txt", "1\n", "first")
        self.clone = clone_repo(origin, tmp / "clone")

    def test_they_match_worktree_state(self):
        git(self.clone, "branch", "plain")  # no upstream
        commit_file(self.clone, "b.txt", "b", "ahead")
        git(self.clone, "branch", "gone", "--track", "origin/main")
        git(self.clone, "update-ref", "-d", "refs/remotes/origin/main")
        found = repo_module.branch_upstreams(self.clone / ".git")
        state = repo_module.worktree_state(self.clone)
        self.assertEqual(found["main"], (state.upstream, state.ahead, state.behind))
        self.assertEqual(found["main"], ("origin/main", None, None))  # gone: no counts
        self.assertEqual(found["plain"], (None, None, None))

    def test_ahead_and_behind(self):
        commit_file(self.clone, "b.txt", "b", "ahead")
        state = repo_module.worktree_state(self.clone)
        self.assertEqual(repo_module.branch_upstreams(self.clone / ".git")["main"],
                         ("origin/main", 1, 0))
        self.assertEqual((state.ahead, state.behind), (1, 0))

    def test_tracked_folders_are_head_s(self):
        (self.clone / "d" / "e").mkdir(parents=True)
        commit_file(self.clone, "d/e/f.txt", "f", "folders")
        (self.clone / "u").mkdir()
        (self.clone / "u" / "x.txt").write_text("x")
        self.assertEqual(repo_module.tracked_folders(self.clone), {"d", "d/e"})


class RepoOutgoingTests(unittest.TestCase):
    """What a push would send (RZG-178): a clone of ``origin``, level with it at first."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        origin = make_repo(tmp / "origin")
        commit_file(origin, "a.txt", "1\n", "first")
        self.clone = clone_repo(origin, tmp / "clone")
        self.repo = Repo(self.clone)

    def current(self):
        return next(b for b in self.repo.branches() if b.is_current)

    def outgoing(self, limit=repo_module.OUTGOING_LIMIT, remote_tracking=True):
        return self.repo.outgoing(self.current(), remote_tracking, limit)

    def test_level_with_the_upstream_is_none_and_runs_no_git(self):
        branch = self.current()

        with mock.patch.object(Repo, "git", side_effect=AssertionError("ran git")):
            self.assertEqual(self.repo.outgoing(branch, True), Outgoing())

    def test_the_commits_not_in_the_upstream_newest_first(self):
        commit_file(self.clone, "b.txt", "b", "second")
        commit_file(self.clone, "c.txt", "c", "third")
        outgoing = self.outgoing()
        self.assertEqual([c.subject for c in outgoing.commits], ["third", "second"])
        self.assertEqual(outgoing.total, 2)
        self.assertEqual(outgoing.commits[0].sha, git(self.clone, "rev-parse", "HEAD").strip())

    def test_past_the_limit_the_total_counts_them_all(self):
        for n in range(3):
            commit_file(self.clone, "b.txt", str(n), f"c{n}")

        outgoing = self.outgoing(limit=2)
        self.assertEqual([c.subject for c in outgoing.commits], ["c2", "c1"])
        self.assertEqual(outgoing.total, 3)

    def test_with_no_upstream_the_commits_on_no_remote(self):
        git(self.clone, "switch", "-q", "-c", "topic")  # tracks nothing
        commit_file(self.clone, "b.txt", "b", "mine")
        outgoing = self.outgoing()
        self.assertEqual([c.subject for c in outgoing.commits], ["mine"])
        self.assertEqual(outgoing.total, 1)

    def test_with_no_upstream_past_the_limit(self):
        git(self.clone, "switch", "-q", "-c", "topic")

        for n in range(3):
            commit_file(self.clone, "b.txt", str(n), f"c{n}")

        outgoing = self.outgoing(limit=2)
        self.assertEqual([c.subject for c in outgoing.commits], ["c2", "c1"])
        self.assertEqual(outgoing.total, 3)

    def test_an_upstream_that_is_gone_is_as_none(self):
        commit_file(self.clone, "b.txt", "b", "mine")
        git(self.clone, "update-ref", "refs/remotes/origin/other", "HEAD~1")
        git(self.clone, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertIsNone(self.current().ahead)
        self.assertEqual([c.subject for c in self.outgoing().commits], ["mine"])

    def test_no_remote_tracking_branch_is_none_without_walking(self):
        git(self.clone, "switch", "-q", "-c", "topic")
        branch = self.current()

        with mock.patch.object(Repo, "git", side_effect=AssertionError("ran git")):
            self.assertEqual(self.repo.outgoing(branch, False), Outgoing())

    def test_no_current_branch_is_none(self):
        self.assertEqual(self.repo.outgoing(None, True), Outgoing())


class RepoCommitFilesTests(unittest.TestCase):
    """A commit's changed files (spec §4.1)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def head(self):
        return git(self.path, "rev-parse", "HEAD").strip()

    def files(self):
        """HEAD's files; read together with its details (RZG-156), they're the same."""
        sha = self.head()
        files = self.repo.commit_files(sha)
        self.assertEqual(self.repo.commit_files_and_details(sha),
                         (files, self.repo.commit_details(sha)))
        return files

    def test_the_first_commit_is_compared_with_nothing(self):
        commit_file(self.path, "a.txt", "1\n", "first")
        self.assertEqual(self.files(), [FileStatus("A", " ", "a.txt")])

    def test_modified_deleted_added_and_renamed(self):
        commit_file(self.path, "a.txt", "1\n", "first")
        commit_file(self.path, "gone.txt", "x\n", "second")
        commit_file(self.path, "old name.txt", "keep\n" * 20, "third")
        (self.path / "a.txt").write_text("2\n")
        git(self.path, "rm", "-q", "gone.txt")
        git(self.path, "mv", "old name.txt", "new name.txt")
        (self.path / "n.txt").write_text("n\n")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-m", "many")
        self.assertEqual(sorted(self.files(), key=lambda f: f.path), [
            FileStatus("M", " ", "a.txt"),
            FileStatus("D", " ", "gone.txt"),
            FileStatus("A", " ", "n.txt"),
            FileStatus("R", " ", "new name.txt", "old name.txt"),
        ])

    def test_a_merge_is_compared_with_its_first_parent(self):
        commit_file(self.path, "a.txt", "1\n", "first")
        git(self.path, "checkout", "-q", "-b", "side")
        commit_file(self.path, "side.txt", "s\n", "on side")
        git(self.path, "checkout", "-q", "main")
        commit_file(self.path, "main.txt", "m\n", "on main")
        git(self.path, "merge", "-q", "--no-edit", "side")
        self.assertEqual(self.files(), [FileStatus("A", " ", "side.txt")])

    def test_an_empty_commit_changed_nothing(self):
        commit_file(self.path, "a.txt", "1\n", "first")
        git(self.path, "commit", "-q", "--allow-empty", "-m", "empty")
        self.assertEqual(self.files(), [])


class ParseDiffTests(unittest.TestCase):
    def test_hunk_without_counts_and_invalid_utf8(self):
        raw = b"diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-old\n+caf\xe9\n"
        (hunk,) = parse_diff(raw, "f").hunks
        self.assertEqual(hunk.lines, (DiffLine(LineKind.REMOVED, 1, None, "old"),
                                      DiffLine(LineKind.ADDED, None, 1, "caf\ufffd")))

    def test_quoted_rename_source(self):
        raw = (b"diff --git a/x b/y\nsimilarity index 90%\n"
               b'rename from "sp\\303\\251cial.txt"\nrename to y\n')
        self.assertEqual(parse_diff(raw, "y").old_path, "sp\u00e9cial.txt")


class RunGitTests(unittest.TestCase):
    """git's stdin: closed with no input, so git never waits on the app's terminal;
    the input as it is, otherwise. Every call goes through the runner (RZG-135)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(remove_tree, self.tmp)
        self.calls = []
        real = pkgutil.resolve_name(POPEN)

        def spy(*args, **kwargs):
            self.calls.append(kwargs)
            return real(*args, **kwargs)

        patcher = mock.patch(POPEN, side_effect=spy)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_input_closes_stdin(self):
        run_git(self.tmp, "--version")
        self.assertIs(self.calls[-1]["stdin"], subprocess.DEVNULL)

    def test_stdin_text_is_written(self):
        out = run_git(self.tmp, "hash-object", "--stdin", stdin_text="caf\udce9\n")
        self.assertIs(self.calls[-1]["stdin"], subprocess.PIPE)
        # As it came from git: the same object as the bytes themselves.
        self.assertEqual(out.strip(), run_git_bytes(self.tmp, "hash-object", "--stdin",
                                                    stdin_bytes=b"caf\xe9\n").decode().strip())


class StartEnvTests(unittest.TestCase):
    """Streamed and network commands start through the runner with the same
    overrides as every other command (spec §4.1, "One git runner", RZG-135)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1", "first")
        self.repo = Repo(self.path)
        self.starts = []
        real = repo_module.start

        def spy(cwd, args, **kwargs):
            self.starts.append(kwargs)
            return real(cwd, args, **kwargs)

        patcher = mock.patch.object(repo_module, "start", side_effect=spy)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def overrides(env):
        return {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
                for i in range(int(env["GIT_CONFIG_COUNT"]))}

    def test_the_search_carries_the_overrides(self):
        self.assertEqual(len(list(self.repo.search_log())), 1)
        (kwargs,) = self.starts
        overrides = self.overrides(kwargs["env"])
        self.assertEqual(overrides["log.showSignature"], "false")
        self.assertEqual(overrides["core.hooksPath"], os.devnull)  # a read runs no hook

    def test_a_network_command_gets_the_network_env_in_a_session_of_its_own(self):
        with mock.patch.dict(os.environ, {"SSH_ASKPASS": "/usr/bin/ksshaskpass"}):
            proc = self.repo.start_network_git("fetch", "--all")
            proc.communicate()

        (kwargs,) = self.starts
        self.assertEqual(kwargs["env"]["SSH_ASKPASS_REQUIRE"], network_env()["SSH_ASKPASS_REQUIRE"])
        self.assertEqual(self.overrides(kwargs["env"])["safe.bareRepository"], "explicit")
        self.assertTrue(kwargs["merge_stderr"])
        self.assertTrue(kwargs["new_session"])

    def test_a_quiet_fetch_never_asks(self):
        with mock.patch.dict(os.environ, {"SSH_ASKPASS": "/usr/bin/ksshaskpass"}), \
                self.assertRaises(GitError):
            self.repo.fetch_quietly("nowhere", "main", stop=StopHandle(), timeout=30)

        env = self.starts[0]["env"]
        self.assertEqual(env["GCM_INTERACTIVE"], "never")
        # ssh asks on a terminal without one: on Windows it is sent to an askpass that isn't.
        self.assertEqual((env["SSH_ASKPASS"], env["SSH_ASKPASS_REQUIRE"]),
                         ("rzgit-never-asks", "force") if sys.platform == "win32"
                         else ("/usr/bin/ksshaskpass", "never"))


class RepoCommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def status(self):
        return {f.path: f.index + f.worktree for f in self.repo.status()}

    def test_before_the_first_commit(self):
        (self.path / "a.txt").write_text("a")
        (self.path / "b.txt").write_text("b")
        self.repo.stage(["a.txt"])
        self.assertEqual(self.status(), {"a.txt": "A ", "b.txt": "??"})
        self.repo.unstage(["a.txt"])
        self.assertEqual(self.status(), {"a.txt": "??", "b.txt": "??"})
        self.repo.stage_all()
        self.assertEqual(self.status(), {"a.txt": "A ", "b.txt": "A "})
        self.repo.unstage_all()
        self.assertEqual(self.status(), {"a.txt": "??", "b.txt": "??"})
        self.repo.unstage_all()  # nothing staged: still fine

    def test_modified_deleted_and_untracked(self):
        commit_file(self.path, "m.txt", "1", "first")
        commit_file(self.path, "d.txt", "1", "second")
        (self.path / "m.txt").write_text("2")
        (self.path / "d.txt").unlink()
        (self.path / "u.txt").write_text("new")
        self.repo.stage(["m.txt", "d.txt", "u.txt"])
        self.assertEqual(self.status(), {"m.txt": "M ", "d.txt": "D ", "u.txt": "A "})
        self.repo.unstage(["m.txt", "d.txt", "u.txt"])
        self.assertEqual(self.status(), {"m.txt": " M", "d.txt": " D", "u.txt": "??"})
        self.repo.stage_all()
        self.repo.unstage_all()
        self.assertEqual(self.status(), {"m.txt": " M", "d.txt": " D", "u.txt": "??"})

    def test_restore_keeps_staged_changes(self):
        commit_file(self.path, "a.txt", "1", "first")
        commit_file(self.path, "d.txt", "1", "second")
        (self.path / "a.txt").write_text("staged")
        self.repo.stage(["a.txt"])
        (self.path / "a.txt").write_text("unstaged")
        (self.path / "d.txt").unlink()
        self.repo.restore(["a.txt", "d.txt"])
        self.assertEqual((self.path / "a.txt").read_text(), "staged")
        self.assertEqual((self.path / "d.txt").read_text(), "1")
        self.assertEqual(self.status(), {"a.txt": "M "})

    def test_paths_mean_themselves(self):
        commit_file(self.path, "base.txt", "1", "first")

        for name in (":x", "*.c", "b.c"):
            (self.path / name).write_text(name)

        self.repo.stage([":x", "*.c"])
        self.assertEqual(self.status(), {":x": "A ", "*.c": "A ", "b.c": "??"})

    def test_a_diff_reads_only_the_path_it_names(self):
        # A tracked file named "*" was a pattern, so its diff took in every file (RZG-126).
        commit_file(self.path, "*", "star\n", "first")
        commit_file(self.path, "a.txt", "a\n", "second")
        (self.path / "*").write_text("star 2\n")
        (self.path / "a.txt").write_text("a 2\n")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", "third")
        sha = git(self.path, "rev-parse", "HEAD").strip()
        (self.path / "*").write_text("star 3\n")
        (self.path / "a.txt").write_text("a 3\n")
        git(self.path, "add", "-A")
        (self.path / "*").write_text("star 4\n")
        (self.path / "a.txt").write_text("a 4\n")

        for source, commit, new in ((DiffSource.WORKTREE, None, "star 4"),
                                    (DiffSource.INDEX, None, "star 3"),
                                    (DiffSource.COMMIT, sha, "star 2")):
            diff = self.repo.diff("*", source, commit=commit)
            texts = [line.text for hunk in diff.hunks for line in hunk.lines]
            self.assertEqual(texts[-1], new, source)
            self.assertFalse([t for t in texts if t.startswith("a")], source)

    def test_failure_raises(self):
        commit_file(self.path, "a.txt", "1", "first")

        with self.assertRaises(GitError):
            self.repo.stage(["no-such-file"])


class RepoOneProcessTests(unittest.TestCase):
    """Reads that took two git processes, in one (RZG-156)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)

    def test_head_is_the_branch_and_the_commit(self):
        self.assertEqual(self.repo.head(), ("main", None))  # before the first commit
        commit_file(self.path, "a.txt", "1", "first")
        sha = git(self.path, "rev-parse", "HEAD").strip()
        (self.path / "HEAD").write_text("a file named HEAD")
        self.assertEqual(self.repo.head(), ("main", sha))
        git(self.path, "checkout", "-q", "--detach")
        self.assertEqual(self.repo.head(), (None, sha))
        self.assertEqual(self.repo.head(), (self.repo.current_branch(), self.repo.head_sha()))

    def test_log_from_a_sha_already_read(self):
        commit_file(self.path, "a.txt", "1", "first")
        commit_file(self.path, "a.txt", "2", "second")
        self.assertEqual(self.repo.log(head=self.repo.head_sha()), self.repo.log())

    def test_the_remotes_and_push_default_as_git_remote_lists_them(self):
        self.assertEqual(self.repo.remotes_config(), Remotes((), None))

        for key, value in (("remote.zz.url", "https://example.invalid/z.git"),
                           ("remote.my.dotted.url", "https://example.invalid/d.git"),
                           ("remote.Fetch-Only.fetch", "+refs/heads/*:refs/remotes/f/*"),
                           ("remote.origin.url", "https://example.invalid/o.git"),
                           ("remote.pushDefault", "zz")):
            git(self.path, "config", key, value)

        remotes = self.repo.remotes_config()
        self.assertEqual(remotes, Remotes(("Fetch-Only", "my.dotted", "origin", "zz"), "zz"))
        self.assertEqual(list(remotes.names), self.repo.remotes())
        self.assertEqual(remotes.push_default, self.repo.push_default())



class RepoCommitDetailsTests(unittest.TestCase):
    """One commit in full (RZG-26, spec §4.1)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def sha(self, rev="HEAD"):
        return git(self.path, "rev-parse", rev).strip()

    def test_the_first_commit(self):
        commit_file(self.path, "a.txt", "1", "First line\n\nThe body,\nover two lines.\n")
        details = self.repo.commit_details(self.sha())
        self.assertEqual(details.sha, self.sha())
        self.assertEqual(details.parents, ())
        self.assertEqual((details.author, details.author_email), ("Test User", "test@example.com"))
        self.assertEqual(details.committer, "Test User")
        self.assertIsNotNone(details.author_date.tzinfo)
        self.assertEqual(details.summary, "First line")
        self.assertEqual(details.body, "The body,\nover two lines.")
        self.assertEqual(details.refs, ("HEAD -> main",))

    def test_parents_refs_and_a_different_committer(self):
        commit_file(self.path, "a.txt", "1", "one")
        git(self.path, "tag", "v1.0")
        git(self.path, "branch", "side")
        git(self.path, "-c", "user.name=Someone Else", "-c", "user.email=else@example.com",
            "commit", "--allow-empty", "-m", "two", "--author", "Author <a@example.com>")
        details = self.repo.commit_details(self.sha())
        self.assertEqual(details.parents, (self.sha("HEAD~1"),))
        self.assertEqual((details.author, details.author_email), ("Author", "a@example.com"))
        self.assertEqual((details.committer, details.committer_email),
                         ("Someone Else", "else@example.com"))
        self.assertEqual(details.body, "")
        old = self.repo.commit_details(self.sha("HEAD~1"))
        self.assertEqual(set(old.refs), {"tag: v1.0", "side"})

    def test_a_merge_has_both_parents(self):
        commit_file(self.path, "a.txt", "1", "one")
        git(self.path, "switch", "-q", "-c", "side")
        commit_file(self.path, "b.txt", "2", "side")
        git(self.path, "switch", "-q", "main")
        commit_file(self.path, "c.txt", "3", "main")
        git(self.path, "merge", "-q", "--no-edit", "side")
        details = self.repo.commit_details(self.sha())
        self.assertEqual(details.parents, (self.sha("HEAD^1"), self.sha("HEAD^2")))
        self.assertTrue(details.summary.startswith("Merge branch"))

    def test_an_unknown_commit_raises(self):
        commit_file(self.path, "a.txt", "1", "one")

        with self.assertRaises(GitError):
            self.repo.commit_details("0" * 40)


class RepoRefsTests(unittest.TestCase):
    """The branches and tags, for History's labels (RZG-77, spec §4.1)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def sha(self, rev="HEAD"):
        return git(self.path, "rev-parse", rev).strip()

    def test_no_commits_no_refs(self):
        self.assertEqual(self.repo.refs(), [])

    def test_branches_remotes_and_tags_with_their_commits(self):
        commit_file(self.path, "a.txt", "1", "one")
        first = self.sha()
        git(self.path, "tag", "light")
        git(self.path, "tag", "-a", "annotated", "-m", "a tag object")
        git(self.path, "update-ref", "refs/remotes/origin/main", first)
        git(self.path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        commit_file(self.path, "a.txt", "2", "two")
        git(self.path, "branch", "side", first)
        git(self.path, "stash", "list")  # no stash: refs/stash is never read anyway
        refs = {r.name: r.sha for r in self.repo.refs()}
        self.assertEqual(refs, {
            "refs/heads/main": self.sha(),
            "refs/heads/side": first,
            "refs/remotes/origin/HEAD": first,  # left for the labels to drop
            "refs/remotes/origin/main": first,
            "refs/tags/annotated": first,  # peeled: the commit, not the tag object
            "refs/tags/light": first,
        })
        self.assertNotEqual(self.sha("annotated"), first)  # a tag object of its own
        targets = {r.name: r.target for r in self.repo.refs() if r.target}
        self.assertEqual(targets, {"refs/remotes/origin/HEAD": "refs/remotes/origin/main"})

    def test_a_stash_is_not_a_ref_here(self):
        commit_file(self.path, "a.txt", "1", "one")
        (self.path / "a.txt").write_text("changed")
        git(self.path, "stash")
        self.assertEqual(self.repo.refs(), [Ref("refs/heads/main", self.sha())])


class RepoCommitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def message(self):
        return git(self.path, "log", "-1", "--format=%B")

    def test_the_first_commit_in_an_empty_repo(self):
        (self.path / "a.txt").write_text("a")
        self.repo.stage(["a.txt"])
        self.repo.commit("First")
        self.assertEqual(self.repo.commit_count(), 1)
        self.assertEqual(self.repo.current_branch(), "main")
        self.assertEqual(self.repo.status(), [])

    def test_a_multi_line_message_is_kept_as_written(self):
        commit_file(self.path, "a.txt", "1", "first")
        (self.path / "a.txt").write_text("2")
        self.repo.stage(["a.txt"])
        self.repo.commit("\nSubject  \n\nBody line one\n#42 is not a comment\n\n\n")
        # Only surrounding blank lines and trailing spaces go.
        self.assertEqual(self.message(), "Subject\n\nBody line one\n#42 is not a comment\n\n")

    def test_a_failing_hook_stops_the_commit_with_its_output(self):
        commit_file(self.path, "a.txt", "1", "first")
        add_hook(self.path, "pre-commit", "echo 'lint failed: a.txt'\nexit 1\n")
        (self.path / "a.txt").write_text("2")
        self.repo.stage(["a.txt"])

        with self.assertRaisesRegex(GitError, "lint failed: a.txt"):
            self.repo.commit("Change")

        self.assertEqual(self.repo.commit_count(), 1)

    def test_hooks_see_the_message(self):
        add_hook(self.path, "commit-msg", "grep -q JIRA- \"$1\" || { echo 'no ticket' >&2; exit 1; }\n")
        (self.path / "a.txt").write_text("a")
        self.repo.stage(["a.txt"])

        with self.assertRaisesRegex(GitError, "no ticket"):
            self.repo.commit("No ticket here")

        self.repo.commit("JIRA-1 With a ticket")
        self.assertEqual(self.message(), "JIRA-1 With a ticket\n\n")

    def test_nothing_staged_is_an_error(self):
        commit_file(self.path, "a.txt", "1", "first")

        with self.assertRaises(GitError):
            self.repo.commit("Nothing")

    def test_git_never_waits_for_an_editor_or_the_terminal(self):
        commit_file(self.path, "a.txt", "1", "first")
        (self.path / "a.txt").write_text("2")
        self.repo.stage(["a.txt"])

        # No message: git would open an editor. It fails at once instead.
        with self.assertRaises(GitError):
            self.repo.git("commit")

        add_hook(self.path, "pre-commit", "read answer\n[ -z \"$answer\" ] || exit 1\n")
        self.repo.commit("Hook read nothing")  # stdin is closed, not the test's terminal


class WorktreeCommandTests(unittest.TestCase):
    """Adding, removing and pruning worktrees (RZG-49, spec §4.1)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = canonical_path(self._tmp.name)
        self.main = make_repo(self.tmp / "main")
        commit_file(self.main, "a.txt", "1\n", "first")
        git(self.main, "branch", "side")
        self.repo = Repo(self.main)

    def listed(self):
        return {w.path: w.branch for w in list_worktrees(self.repo.common_dir)}

    def test_add_on_a_new_branch_from_a_start_point(self):
        git(self.main, "switch", "-q", "-c", "later")
        commit_file(self.main, "b.txt", "2\n", "second")
        self.repo.worktree_add("-odd", "topic", "side")  # like an option; in the repo's folder
        self.assertEqual(self.listed()[str(self.main / "-odd")], "topic")
        self.assertEqual(git(self.main, "rev-parse", "topic").strip(),
                         git(self.main, "rev-parse", "side").strip())

    def test_add_on_an_existing_branch(self):
        self.repo.worktree_add(self.tmp / "side", "side")
        self.assertEqual(self.listed()[str(self.tmp / "side")], "side")
        self.assertTrue((self.tmp / "side" / "a.txt").is_file())

    def test_add_refuses_a_branch_checked_out_elsewhere_and_a_folder_in_use(self):
        with self.assertRaises(GitError):
            self.repo.worktree_add(self.tmp / "again", "main")

        (self.tmp / "full").mkdir()
        (self.tmp / "full" / "x").write_text("x")

        with self.assertRaises(GitError):
            self.repo.worktree_add(self.tmp / "full", "side")

        self.assertEqual(set(self.listed()), {str(self.main)})

    def test_remove_refuses_changes_unless_forced_and_keeps_the_branch(self):
        self.repo.worktree_add(self.tmp / "side", "side")
        (self.tmp / "side" / "new.txt").write_text("n")

        with self.assertRaises(GitError):
            self.repo.worktree_remove(self.tmp / "side")

        self.assertTrue((self.tmp / "side" / "new.txt").exists())
        self.repo.worktree_remove(self.tmp / "side", force=True)
        self.assertFalse((self.tmp / "side").exists())
        self.assertEqual(set(self.listed()), {str(self.main)})
        self.assertIn("side", git(self.main, "branch", "--list", "side"))

    def test_remove_refuses_a_locked_worktree_even_forced(self):
        self.repo.worktree_add(self.tmp / "side", "side")
        git(self.main, "worktree", "lock", str(self.tmp / "side"))

        with self.assertRaises(GitError):
            self.repo.worktree_remove(self.tmp / "side", force=True)

        self.assertTrue((self.tmp / "side").is_dir())

    def test_remove_a_missing_worktree_drops_its_record(self):
        self.repo.worktree_add(self.tmp / "side", "side")
        remove_tree(self.tmp / "side")
        self.repo.worktree_remove(self.tmp / "side")
        self.assertEqual(set(self.listed()), {str(self.main)})

    def test_prune_drops_missing_worktrees_but_not_locked_ones(self):
        self.repo.worktree_add(self.tmp / "side", "side")
        self.repo.worktree_add(self.tmp / "kept", "kept", "main")
        git(self.main, "worktree", "lock", str(self.tmp / "kept"))
        remove_tree(self.tmp / "side")
        remove_tree(self.tmp / "kept")
        self.repo.worktree_prune()
        self.assertEqual(set(self.listed()), {str(self.main), str(self.tmp / "kept")})


class RepoWatchListingTests(unittest.TestCase):
    """What the repo watcher asks git for (spec §4.3)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        (self.path / ".gitignore").write_text("build/\n*.o\n")
        (self.path / "src" / "a").mkdir(parents=True)
        (self.path / "src" / "a" / "y.c").write_text("c")
        (self.path / "src" / "a" / "y.o").write_text("o")
        (self.path / "build").mkdir()
        (self.path / "build" / "out").write_text("x")
        (self.path / "empty").mkdir()
        commit_file(self.path, "t.txt", "t", "first")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_git_dir_and_common_dir(self):
        self.assertEqual(self.repo.git_dir, self.repo.root / ".git")
        self.assertEqual(self.repo.common_dir, self.repo.git_dir)

    def test_git_dir_and_common_dir_of_a_linked_worktree(self):
        other = Path(self._tmp.name) / "linked"
        git(self.path, "worktree", "add", "-q", str(other))
        linked = Repo(other)
        git_dir, common = linked.git_dir, linked.common_dir
        self.assertEqual(common, self.repo.root / ".git")
        self.assertEqual(git_dir.parent, common / "worktrees")

    def test_listed_files_leave_out_ignored_ones(self):
        self.assertEqual(sorted(self.repo.listed_files()), [".gitignore", "src/a/y.c", "t.txt"])

    def test_workspace_files_are_the_tracked_ones_in_any_folder(self):
        """RZG-96: a pattern, not a literal path; untracked ones don't count."""
        self.assertEqual(self.repo.workspace_files(), [])

        for name in ("a b.code-workspace", "src/a/deep.code-workspace", "untracked.code-workspace",
                     "src/a/not.code-workspace.bak"):
            (self.path / name).write_text("{}")

        git(self.path, "add", "a b.code-workspace", "src/a/deep.code-workspace",
            "src/a/not.code-workspace.bak")
        self.assertEqual(self.repo.workspace_files(),
                         ["a b.code-workspace", "src/a/deep.code-workspace"])

    def test_untracked_folders_include_empty_ones(self):
        self.assertEqual(sorted(self.repo.untracked_folders()), ["empty", "src"])

    def test_ignored(self):
        names = ["build", "build/out", "src/a/y.o", "src/a/y.c", "t.txt", "gone.o", "a b/c.o"]
        self.assertEqual(self.repo.ignored(names),
                         {"build", "build/out", "src/a/y.o", "gone.o", "a b/c.o"})
        self.assertEqual(self.repo.ignored([]), set())

    def test_tracked_files_are_never_ignored(self):
        (self.path / "kept.o").write_text("o")
        git(self.path, "add", "-f", "kept.o")
        self.assertEqual(self.repo.ignored(["kept.o"]), set())

    def test_status_doesnt_write_the_index(self):
        index = self.path / ".git" / "index"
        (self.path / "t.txt").write_text("t")  # same content, newer mtime: stat info is stale
        before = index.stat().st_mtime_ns
        self.repo.status()
        self.assertEqual(index.stat().st_mtime_ns, before)


class RepoBranchTests(unittest.TestCase):
    """Branch commands (spec §4.1, "Branch commands")."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def names(self):
        return {b.name: (b.is_current, b.merged) for b in self.repo.branches()}

    def diverge(self):
        """``side`` and ``main`` both change a.txt: merging them conflicts."""
        git(self.path, "switch", "-q", "-c", "side")
        commit_file(self.path, "a.txt", "side\n", "side")
        git(self.path, "switch", "-q", "main")
        commit_file(self.path, "a.txt", "main\n", "main")

    def assert_clean(self, head="main"):
        self.assertEqual(self.repo.current_branch(), head)
        self.assertEqual(self.repo.status(), [])
        self.assertIsNone(self.repo._resolve("MERGE_HEAD"))
        self.assertFalse(self.repo._rebasing())

    def test_branches_say_whether_they_are_merged_into_head(self):
        git(self.path, "branch", "old")
        git(self.path, "switch", "-q", "-c", "ahead")
        commit_file(self.path, "b.txt", "b", "second")
        git(self.path, "switch", "-q", "main")
        self.assertEqual(self.names(), {"ahead": (False, False), "main": (True, True),
                                        "old": (False, True)})

    def test_merged_flags_are_kept_while_head_and_the_tips_stay_put(self):
        # RZG-154: --merged walks the history; its answer depends on HEAD and the tips only.
        git(self.path, "branch", "old")
        first = self.repo.branches()
        self.assertEqual({b.name: b.sha for b in first},
                         dict.fromkeys(("main", "old"), git(self.path, "rev-parse", "HEAD").strip()))
        known = [dataclasses.replace(b, merged=False) for b in first]  # tells a reuse apart
        walks = []
        real = self.repo.git

        def spy(*args, **kwargs):
            walks.extend(["merged"] if "--merged" in args else [])
            return real(*args, **kwargs)

        with mock.patch.object(self.repo, "git", spy):
            self.assertEqual({b.merged for b in self.repo.branches(known)}, {False})  # reused
            self.assertEqual(walks, [])
            git(self.path, "branch", "newer")  # a new tip: walked again
            self.assertEqual({b.merged for b in self.repo.branches(known)}, {True})
            self.assertEqual(walks, ["merged"])
            git(self.path, "checkout", "-q", "--detach")  # no current branch: always walked
            detached = self.repo.branches()
            self.repo.branches(detached)
            self.assertEqual(walks, ["merged"] * 3)

    def test_branches_know_their_upstream_and_how_far_from_it_they_are(self):
        remote = Path(self._tmp.name) / "remote.git"
        git(self.path, "clone", "-q", "--bare", str(self.path), str(remote))
        git(self.path, "remote", "add", "origin", str(remote))
        git(self.path, "fetch", "-q", "origin")
        git(self.path, "branch", "-q", "--set-upstream-to", "origin/main", "main")
        git(self.path, "branch", "-q", "--track", "even", "origin/main")
        git(self.path, "branch", "-q", "--track", "gone", "origin/main")
        git(self.path, "config", "branch.gone.merge", "refs/heads/deleted")
        git(self.path, "branch", "-q", "local")
        commit_file(self.path, "b.txt", "b", "second")  # main: 1 ahead
        git(self.path, "update-ref", "refs/remotes/origin/main", "HEAD")  # ... then even,
        git(self.path, "reset", "-q", "--hard", "HEAD~")  # ... then 1 behind
        commit_file(self.path, "c.txt", "c", "third")  # ... and 1 ahead: diverged
        tracking = {b.name: (b.upstream, b.ahead, b.behind) for b in self.repo.branches()}
        self.assertEqual(tracking, {
            "main": ("origin/main", 1, 1),
            "even": ("origin/main", 0, 1),
            "gone": ("origin/deleted", None, None),
            "local": (None, None, None),
        })
        self.assertEqual(self.repo.remotes(), ["origin"])

    def test_no_remotes(self):
        self.assertEqual(self.repo.remotes(), [])

    def test_branches_have_their_tip_s_committer_date(self):
        """RZG-43: Branches' Last Commit sort."""
        import os
        import subprocess
        from datetime import datetime
        env = {**os.environ, "GIT_COMMITTER_DATE": "2026-01-02T03:04:05+01:00"}
        git(self.path, "switch", "-q", "-c", "dated")
        (self.path / "d.txt").write_text("d")
        git(self.path, "add", "d.txt")
        subprocess.run(["git", "commit", "-q", "-m", "dated"], cwd=self.path, check=True, env=env)
        dates = {b.name: b.date for b in self.repo.branches()}
        self.assertEqual(dates["dated"], datetime.fromisoformat("2026-01-02T03:04:05+01:00"))
        self.assertIsNotNone(dates["main"])

    def test_no_branch_is_merged_into_an_unborn_head(self):
        git(self.path, "switch", "-q", "--orphan", "fresh")
        self.assertEqual(self.names(), {"main": (False, False)})

    def test_create_switch_rename_delete(self):
        self.repo.create_branch("topic", "main")
        self.assertEqual(self.repo.current_branch(), "main")
        self.repo.create_branch("other", "main", switch=True)
        self.assertEqual(self.repo.current_branch(), "other")
        self.repo.switch("topic")
        self.repo.rename_branch("topic", "renamed")  # the current branch
        self.assertEqual(self.repo.current_branch(), "renamed")
        self.repo.delete_branch("other")
        self.assertEqual(set(self.names()), {"main", "renamed"})

    def test_an_unmerged_branch_is_deleted_only_by_force(self):
        self.diverge()

        with self.assertRaises(GitError):
            self.repo.delete_branch("side")

        self.assertIn("side", self.names())
        self.repo.delete_branch("side", force=True)
        self.assertNotIn("side", self.names())

    def test_bad_names_are_git_s_errors(self):
        for bad in ("has space", "main", "a..b"):
            with self.subTest(bad), self.assertRaises(GitError):
                self.repo.create_branch(bad, "main")

    def test_merge(self):
        git(self.path, "switch", "-q", "-c", "side")
        commit_file(self.path, "b.txt", "b", "side")
        git(self.path, "switch", "-q", "main")
        commit_file(self.path, "c.txt", "c", "main")
        self.repo.merge("side")
        self.assertTrue((self.path / "b.txt").exists())
        self.assertEqual(git(self.path, "log", "-1", "--format=%P").count(" "), 1)  # a merge
        self.assert_clean()

    def test_a_conflicting_merge_is_aborted(self):
        self.diverge()
        head = self.repo.head_sha()

        with self.assertRaises(GitError) as caught:
            self.repo.merge("side")

        self.assertIn("CONFLICT", str(caught.exception))
        self.assertIn("aborted", str(caught.exception))
        self.assertEqual(self.repo.head_sha(), head)
        self.assertEqual((self.path / "a.txt").read_text(), "main\n")
        self.assert_clean()

    def test_a_merge_refused_before_it_starts_needs_no_abort(self):
        self.diverge()
        (self.path / "a.txt").write_text("dirty\n")

        with self.assertRaises(GitError) as caught:
            self.repo.merge("side")

        self.assertNotIn("aborted", str(caught.exception))
        self.assertEqual((self.path / "a.txt").read_text(), "dirty\n")

    def test_rebase(self):
        git(self.path, "switch", "-q", "-c", "side")
        commit_file(self.path, "b.txt", "b", "side")
        git(self.path, "switch", "-q", "main")
        commit_file(self.path, "c.txt", "c", "main")
        self.repo.rebase("side")
        self.assertEqual(git(self.path, "log", "--format=%s").split(), ["main", "side", "first"])
        self.assert_clean()

    def test_a_conflicting_rebase_is_aborted(self):
        self.diverge()
        head = self.repo.head_sha()

        with self.assertRaises(GitError) as caught:
            self.repo.rebase("side")

        self.assertIn("aborted", str(caught.exception))
        self.assertNotIn("hint:", str(caught.exception))  # "resolve them" no longer applies
        self.assertEqual(self.repo.head_sha(), head)
        self.assert_clean()

    def test_stash_push_takes_untracked_files_and_pop_restores_the_index(self):
        commit_file(self.path, ".gitignore", "*.log\n", "ignore")
        (self.path / "a.txt").write_text("staged\n")
        git(self.path, "add", "a.txt")
        (self.path / "new.txt").write_text("new")
        (self.path / "x.log").write_text("ignored")
        self.assertTrue(self.repo.stash_push("msg"))
        self.assertEqual(self.repo.status(), [])
        self.assertTrue((self.path / "x.log").exists())  # ignored files are left alone
        self.assertEqual(git(self.path, "stash", "list", "--format=%gs"), "On main: msg\n")
        self.repo.stash_pop()
        status = {f.path: f.index + f.worktree for f in self.repo.status()}
        self.assertEqual(status, {"a.txt": "M ", "new.txt": "??"})

    def test_stash_push_with_nothing_to_stash_says_so(self):
        self.assertFalse(self.repo.stash_push("msg"))

    def test_stash_push_without_untracked_files_and_with_git_s_message(self):
        (self.path / "a.txt").write_text("changed\n")
        (self.path / "new.txt").write_text("new")
        self.assertTrue(self.repo.stash_push("", untracked=False))
        self.assertEqual([f.path for f in self.repo.status()], ["new.txt"])  # left behind
        [stash] = self.repo.stashes()
        self.assertTrue(stash.message.endswith(" first"))  # "<sha> first": git's own
        self.assertEqual(stash.branch, "main")
        self.assertFalse(stash.untracked)

    def test_stashes_newest_first_with_their_branch_message_and_parts(self):
        (self.path / "a.txt").write_text("one\n")
        (self.path / "new.txt").write_text("new")
        self.repo.stash_push("first: with a colon")
        git(self.path, "switch", "-q", "-c", "side")
        (self.path / "a.txt").write_text("two\n")
        self.repo.stash_push("second", untracked=False)
        newest, older = self.repo.stashes()
        self.assertEqual((newest.index, newest.ref, newest.branch, newest.message),
                         (0, "stash@{0}", "side", "second"))
        self.assertEqual((older.ref, older.branch, older.message, older.subject),
                         ("stash@{1}", "main", "first: with a colon", "first: with a colon"))
        self.assertEqual(older.sha, git(self.path, "rev-parse", "stash@{1}").strip())
        self.assertTrue(older.untracked)
        self.assertFalse(newest.untracked)
        # Its parents, base commit first (History's labels, RZG-77).
        self.assertEqual(older.parents[0], git(self.path, "rev-parse", "main").strip())
        self.assertEqual(len(older.parents), 3)  # base, index, untracked
        self.assertEqual(len(newest.parents), 2)
        self.assertEqual(newest.author, "Test User")
        self.assertIsNotNone(newest.date.tzinfo)
        self.assertNotEqual(newest, Commit(newest.sha, newest.author, newest.date, newest.subject))

    def test_no_stashes(self):
        self.assertEqual(self.repo.stashes(), [])

    def test_stash_files_are_its_changes_then_its_untracked_files(self):
        (self.path / "a.txt").write_text("changed\n")
        (self.path / "new.txt").write_text("new")
        self.repo.stash_push("msg")
        [stash] = self.repo.stashes()
        self.assertEqual(self.repo.stash_files(stash),
                         [FileStatus("M", " ", "a.txt"), FileStatus("?", "?", "new.txt")])
        diff = self.repo.diff("new.txt", DiffSource.COMMIT, commit=f"{stash.sha}^3")
        self.assertEqual([line.text for h in diff.hunks for line in h.lines], ["new"])

    def test_stash_apply_and_drop(self):
        (self.path / "a.txt").write_text("staged\n")
        git(self.path, "add", "a.txt")
        self.repo.stash_push("msg")
        [stash] = self.repo.stashes()
        self.repo.stash_apply(stash.sha)
        self.assertEqual({f.path: f.index + f.worktree for f in self.repo.status()},
                         {"a.txt": "M "})
        self.repo.stash_drop(stash.ref)
        self.assertEqual(self.repo.stashes(), [])


class RepoAmendTests(unittest.TestCase):
    """The last commit and amending it (spec §4.1)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = make_repo(Path(self._tmp.name) / "repo")
        self.repo = Repo(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def message(self):
        return git(self.path, "log", "-1", "--format=%B").rstrip("\n")

    def test_no_last_commit_before_the_first(self):
        self.assertIsNone(self.repo.last_commit())

    def test_last_commit_has_the_full_message_and_whether_it_is_pushed(self):
        (self.path / "a.txt").write_text("a")
        git(self.path, "add", "a.txt")
        git(self.path, "commit", "-q", "-m", "Summary", "-m", "Body line\n\n# kept")
        last = self.repo.last_commit()
        self.assertEqual(last.sha, self.repo.head_sha())
        self.assertEqual(last.message, "Summary\n\nBody line\n\n# kept")
        self.assertFalse(last.pushed)
        git(self.path, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertTrue(self.repo.last_commit().pushed)
        commit_file(self.path, "b.txt", "b", "Not pushed yet")
        self.assertFalse(self.repo.last_commit().pushed)

    def test_amend_the_message_only(self):
        commit_file(self.path, "a.txt", "a", "first")
        commit_file(self.path, "b.txt", "b", "Tpyo")
        git(self.path, "commit", "-q", "--amend", "--author=Someone <s@example.com>",
            "--no-edit", "--date=2001-02-03T04:05:06")
        self.repo.amend("Typo fixed\n\n# a heading, kept\n\n")
        self.assertEqual(self.message(), "Typo fixed\n\n# a heading, kept")
        self.assertEqual(git(self.path, "rev-list", "--count", "HEAD").strip(), "2")
        self.assertEqual(git(self.path, "log", "-1", "--format=%an %ad", "--date=short"),
                         "Someone 2001-02-03\n")  # the author and author date stay
        self.assertEqual(git(self.path, "show", "--format=", "--name-only", "HEAD"), "b.txt\n")

    def test_amend_with_staged_changes(self):
        commit_file(self.path, "a.txt", "a", "first")
        (self.path / "c.txt").write_text("c")
        git(self.path, "add", "c.txt")
        self.repo.amend("first, and c")
        self.assertEqual(git(self.path, "rev-list", "--count", "HEAD").strip(), "1")
        self.assertEqual(sorted(git(self.path, "ls-tree", "--name-only", "HEAD").split()),
                         ["a.txt", "c.txt"])
        self.assertEqual(self.repo.status(), [])

    def test_amend_before_the_first_commit_is_git_s_error(self):
        with self.assertRaises(GitError):
            self.repo.amend("nothing to amend")


class WorktreeTests(unittest.TestCase):
    """Listing worktrees and reading their state (RZG-48, spec §4.4)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = canonical_path(self._tmp.name)
        self.main = make_repo(self.tmp / "main")
        commit_file(self.main, "a.txt", "1\n", "first")
        self.repo = Repo(self.main)

    def add(self, name, *args):
        git(self.main, "worktree", "add", "-q", *args, str(self.tmp / name))
        return self.tmp / name

    def test_lists_the_main_worktree_first_then_the_linked_ones(self):
        self.add("feature", "-b", "feature")
        self.add("loose", "--detach")
        head = git(self.main, "rev-parse", "HEAD").strip()
        self.assertEqual(list_worktrees(self.repo.common_dir), [
            Worktree(str(self.main), head, "main", main=True),
            Worktree(str(self.tmp / "feature"), head, "feature"),
            Worktree(str(self.tmp / "loose"), head, None),
        ])
        self.assertEqual(list_worktrees(self.repo.common_dir)[1].name, "feature")

    def test_the_same_list_from_a_linked_worktree(self):
        linked = self.add("feature", "-b", "feature")
        self.assertEqual(list_worktrees(Repo(linked).common_dir), list_worktrees(self.repo.common_dir))
        self.assertEqual(Repo(linked).common_dir, self.repo.common_dir)
        self.assertEqual(self.repo.common_dir, self.main / ".git")

    def test_locked_and_missing_worktrees(self):
        self.add("usb", "-b", "usb")
        git(self.main, "worktree", "lock", "--reason", "on a usb stick", str(self.tmp / "usb"))
        gone = self.add("gone", "-b", "gone")
        gone.rename(self.tmp / "moved")
        listed = {w.name: w for w in list_worktrees(self.repo.common_dir)}
        self.assertTrue(listed["usb"].locked)
        self.assertEqual(listed["usb"].lock_reason, "on a usb stick")
        self.assertFalse(listed["usb"].missing)
        self.assertTrue(listed["gone"].missing)
        self.assertFalse(listed["main"].missing)

    def test_a_bare_main_repository_is_left_out(self):
        bare = self.tmp / "bare.git"
        git(self.tmp, "clone", "-q", "--bare", str(self.main), str(bare))
        git(bare, "worktree", "add", "-q", str(self.tmp / "work"), "main")
        listed = list_worktrees(Repo(self.tmp / "work").common_dir)
        self.assertEqual([w.name for w in listed], ["work"])
        self.assertFalse(listed[0].main)

    def test_parsing_before_the_first_commit_and_odd_names(self):
        out = ("worktree /x/new\0HEAD " + "0" * 40 + "\0branch refs/heads/main\0\0"
               "worktree /x/b\0HEAD abc\0branch refs/heads/feat/a b\0locked\0\0")
        first, second = parse_worktrees(out)
        self.assertIsNone(first.head)
        self.assertTrue(first.main)
        self.assertEqual(second.branch, "feat/a b")
        self.assertTrue(second.locked)
        self.assertEqual(second.lock_reason, "")

    def test_state_counts_each_changed_file_once(self):
        (self.main / "a.txt").write_text("2\n")
        git(self.main, "add", "a.txt")
        (self.main / "a.txt").write_text("3\n")  # staged and unstaged: one file
        (self.main / "new.txt").write_text("n\n")
        self.assertEqual(worktree_state(self.main), WorktreeState(2))
        git(self.main, "reset", "-q", "--hard")
        git(self.main, "clean", "-fq")
        self.assertEqual(worktree_state(self.main), WorktreeState(0))

    def test_state_counts_ahead_and_behind_its_upstream(self):
        clone = clone_repo(self.main, self.tmp / "clone")
        self.assertEqual(worktree_state(clone), WorktreeState(0, "origin/main", 0, 0))
        commit_file(clone, "b.txt", "b", "mine")
        commit_file(clone, "c.txt", "c", "mine too")
        commit_file(self.main, "d.txt", "d", "theirs")
        git(clone, "fetch", "-q")
        self.assertEqual(worktree_state(clone), WorktreeState(0, "origin/main", 2, 1))
        self.assertEqual(worktree_state(self.main), WorktreeState(0))  # no upstream

    def test_parsing_a_rename_an_unmerged_file_and_a_gone_upstream(self):
        out = ("# branch.oid abc\0# branch.head main\0# branch.upstream origin/old\0"
               "2 R. N... 100644 100644 100644 a b R100 new name\0? old name\0"
               "u UU N... 1 2 3 4 a b c conflict\0? untracked\0")
        self.assertEqual(parse_worktree_status(out), WorktreeState(3, "origin/old", None, None))

    def test_the_state_of_a_missing_folder_is_git_s_error(self):
        with self.assertRaises(GitError):
            worktree_state(self.tmp / "nowhere")
