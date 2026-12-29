import gc
import inspect
import threading
import unittest
import weakref

from rzgit import app as app_module
from PySide6.QtTest import QTest

from rzgit.core.gc_on_main_thread import GcOnMainThread
from tests.support import qt_app, wait_until


class _Node:
    """Garbage only the cyclic collector frees: it refers to itself."""

    def __init__(self):
        self.me = self


def _cycle() -> weakref.ref:
    return weakref.ref(_Node())


class GcOnMainThreadTests(unittest.TestCase):
    """RZG-101 (spec §4.1): garbage is collected on the main thread only."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        thresholds = gc.get_threshold()
        self.addCleanup(gc.set_threshold, *thresholds)

    def test_installed_once_and_automatic_collection_is_off(self):
        first = GcOnMainThread.install(self.app)
        self.assertIs(GcOnMainThread.install(self.app), first)
        self.assertIs(first.parent(), self.app)
        self.assertFalse(gc.isenabled())

    def test_it_collects_only_over_a_threshold(self):
        collector = GcOnMainThread.install(self.app)
        gc.collect()
        gc.set_threshold(1_000_000, 10, 10)
        dead = _cycle()
        self.assertIsNone(collector.check())
        self.assertIsNotNone(dead())  # not over: left for later
        gc.set_threshold(1, 10, 10)
        _cycle()
        self.assertEqual(collector.check(), 0)
        self.assertIsNone(dead())

    def test_the_oldest_generation_over_its_threshold_is_collected(self):
        collector = GcOnMainThread.install(self.app)
        gc.collect()
        gc.set_threshold(1, 1, 1_000_000)

        for _ in range(3):  # each young collection counts one towards the next generation
            _cycle()
            gc.collect(0)

        _cycle()
        self.assertEqual(collector.check(), 1)
        self.assertEqual(gc.get_count()[1], 0)

    def test_a_full_collection_waits_for_cpython_s_growth(self):
        """RZG-167: gc.collect(2) skips CPython's rule; the collector applies it."""
        collector = GcOnMainThread(interval_ms=1_000_000)  # checked here only
        self.addCleanup(collector.deleteLater)
        gc.collect()
        gc.set_threshold(1, 1, 1)  # every generation over, once two younger passes ran
        gc.collect(1), gc.collect(1)
        self.assertEqual(collector.check(), 2)  # nothing kept yet: the first may run
        kept = []  # alive till the test ends

        for _ in range(2):  # each full pass starts the count again
            QTest.qWait(1)  # it counts what the full pass kept
            long_lived = len(gc.get_objects(2))
            # Sized to the heap, which other tests leave large: each pass counts a few
            # objects of its own, so hundreds of small chunks would drift past the limits.
            grown, passes, chunk = [], [], long_lived // 60

            while 2 not in passes and len(grown) < long_lived:  # survivors move up a pass at a time
                grown.extend([i] for i in range(chunk))
                passes.append(collector.check())

            kept.append(grown)
            self.assertEqual(passes[-1], 2)
            self.assertGreater(passes.count(1), 2)  # generation 1 instead, till the growth is there
            self.assertGreaterEqual(len(grown), long_lived / 4 - chunk)  # CPython's quarter
            self.assertLess(len(grown), long_lived / 4 + 4 * chunk)

    def test_garbage_made_on_a_worker_is_collected_on_the_main_thread(self):
        threads: list[str] = []

        def record(phase, _info):
            if phase == "start":
                threads.append(threading.current_thread().name)

        gc.callbacks.append(record)
        self.addCleanup(gc.callbacks.remove, record)
        collector = GcOnMainThread(interval_ms=5)
        self.addCleanup(collector.deleteLater)
        gc.set_threshold(100, 10, 10)  # a worker crosses it many times over
        refs: list[weakref.ref] = []
        worker = threading.Thread(target=lambda: refs.extend(_cycle() for _ in range(20_000)),
                                  name="worker")
        worker.start()
        worker.join()
        self.assertEqual(threads, [])  # nothing collected on the worker
        wait_until(lambda: all(r() is None for r in refs), 5, "the objects to be collected")
        self.assertEqual(set(threads), {threading.main_thread().name})

    def test_the_app_installs_it_before_anything_else(self):
        lines = [line.strip() for line in inspect.getsource(app_module.main).splitlines()]
        made = lines.index("app = QApplication(argv)")
        self.assertTrue(lines[made + 1].startswith("GcOnMainThread.install(app)"))
