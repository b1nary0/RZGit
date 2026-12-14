"""Repository text shown as plain text, and the length caps (spec §8, §4.1; RZG-121).

The payloads are the review's: ``<img src=/dev/zero>`` (an image Qt would read
until memory ran out), a link, and ``<br>``/``<!--`` that would rewrite a
confirmation.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QWidget

from rzgit.core import network_worker
from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import Selection
from rzgit.git.git_models import Branch
from rzgit.git.repo import MESSAGE_LIMIT, NAME_LIMIT, Repo
from rzgit.ui.app_actions import AppActions, BranchOp
from rzgit.ui.branch_dialogs import BranchDialogs
from rzgit.ui.panels.diff_panel import DiffPanel
from rzgit.ui.panels.files_panel import FilesPanel
from rzgit.ui.widgets.message_box import ERROR_LINES, ButtonRole, MessageBox, Prompts, error_text
from rzgit.ui.widgets.plain_text import LINE_LIMIT, elide_line, elide_lines, plain_label, plain_tip
from tests.support import amend_yes, commit_file, git, make_panel_context, make_repo, qt_app, wait_idle

IMAGE = "<img src=/dev/zero>"
LINK = "Token expired. <a href=https://example.com>Sign in again</a>"
HIDING = "x<br>Nothing is deleted.<!--"


def shown_text(rich: str) -> str:
    """What Qt shows for rich text ``rich``."""
    document = QTextDocument()
    document.setHtml(rich)
    return document.toPlainText()


def answer_later(act) -> None:
    """Run ``act(box)`` on the next modal box, then close it whatever happens."""
    def run():
        box = QApplication.activeModalWidget()

        try:
            act(box)
        finally:
            if box is not None and box.isVisible():
                box.reject()  # never leave the test waiting on a dialog

    QTimer.singleShot(0, run)


class PlainTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def test_elide(self):
        self.assertEqual(elide_line("abc"), "abc")
        cut = elide_line("a" * 300 + "b" * 300)
        self.assertEqual(len(cut), LINE_LIMIT)
        self.assertTrue(cut.startswith("a") and cut.endswith("b") and "…" in cut)
        self.assertEqual(elide_lines("ok\n" + "x" * 900).split("\n")[0], "ok")
        self.assertEqual(len(elide_lines("ok\n" + "x" * 900).split("\n")[1]), LINE_LIMIT)

    def test_plain_tip(self):
        self.assertEqual(plain_tip(""), "")
        self.assertEqual(plain_tip("Push main to origin/main"), "Push main to origin/main")

        for text in (IMAGE, LINK, HIDING, f"{IMAGE}\nsecond <b>line</b> & more"):
            with self.subTest(text):
                self.assertNotIn("<img", plain_tip(text))
                self.assertEqual(shown_text(plain_tip(text)), text)

    def test_plain_label(self):
        label = plain_label(IMAGE)
        self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)
        label.setText(LINK)
        self.assertEqual(label.text(), LINK)
        self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)


class MessageBoxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def labels(self, box: QMessageBox) -> dict[str, QLabel]:
        return {label.objectName(): label for label in box.findChildren(QLabel)}

    def test_text_and_informative_text_are_plain_with_no_links(self):
        box = MessageBox(QMessageBox.Icon.Warning, "Delete", f"Delete branch {HIDING}?")
        self.addCleanup(box.deleteLater)
        box.setInformativeText(LINK)
        labels = self.labels(box)

        for name in ("qt_msgbox_label", "qt_msgbox_informativelabel"):
            with self.subTest(name):
                self.assertEqual(labels[name].textFormat(), Qt.TextFormat.PlainText)
                self.assertFalse(labels[name].openExternalLinks())

        self.assertEqual(box.text(), f"Delete branch {HIDING}?")
        self.assertEqual(box.informativeText(), LINK)

    def test_an_image_is_text_not_an_image(self):
        box = MessageBox(QMessageBox.Icon.Warning, "T", IMAGE)
        self.addCleanup(box.deleteLater)
        box.show()  # lays it out: an image would be read here
        self.assertEqual(self.labels(box)["qt_msgbox_label"].text(), IMAGE)
        box.hide()

    def test_a_long_line_is_cut(self):
        box = MessageBox(QMessageBox.Icon.Warning, "T", "s" * 10_000)
        self.addCleanup(box.deleteLater)
        self.assertEqual(len(box.text()), LINE_LIMIT)

    def test_prompts_boxes_are_plain(self):
        seen = {}

        def look(box):
            seen["format"] = box.textFormat()
            seen["text"] = box.text()
            seen["icon"] = box.icon()

        answer_later(look)
        Prompts().tell(None, "T", IMAGE, warn=True)
        self.assertEqual(seen, {"format": Qt.TextFormat.PlainText, "text": IMAGE,
                                "icon": QMessageBox.Icon.Warning})
        answer_later(look)
        self.assertIsNone(Prompts().ask(None, "T", LINK, buttons=[("Go", ButtonRole.AcceptRole)]))
        self.assertEqual(seen, {"format": Qt.TextFormat.PlainText, "text": LINK,
                                "icon": QMessageBox.Icon.Question})

    def test_a_long_error_shows_its_tail_and_the_rest_in_details(self):
        lines = [f"remote: line {n}" for n in range(200)]
        seen = {}

        def look(box):
            seen["text"], seen["details"] = box.text(), box.detailedText()

        answer_later(look)
        Prompts().error(None, "Git error", "\n".join(lines))
        shown = seen["text"].split("\n")
        self.assertEqual(shown[0], "(180 earlier lines: Show Details)")
        self.assertEqual(shown[1:], lines[-ERROR_LINES:])
        self.assertEqual(seen["details"], "\n".join(lines))
        self.assertEqual(error_text("fatal: short"), "fatal: short")


class ConfirmationTests(unittest.TestCase):
    """A branch name in a real confirmation (the box BranchDialogs builds)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def test_delete_names_the_branch_as_it_is(self):
        real = RepoSession()
        self.addCleanup(real.shutdown)
        actions = AppActions(real, Selection(real), confirm_amend=amend_yes)
        session = mock.Mock(spec=RepoSession)
        session.head = "main"
        session.status = ()
        session.branches = (Branch("main", True, True), Branch(HIDING, False, False))
        window = QWidget()
        self.addCleanup(window.deleteLater)
        BranchDialogs(window, session, actions, Prompts())
        seen = {}

        def look(box):
            seen["text"], seen["format"] = box.text(), box.textFormat()

        answer_later(look)
        actions.request_branch(BranchOp.DELETE, HIDING)
        self.assertIn(HIDING, seen["text"])
        self.assertEqual(seen["format"], Qt.TextFormat.PlainText)
        session.delete_branch.assert_not_called()


