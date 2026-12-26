"""History search: every commit from HEAD, matched for History's filter (spec §4.1, RZG-88)."""

import os
import pkgutil
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QThread

from rzgit.core import history_search
from rzgit.core.find_query import FindQuery
from rzgit.core.history_search import HistoryFilter, HistoryMatches, commit_matches
from rzgit.core.repo_session import RepoSession
from rzgit.git.git_models import HistoryOrder
from rzgit.git import git_runner
from rzgit.git.repo import GitError, Repo, StopHandle
from tests.support import (KILLED, POPEN, SignalRecorder, commit_file, git, make_repo, qt_app,
                           wait_idle, wait_until)
import itertools


class SearchLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")

    def test_records_carry_email_refs_and_whole_message(self):
        commit_file(self.path, "a.txt", "1", "first")
        commit_file(self.path, "a.txt", "2", "second line\n\nthe body\nmore")
        git(self.path, "tag", "v1.0")
        records = list(Repo(self.path).search_log())
        self.assertEqual([c.subject for c, *_ in records], ["second line", "first"])
        commit, email, refs, message = records[0]
        self.assertEqual(email, "test@example.com")
        self.assertIn("tag: v1.0", refs)
        self.assertEqual(message, "second line\n\nthe body\nmore")
        self.assertEqual(commit.parents, (records[1][0].sha,))
        self.assertEqual([c for c, *_ in records], Repo(self.path).log())  # the same commits

    def test_empty_repo_yields_nothing(self):
        self.assertEqual(list(Repo(self.path).search_log(HistoryOrder.TOPO)), [])

    def test_a_stop_handle_kills_its_git(self):
        """RZG-168: killed before git starts, it's killed as it starts."""
        commit_file(self.path, "a.txt", "1", "first")
        stop = StopHandle()
        stop.kill()

        with self.assertRaises(GitError):  # killed: no clean end
            list(Repo(self.path).search_log(stop=stop))

    def test_closing_early_ends_git(self):
        for n in range(3):
            commit_file(self.path, "a.txt", str(n), f"c{n}")

        started = []
        real = pkgutil.resolve_name(POPEN)

        def popen(*args, **kwargs):
            started.append(real(*args, **kwargs))
            return started[-1]

        records = Repo(self.path).search_log()

        with mock.patch(POPEN, side_effect=popen):
            next(records)

        records.close()
        log = started[-1]  # after has_commits' rev-parse
        self.assertIn("log", log.args)
        self.assertIsNotNone(log.poll())  # killed, or already done and waited for
        self.assertTrue(log.stdout.closed)


class CommitMatchesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(path, "a.txt", "1", "Fix the parser\n\nIt crashed on tabs.")
        git(path, "branch", "feature/tabs")
        self.record = next(Repo(path).search_log())

    def matches(self, *texts, flags=re.IGNORECASE, prefix=None):
        patterns = [re.compile(re.escape(text), flags) for text in texts if text]
        return commit_matches(patterns, prefix, *self.record)

    def test_fields(self):
        self.assertTrue(self.matches("parser"))  # the subject
        self.assertTrue(self.matches("crashed"))  # the body
        self.assertTrue(self.matches("test user"))  # the author
        self.assertTrue(self.matches("example.com"))  # the email
        self.assertTrue(self.matches("feature/tabs"))  # a ref
        self.assertFalse(self.matches("nowhere"))
        self.assertFalse(self.matches("PARSER", flags=0))  # match case

    def test_every_pattern_somewhere(self):
        """RZG-88: each word of the query on its own, in any order and any field."""
        self.assertTrue(self.matches("tabs", "parser"))  # the body and the subject
        self.assertTrue(self.matches("parser", "test user", "feature/tabs"))
        self.assertFalse(self.matches("parser", "nowhere"))  # every one, not any

    def test_sha_only_as_a_prefix(self):
        sha = self.record[0].sha
        self.assertTrue(self.matches("", prefix=sha[:6]))
        self.assertFalse(self.matches("", prefix=sha[2:8]))
        self.assertFalse(self.matches(sha[2:8]))  # the pattern never looks at the SHA


