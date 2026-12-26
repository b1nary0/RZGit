"""Deleting a branch on a remote (spec §4.1, RZG-181): the command, the session's
delete on the network worker and after a local delete, against a bare origin."""

import unittest

from rzgit.core.network_worker import NetworkCommand, NetworkKind, delete_refused
from rzgit.core.remote_branch import RemoteBranch
from rzgit.core.repo_session import RepoSession
from rzgit.git.git_models import Ref
from tests.support import Clones, SignalRecorder, commit_file, git, qt_app, wait_idle, wait_network


class DeleteArgsTests(unittest.TestCase):
    def test_the_branch_by_its_full_name_never_forced(self):
        command = NetworkCommand(NetworkKind.DELETE, remote="origin", branch="feature/x")
        self.assertEqual(command.git_args(None),
                         ("push", "--progress", "--delete", "--", "origin",
                          "refs/heads/feature/x"))

    def test_why_a_delete_failed(self):
        command = NetworkCommand(NetworkKind.DELETE, remote="origin", branch="x")
        gone = ["error: unable to delete 'x': remote ref does not exist"]
        self.assertEqual(delete_refused(command, gone),
                         "origin no longer has x. Fetch to update RZGit's list.")
        self.assertEqual(delete_refused(command, ["remote: protected branch"]),
                         "origin didn't delete x.")


class DefaultBranchTests(unittest.TestCase):
    def test_the_branch_origin_head_points_at(self):
        refs = [Ref("refs/remotes/origin/HEAD", "c", "refs/remotes/origin/trunk"),
                Ref("refs/remotes/origin/trunk", "c"), Ref("refs/remotes/up/HEAD", "c",
                                                           "refs/remotes/up/main")]
        self.assertTrue(RemoteBranch("origin", "trunk").is_default(refs))
        self.assertFalse(RemoteBranch("origin", "main").is_default(refs))
        self.assertFalse(RemoteBranch("up", "trunk").is_default(refs))
        self.assertFalse(RemoteBranch("origin", "trunk").is_default([]))  # no origin/HEAD


class SessionDeleteRemoteTests(Clones, unittest.TestCase):
    """Through the session, on the network worker, against a bare origin."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.make_clones()
        self.origin = self.tmp / "origin.git"
        self.session = RepoSession()
        self.addCleanup(self.session.shutdown)
        self.rec = SignalRecorder(self.session, "error_occurred")

    def on_origin(self):
        return set(git(self.origin, "for-each-ref", "--format=%(refname)").split())

    def share(self, name="feature", merged=True):
        """Branch ``name``, pushed and tracking origin/``name``; with ``merged`` False,
        it has a commit main doesn't, pushed too."""
        git(self.path, "switch", "-q", "-c", name)

        if not merged:
            commit_file(self.path, "f.txt", "f", "only on feature")

        git(self.path, "push", "-q", "-u", "origin", name)
        git(self.path, "switch", "-q", "main")

    def open(self):
        self.assertTrue(self.session.open(self.path))
        wait_network(self.session)
        self.rec.clear()

    def wait(self):
        """The local delete's job, then the remote delete it starts."""
        wait_idle(self.session)
        wait_network(self.session)

    def remote_refs(self):
        return {r.name for r in self.session.refs if r.name.startswith("refs/remotes/")}

    def test_it_deletes_the_branch_on_origin_and_its_remote_tracking_branch(self):
        self.share()
        git(self.origin, "tag", "feature")  # a tag of the same name stays
        self.open()
        self.assertIn("refs/remotes/origin/feature", self.remote_refs())
        command = self.session.delete_remote_branch(RemoteBranch("origin", "feature"))
        self.assertEqual((command.kind, command.remote, command.branch),
                         (NetworkKind.DELETE, "origin", "feature"))
        self.assertIsNone(self.session.delete_remote_branch(RemoteBranch("origin", "x")))
        self.assertIsNone(self.session.fetch())  # one network command at a time
        wait_network(self.session)
        self.assertEqual(self.on_origin(), {"refs/heads/main", "refs/tags/feature"})
        self.assertNotIn("refs/remotes/origin/feature", self.remote_refs())  # reloaded
        self.assertIn("feature", [b.name for b in self.session.branches])  # local stays
        self.assertEqual(self.rec.values("error_occurred"), [])

    def test_a_remote_that_isnt_configured_is_refused(self):
        self.open()
        self.assertIsNone(self.session.delete_remote_branch(RemoteBranch("elsewhere", "main")))

    def test_with_the_local_delete_the_remote_copy_goes_after_it(self):
        self.share()
        self.open()
        self.session.delete_branch("feature", remote=RemoteBranch("origin", "feature"))
        self.wait()
        self.assertNotIn("feature", [b.name for b in self.session.branches])
        self.assertEqual(self.on_origin(), {"refs/heads/main"})
        self.assertEqual(self.rec.values("error_occurred"), [])

    def test_a_local_delete_that_fails_leaves_the_remote_alone(self):
        self.share(merged=False)
        # A commit in neither main nor origin/feature: git branch -d refuses it (one
        # merged into its upstream it would delete, even unmerged into HEAD).
        git(self.path, "switch", "-q", "feature")
        commit_file(self.path, "g.txt", "g", "not pushed")
        git(self.path, "switch", "-q", "main")
        self.open()
        self.session.delete_branch("feature", remote=RemoteBranch("origin", "feature"))
        self.wait()
        self.assertIn("feature", [b.name for b in self.session.branches])  # unmerged: refused
        self.assertIn("refs/heads/feature", self.on_origin())
        self.assertEqual(len(self.rec.values("error_occurred")), 1)  # git's refusal only
        self.assertIsNone(self.session.network)

    def test_a_refused_remote_delete_says_so_and_the_local_delete_stands(self):
        self.share()
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'protected branch'\nexit 1\n")
        hook.chmod(0o755)
        self.open()
        self.session.delete_branch("feature", remote=RemoteBranch("origin", "feature"))
        self.wait()
        self.assertNotIn("feature", [b.name for b in self.session.branches])
        self.assertIn("refs/heads/feature", self.on_origin())
        [error] = self.rec.values("error_occurred")
        self.assertTrue(error.startswith("origin didn't delete feature.\n\n"), error)
        self.assertIn("protected branch", error)

    def test_with_a_network_command_running_the_remote_copy_stays_and_it_says_so(self):
        self.share()
        # Slow enough to be running still, however long the local delete takes.
        git(self.path, "config", "remote.origin.uploadpack", "sleep 3; git-upload-pack")
        self.open()
        self.session.delete_branch("feature", remote=RemoteBranch("origin", "feature"))
        self.assertIsNotNone(self.session.fetch())  # running when the local delete ends
        self.wait()
        self.assertNotIn("feature", [b.name for b in self.session.branches])
        self.assertIn("refs/heads/feature", self.on_origin())
        self.assertEqual(self.rec.values("error_occurred"),
                         ["origin/feature wasn't deleted: another network command was "
                          "running. Delete it from its label in History."])


if __name__ == "__main__":
    unittest.main()
