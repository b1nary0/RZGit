"""What the user has selected, shared by every panel (spec §4.2).

Panels talk to each other through Selection instead of holding references to
one another: History sets the commit, and whatever shows a commit listens.
Selected files follow the status (§4.2), so the Unstaged and Staged panels
need not know each other.

**One publish per user action:** a file list calls ``select()`` once per mouse or
key event, after it. On a click Qt moves the current row before the selection,
and publishing in between would send a state that was never true.

**Selected files follow the status.** Selection hears ``status_changed`` before any
panel (it is made first). Each selected row stays if the new status has it;
else moves to its follow target (``follow(paths, source)``, which Stage and
Unstage call; the target waits for a status that has the row, and ``select()``
cancels it); else moves to the same path in the other source (staged or
unstaged outside the app); else is dropped.

**The selected commit** is None for the Uncommitted changes row, where it starts.
Selecting another commit keeps only the rows that belong to it (the panels of
the others are collapsed, so nothing acts on rows the user can't see). A selected
stash follows ``stashes_changed``: it is replaced by the stash with the same sha
(its ``stash@{n}`` may have moved), or cleared if it's gone. A selected commit that
leaves the history (amend, reset, rebase) is cleared; one selected in History's
filter, older than the loaded pages, stays until it has been loaded once. That
rule is ``CommitPresence``, which a commit window's title uses too.

**A pinned selection** (a commit window's, spec §8.1, RZG-170) has one commit for
good: setting another, the history and the stashes never change it. Its files are
selected as usual.

**A pinned file** (a diff window's, spec §8.1, RZG-183) is the one file for good: the
panels' ``select`` and ``clear`` don't change it. A status moves it to its other side
(unstaged, staged) as it moves a selected file, and when the file has no row on either
side it stays as it was, so the Diff says there are no changes.
"""

from __future__ import annotations

from collections.abc import Container, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

from rzgit.core.commit_index import index_of
from rzgit.git.git_models import Commit, FileStatus, Stash

if TYPE_CHECKING:  # repo_session imports FileSelection from here
    from rzgit.core.repo_session import RepoSession


class FileSource(StrEnum):
    """Which version of a file is selected."""

    WORKTREE = "worktree"
    INDEX = "index"
    COMMIT = "commit"


@dataclass(frozen=True)
class FileSelection:
    path: str
    source: FileSource
    commit: str | None = None  # set only when source is COMMIT

    def __post_init__(self) -> None:
        if (self.source is FileSource.COMMIT) != (self.commit is not None):
            raise ValueError("commit must be set when, and only when, source is COMMIT")


def has_row(status: FileStatus, source: FileSource) -> bool:
    """Whether the file panels show ``status`` as a row of ``source``: a worktree
    row for an unstaged or untracked file, an index row for a staged one. Top to
    bottom, the worktree rows come first, each in the status's order."""
    if source is FileSource.INDEX:
        return status.is_staged

    return source is FileSource.WORKTREE and (status.is_untracked or status.has_unstaged)


def rows_for(changes: Iterable[FileStatus], source: FileSource) -> list[tuple[FileStatus, str]]:
    """The rows a file list of ``source`` shows for ``changes``, as ``(status, code)``:
    those ``has_row`` gives, and for a commit every change (coded like staged ones).
    ``code`` picks the row's label and colour: "?" for an untracked file."""
    if source is FileSource.COMMIT:
        return [(f, f.index) for f in changes]
    if source is FileSource.INDEX:
        return [(f, f.index) for f in changes if has_row(f, source)]

    return [(f, "?" if f.is_untracked else f.worktree) for f in changes if has_row(f, source)]


class CommitPresence:
    """Whether a selected commit is still in the history (spec §4.2, §8.1).

    A commit the history had and no longer has is gone (amend, reset, rebase). One
    selected in History's filter (RZG-88) may be older than the loaded pages: it
    isn't gone until it has been loaded once. Selection and the commit window's
    title use it. A stash isn't in the history: its owner checks the stashes."""

    def __init__(self, commit: Commit, history: Container[str] = ()):
        """``history``: the shas of the one shown when ``commit`` was selected (a
        ``CommitIndex``, so nothing walks the history)."""
        self.commit = commit
        self._loaded = commit.sha in history

    def gone(self, history: Container[str]) -> bool:
        """Whether the commit is gone, now that the history's shas are ``history``."""
        if self.commit.sha in history:
            self._loaded = True
            return False

        return self._loaded


def other_source(source: FileSource) -> FileSource:
    """Staged for unstaged and back (a commit's files have no other side)."""
    return {FileSource.WORKTREE: FileSource.INDEX,
            FileSource.INDEX: FileSource.WORKTREE}.get(source, source)