class HistoryFilterTests(unittest.TestCase):
    """What the find bar's query makes History look for (spec §5.4)."""

    def test_words_and_a_sha_prefix(self):
        wanted = HistoryFilter.of(FindQuery(" fix  ABCD "))
        self.assertEqual([t.pattern for t in wanted.terms], ["fix", "ABCD"])
        self.assertIsNone(wanted.prefix)  # "fix ABCD" isn't a SHA
        wanted = HistoryFilter.of(FindQuery(" ABCD "))
        self.assertEqual(wanted.prefix, "abcd")
        self.assertFalse(wanted.empty)

    def test_empty(self):
        self.assertTrue(HistoryFilter().empty)
        self.assertTrue(HistoryFilter.of(FindQuery("   ")).empty)
        self.assertFalse(HistoryFilter(prefix="abcd").empty)

    def test_an_invalid_regex_raises(self):
        with self.assertRaises(ValueError):
            HistoryFilter.of(FindQuery("(", regex=True))


class SessionSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")

        for n in range(1, 7):
            commit_file(self.path, "a.txt", str(n), f"{'odd' if n % 2 else 'even'} {n}")

        self.session = RepoSession()
        self.addCleanup(self.session.shutdown)
        self.session.open(self.path)
        wait_idle(self.session)
        self.rec = SignalRecorder(self.session, "history_matches_changed", "error_occurred")

    def done(self) -> HistoryMatches:
        wait_until(lambda: any(m.done for m in self.rec.values("history_matches_changed")))
        return self.rec.values("history_matches_changed")[-1]

    def test_finds_every_match_newest_first(self):
        search_id = self.session.search_history(HistoryFilter((re.compile("odd"),)))
        result = self.done()
        self.assertEqual(result.search_id, search_id)
        self.assertEqual([c.subject for c in result.commits], ["odd 5", "odd 3", "odd 1"])
        self.assertFalse(result.capped)
        self.assertEqual(self.rec.values("error_occurred"), [])

    def test_every_pattern_must_match(self):
        self.session.search_history(HistoryFilter((re.compile("odd"), re.compile(r"\b[13]$"))))
        self.assertEqual([c.subject for c in self.done().commits], ["odd 3", "odd 1"])

    def test_sha_prefix(self):
        target = self.session.history[2]
        self.session.search_history(HistoryFilter(prefix=target.sha[:7]))
        self.assertEqual(self.done().commits, (target,))

    def test_not_only_the_loaded_page(self):
        with mock.patch("rzgit.core.session_job.HISTORY_PAGE", 2):
            self.session.open(self.path)
            wait_idle(self.session)

        self.assertEqual(len(self.session.history), 2)
        self.session.search_history(HistoryFilter((re.compile(r"\b1$"),)))
        self.assertEqual([c.subject for c in self.done().commits], ["odd 1"])

    def test_cap(self):
        with mock.patch("rzgit.core.history_search.MAX_MATCHES", 2):
            self.session.search_history(HistoryFilter((re.compile("."),)))
            result = self.done()

        self.assertEqual(len(result.commits), 2)
        self.assertTrue(result.capped)

    def test_a_new_search_drops_the_last(self):
        first = self.session.search_history(HistoryFilter((re.compile("odd"),)))
        second = self.session.search_history(HistoryFilter((re.compile("even"),)))
        result = self.done()
        self.assertEqual(result.search_id, second)
        self.assertNotIn(first, [m.search_id for m in self.rec.values("history_matches_changed")])
        self.assertEqual([c.subject for c in result.commits], ["even 6", "even 4", "even 2"])

    def test_a_new_search_does_not_wait_for_the_stopped_one_s_git(self):
        """RZG-168: the stopped search's git, still printing nothing (a log sorting the
        whole history first), is killed, so the next search runs at once."""
        real = Repo.search_log
        waiting = []

        def search_log(repo, order=HistoryOrder.DATE, stop=None):
            if waiting:
                yield from real(repo, order, stop)
                return

            # Prints nothing until its stdin closes, which never happens here.
            proc = git_runner.start(repo.root, ("hash-object", "--stdin"), env=dict(os.environ),
                                    input=True, stop=stop)
            self.addCleanup(proc.stdin.close)
            safety = threading.Timer(10, proc.stdin.close)  # not killed: fail, don't hang
            safety.start()
            self.addCleanup(safety.cancel)
            waiting.append(proc)
            yield from ()  # a generator, started on the worker
            list(git_runner.stream_records(proc, 4))

        with mock.patch.object(Repo, "search_log", search_log):
            self.session.search_history(HistoryFilter((re.compile("odd"),)))
            wait_until(lambda: bool(waiting))
            began = time.monotonic()
            second = self.session.search_history(HistoryFilter((re.compile("even"),)))
            result = self.done()
            self.assertLess(time.monotonic() - began, 5)  # not after the old git's end

        self.assertEqual(result.search_id, second)
        self.assertEqual([c.subject for c in result.commits], ["even 6", "even 4", "even 2"])
        self.assertEqual(waiting[0].wait(5), KILLED)
        self.assertEqual(self.rec.values("error_occurred"), [])

    def test_a_late_result_of_a_stopped_search_is_dropped(self):
        release = threading.Event()
        real = history_search._search

        def late(repo, order, patterns, sha_prefix, token, emit):
            if patterns[0].pattern != "odd":
                return real(repo, order, patterns, sha_prefix, token, emit)

            release.wait(10)  # until the next search has stopped it
            emit(HistoryMatches(token.search_id, (), False))  # arrives late
            return history_search._SearchEnd(HistoryMatches(token.search_id, (), True),
                                             "late error")

        with mock.patch("rzgit.core.history_search._search", late):
            old = self.session.search_history(HistoryFilter((re.compile("odd"),)))
            self.session.search_history(HistoryFilter((re.compile("even"),)))
            release.set()
            self.done()

        self.assertNotIn(old, [m.search_id for m in self.rec.values("history_matches_changed")])
        self.assertEqual(self.rec.values("error_occurred"), [])

    def test_a_search_that_raises_ends_with_an_error_and_its_matches(self):
        def broken(repo, order, patterns, sha_prefix, token, emit):
            emit(HistoryMatches(token.search_id, ("a",), False))
            raise ValueError("a bug")

        with mock.patch("rzgit.core.history_search._search", broken), \
                self.assertLogs("rzgit.core.background_worker", "ERROR"):
            search_id = self.session.search_history(HistoryFilter((re.compile("odd"),)))
            result = self.done()

        self.assertEqual((result.search_id, result.commits, result.done), (search_id, ("a",), True))
        self.assertEqual(self.rec.values("error_occurred"), ["Unexpected error: a bug"])

    def test_an_empty_filter_starts_no_search(self):
        for wanted in (HistoryFilter(), HistoryFilter.of(FindQuery("   "))):
            self.session.search_history(wanted)
            deadline = time.monotonic() + 0.5  # a search of these commits takes ~50 ms

            while time.monotonic() < deadline:
                self.app.processEvents()
                QThread.msleep(10)

        self.assertEqual(self.rec.values("history_matches_changed"), [])

    def test_stop_and_open_emit_nothing_more(self):
        self.session.search_history(HistoryFilter((re.compile("odd"),)))
        self.session.search_history(None)  # stops it
        self.session.search_history(HistoryFilter((re.compile("even"),)))
        self.session.open(self.path)  # stops it too
        QThread.msleep(200)
        self.app.processEvents()
        self.assertEqual(self.rec.values("history_matches_changed"), [])

    def test_batches_append_the_same_objects(self):
        with mock.patch("rzgit.core.history_search.BATCH_INTERVAL", 0):
            self.session.search_history(HistoryFilter((re.compile("."),)))
            self.done()

        emits = self.rec.values("history_matches_changed")
        self.assertGreater(len(emits), 1)

        for before, after in itertools.pairwise(emits):
            self.assertTrue(all(a is b for a, b in zip(before.commits, after.commits)))

        self.assertEqual(len(emits[-1].commits), 6)

    def test_history_order(self):
        git(self.path, "checkout", "-q", "-b", "side", "HEAD~3")
        commit_file(self.path, "b.txt", "x", "side commit")
        git(self.path, "checkout", "-q", "main")
        git(self.path, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        self.session.set_history_order(HistoryOrder.TOPO)
        wait_idle(self.session)
        self.session.search_history(HistoryFilter((re.compile("."),)))
        found = [c.sha for c in self.done().commits]
        self.assertEqual(found, [c.sha for c in Repo(self.path).log(100, order=HistoryOrder.TOPO)])
