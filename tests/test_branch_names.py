"""Branch names go to git exactly (spec §4.1 "Branch commands", RZG-124).

A fetched tag can share a branch's name: git then reads a bare name as the tag and
shortens the branch to ``heads/<name>``. A clone can make a branch whose name starts
with ``-``. Each command here must still act on the branch, and read no option.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rzgit.git.repo import GitError, Repo
from tests.support import commit_file, git, make_repo

EXEC = "--exec=touch${IFS}pwned"  # a valid ref name; as an option, rebase runs it


class SameNamedTagTests(unittest.TestCase):
    """Tags ``main`` and ``feature`` on the root commit, as a fetch could bring."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "root")
        self.root = self.sha("HEAD")
        git(self.path, "switch", "-q", "-c", "feature")
        commit_file(self.path, "b.txt", "2\n", "feature work")
        git(self.path, "switch", "-q", "main")
        commit_file(self.path, "c.txt", "3\n", "main work")
        git(self.path, "tag", "main", self.root)
        git(self.path, "tag", "feature", self.root)
        self.repo = Repo(self.path)

    def sha(self, rev: str) -> str:
        return git(self.path, "rev-parse", "--verify", "-q", rev).strip()

    def subject(self, rev: str = "HEAD") -> str:
        return git(self.path, "log", "-1", "--format=%s", rev).strip()

    def test_branches_and_head_are_their_exact_names(self):
        branches = {b.name: b for b in self.repo.branches()}
        self.assertEqual(set(branches), {"main", "feature"})  # not heads/main
        self.assertTrue(branches["main"].is_current and branches["main"].merged)
        self.assertFalse(branches["feature"].merged)
        self.assertEqual(self.repo.current_branch(), "main")

    def test_merge_takes_the_branch_with_gits_usual_message(self):
        self.repo.merge("feature")
        self.assertEqual(self.sha("HEAD^2"), self.sha("refs/heads/feature"))
        self.assertEqual(self.subject(), "Merge branch 'feature'")

    def test_the_message_says_into_off_the_default_branch_and_lists_once(self):
        git(self.path, "switch", "-q", "-c", "dev")
        git(self.path, "config", "merge.log", "true")
        self.repo.merge("feature")
        message = git(self.path, "log", "-1", "--format=%B")
        self.assertEqual(self.subject(), "Merge branch 'feature' into dev")
        self.assertEqual(message.count("feature work"), 1)  # merge.log's list, not twice

    def test_rebase_goes_onto_the_branch(self):
        git(self.path, "switch", "-q", "-c", "topic", self.root)
        commit_file(self.path, "d.txt", "4\n", "topic work")
        self.repo.rebase("main")  # the tag main is the root: a bare name would do nothing
        self.assertEqual(self.sha("HEAD~1"), self.sha("refs/heads/main"))

    def test_a_new_branch_starts_at_the_branch_not_the_tag(self):
        self.repo.create_branch("from-main", "main")
        self.repo.create_branch("switched", "feature", switch=True)
        self.assertEqual(self.sha("refs/heads/from-main"), self.sha("refs/heads/main"))
        self.assertEqual(self.sha("refs/heads/switched"), self.sha("refs/heads/feature"))
        self.assertEqual(self.repo.current_branch(), "switched")

    def test_a_start_that_is_no_branch_goes_as_given(self):
        self.repo.create_branch("at-root", self.root)
        self.repo.create_branch("at-head", "HEAD")
        self.repo.create_branch("at-parent", "HEAD~1")  # a revision: as typed
        git(self.path, "tag", "release", self.root)
        # Below refs/heads/release, but no branch release. (git's own `branch <name>` with
        # no start dies here: HEAD's branch main is ambiguous with the tag main.)
        git(self.path, "branch", "release/1", "refs/heads/main")
        self.repo.create_branch("at-tag", "release")
        self.assertEqual(self.sha("refs/heads/at-root"), self.root)
        self.assertEqual(self.sha("refs/heads/at-head"), self.sha("refs/heads/main"))
        self.assertEqual(self.sha("refs/heads/at-tag"), self.root)
        self.assertEqual(self.sha("refs/heads/at-parent"), self.root)

    def test_a_worktree_starts_at_the_branch(self):
        folder = Path(self._tmp.name) / "wt"
        self.repo.worktree_add(folder, "wt-branch", "feature")
        self.assertEqual(self.sha("refs/heads/wt-branch"), self.sha("refs/heads/feature"))

    def test_switch_rename_and_delete_act_on_the_branch(self):
        self.repo.switch("feature")
        self.assertEqual(self.repo.current_branch(), "feature")
        self.repo.switch("main")
        self.repo.rename_branch("feature", "renamed")
        self.assertEqual({b.name for b in self.repo.branches()}, {"main", "renamed"})
        self.repo.delete_branch("renamed", force=True)
        self.assertEqual({b.name for b in self.repo.branches()}, {"main"})
        self.assertEqual(self.sha("refs/tags/feature"), self.root)  # the tag is untouched

    def test_delete_tag_acts_on_the_tag(self):
        main = self.sha("refs/heads/main")
        self.repo.delete_tag("main")
        self.assertEqual(self.sha("refs/heads/main"), main)  # the branch is untouched
        self.assertEqual(git(self.path, "tag", "-l"), "feature\n")

    def test_an_upstream_is_shown_as_its_name(self):
        git(self.path, "config", "remote.origin.url", ".")
        git(self.path, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        git(self.path, "update-ref", "refs/remotes/origin/main", "refs/heads/main")
        git(self.path, "config", "branch.main.remote", "origin")
        git(self.path, "config", "branch.main.merge", "refs/heads/main")
        git(self.path, "tag", "origin/main", self.root)
        main = next(b for b in self.repo.branches() if b.name == "main")
        self.assertEqual(main.upstream, "origin/main")  # not remotes/origin/main
        self.assertEqual((main.ahead, main.behind), (0, 0))


class OptionNamedBranchTests(unittest.TestCase):
    """Branches named like options, made as a clone could (git branch refuses them)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "root")
        git(self.path, "switch", "-q", "-c", "side")
        commit_file(self.path, "b.txt", "2\n", "side work")
        git(self.path, "switch", "-q", "main")
        commit_file(self.path, "c.txt", "3\n", "main work")

        for name in ("-x", EXEC):
            git(self.path, "update-ref", f"refs/heads/{name}", "refs/heads/side")

        self.repo = Repo(self.path)

    def test_they_are_listed_switched_to_and_deleted(self):
        self.assertEqual({b.name for b in self.repo.branches()}, {"main", "side", "-x", EXEC})
        self.repo.switch("-x")
        self.assertEqual(self.repo.current_branch(), "-x")
        self.repo.switch("main")
        self.repo.delete_branch("-x", force=True)
        self.assertNotIn("-x", {b.name for b in self.repo.branches()})

    def test_tags_named_like_options_are_deleted_not_read_as_options(self):
        for name in ("-x", EXEC):
            git(self.path, "update-ref", f"refs/tags/{name}", "HEAD")
            self.repo.delete_tag(name)
            self.assertEqual(git(self.path, "tag", "-l"), "")

        self.assertFalse((self.path / "pwned").exists())

    def test_a_remote_branch_named_like_an_option_is_refused_as_a_new_branch(self):
        git(self.path, "update-ref", f"refs/remotes/origin/{EXEC}", "HEAD")

        with self.assertRaises(GitError):  # git refuses the name; nothing runs
            self.repo.switch(EXEC, track=f"refs/remotes/origin/{EXEC}")

        self.assertEqual(self.repo.current_branch(), "main")
        self.assertFalse((self.path / "pwned").exists())

    def test_merge_and_rebase_take_them_as_branches_not_options(self):
        self.repo.merge(EXEC)
        self.assertEqual(git(self.path, "log", "-1", "--format=%s").strip(),
                         f"Merge branch '{EXEC}'")
        git(self.path, "reset", "-q", "--hard", "HEAD~1")
        self.repo.rebase(EXEC)
        self.assertFalse((self.path / "pwned").exists())
        self.assertIn("side work", git(self.path, "log", "--format=%s"))

    def test_an_option_that_is_no_branch_is_still_no_option(self):
        # With an upstream, `git rebase --exec=…` alone would rebase onto it and run the command.
        git(self.path, "config", "branch.main.remote", ".")
        git(self.path, "config", "branch.main.merge", "refs/heads/side")
        option = "--exec=touch${IFS}other"

        with self.assertRaises(GitError) as rebase:
            self.repo.rebase(option)

        with self.assertRaises(GitError) as merge:
            self.repo.merge(option)

        self.assertFalse((self.path / "other").exists())
        self.assertIn(option, str(rebase.exception))  # read as a name, which isn't a revision
        self.assertIn("not something we can merge", str(merge.exception))

    def test_a_quote_in_a_name_keeps_the_message(self):
        git(self.path, "branch", "it's", "side")
        self.repo.merge("it's")
        self.assertEqual(git(self.path, "log", "-1", "--format=%s").strip(),
                         "Merge branch 'it's'")