class Selection(QObject):
    commit_changed = Signal(object)  # Commit | None
    file_changed = Signal(object)  # FileSelection | None: the current row, what Diff shows
    files_changed = Signal(object)  # tuple[FileSelection, ...]: every selected row

    def __init__(self, session: RepoSession, parent: QObject | None = None, *,
                 pinned: Commit | None = None, pinned_file: FileSelection | None = None):
        """``pinned``: the one commit this selection has, for good. ``pinned_file``
        (a diff window's, RZG-183): the one file, for good: it moves to its other side
        with its changes, as a selected file does, and stays when it has none."""
        super().__init__(parent)
        self._commit: Commit | None = pinned
        self._pinned = pinned is not None
        self._pinned_file = pinned_file is not None
        self._presence: CommitPresence | None = None  # the selected commit's, not a stash's
        self._session = session
        self._history: tuple[Commit, ...] = ()  # the last history_changed's
        self._file: FileSelection | None = pinned_file
        self._files: tuple[FileSelection, ...] = (pinned_file,) if pinned_file else ()
        # Paths that Stage or Unstage is moving, and where to (see follow).
        self._follow: dict[str, FileSource] = {}
        session.repo_changed.connect(self._on_repo_changed)
        # Before any panel connects: they render what this decides.
        session.status_changed.connect(self._on_status)
        session.history_changed.connect(self._on_history)
        session.stashes_changed.connect(self._on_stashes)

    @property
    def commit(self) -> Commit | None:
        return self._commit

    @commit.setter
    def commit(self, commit: Commit | None) -> None:
        """The commit selected in History, or the Stash selected in the Stash
        panel; None for Uncommitted changes (§4.2).
        Only the selected files that belong to it are kept: its own, or the
        worktree and index rows for Uncommitted changes."""
        if commit == self._commit or self._pinned:
            return

        sha = commit.sha if commit is not None else None

        def kept(f: FileSelection | None) -> bool:
            return f is not None and f.commit == sha

        self._commit = commit
        history = index_of(self._history, self._session.history_index)
        self._presence = (CommitPresence(commit, history)
                          if commit is not None and not isinstance(commit, Stash) else None)
        self.files = tuple(f for f in self._files if kept(f))

        if self._file is not None and not kept(self._file):
            self.file = None

        self.commit_changed.emit(commit)

    @property
    def pinned(self) -> bool:
        """The commit never changes (a commit window's)."""
        return self._pinned

    @property
    def file(self) -> FileSelection | None:
        return self._file

    @file.setter
    def file(self, file: FileSelection | None) -> None:
        if file == self._file:
            return

        self._file = file
        self.file_changed.emit(file)

    @property
    def files(self) -> tuple[FileSelection, ...]:
        """Every selected file, in list order; what the stage actions act on."""
        return self._files

    @files.setter
    def files(self, files: tuple[FileSelection, ...]) -> None:
        files = tuple(files)

        if files == self._files:
            return

        self._files = files
        self.files_changed.emit(files)

    def select(self, files: Iterable[FileSelection], current: FileSelection | None) -> None:
        """The user selected ``files``, ``current`` among them: what file panels call.
        Cancels any follow (the user chose). A pinned file stays."""
        if self._pinned_file:
            return

        self._follow.clear()
        self.files = tuple(files)
        self.file = current

    def follow(self, paths: Iterable[str], source: FileSource) -> None:
        """``paths`` are being moved to ``source`` (Stage, Unstage): once a status
        has their rows there, those rows are selected instead of the old ones."""
        self._follow.update(dict.fromkeys(paths, source))

    def clear(self) -> None:
        if self._pinned_file:
            return  # its window closes instead (another repository)

        self._follow.clear()
        self.commit = None
        self.files = ()
        self.file = None

    def _on_repo_changed(self, _repo: object) -> None:
        self.clear()

    def _on_history(self, history: tuple[Commit, ...]) -> None:
        """A selected commit the history had and no longer has is gone (amend,
        reset, rebase): back to Uncommitted changes. One that was never loaded (from
        History's filter) stays. A stash isn't in the history."""
        self._history = history

        if self._presence is not None and self._presence.gone(
                index_of(history, self._session.history_index)):
            self.commit = None

    def _on_stashes(self, stashes: tuple[Stash, ...]) -> None:
        """The selected stash, as the new list has it (its stash@{n} may have
        moved); back to Uncommitted changes if it's gone (popped, dropped)."""
        if isinstance(self._commit, Stash):
            sha = self._commit.sha
            self.commit = next((s for s in stashes if s.sha == sha), None)

    def _on_status(self, status: tuple[FileStatus, ...]) -> None:
        """Each selected file stays, moves where it was sent, moves to the same
        path's other side (changed outside the app), or is dropped."""
        if not self._files and self._file is None:
            return

        files = {f.path: (i, f) for i, f in enumerate(status)}  # only the selected are looked up
        arrived: set[str] = set()

        def shown(f: FileSelection) -> bool:
            """Whether the new status has ``f``'s row."""
            found = files.get(f.path)
            return found is not None and has_row(found[1], f.source)

        def order(f: FileSelection) -> tuple[int, int]:
            """``f``'s place in the panels (``has_row``): the worktree rows, then the
            index rows; a commit's row first, as it isn't in the status."""
            if f.source is FileSource.COMMIT:
                return (-1, 0)

            return (f.source is FileSource.INDEX, files[f.path][0])

        def place(f: FileSelection) -> FileSelection | None:
            if f.source is FileSource.COMMIT:
                return f

            target = self._follow.get(f.path)

            if target is not None and shown(moved := FileSelection(f.path, target)):
                arrived.add(f.path)
                return moved

            if shown(f):
                return f

            other = FileSelection(f.path, other_source(f.source))
            return other if shown(other) else None

        if self._pinned_file:  # it moves with its changes, and stays with none
            assert self._file is not None  # pinned
            pinned = place(self._file) or self._file
            self.files, self.file = (pinned,), pinned
            return

        placed = {p for f in self._files if (p := place(f)) is not None}
        current = place(self._file) if self._file is not None else None

        for path in arrived:
            del self._follow[path]

        self.files = tuple(sorted(placed, key=order))
        self.file = current
