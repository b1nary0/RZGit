import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.git import repo as repo_module
from rzgit.git.git_models import HistoryOrder
from rzgit.git.log_reader import LogReader
from rzgit.git.repo import GitError, Repo
from tests.support import commit_file, git, make_repo


class LogReaderTests(unittest.TestCase):
    """History's pages from one parked git log (RZG-138)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = make_repo(Path(tmp.name) / "repo")

        for n in range(1, 8):
            commit_file(self.path, "a.txt", str(n), f"c{n}")

        self.repo = Repo(self.path)
        self.head = git(self.path, "rev-parse", "HEAD").strip()
        self.procs = []
        real_start = repo_module.start

        def start(cwd, args, **kwargs):
            proc = real_start(cwd, args, **kwargs)
            self.procs.append(proc)
            return proc

        self.enterContext(mock.patch.object(repo_module, "start", start))

    def reader(self, order=HistoryOrder.DATE, skip=0):
        reader = LogReader(self.repo, self.head, order, skip)
        self.addCleanup(reader.close)
        return reader

    def test_pages_are_one_full_listing_in_order_from_one_git(self):
        for order in HistoryOrder:
            with self.subTest(order=order):
                self.procs.clear()
                reader, pages = self.reader(order), []

                while not reader.ended:
                    page, _ = reader.read(3)
                    pages += page

                full = self.repo.log(limit=100, order=order)
                self.assertEqual([c.sha for c in pages], [c.sha for c in full])
                self.assertEqual(pages, full)
                self.assertEqual(len(self.procs), 1)
                self.assertEqual(reader.position, 7)

    def test_a_full_last_page_is_known_to_be_the_last(self):
        reader = self.reader()
        self.assertEqual([len(reader.read(3)[0]), len(reader.read(3)[0])], [3, 3])
        page, last = reader.read(1)  # the seventh, and git has nothing after it
        self.assertEqual(([c.subject for c in page], last), (["c1"], True))
        self.assertTrue(reader.ended)
        self.assertEqual(self.procs[0].poll(), 0)  # git ended by itself

    def test_a_page_short_of_the_end_isnt_the_last(self):
        reader = self.reader()
        self.assertEqual([len(reader.read(6)[0]), reader.read(0)[1]], [6, False])
        self.assertFalse(reader.ended)

    def test_skip_starts_further_down(self):
        page, _ = self.reader(skip=5).read(10)
        self.assertEqual([c.subject for c in page], ["c2", "c1"])

    def test_unread_commits_come_first_on_the_next_read(self):
        reader = self.reader()
        page, _ = reader.read(4)
        reader.unread(page[2:])
        self.assertEqual(reader.position, 2)
        again, _ = reader.read(3)
        self.assertEqual(again[:2], page[2:])
        self.assertIs(again[0], page[2])
        self.assertEqual([c.subject for c in again], ["c5", "c4", "c3"])
        self.assertEqual(reader.position, 5)

    def test_close_kills_git(self):
        reader = self.reader()
        reader.read(1)
        self.assertIsNone(self.procs[0].poll())  # parked: waiting on its pipe
        stream = reader._commits  # held elsewhere too: close kills git itself, not the collector
        reader.close()
        self.assertIsNotNone(stream)
        self.assertIsNotNone(self.procs[0].poll())
        self.assertTrue(reader.ended)
        self.assertEqual(reader.read(3), ([], True))

    def test_it_fits_the_same_repository_head_order_and_position(self):
        reader = self.reader()
        reader.read(2)
        self.assertTrue(reader.fits(self.repo, self.head, HistoryOrder.DATE, 2))
        self.assertFalse(reader.fits(self.repo, self.head, HistoryOrder.DATE, 3))
        self.assertFalse(reader.fits(self.repo, self.head, HistoryOrder.TOPO, 2))
        self.assertFalse(reader.fits(self.repo, "0" * 40, HistoryOrder.DATE, 2))
        other = Repo(make_repo(self.path.parent / "other"))
        self.assertFalse(reader.fits(other, self.head, HistoryOrder.DATE, 2))
        reader.moved("1" * 40, 3)  # three commits went on top
        self.assertTrue(reader.fits(self.repo, "1" * 40, HistoryOrder.DATE, 5))
        reader.close()
        self.assertFalse(reader.fits(self.repo, "1" * 40, HistoryOrder.DATE, 5))

    def test_a_failing_git_ends_the_reader(self):
        reader = LogReader(self.repo, "0" * 40, HistoryOrder.DATE)
        self.addCleanup(reader.close)

        with self.assertRaises(GitError):
            reader.read(3)

        self.assertTrue(reader.ended)
        self.assertIsNotNone(self.procs[0].poll())

    def test_a_sha_that_looks_like_an_option_is_not_one(self):
        reader = LogReader(self.repo, "--all", HistoryOrder.DATE)
        self.addCleanup(reader.close)

        with self.assertRaises(GitError):
            reader.read(3)

        self.assertIn("--end-of-options", self.procs[0].args)


class LogRangeTests(unittest.TestCase):
    def test_it_lists_what_head_has_and_old_hasnt_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_repo(Path(tmp) / "repo")
            commit_file(path, "a.txt", "1", "c1")
            old = git(path, "rev-parse", "HEAD").strip()
            commit_file(path, "a.txt", "2", "c2")
            commit_file(path, "a.txt", "3", "c3")
            head = git(path, "rev-parse", "HEAD").strip()
            repo = Repo(path)
            self.assertEqual([c.subject for c in repo.log_range(old, head)], ["c3", "c2"])
            self.assertEqual(repo.log_range(head, head), [])
            self.assertEqual([c.subject for c in repo.log_range(head, old)], [])
