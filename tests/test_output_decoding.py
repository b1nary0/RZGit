"""A repository with bytes that aren't UTF-8 and separator bytes in its messages
(spec §4.1, "Output decoding"; RZG-120).

One Latin-1 byte (0xE9, "é") in a file name, a branch name, an author and a
message, and the old record and field separators (0x1E, 0x1F) in a message.
Python holds the byte as the lone surrogate U+DCE9; ``display_text`` shows it
as U+FFFD.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from rzgit.core.commit_drafts import CommitDrafts
from rzgit.core.refresh import Refresh
from rzgit.core.repo_session import RepoSession
from rzgit.core.repo_watcher import RepoWatcher
from rzgit.core.vscode_socket import socket_path
from rzgit.git.git_models import DiffSource
from rzgit.git.repo import Repo, display_text
from rzgit.ui.app_actions import BranchOp
from rzgit.ui.panels.branches_panel import BranchesPanel
from rzgit.ui.panels.files_panel import FilesPanel
from tests.support import (SignalRecorder, commit_file, git, make_panel_context, make_repo,
                           not_on_windows, qt_app, wait_idle, wait_until)

FILE = "caf\udce9.txt"  # b"caf\xe9.txt"
BRANCH = "f\udce9ture"
AUTHOR = "L\udce9a"
SUBJECT = "sub\x1fje\x1ect caf\udce9"
SHOWN_SUBJECT = "sub\x1fje\x1ect caf�"


def commit_as(repo: Path, message: str) -> None:
    """Commit the index with ``AUTHOR`` and ``message``, their bytes as they are
    (surrogates go out as the bytes they stand for). Written as an object, as a
    hostile repository would: ``git commit`` would re-encode them as Latin-1."""
    tree = git(repo, "write-tree").strip()
    parent = git(repo, "rev-parse", "HEAD").strip()
    body = (f"tree {tree}\nparent {parent}\n"
            f"author {AUTHOR} <l\udce9a@example.com> 1700000000 +0000\n"
            f"committer {AUTHOR} <l\udce9a@example.com> 1700000000 +0000\n\n{message}")
    sha = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--literally", "--stdin"],
                         cwd=repo, input=body.encode("utf-8", "surrogateescape"),
                         capture_output=True, check=True).stdout.decode().strip()
    git(repo, "update-ref", "HEAD", sha)


@not_on_windows("a file's name is Unicode there")
class LatinRepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        (self.path / FILE).write_text("1\n")
        git(self.path, "add", FILE)
        commit_as(self.path, f"{SUBJECT}\n\nbody \x1e\x1f caf\udce9\n")
        git(self.path, "branch", BRANCH)
        (self.path / "a.txt").write_text("stashed\n")
        git(self.path, "stash", "push", "-q", "-m", "st\x1fash caf\udce9")


class DecodingRepoTests(LatinRepoCase):
    def test_history_reads_every_field(self):
        repo = Repo(self.path)
        commit = repo.log()[0]
        self.assertEqual((commit.author, commit.subject), ("L�a", SHOWN_SUBJECT))
        self.assertEqual(len(repo.log()), 2)
        details = repo.commit_details(commit.sha)
        self.assertEqual(details.message, "sub\x1fje\x1ect caf�\n\nbody \x1e\x1f caf�")
        self.assertEqual(details.author_email, "l�a@example.com")

    def test_search_reads_every_field(self):
        found = list(Repo(self.path).search_log())
        self.assertEqual(len(found), 2)
        commit, email, refs, message = found[0]
        self.assertEqual(commit.subject, SHOWN_SUBJECT)
        self.assertEqual(email, "l�a@example.com")
        self.assertIn("HEAD -> main", refs)
        self.assertEqual(message, "sub\x1fje\x1ect caf�\n\nbody \x1e\x1f caf�")

    def test_a_search_stopped_early(self):
        search = Repo(self.path).search_log()
        self.assertEqual(next(search)[0].subject, SHOWN_SUBJECT)
        search.close()

    def test_stashes(self):
        [stash] = Repo(self.path).stashes()
        self.assertEqual((stash.message, stash.author), ("st\x1fash caf�", "Test User"))

    def test_a_file_name_goes_back_to_git_exactly(self):
        repo = Repo(self.path)
        self.assertIn(FILE, repo.listed_files())
        (self.path / FILE).write_text("2\n")
        self.assertEqual([f.path for f in repo.status()], [FILE])
        self.assertTrue(repo.diff(FILE, DiffSource.WORKTREE).hunks)
        repo.stage([FILE])
        self.assertEqual([(f.index, f.path) for f in repo.status()], [("M", FILE)])
        self.assertEqual(repo.ignored([FILE]), set())
        repo.unstage([FILE])
        self.assertEqual([(f.index, f.path) for f in repo.status()], [(" ", FILE)])

    def test_a_branch_name_goes_back_to_git_exactly(self):
        repo = Repo(self.path)
        self.assertIn(BRANCH, [b.name for b in repo.branches()])
        repo.switch(BRANCH)
        self.assertEqual(repo.current_branch(), BRANCH)

    def test_display_text(self):
        self.assertEqual(display_text("caf\udce9 \x1e ok é"), "caf� \x1e ok é")


class SessionTests(LatinRepoCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def test_it_loads_and_refreshes(self):
        session = RepoSession()
        self.addCleanup(session.shutdown)
        rec = SignalRecorder(session, "error_occurred", "status_changed")
        self.assertTrue(session.open(self.path))
        wait_idle(session)
        self.assertEqual(rec.values("error_occurred"), [])
        self.assertEqual(session.history[0].subject, SHOWN_SUBJECT)
        self.assertIn(BRANCH, [b.name for b in session.branches])
        (self.path / FILE).write_text("2\n")
        session.refresh(Refresh.ALL)
        wait_idle(session)
        self.assertEqual(rec.values("error_occurred"), [])
        self.assertEqual([f.path for f in session.status], [FILE])

    def test_it_stays_live(self):
        session = RepoSession()
        self.addCleanup(session.shutdown)
        watcher = RepoWatcher(session, delay_ms=30, max_delay_ms=300, max_folders=10_000)
        self.addCleanup(watcher.shutdown)

        if not watcher._folder_watcher.available:
            self.skipTest("no folder watcher")

        session.open(self.path)
        wait_idle(session)

        for name in ("n\udce9w.txt", "again.txt"):  # the second: still watching after the first
            (self.path / name).write_text("1\n")
            wait_until(lambda name=name: name in [f.path for f in session.status],
                       what=f"{name!r} in the status")

        self.assertFalse(watcher._worker.busy)


class DecodingPanelTests(LatinRepoCase):
    """A path or ref name keeps its byte through a Qt role and a signal."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        super().setUp()
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)

    def test_switch_from_the_branches_panel(self):
        panel = BranchesPanel(self.ctx)
        self.ctx.session.open(self.path)
        wait_idle(self.ctx.session)
        seen = SignalRecorder(self.ctx.actions, "branch_requested")
        # The row keeps the exact name (RZG-173); Qt shows it without the byte.
        row = next(item for item in panel._list.rows() if item.text(0) == "f\udce9ture")
        panel._list.itemDoubleClicked.emit(row, 0)
        self.assertEqual(seen.args(), [(BranchOp.SWITCH, BRANCH)])

    def test_stage_a_folder_from_the_files_panel(self):
        folder = self.path / "d\udce9r"
        folder.mkdir()
        (folder / "x.txt").write_text("1\n")
        panel = FilesPanel(self.ctx)
        self.ctx.session.open(self.path)
        wait_idle(self.ctx.session)
        files = panel._list
        [item] = [i for i in files._folder_items() if i.text(0) == "d\udce9r"]
        self.assertEqual(files._folder_key(item)[1], "d\udce9r")


class FolderNameTests(unittest.TestCase):
    """A repository whose own folder name isn't UTF-8 now opens: what keys on its
    path takes the byte too."""

    def test_a_commit_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            drafts = CommitDrafts(folder)
            root = Path(folder) / "caf\udce9"
            drafts.set(root, "draft")
            drafts.flush()
            self.assertEqual(CommitDrafts(folder).get(root), "draft")
            self.assertEqual(drafts.get(Path(folder) / "caf"), "")

    def test_a_vs_code_socket(self):
        self.assertNotEqual(socket_path("/w/caf\udce9"), socket_path("/w/caf"))
