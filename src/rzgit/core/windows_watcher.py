"""Windows' ReadDirectoryChangesExW on a QWinEventNotifier (spec §4.3).

**One handle per tree, not per folder.** An open handle on a folder keeps its parents from
being renamed or deleted, so a handle on every folder would lock the user's working tree. The
topmost folders added are opened, each with everything under it; a change in a folder that
wasn't added is dropped here. A folder added above one already open takes it over.

Changes are read on the main thread, with no thread of its own: Windows sets an event when
some are waiting. A folder's own change (its time, when an entry in it changes) isn't
reported, as inotify doesn't. Names are matched without case, as Windows matches them.

**After an overflow** Windows dropped the changes that didn't fit in its buffer, so a folder
may be gone: ``add`` looks for it again, once (as InotifyWatcher does, RZG-169).
"""

from __future__ import annotations

import logging
import os
import struct
import sys
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WindowsFolderEvent:
    folder: str  # the watched folder, as it was added
    name: str  # the entry inside it
    is_dir: bool
    appeared: bool
    vanished: bool


# FILE_NOTIFY_EXTENDED_INFORMATION: next entry, action, 4 times, 2 sizes, attributes, a tag,
# 2 file ids, the name's length in bytes; then the name, in UTF-16.
_ENTRY = struct.Struct("<II4q2qII2qI")
_ADDED, _REMOVED, _MODIFIED, _RENAMED_FROM, _RENAMED_TO = range(1, 6)
_ATTRIBUTE_DIRECTORY = 0x10


