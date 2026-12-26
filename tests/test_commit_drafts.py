import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtTest import QTest

from rzgit.core.commit_drafts import SAVE_DELAY_MS, CommitDrafts, drafts_folder
from tests.support import qt_app


class CommitDraftsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.folder = self.tmp / "drafts"

    def tearDown(self):
        self._tmp.cleanup()

    def files(self):
        return sorted(self.folder.iterdir()) if self.folder.exists() else []

    def test_one_draft_per_repository(self):
        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Fix one")
        drafts.set(Path("/repos/two"), "Fix two")
        self.assertEqual(drafts.get(Path("/repos/one")), "Fix one")
        self.assertEqual(drafts.get("/repos/two"), "Fix two")
        self.assertEqual(drafts.get("/repos/three"), "")

    def test_each_repository_is_a_file_of_its_own(self):
        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Fix one")
        drafts.set("/repos/two", "Fix two")
        drafts.flush()
        files = self.files()
        self.assertEqual(len(files), 2)
        self.assertEqual({json.loads(f.read_text())["root"] for f in files},
                         {str(Path("/repos/one").resolve()), str(Path("/repos/two").resolve())})
        self.assertEqual([f.suffix for f in files], [".json", ".json"])  # no temp file left

    def test_two_instances_never_overwrite_each_others_drafts(self):
        """Two windows, or two app processes, each with its own CommitDrafts."""
        first, second = CommitDrafts(self.folder), CommitDrafts(self.folder)
        first.get("/repos/one"), second.get("/repos/two")
        first.set("/repos/one", "From the first")
        second.set("/repos/two", "From the second")
        second.flush()
        first.set("/repos/one", "From the first, again")
        first.flush()
        self.assertEqual(second.get("/repos/one"), "From the first, again")  # read, not cached
        self.assertEqual(first.get("/repos/two"), "From the second")
        self.assertEqual(CommitDrafts(self.folder).get("/repos/two"), "From the second")

    def test_every_path_to_a_repository_finds_its_draft(self):
        real = self.tmp / "repo"
        real.mkdir()
        link = self.tmp / "link"
        link.symlink_to(real)
        drafts = CommitDrafts(self.folder)
        drafts.set(link, "Through the link")
        self.assertEqual(drafts.get(real), "Through the link")
        drafts.set(real, "  ")
        self.assertEqual(drafts.get(link), "")

    def test_a_blank_draft_is_removed(self):
        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Fix")
        drafts.flush()
        drafts.set("/repos/one", "  \n")
        self.assertEqual(drafts.get("/repos/one"), "")
        drafts.flush()
        self.assertEqual(self.files(), [])

    def test_a_clear_replaces_the_text_still_waiting(self):
        """A commit clears its draft within the delay: the typed text never lands after it."""
        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Saved at a pause")
        drafts.flush()
        drafts.set("/repos/one", "Typed, then committed at once")
        drafts.set("/repos/one", "")
        QTest.qWait(SAVE_DELAY_MS + 200)
        self.assertEqual(self.files(), [])
        self.assertEqual(CommitDrafts(self.folder).get("/repos/one"), "")

    def test_an_unchanged_draft_isnt_written_again(self):
        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Fix")
        drafts.flush()

        with mock.patch.object(CommitDrafts, "_replace") as replace:
            drafts.set("/repos/one", "Fix")
            drafts.flush()

        replace.assert_not_called()

    def test_drafts_survive_a_restart(self):
        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Half written\n\nBody é 日本")
        drafts.flush()  # as the app does when it quits
        self.assertEqual(CommitDrafts(self.folder).get("/repos/one"), "Half written\n\nBody é 日本")

    def test_a_file_that_isnt_valid_reads_as_no_draft(self):
        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Fix")
        drafts.flush()
        (file,) = self.files()

        for content in ("{not json", "[1]", json.dumps({"root": "/repos/other", "text": "x"}),
                        json.dumps({"root": "/repos/one", "text": 3})):
            file.write_text(content)

            with self.assertLogs("rzgit.core.commit_drafts", "WARNING"):
                self.assertEqual(drafts.get("/repos/one"), "")

        drafts.set("/repos/one", "Fixed")  # replaces it
        drafts.flush()
        self.assertEqual(CommitDrafts(self.folder).get("/repos/one"), "Fixed")

    def test_a_failed_write_is_logged_not_raised(self):
        self.folder.write_text("a file, not a folder")

        drafts = CommitDrafts(self.folder)
        drafts.set("/repos/one", "Fix")

        with self.assertLogs("rzgit.core.commit_drafts", "WARNING"):
            drafts.flush()

    def test_typing_writes_once_it_pauses_and_meanwhile_reads_get_the_text(self):
        """RZG-166: each keystroke used to read, parse and rewrite the file."""
        drafts = CommitDrafts(self.folder)

        with mock.patch.object(CommitDrafts, "_replace", wraps=CommitDrafts._replace) as replace:
            for typed in ("F", "Fi", "Fix"):  # one per keystroke
                drafts.set("/repos/one", typed)

            self.assertEqual(drafts.get("/repos/one"), "Fix")  # this process sees it at once
            self.assertEqual(CommitDrafts(self.folder).get("/repos/one"), "")  # not written
            replace.assert_not_called()
            QTest.qWait(SAVE_DELAY_MS + 300)
            self.assertEqual(replace.call_count, 1)

        self.assertEqual(CommitDrafts(self.folder).get("/repos/one"), "Fix")

    def test_the_app_keeps_drafts_in_its_data_folder(self):
        self.assertEqual(drafts_folder().name, "commit-drafts")