class RepositoryTextTests(unittest.TestCase):
    """A file named like HTML, in the Files panel and the Diff panel."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")
        self.name = "<img src=zero>.txt"
        (self.path / self.name).write_text("x\n")
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)

    def test_the_files_panel_tooltip_shows_the_name(self):
        panel = FilesPanel(self.ctx)
        self.ctx.session.open(self.path)
        wait_idle(self.ctx.session)
        [item] = [i for i in panel._list.tree.all_items() if i.text(0) == self.name]
        tip = item.toolTip(0)
        self.assertIn("&lt;img", tip)
        self.assertEqual(shown_text(tip), f"{self.name} · Untracked")

    def test_the_diff_panel_path_label_is_plain(self):
        panel = DiffPanel(self.ctx)
        self.assertEqual(panel._path.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(panel._message.textFormat(), Qt.TextFormat.PlainText)


class CapTests(unittest.TestCase):
    """One crafted commit or remote can't make the app read or paint without end."""

    def test_a_huge_subject_and_author_are_cut_where_git_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_repo(Path(tmp) / "repo")
            commit_file(path, "a.txt", "1\n", "first")
            tree = git(path, "rev-parse", "HEAD^{tree}").strip()
            parent = git(path, "rev-parse", "HEAD").strip()
            author = "A" * 5_000
            body = (f"tree {tree}\nparent {parent}\n"
                    f"author {author} <a@example.com> 1700000000 +0000\n"
                    f"committer C <c@example.com> 1700000000 +0000\n\n"
                    f"{'s' * 1_000_000}\n\n{'b' * 200_000}\n")
            sha = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin"],
                                 cwd=path, input=body.encode(), capture_output=True,
                                 check=True).stdout.decode().strip()
            git(path, "update-ref", "HEAD", sha)
            repo = Repo(path)
            commit = repo.log()[0]
            self.assertEqual(len(commit.subject), NAME_LIMIT)
            self.assertEqual(len(commit.author), NAME_LIMIT)
            self.assertTrue(commit.subject.endswith("…"))
            self.assertEqual(len(repo.commit_details(sha).message), MESSAGE_LIMIT)
            found = next(repo.search_log())
            self.assertEqual(len(found[0].subject), NAME_LIMIT)
            self.assertEqual(len(found[3]), MESSAGE_LIMIT)

    def read(self, data: bytes) -> list[str]:
        """``_read`` of ``data``, written by a thread: a pipe holds less than it."""
        r, w = os.pipe()
        popen = mock.Mock()
        popen.stdout = os.fdopen(r, "rb")
        self.addCleanup(popen.stdout.close)

        def write():
            with os.fdopen(w, "wb") as out:
                out.write(data)

        thread = threading.Thread(target=write)
        thread.start()
        lines = network_worker._read(popen, lambda _line: None)
        thread.join()
        return lines

    def test_a_remote_that_never_stops_is_kept_to_a_tail(self):
        huge = b"remote: " + b"x" * 2_000_000 + b"\n"
        many = b"".join(b"remote: line %d\n" % n for n in range(5_000))
        lines = self.read(huge + many + b"remote: " + LINK.encode() + b"\n")
        self.assertEqual(len(lines), network_worker.MAX_LINES)
        self.assertEqual(lines[-1], "remote: " + LINK)
        self.assertEqual(lines[0], "remote: line 4801")
        self.assertTrue(all(len(line) <= network_worker.MAX_LINE_LENGTH for line in lines))

    def test_a_huge_line_is_cut(self):
        lines = self.read(b"fatal: " + b"y" * 3_000_000)
        self.assertEqual(lines, ["fatal: " + "y" * (network_worker.MAX_LINE_LENGTH - 7)])
