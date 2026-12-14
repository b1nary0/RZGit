"""The repositories and worktrees opened recently (spec §6.3).

One record for the app: File → Recent Repositories lists its main repositories, and
the Worktrees panel's recently-used sort reads each worktree's time.

An entry is a worktree root, its main root and when it was opened. A main
repository's time is its newest worktree's, so opening a linked worktree moves
its repository to the top; only the worktrees of the ``LIMIT`` newest main
repositories are kept. A folder that no longer exists is kept (its drive may be
back), and the menu shows it as missing.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from rzgit.core.app_settings import AppSettings
from rzgit.git.repo import Repo, canonical_path

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Entry:
    root: Path  # the worktree's root (canonical)
    main: Path  # its main repository's root (canonical)
    opened: float  # epoch seconds


class RecentRepos(QObject):
    changed = Signal()
    LIMIT = 10  # main repositories listed and kept

    def __init__(self, settings: AppSettings, parent: QObject | None = None,
                 *, clock: Callable[[], float] = time.time):
        """``settings``: where the list is saved."""
        super().__init__(parent)
        self._settings = settings
        self._clock = clock
        self._entries: list[_Entry] = self._load(settings)

    # ---- reading ---------------------------------------------------------------

    def repositories(self) -> tuple[Path, ...]:
        """The main repositories, newest first, at most ``LIMIT``."""
        return tuple(dict.fromkeys(e.main for e in self._entries))[:self.LIMIT]

    def last_opened(self, root: str | Path) -> float | None:
        """When the worktree at ``root`` was last opened (epoch seconds), if it was."""
        root = canonical_path(root)
        return next((e.opened for e in self._entries if e.root == root), None)

    # ---- changing --------------------------------------------------------------

    def touch(self, repo: Repo) -> None:
        """``repo`` was opened now: it, and its main repository, go to the top. If it's
        there already, nothing changes: the times only order the entries (RZG-166:
        each window activation touches its repository)."""
        root, main = canonical_path(repo.root), canonical_path(repo.main_root)

        if self._entries and (self._entries[0].root, self._entries[0].main) == (root, main):
            return

        entry = _Entry(root, main, self._clock())
        self._entries = [entry] + [e for e in self._entries if e.root != entry.root]
        self._save()

    def remove(self, main_root: str | Path) -> None:
        """Take a repository, with its worktrees, off the list."""
        main = canonical_path(main_root)
        kept = [e for e in self._entries if e.main != main]

        if len(kept) != len(self._entries):
            self._entries = kept
            self._save()

    def clear(self) -> None:
        if self._entries:
            self._entries = []
            self._save()

    # ---- internals -------------------------------------------------------------

    def _save(self) -> None:
        mains = set(self.repositories())
        self._entries = [e for e in self._entries if e.main in mains]

        self._settings.recent_repos = [
            {"root": str(e.root), "main": str(e.main), "opened": e.opened}
            for e in self._entries]

        self.changed.emit()

    def _load(self, settings: AppSettings) -> list[_Entry]:
        entries: list[_Entry] = []
        seen: set[Path] = set()

        for raw in settings.recent_repos:
            entry = _parse(raw)

            if entry is None:
                log.warning("Dropping a malformed recent repository: %.80r", raw)
            elif entry.root not in seen:
                seen.add(entry.root)
                entries.append(entry)

        mains = set(tuple(dict.fromkeys(e.main for e in entries))[:self.LIMIT])
        return [e for e in entries if e.main in mains]


def _parse(raw: Any) -> _Entry | None:
    if not isinstance(raw, dict):
        return None

    root, main, opened = raw.get("root"), raw.get("main"), raw.get("opened")

    if not (isinstance(root, str) and root and isinstance(main, str) and main
            and isinstance(opened, (int, float)) and not isinstance(opened, bool)):
        return None

    return _Entry(Path(root), Path(main), float(opened))
