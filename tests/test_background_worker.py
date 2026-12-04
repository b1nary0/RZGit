"""BackgroundWorker: one worker thread and its contract (spec §4.1, "Background workers", RZG-127)."""

import threading
import time
import unittest

from PySide6.QtCore import QCoreApplication, QThread

from rzgit.core.background_worker import BackgroundWorker, error_text
from rzgit.git.repo import GitError
from tests.support import qt_app


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout

    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")

        QCoreApplication.processEvents()
        QThread.msleep(1)


def settle(ms=50):
    """Process events for a while: whatever is still to be delivered arrives."""
    deadline = time.monotonic() + ms / 1000

    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        QThread.msleep(1)


class BackgroundWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.worker = BackgroundWorker(name="test worker")
        self.addCleanup(self.worker.shutdown)
        self.got = []  # what reached the main thread, in order
        self.idles = 0
        self.worker.idle.connect(self._on_idle)
        self.release = threading.Event()
        self.addCleanup(self.release.set)  # no job is left waiting

    def _on_idle(self):
        self.idles += 1

    def start(self, work, *, item=False):
        self.worker.start(work, lambda result: self.got.append(("done", result)),
                          failed=lambda exc: self.got.append(("failed", exc)),
                          item=(lambda value: self.got.append(("item", value))) if item else None)

    def held(self, result="held"):
        """A job that waits for ``self.release``."""
        def work():
            self.release.wait(10)
            return result

        return work

    def test_a_job_ends_in_done_on_the_main_thread(self):
        threads = []

        def work():
            threads.append(QThread.currentThread())
            return 42

        self.start(work)
        self.assertTrue(self.worker.busy)
        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [("done", 42)])
        self.assertIsNot(threads[0], QThread.currentThread())
        self.assertEqual(self.idles, 1)

    def test_a_job_that_raises_ends_in_failed_and_is_logged(self):
        def work():
            raise ValueError("a bug")

        with self.assertLogs("rzgit.core.background_worker", "ERROR") as logs:
            self.start(work)
            wait_until(lambda: not self.worker.busy)

        (kind, exc), = self.got
        self.assertEqual((kind, type(exc), str(exc)), ("failed", ValueError, "a bug"))
        self.assertIn("test worker: a job failed", logs.output[0])
        self.assertIn("Traceback", logs.output[0])
        self.assertEqual(error_text(exc), "Unexpected error: a bug")

    def test_an_expected_error_fails_without_a_traceback(self):
        def work():
            raise GitError("fatal: not a repository")

        with self.assertNoLogs("rzgit.core.background_worker"):
            self.start(work)
            wait_until(lambda: not self.worker.busy)

        (kind, exc), = self.got
        self.assertEqual((kind, error_text(exc)), ("failed", "fatal: not a repository"))

    def test_jobs_run_one_at_a_time_in_order(self):
        running, overlaps = [], []

        def work(n):
            def run():
                if running:
                    overlaps.append(n)

                running.append(n)
                QThread.msleep(5)
                running.remove(n)
                return n

            return run

        for n in range(5):
            self.start(work(n))

        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [("done", n) for n in range(5)])
        self.assertEqual(overlaps, [])
        self.assertEqual(self.idles, 1)  # once, when the last one ended

    def test_a_streaming_job_sends_its_items_in_order_before_its_end(self):
        def work(emit):
            for n in range(3):
                emit(n)

            return "end"

        self.start(work, item=True)
        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [("item", 0), ("item", 1), ("item", 2), ("done", "end")])

    def test_a_dropped_job_delivers_nothing_and_is_busy_until_it_ends(self):
        def work(emit):
            self.release.wait(10)
            emit("late item")
            return "late"

        self.start(work, item=True)
        self.worker.drop()
        settle()
        self.assertTrue(self.worker.busy)  # its thread still runs
        self.release.set()
        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [])
        self.assertEqual(self.idles, 1)  # the thread is free: users waiting on it go on

    def test_a_dropped_job_that_raises_delivers_nothing_either(self):
        def work():
            self.release.wait(10)
            raise GitError("late")

        self.start(work)
        self.worker.drop()
        self.release.set()
        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [])

    def test_a_job_started_after_drop_is_delivered(self):
        self.start(self.held("old"))
        self.worker.drop()
        self.start(lambda: "new")
        self.release.set()
        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [("done", "new")])

    def test_shutdown_waits_and_delivers_nothing_after(self):
        ended = threading.Event()

        def work():
            QThread.msleep(50)
            ended.set()
            return "late"

        self.start(work)
        self.start(lambda: "queued")
        self.worker.shutdown()
        self.assertTrue(ended.is_set())  # it waited for the running job
        self.assertFalse(self.worker.busy)  # at once
        settle()
        self.assertEqual(self.got, [])
        self.assertEqual(self.idles, 0)
        self.assertFalse(self.worker.busy)

    def test_it_runs_again_after_shutdown(self):
        self.start(lambda: "before")
        self.worker.shutdown()
        self.start(lambda: "after")
        self.assertTrue(self.worker.busy)
        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [("done", "after")])

    def test_a_callback_that_starts_a_job_keeps_it_busy(self):
        def done(result):
            self.got.append(("done", result))

            if result == "first":
                self.worker.start(lambda: "second", done, failed=self.fail)

        self.worker.start(lambda: "first", done, failed=self.fail)
        wait_until(lambda: not self.worker.busy)
        self.assertEqual(self.got, [("done", "first"), ("done", "second")])
        self.assertEqual(self.idles, 1)


if __name__ == "__main__":
    unittest.main()