def read_entries(data: bytes) -> list[tuple[str, int, bool]]:
    """Each change in ``data``, a buffer Windows filled: its path relative to the tree's
    root, its action, and whether it is a folder."""
    entries = []
    offset = 0

    while offset + _ENTRY.size <= len(data):
        fields = _ENTRY.unpack_from(data, offset)
        step, action, attributes, length = fields[0], fields[1], fields[8], fields[12]
        start = offset + _ENTRY.size
        name = data[start:start + length].decode("utf-16-le", "surrogatepass")
        entries.append((name, action, bool(attributes & _ATTRIBUTE_DIRECTORY)))

        if step == 0:
            break

        offset += step

    return entries


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from typing import cast

    # Only PySide's Windows stubs have the notifier.
    from PySide6.QtCore import QObject, QWinEventNotifier, Signal  # type: ignore[attr-defined, unused-ignore]
    from shiboken6 import VoidPtr

    _BUFFERS = (1024 * 1024, 64 * 1024)  # some 7000 changes; the most a network folder allows
    _LIST_DIRECTORY = 0x1
    _SHARE_ALL = 0x7  # read, write and delete: the folder can still be deleted
    _OPEN_EXISTING = 3
    _BACKUP_SEMANTICS = 0x02000000  # needed to open a folder
    _OVERLAPPED = 0x40000000
    # File names, folder names, attributes, size, last write, creation.
    _FILTER = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x40
    _EXTENDED = 2  # ReadDirectoryNotifyExtendedInformation
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _IO_INCOMPLETE = 996
    _NOTIFY_ENUM_DIR = 1022  # the changes didn't fit in the buffer

    class _Overlapped(ctypes.Structure):
        _fields_ = (("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE))

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.ReadDirectoryChangesExW.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
        ctypes.c_void_p, ctypes.POINTER(_Overlapped), ctypes.c_void_p, ctypes.c_int]
    _k32.ReadDirectoryChangesExW.restype = wintypes.BOOL
    _k32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Overlapped),
                                         ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
    _k32.GetOverlappedResult.restype = wintypes.BOOL
    _k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Overlapped)]
    _k32.CancelIoEx.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    class _Tree:
        """An open folder, whose changes Windows collects with those of all under it."""

        def __init__(self, root: str):
            """Raises OSError if it can't be watched."""
            self.root = root
            self._asked = False  # Windows holds a request: it may write to the buffer
            self._buffer = ctypes.create_string_buffer(_BUFFERS[0])
            self._overlapped = _Overlapped()
            self.closed = True  # until it's open
            self._handle = _k32.CreateFileW(
                root, _LIST_DIRECTORY, _SHARE_ALL, None, _OPEN_EXISTING,
                _BACKUP_SEMANTICS | _OVERLAPPED, None)

            if self._handle in (None, _INVALID_HANDLE):
                raise ctypes.WinError(ctypes.get_last_error())

            self.event: int = _k32.CreateEventW(None, True, False, None)
            self._overlapped.hEvent = self.event
            self.closed = False

            if not self._ask():
                self._buffer = ctypes.create_string_buffer(_BUFFERS[1])
                self._ask()

            if not self._asked:
                error = ctypes.WinError(ctypes.get_last_error())
                self.close()
                raise error

        def _ask(self) -> bool:
            """Ask for the next changes: Windows keeps those that come meanwhile."""
            self._asked = bool(_k32.ReadDirectoryChangesExW(
                self._handle, self._buffer, len(self._buffer), True, _FILTER, None,
                ctypes.byref(self._overlapped), None, _EXTENDED))
            return self._asked

        def read(self) -> tuple[list[tuple[str, int, bool]], bool, bool]:
            """The changes waiting; whether some were dropped; whether the folder is
            gone, so that no more will come."""
            entries: list[tuple[str, int, bool]] = []
            overflow = False
            size = wintypes.DWORD()

            while True:
                if _k32.GetOverlappedResult(self._handle, ctypes.byref(self._overlapped),
                                            ctypes.byref(size), False):
                    if size.value:
                        entries += read_entries(ctypes.string_at(self._buffer, size.value))
                    else:
                        overflow = True
                elif (error := ctypes.get_last_error()) == _IO_INCOMPLETE:
                    return entries, overflow, False
                elif error == _NOTIFY_ENUM_DIR:
                    overflow = True
                else:
                    self._asked = False
                    return entries, overflow, True

                if not self._ask():
                    return entries, overflow, True

        def close(self) -> None:
            if self.closed:
                return

            self.closed = True

            if self._asked:  # wait for its end; with none, the wait would never end
                _k32.CancelIoEx(self._handle, ctypes.byref(self._overlapped))
                _k32.GetOverlappedResult(self._handle, ctypes.byref(self._overlapped),
                                         ctypes.byref(wintypes.DWORD()), True)

            _k32.CloseHandle(self._handle)
            _k32.CloseHandle(self.event)

        def __del__(self) -> None:
            self.close()  # Windows must not write to a buffer that's gone

    def _under(key: str, root: str) -> bool:
        return key == root or key.startswith(root.rstrip("\\") + "\\")

    class WindowsWatcher(QObject):
        """Watches folders; emits what changed inside them, read in batches."""

        events_read = Signal(object)  # tuple[WindowsFolderEvent, ...]
        overflowed = Signal()  # Windows dropped changes: anything may have changed

        def __init__(self, parent: QObject | None = None):
            super().__init__(parent)
            # By key: the path in lower case, as Windows compares names.
            self._folders: dict[str, str] = {}  # as they were added
            self._trees: dict[str, _Tree] = {}
            self._notifiers: dict[str, QWinEventNotifier] = {}
            self._unconfirmed: set[str] = set()  # since an overflow: see the module's doc
            self._closed = False
            self.out_of_watches = False  # the last add() failed though the folder is there

        @property
        def available(self) -> bool:
            return not self._closed

        @property
        def folders(self) -> set[str]:
            return set(self._folders.values())

        @property
        def trees(self) -> set[str]:
            """The folders held open."""
            return {tree.root for tree in self._trees.values()}

        def add(self, folder: str) -> bool:
            """Watch ``folder``. False if it can't be (gone, or on a file system that
            can't tell what changes: then ``out_of_watches``)."""
            self.out_of_watches = False

            if self._closed:
                return False

            key = os.path.normcase(folder)

            if key in self._folders and key not in self._unconfirmed:
                return True

            self._unconfirmed.discard(key)

            if not os.path.isdir(folder):
                self.remove(folder)
                return False

            if self._tree_of(key) is None and not self._open(key, folder):
                return False

            self._folders[key] = folder
            return True

        def remove(self, folder: str) -> None:
            key = os.path.normcase(folder)
            self._unconfirmed.discard(key)

            if self._folders.pop(key, None) is None:
                return

            root = self._tree_of(key)

            # Only the last folder of a tree closes it: look only when its root goes.
            if root is not None and (key == root or root not in self._folders) and not any(
                    _under(k, root) for k in self._folders):
                self._close_tree(root)

        def clear(self) -> None:
            self._folders.clear()
            self._unconfirmed.clear()

            for root in list(self._trees):
                self._close_tree(root)

        def close(self) -> None:
            self.clear()
            self._closed = True

        def read_now(self) -> None:
            """Read the changes waiting in Windows and emit them now."""
            self._read(list(self._trees))

        # ---- trees ---------------------------------------------------------------

        def _tree_of(self, key: str) -> str | None:
            """The open tree ``key`` is in, if any (few are open: one per repository)."""
            return next((root for root in self._trees if _under(key, root)), None)

        def _open(self, key: str, folder: str) -> bool:
            try:
                tree = _Tree(folder)
            except OSError as exc:
                if os.path.isdir(folder):
                    log.warning("can't watch %s: %s", folder, exc)
                    self.out_of_watches = True

                return False

            inside = [root for root in self._trees if _under(root, key)]
            self._read(inside)  # what they still hold

            for root in inside:
                self._close_tree(root)

            self._trees[key] = tree
            notifier = QWinEventNotifier(
                cast(int, VoidPtr(tree.event)), self)  # PySide refuses the int it asks for
            notifier.activated.connect(lambda: self._read([key]))
            self._notifiers[key] = notifier
            return True

        def _close_tree(self, root: str) -> None:
            tree = self._trees.pop(root, None)

            if tree is None:
                return

            notifier = self._notifiers.pop(root)
            notifier.setEnabled(False)  # before its event is closed
            # Its slot holds this watcher. Let go of only as Qt deletes the notifier, that could be
            # the last reference: the watcher would then delete the notifier again, and Qt aborts.
            notifier.activated.disconnect()
            notifier.deleteLater()
            tree.close()

        def _read(self, roots: list[str]) -> None:
            events: list[WindowsFolderEvent] = []
            overflowed = False

            for root in roots:
                tree = self._trees.get(root)

                if tree is None:
                    continue

                entries, overflow, gone = tree.read()
                overflowed |= overflow

                for path, action, is_dir in entries:
                    event = self._event(tree.root, path, action, is_dir)

                    if event is not None:
                        events.append(event)

                if overflow:
                    self._unconfirmed |= {k for k in self._folders if _under(k, root)}

                if gone:  # deleted: nothing under it is watched any more
                    self._forget(root)
                    self._close_tree(root)

            if events:
                self.events_read.emit(tuple(events))

            if overflowed:
                self.overflowed.emit()

        def _event(self, root: str, path: str, action: int,
                   is_dir: bool) -> WindowsFolderEvent | None:
            """The change to report, or None: not in a folder added, or a folder's own."""
            if is_dir and action == _MODIFIED:
                return None

            full = os.path.join(root, path)
            key = os.path.normcase(full)

            if is_dir and action == _REMOVED:  # its folders went before it, or moved away with it
                self._folders.pop(key, None)
                self._unconfirmed.discard(key)
            elif is_dir and action == _RENAMED_FROM:
                self._forget(key)

            folder = self._folders.get(os.path.dirname(key))

            if folder is None:
                return None

            return WindowsFolderEvent(folder, os.path.basename(full), is_dir,
                                      appeared=action in (_ADDED, _RENAMED_TO),
                                      vanished=action in (_REMOVED, _RENAMED_FROM))

        def _forget(self, top: str) -> None:
            """Stop watching ``top`` and every folder under it."""
            for key in [k for k in self._folders if _under(k, top)]:
                del self._folders[key]
                self._unconfirmed.discard(key)
