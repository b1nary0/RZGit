"""The remote-tracking branches and what checking one out does (core/remote_branch.py)."""

import unittest

from rzgit.core.remote_branch import Checkout, RemoteBranch, remote_branches
from rzgit.git.git_models import Branch, Ref


def refs(*names):
    return [Ref(name, "0" * 40) for name in names]


class RemoteBranchesTests(unittest.TestCase):
    def test_by_remote_then_name_without_head_or_unknown_remotes(self):
        found = remote_branches(refs(
            "refs/heads/main", "refs/tags/origin/x", "refs/remotes/origin/HEAD",
            "refs/remotes/upstream/b", "refs/remotes/origin/z", "refs/remotes/origin/a/b",
            "refs/remotes/gone/c"), ["upstream", "origin"])
        self.assertEqual([(b.remote, b.name) for b in found],
                         [("upstream", "b"), ("origin", "a/b"), ("origin", "z")])

    def test_a_remote_name_with_a_slash_takes_the_longest_match(self):
        branch = RemoteBranch.of("team/fork/x", ["team", "team/fork"])
        self.assertEqual((branch.remote, branch.name), ("team/fork", "x"))
        self.assertEqual((branch.short, branch.ref), ("team/fork/x", "refs/remotes/team/fork/x"))
        self.assertIsNone(RemoteBranch.of("origin/", ["origin"]))
        self.assertIsNone(RemoteBranch.of("other/x", ["origin"]))


class CheckoutTests(unittest.TestCase):
    BRANCH = RemoteBranch("origin", "feature")

    def test_what_choosing_it_does(self):
        tracking = Branch("feature", False, upstream="origin/feature")
        self.assertIs(self.BRANCH.checkout([Branch("main", True)]), Checkout.NEW)
        self.assertIs(self.BRANCH.checkout([tracking]), Checkout.LOCAL)
        current = Branch("feature", True, upstream="origin/feature")
        self.assertIs(self.BRANCH.checkout([current]), Checkout.CURRENT)
        self.assertIs(self.BRANCH.checkout([Branch("feature", False)]), Checkout.TAKEN)
        other = Branch("feature", False, upstream="upstream/feature")
        self.assertIs(self.BRANCH.checkout([other]), Checkout.TAKEN)
