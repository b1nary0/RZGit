"""One interface over the platforms' folder watchers (spec §4.3)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from rzgit.core.folder_watcher import make_folder_watcher
from tests.support import qt_app, wait_until


@unittest.skipUnless(sys.platform in ("linux", "win32"), "no folder watcher here")
class FolderWatcherTests(unittest.TestCase):
    def test_this_platforms_watcher_names_what_changes(self):
        qt_app()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = str(Path(tmp.name).resolve())
        watcher = make_folder_watcher()
        self.addCleanup(watcher.close)
        self.assertTrue(watcher.available)
        events = []
        watcher.events_read.connect(events.extend)
        self.assertTrue(watcher.add(folder))
        self.assertFalse(watcher.add(os.path.join(folder, "missing")))
        self.assertFalse(watcher.out_of_watches)
        self.assertEqual(watcher.folders, {folder})
        Path(folder, "sub").mkdir()
        wait_until(lambda: events, 5, "a change")
        event = events[0]
        self.assertEqual((event.folder, event.name), (folder, "sub"))
        self.assertTrue(event.is_dir and event.appeared and not event.vanished)
        watcher.remove(folder)
        self.assertEqual(watcher.folders, set())
