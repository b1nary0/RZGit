"""Windows' watcher (spec §4.3): what test_inotify_watcher.py checks, and one handle per tree."""

import os
import struct
import sys
import tempfile
import unittest
import weakref
from pathlib import Path
from unittest import mock

from rzgit.core.windows_watcher import _ENTRY, read_entries
from tests.support import pump, qt_app, wait_until

if sys.platform == "win32":
    from rzgit.core import windows_watcher
    from rzgit.core.windows_watcher import WindowsWatcher


def entry(name: str, action: int, attributes: int = 0, last: bool = True) -> bytes:
    raw = name.encode("utf-16-le")
    size = _ENTRY.size + len(raw)
    padded = size + -size % 8
    head = _ENTRY.pack(0 if last else padded, action, 0, 0, 0, 0, 0, 0, attributes, 0, 0, 0, len(raw))
    return (head + raw).ljust(padded, b"\0")


class ReadEntriesTests(unittest.TestCase):
    """The buffer's layout, on every platform."""

    def test_each_entry_in_order(self):
        data = entry("src\\café.txt", 3, last=False) + entry("d", 1, 0x10)
        self.assertEqual(read_entries(data), [("src\\café.txt", 3, False), ("d", 1, True)])

    def test_the_names_length_is_at_the_documented_offset(self):
        self.assertEqual(_ENTRY.size, 84)
        self.assertEqual(struct.unpack_from("<I", entry("abc", 1), 80)[0], 6)

    def test_nothing(self):
        self.assertEqual(read_entries(b""), [])


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class WindowsWatcherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "top"
        (self.path / "sub" / "deep").mkdir(parents=True)
        (self.path / "f").write_text("a")
        self.watcher = WindowsWatcher()
        self.addCleanup(self.watcher.close)
        self.events, self.overflows = [], []
        self.watcher.events_read.connect(self.events.extend)
        self.watcher.overflowed.connect(lambda: self.overflows.append(True))
        self.root = str(self.path)
        self.assertTrue(self.watcher.add(self.root))

    def named(self, name):
        self.watcher.read_now()
        return [e for e in self.events if e.name == name]

    def test_a_closed_watcher_isnt_held_by_its_notifier(self):
        """Else it's freed while Qt deletes the notifier, its child, and Qt aborts (RZG-192)."""
        watcher = WindowsWatcher()
        self.assertTrue(watcher.add(self.root))
        watcher.close()
        freed = weakref.ref(watcher)
        del watcher
        type(self).held = freed()  # kept for the whole run, so that a failure isn't a crash later
        self.assertIsNone(self.held)
        pump(20)

    def test_a_file_changed_in_place_is_named_without_asking(self):
        with open(self.path / "f", "a") as f:
            f.write("more")

        wait_until(lambda: self.events, 5, "a change")  # the event loop alone brings it
        event = self.events[0]
        self.assertEqual((event.folder, event.name, event.is_dir), (self.root, "f", False))
        self.assertFalse(event.appeared or event.vanished)

    def test_create_rename_delete(self):
        (self.path / "g").write_text("b")
        os.replace(self.path / "g", self.path / "h")
        (self.path / "h").unlink()
        self.assertTrue(self.named("g")[0].appeared)
        self.assertTrue(self.named("g")[-1].vanished)
        self.assertTrue(self.named("h")[0].appeared)
        self.assertTrue(self.named("h")[-1].vanished)

    def test_folders_are_marked_made_and_deleted(self):
        (self.path / "d").mkdir()
        (self.path / "d").rmdir()
        made, gone = self.named("d")[0], self.named("d")[-1]
        self.assertTrue(made.is_dir and made.appeared)
        self.assertTrue(gone.is_dir and gone.vanished)

    def test_only_in_the_folders_added(self):
        (self.path / "sub" / "x").write_text("x")
        self.assertEqual(self.named("x"), [])
        self.assertEqual(self.named("sub"), [])  # its own time changed: not reported
        self.assertTrue(self.watcher.add(str(self.path / "sub")))
        (self.path / "sub" / "y").write_text("y")
        self.assertEqual(self.named("y")[0].folder, str(self.path / "sub"))

    def test_one_handle_for_a_tree_so_its_folders_can_be_renamed(self):
        sub, deep = self.path / "sub", self.path / "sub" / "deep"
        self.assertTrue(self.watcher.add(str(sub)))
        self.assertTrue(self.watcher.add(str(deep)))
        self.assertEqual(self.watcher.trees, {self.root})
        sub.rename(self.path / "other")
        self.assertTrue(self.named("sub")[-1].vanished)
        self.assertEqual(self.watcher.folders, {self.root})  # sub's folders went with it

    def test_a_folder_added_above_takes_a_tree_over(self):
        """A repository's .git is watched before its working tree."""
        other = WindowsWatcher()
        self.addCleanup(other.close)
        events = []
        other.events_read.connect(events.extend)
        sub = str(self.path / "sub")
        self.assertTrue(other.add(sub))
        (self.path / "sub" / "before").write_text("")
        self.assertTrue(other.add(self.root))
        self.assertEqual(other.trees, {self.root})
        (self.path / "sub" / "after").write_text("")
        other.read_now()
        self.assertEqual({(e.folder, e.name) for e in events}, {(sub, "before"), (sub, "after")})

    def test_the_watched_folder_can_be_renamed_and_deleted(self):
        moved = self.path.with_name("moved")
        self.path.rename(moved)
        moved.rename(self.path)
        (self.path / "f").unlink()
        (self.path / "sub" / "deep").rmdir()
        (self.path / "sub").rmdir()
        self.path.rmdir()
        wait_until(lambda: self.watcher.folders == set(), 5, "the folder to be forgotten")
        self.assertEqual(self.watcher.trees, set())
        self.assertFalse(self.path.exists())

    def test_removed_folders_report_nothing_and_close_their_tree(self):
        self.watcher.remove(self.root)
        (self.path / "f").write_text("b")
        pump(50)
        self.assertEqual((self.events, self.watcher.folders, self.watcher.trees), ([], set(), set()))

    def test_a_missing_folder_cant_be_added(self):
        self.assertFalse(self.watcher.add(str(self.path / "missing")))
        self.assertFalse(self.watcher.out_of_watches)

    def test_a_folder_the_system_cant_watch(self):
        """A network folder may not say what changes: the caller polls instead."""
        self.watcher.clear()

        def refuse(_root):
            raise OSError("not supported")

        real, windows_watcher._Tree = windows_watcher._Tree, refuse
        self.addCleanup(setattr, windows_watcher, "_Tree", real)

        with self.assertLogs(windows_watcher.log, "WARNING"):
            self.assertFalse(self.watcher.add(self.root))

        self.assertTrue(self.watcher.out_of_watches)

    def test_names_match_without_case(self):
        self.assertTrue(self.watcher.add(str(self.path / "SUB")))
        (self.path / "sub" / "x").write_text("x")
        self.assertEqual(self.named("x")[0].folder, str(self.path / "SUB"))  # as it was added

    def test_an_overflow_says_so_and_a_deleted_folder_is_forgotten(self):
        self.watcher.clear()

        with mock.patch.object(windows_watcher, "_BUFFERS", (4096, 4096)):
            self.assertTrue(self.watcher.add(self.root))

        sub = self.path / "gone"
        sub.mkdir()
        self.assertTrue(self.watcher.add(str(sub)))

        for n in range(200):  # far more than the buffer holds
            (self.path / f"a-rather-long-file-name-{n}").touch()

        sub.rmdir()
        self.watcher.read_now()
        self.assertEqual(self.overflows, [True])
        self.assertIn(str(sub), self.watcher.folders)  # its removal was dropped
        self.assertFalse(self.watcher.add(str(sub)))
        self.assertEqual(self.watcher.folders, {self.root})
        (self.path / "later").touch()
        self.assertTrue(self.named("later"))  # it still watches
