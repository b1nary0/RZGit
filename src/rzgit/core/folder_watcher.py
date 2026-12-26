"""The folder watcher RepoWatcher and WorktreeReader use, whatever the platform (spec §4.3).

A backend watches the folders it is given, each without its subfolders, and names every
entry that changes in them: ``InotifyWatcher`` on Linux, ``WindowsWatcher`` on Windows.
Elsewhere ``make_folder_watcher`` gives inotify's, which isn't ``available``: nothing is
watched, and only becoming active refreshes. QtCore only.
"""

from __future__ import annotations

import sys
from typing import Protocol

from PySide6.QtCore import QObject, SignalInstance

from rzgit.core.inotify_watcher import InotifyWatcher

if sys.platform == "win32":
    from rzgit.core.windows_watcher import WindowsWatcher


class FolderEvent(Protocol):
    """A change to an entry of a watched folder."""

    @property
    def folder(self) -> str: ...  # the watched folder, as it was added

    @property
    def name(self) -> str: ...  # the entry inside it; "" for the folder itself

    @property
    def is_dir(self) -> bool: ...

    @property
    def appeared(self) -> bool: ...  # made, or moved in

    @property
    def vanished(self) -> bool: ...  # deleted, or moved away


class FolderWatcher(Protocol):
    @property
    def events_read(self) -> SignalInstance: ...  # tuple[FolderEvent, ...]

    @property
    def overflowed(self) -> SignalInstance: ...  # events were dropped: anything may have changed

    @property
    def available(self) -> bool: ...

    @property
    def folders(self) -> set[str]: ...

    @property
    def out_of_watches(self) -> bool: ...  # why the last ``add`` failed: the system can't watch it

    def add(self, folder: str) -> bool: ...  # False if it can't be watched (gone, say)

    def remove(self, folder: str) -> None: ...

    def clear(self) -> None: ...

    def close(self) -> None: ...

    def read_now(self) -> None: ...  # emit the changes waiting in the system now


def make_folder_watcher(parent: QObject | None = None) -> FolderWatcher:
    """This platform's watcher."""
    if sys.platform == "win32":
        return WindowsWatcher(parent)

    return InotifyWatcher(parent)
