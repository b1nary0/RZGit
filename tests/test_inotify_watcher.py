import os
import sys
import tempfile
import unittest
from pathlib import Path

from rzgit.core.inotify_watcher import (
    IN_CREATE,
    IN_DELETE,
    IN_ISDIR,
    IN_MODIFY,
    IN_MOVED_FROM,
    IN_MOVED_TO,
    InotifyWatcher,
)
from tests.support import pump, qt_app


class InotifyAvailableTests(unittest.TestCase):
    """The tests below skip without inotify; on Linux, the app's platform, it's there."""

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_available_on_linux(self):
        qt_app()
        watcher = InotifyWatcher()
        self.addCleanup(watcher.close)
        self.assertTrue(watcher.available)


class InotifyWatcherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name)
        (self.path / "f").write_text("a")
        self.watcher = InotifyWatcher()

        if not self.watcher.available:
            self.skipTest("inotify unavailable")

        self.events = []
        self.watcher.events_read.connect(self.events.extend)
        self.assertTrue(self.watcher.add(str(self.path)))

    def tearDown(self):
        self.watcher.close()
        self._tmp.cleanup()

    def named(self, name):
        return [e for e in self.events if e.name == name]

    def test_a_file_changed_in_place_is_named(self):
        with open(self.path / "f", "a") as f:
            f.write("more")

        pump(50)
        events = self.named("f")
        self.assertTrue(events)
        self.assertEqual(events[0].folder, str(self.path))
        self.assertTrue(any(e.mask & IN_MODIFY for e in events))

    def test_create_rename_delete(self):
        (self.path / "g").write_text("b")
        os.replace(self.path / "g", self.path / "h")
        (self.path / "h").unlink()
        pump(50)
        self.assertTrue(self.named("g")[0].mask & IN_CREATE)
        self.assertTrue(any(e.mask & IN_MOVED_FROM for e in self.named("g")))
        self.assertTrue(self.named("h")[0].mask & IN_MOVED_TO)
        self.assertTrue(self.named("h")[-1].mask & IN_DELETE)
        self.assertTrue(self.named("h")[0].appeared)
        self.assertTrue(self.named("h")[-1].vanished)

    def test_folders_are_marked(self):
        (self.path / "d").mkdir()
        pump(50)
        self.assertTrue(self.named("d")[0].mask & IN_ISDIR)
        self.assertTrue(self.named("d")[0].is_dir)

    def test_read_now_emits_at_once(self):
        (self.path / "f").write_text("b")
        self.watcher.read_now()
        self.assertTrue(self.named("f"))

    def test_a_deleted_folder_stops_being_watched(self):
        sub = self.path / "sub"
        sub.mkdir()
        self.assertTrue(self.watcher.add(str(sub)))
        sub.rmdir()
        pump(50)
        self.assertEqual(self.watcher.folders, {str(self.path)})

    def test_removed_folders_report_nothing(self):
        self.watcher.remove(str(self.path))
        (self.path / "f").write_text("b")
        pump(50)
        self.assertEqual(self.events, [])
        self.assertEqual(self.watcher.folders, set())

    def test_a_missing_folder_cant_be_added(self):
        self.assertFalse(self.watcher.add(str(self.path / "missing")))


class OverflowTests(unittest.TestCase):
    """After the kernel's queue overflows, a watch it listed may be gone (RZG-169):
    ``add`` asks the kernel again, once, for each folder it had."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name)
        (self.path / "x").mkdir()
        self.watcher = InotifyWatcher()
        self.addCleanup(self.watcher.close)

        if not self.watcher.available:
            self.skipTest("inotify unavailable")

        self.overflows = []
        self.watcher.overflowed.connect(lambda: self.overflows.append(True))
        self.root, self.x = str(self.path), str(self.path / "x")
        self.assertTrue(self.watcher.add(self.root))
        self.assertTrue(self.watcher.add(self.x))

    def overflow(self, then=lambda: None):
        """Fill the kernel's queue, do ``then`` (its events are dropped), and read."""
        limit = int(Path("/proc/sys/fs/inotify/max_queued_events").read_text())

        for n in range(limit + 10):
            (self.path / f"f{n}").touch()

        then()
        self.watcher.read_now()
        self.assertEqual(self.overflows, [True])

    def kernel_watches(self):
        """How many watches the kernel holds for the watcher."""
        text = Path(f"/proc/self/fdinfo/{self.watcher._fd}").read_text()
        return sum(line.startswith("inotify wd:") for line in text.splitlines())

    def test_a_folder_deleted_meanwhile_is_forgotten(self):
        self.overflow(lambda: (self.path / "x").rmdir())
        self.assertIn(self.x, self.watcher.folders)  # its IN_IGNORED was dropped
        self.assertFalse(self.watcher.add(self.x))
        self.assertEqual(self.watcher.folders, {self.root})

    def test_a_folder_moved_away_meanwhile_lets_its_old_watch_go(self):
        def move():
            (self.path / "x").rename(self.path / "y")
            (self.path / "x").mkdir()

        self.overflow(move)
        self.assertTrue(self.watcher.add(self.x))  # the new folder of that name
        self.assertEqual(self.watcher.folders, {self.root, self.x})
        self.assertEqual(self.kernel_watches(), 2)  # not y's too

    def test_each_folder_is_asked_about_once(self):
        self.overflow()
        calls = []
        libc = self.watcher._libc
        real = libc.inotify_add_watch

        def counted(*args):
            calls.append(args[1])
            return real(*args)

        libc.inotify_add_watch = counted
        self.addCleanup(setattr, libc, "inotify_add_watch", real)

        for _ in range(2):
            self.assertTrue(self.watcher.add(self.root))
            self.assertTrue(self.watcher.add(self.x))

        self.assertEqual(len(calls), 2)
        self.assertEqual(self.kernel_watches(), 2)
