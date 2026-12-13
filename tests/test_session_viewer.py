import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.core.refresh import Refresh
from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import FileSelection, FileSource
from rzgit.core.session_viewer import SessionViewer
from rzgit.git.repo import Repo
from tests.support import SignalRecorder, commit_file, git, make_repo, qt_app, wait_idle


class SessionViewerTests(unittest.TestCase):
    """Two windows view one session, each with its own targets (spec §4.1, §8.1, RZG-170)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        commit_file(self.path, "b.txt", "2\n", "second")
        self.first = git(self.path, "rev-parse", "HEAD~1").strip()
        self.second = git(self.path, "rev-parse", "HEAD").strip()
        self.session = RepoSession()
        self.addCleanup(self.session.shutdown)
        self.main = SessionViewer(self.session)
        self.window = SessionViewer(self.session)  # a commit window's
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.main_details = SignalRecorder(self.main, "commit_details_changed")
        self.window_details = SignalRecorder(self.window, "commit_details_changed")

    def commits(self):
        return {c.sha: c for c in self.session.history}

    def test_each_viewer_gets_its_own_answers_at_once(self):
        self.main.request_commit_details(self.second)
        self.window.request_commit_details(self.first)  # before the first is read
        self.main.request_commit_files(self.commits()[self.second])
        self.window.request_commit_files(self.commits()[self.first])
        wait_idle(self.session)
        self.assertEqual((self.main.commit_details_sha, self.window.commit_details_sha),
                         (self.second, self.first))
        self.assertEqual(([f.path for f in self.main.commit_files],
                          [f.path for f in self.window.commit_files]), (["b.txt"], ["a.txt"]))
        self.assertEqual(self.main_details.values("commit_details_changed"), [self.second])
        self.assertEqual(self.window_details.values("commit_details_changed"), [self.first])

    def test_each_viewer_has_its_own_diff(self):
        (self.path / "a.txt").write_text("changed\n")
        self.session.refresh(Refresh.STATUS)
        commit_b = FileSelection("b.txt", FileSource.COMMIT, self.second)
        self.main.request_diff(FileSelection("a.txt", FileSource.WORKTREE))
        self.window.request_diff(commit_b)
        wait_idle(self.session)
        self.assertEqual((self.main.diff.path, self.window.diff.path), ("a.txt", "b.txt"))
        self.assertEqual(self.window.diff_file, commit_b)

    def test_a_closed_viewer_drops_its_targets_and_is_not_read_again(self):
        self.window.request_commit_details(self.first)
        wait_idle(self.session)
        self.window.close()
        self.assertEqual(self.session.viewers, (self.main,))
        self.assertIsNone(self.window.commit_details_sha)  # dropped, and sent as empty
        self.assertEqual(self.window_details.values("commit_details_changed"),
                         [self.first, None])
        git(self.path, "tag", "v1", self.first)  # its details would follow the refs
        self.session.refresh(Refresh.REFS)
        wait_idle(self.session)
        self.window.request_commit_details(self.second)  # asked after close: nothing
        self.assertFalse(self.session.busy)  # no job for it
        wait_idle(self.session)
        self.assertEqual(self.window_details.values("commit_details_changed"),
                         [self.first, None])
        self.assertFalse(self.session.busy)

    def test_an_answer_for_a_viewer_closed_meanwhile_is_dropped(self):
        errors = []
        self.window.error_occurred.connect(errors.append)
        self.window.request_commit_details("0" * 40)  # a read that fails
        self.main.request_commit_details(self.second)
        self.session.refresh(Refresh.STATUS)  # a job runs now, with both reads
        self.window.close()
        wait_idle(self.session)
        self.assertEqual((self.window_details.values("commit_details_changed"), errors),
                         ([], []))  # not even its error: its window is gone
        self.assertEqual(self.main.commit_details_sha, self.second)  # the other's still comes

    def test_details_are_read_again_only_when_a_ref_or_head_changed(self):
        """RZG-156, per viewer: a job that loads the refs reads the details it didn't
        ask for only if REFS or HEAD came out different."""
        self.window.request_commit_details(self.first)
        wait_idle(self.session)
        real, reads = Repo.commit_details, []
        self.enterContext(mock.patch.object(  # on the class: every Repo the job uses
            Repo, "commit_details", lambda repo, sha: reads.append(sha) or real(repo, sha)))
        self.session.refresh(Refresh.BRANCHES)  # nothing moved
        wait_idle(self.session)
        self.assertEqual(reads, [])
        git(self.path, "tag", "v1", self.first)
        self.session.refresh(Refresh.BRANCHES)
        wait_idle(self.session)
        self.assertEqual(reads, [self.first])
        self.assertIn("tag: v1", self.window.commit_details.refs)

    def test_opening_a_repository_drops_every_viewers_targets(self):
        self.main.request_commit_details(self.second)
        self.window.request_commit_details(self.first)
        wait_idle(self.session)
        self.session.open(self.path)
        self.assertEqual((self.main.commit_details_sha, self.window.commit_details_sha),
                         (None, None))


if __name__ == "__main__":
    unittest.main()
