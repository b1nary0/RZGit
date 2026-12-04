"""Keeps the session up to date with changes on disk (spec §4.3).

RepoWatcher watches the git dir, its refs and the working tree's folders git
doesn't ignore, and turns what changed into one ``session.refresh(parts)``
per burst. Changes the app's own commands make are left to them. QtCore only.
"""

from __future__ import annotations

import errno
import logging
import os
import time
from collections.abc import Callable
from typing import Any, TypeVar
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QThreadPool, QTimer, Signal

from rzgit.core.git_commands import CommandKind, GitCommand
from rzgit.core.inotify_watcher import InotifyEvent, InotifyWatcher
from rzgit.core.repo_session import Refresh, RepoSession
from rzgit.git.repo import GitError, Repo

log = logging.getLogger(__name__)

R = TypeVar("R")  # a background task's result
# What a task sends back: its generation, its done, and its result or error.
_TaskDone = tuple[int, Callable[[Any], None], object, Exception | None]

# refs/stash is rewritten by every stash change, dropping an older one too.
REF_PARTS = Refresh.HEAD | Refresh.BRANCHES | Refresh.HISTORY | Refresh.STASHES | Refresh.COUNT
_REF_FILES = frozenset({"HEAD", "packed-refs"})  # in the git dir or the common dir
# What a change under refs/ reloads, by its namespace (spec §4.3, RZG-154). One not
# listed may move what HEAD reaches, so it reloads all of REF_PARTS.
_REF_NAMESPACES = {
    "heads": REF_PARTS,
    "remotes": Refresh.BRANCHES | Refresh.REFS,  # upstream counts, remote labels
    "tags": Refresh.REFS,
    "stash": Refresh.STASHES,
    "prefetch": Refresh(0),  # git maintenance's copies of the remotes: never shown
}
# Change what HEAD reaches without moving it: the count and --merged are walked again.
_RECOUNT_REFS = frozenset({"replace"})
# Written by a fetch or a push, whose own refresh covers them when it ends (§4.1).
_NETWORK_REFS = frozenset({"remotes", "tags"})
_WRITES_WORKTREE = frozenset({CommandKind.DISCARD, CommandKind.DISCARD_LINES})
_MAX_IGNORED = 10_000  # ignored names remembered at most (RZG-157)


@dataclass(frozen=True)
class _WatchSet:
    """What to watch, as a build job found it."""

    git_dir: str
    common_dir: str
    git_folders: tuple[str, ...]  # absolute: the git dir, the common dir, refs/**
    worktree: tuple[str, ...] | None  # relative ("" is the root); None: over the cap
    known: frozenset[str]  # relative files and folders git doesn't ignore


@dataclass(frozen=True)
class _CheckResult:
    kept: frozenset[str]  # new names git doesn't ignore
    folders: tuple[str, ...]  # new folders git doesn't ignore, with their subfolders
    watch_set: _WatchSet | None  # rebuilt, if asked
    ignored: frozenset[str] = frozenset()  # names and new folders git ignores (RZG-157)


class _FolderTree:
    """The watched working tree folders (relative; "" is the root), indexed by
    parent so that a folder's subtree is found in its own size (RZG-133). A folder
    whose parent isn't watched is still linked to it, through the parent's own
    parents: the links reach every watched folder from the root."""

    def __init__(self) -> None:
        self._folders: set[str] = set()
        self._children: dict[str, set[str]] = {}  # linked folder → its linked children

    def __len__(self) -> int:
        return len(self._folders)

    def __contains__(self, rel: object) -> bool:
        return rel in self._folders

    def __iter__(self):
        return iter(self._folders)

    def add(self, rel: str) -> None:
        self._folders.add(rel)
        child = rel

        while child:  # link it, and any parents not linked yet
            kids = self._children.setdefault(_parent(child), set())

            if child in kids:
                break

            kids.add(child)
            child = _parent(child)

    def discard(self, rel: str) -> None:
        """Stop watching one folder; the ones under it stay."""
        self._folders.discard(rel)
        self._unlink(rel)

    def discard_tree(self, rel: str) -> list[str]:
        """Stop watching ``rel`` and every folder under it; those that were watched."""
        gone: list[str] = []
        stack = [rel]

        while stack:
            folder = stack.pop()
            stack += self._children.pop(folder, ())

            if folder in self._folders:
                self._folders.remove(folder)
                gone.append(folder)

        self._unlink(rel)
        return gone

    def clear(self) -> None:
        self._folders.clear()
        self._children.clear()

    def _unlink(self, rel: str) -> None:
        """Drop the links no watched folder needs any more, from ``rel`` up."""
        while rel and rel not in self._folders and not self._children.get(rel):
            self._children.pop(rel, None)
            parent = _parent(rel)
            kids = self._children.get(parent)

            if kids is not None:
                kids.discard(rel)

            rel = parent


def _parent(rel: str) -> str:
    return rel.rpartition("/")[0]


class _Relay(QObject):
    done = Signal(object)  # (generation, callback, result, error)


class RepoWatcher(QObject):
    def __init__(self, session: RepoSession, parent: QObject | None = None, *,
                 delay_ms: int = 300, max_delay_ms: int = 2000,
                 max_folders: int = 10_000, poll_ms: int = 3000):
        super().__init__(parent)
        self._session = session
        self._delay_ms = delay_ms
        self._max_delay_ms = max_delay_ms
        self._max_folders = max_folders
        self._inotify = InotifyWatcher(self)
        self._inotify.events_read.connect(self._on_events)
        self._inotify.overflowed.connect(self._on_overflow)
        self._repo: Repo | None = None
        self._generation = 0  # bumped per repository; older task results are dropped
        self._root = ""
        self._git_dir = ""
        self._common_dir = ""
        self._refs = ""
        self._git_folders: set[str] = set()  # absolute
        self._worktree = _FolderTree()  # relative folders watched
        self._known: set[str] = set()
        # Names check-ignore found ignored: not checked again until a rule may have
        # changed (RZG-157).
        self._ignored: set[str] = set()
        self._ignored_clears = 0  # a check's ignored names are kept only if none came since
        self._polling = False
        self._active = False
        self._was_active = False
        # The change being collected.
        self._parts = Refresh(0)
        self._recount = False  # a replace ref or shallow changed (RZG-154)
        self._unknown: set[str] = set()  # names to check with check-ignore
        self._new_folders: set[str] = set()
        self._rebuild = False
        self._first_change = 0.0
        self._network = False  # a fetch or push runs: its ref changes are its own
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._flush)
        self._poll = QTimer(self)
        self._poll.setInterval(poll_ms)
        self._poll.timeout.connect(lambda: self._session.refresh(Refresh.STATUS))
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._relay = _Relay()  # no parent, like the session's
        self._relay.done.connect(self._on_task_done)
        self._tasks = 0  # queued or running
        self._flush_waiting = False  # the timer fired while a task ran
        session.repo_changed.connect(self._on_repo_changed)
        session.command_finished.connect(self._on_command_finished)
        session.network_changed.connect(self._on_network_changed)

        if session.repo is not None:
            self._on_repo_changed(session.repo)

    # ---- state ---------------------------------------------------------------

    @property
    def busy(self) -> bool:
        """A change waits to be sent, or a background task runs."""
        return self._timer.isActive() or self._tasks > 0

    @property
    def polling(self) -> bool:
        """Over the cap: the working tree isn't watched, its status is polled."""
        return self._polling

    @property
    def folder_count(self) -> int:
        return len(self._worktree)

    def set_active(self, active: bool) -> None:
        """The window became active or inactive. Becoming active again
        refreshes everything, catching whatever the watcher missed."""
        if active and self._was_active and not self._active:
            self._session.refresh(Refresh.ALL)

        self._was_active |= active
        self._active = active
        self._update_poll()

    def shutdown(self) -> None:
        self._generation += 1
        self._timer.stop()
        self._poll.stop()
        self._inotify.close()
        self._pool.waitForDone()

    # ---- the watch set ---------------------------------------------------------

    def _on_repo_changed(self, repo: Repo | None) -> None:
        self._generation += 1
        self._inotify.clear()
        self._repo = repo
        self._git_folders.clear()
        self._worktree.clear()
        self._known.clear()
        self._forget_ignored()
        self._parts = Refresh(0)
        self._recount = False
        self._unknown.clear()
        self._new_folders.clear()
        self._rebuild = False
        self._flush_waiting = False
        self._timer.stop()
        self._set_polling(False)

        if repo is None or not self._inotify.available:
            return

        self._root = str(repo.root)
        max_folders = self._max_folders
        self._start_task(lambda: _build(repo, max_folders), self._apply_watch_set)

    def _apply_watch_set(self, ws: _WatchSet) -> None:
        self._git_dir, self._common_dir = ws.git_dir, ws.common_dir
        self._refs = os.path.join(ws.common_dir, "refs")

        for folder in self._git_folders - set(ws.git_folders):
            self._inotify.remove(folder)

        self._git_folders = {f for f in ws.git_folders if self._inotify.add(f)}
        self._known = set(ws.known)
        self._forget_ignored()  # built afresh: a .gitignore may have changed
        wanted = set(ws.worktree or ())

        for rel in [r for r in self._worktree if r not in wanted]:
            self._inotify.remove(self._abs(rel))
            self._worktree.discard(rel)

        if ws.worktree is None:
            self._over_cap()
            return

        self._set_polling(False)

        for rel in sorted(wanted.difference(self._worktree)):
            if not self._watch(rel):
                return

    def _watch(self, rel: str) -> bool:
        """Watch a working tree folder. False once over the cap."""
        if self._polling or len(self._worktree) >= self._max_folders:
            self._over_cap()
            return False

        if self._inotify.add(self._abs(rel)):
            self._worktree.add(rel)
        elif self._inotify.last_error == errno.ENOSPC:  # out of inotify watches
            self._over_cap()
            return False

        return True

    def _unwatch_tree(self, rel: str) -> None:
        for folder in self._worktree.discard_tree(rel):  # in its own size (RZG-133)
            self._inotify.remove(self._abs(folder))

    def _over_cap(self) -> None:
        for rel in self._worktree:
            self._inotify.remove(self._abs(rel))

        self._worktree.clear()
        self._set_polling(True)

    def _set_polling(self, polling: bool) -> None:
        self._polling = polling
        self._update_poll()

    def _update_poll(self) -> None:
        if self._polling and self._active and self._repo is not None:
            if not self._poll.isActive():
                self._poll.start()
        else:
            self._poll.stop()

    def _abs(self, rel: str) -> str:
        return os.path.join(self._root, rel) if rel else self._root

    def _rel(self, folder: str) -> str | None:
        if folder == self._root:
            return ""
        if folder.startswith(self._root + "/"):
            return folder[len(self._root) + 1:]

        return None

    # ---- events ----------------------------------------------------------------

    def _on_command_finished(self, _command: GitCommand, _ok: bool) -> None:
        # Its changes are in the kernel's queue by now: read them while the
        # command still counts as in flight, so they are dropped as its own.
        self._inotify.read_now()

    def _on_network_changed(self, command: object) -> None:
        if command is None:
            # Its ref changes waiting in the kernel are its own too: read them first.
            self._inotify.read_now()

        self._network = command is not None

    def _on_overflow(self) -> None:
        self._rebuild = True
        self._parts |= Refresh.ALL
        self._schedule()

    def _on_events(self, events: tuple[InotifyEvent, ...]) -> None:
        if self._repo is None:
            return

        in_flight = self._session.commands_in_flight
        own_paths = {p for c in in_flight if c.kind in _WRITES_WORKTREE for p in c.paths}
        changed = False

        for event in events:
            if not event.name:
                continue  # the folder itself: its parent reports it

            if event.folder in self._git_folders:
                changed |= self._on_git_event(event, bool(in_flight))
            else:
                changed |= self._on_worktree_event(event, own_paths)

        if changed:
            self._schedule()

    def _on_git_event(self, event: InotifyEvent, own: bool) -> bool:
        name, folder = event.name, event.folder
        recount = False

        if folder == self._refs or folder.startswith(self._refs + "/"):
            path = os.path.join(folder, name)

            if event.is_dir and event.appeared:
                self._watch_refs(path)

            namespace = path[len(self._refs) + 1:].partition("/")[0]

            if self._network and namespace in _NETWORK_REFS:
                return False

            parts = _REF_NAMESPACES.get(namespace, REF_PARTS)
            recount = namespace in _RECOUNT_REFS
        elif name == "index":
            parts = Refresh.STATUS
            self._forget_ignored()  # `git add -f` may have made an ignored file tracked
        elif name in _REF_FILES:
            parts = REF_PARTS
        elif name == "shallow":  # a shallow clone deepened: grafts change what HEAD reaches
            parts, recount = REF_PARTS, True
        elif name == "config":  # remotes and upstreams (spec §4.3)
            parts = Refresh.BRANCHES | Refresh.REMOTES
            self._forget_ignored()  # core.excludesFile may have changed
        else:
            return False  # locks, logs, FETCH_HEAD, objects/…

        if name.endswith(".lock") or own or not parts:
            return False

        self._parts |= parts
        self._recount |= recount
        return True

    def _watch_refs(self, path: str) -> None:
        for folder, _dirs, _files in os.walk(path):
            if self._inotify.add(folder):
                self._git_folders.add(folder)

    def _on_worktree_event(self, event: InotifyEvent, own_paths: set[str]) -> bool:
        base = self._rel(event.folder)

        if base is None:
            return False

        name = event.name

        if base == "" and name == ".git":
            return False

        rel = f"{base}/{name}" if base else name

        if rel in own_paths:
            return False

        if event.is_dir:
            if event.vanished:
                if rel not in self._worktree and rel not in self._known:
                    return False  # it was ignored

                self._unwatch_tree(rel)
                self._parts |= Refresh.STATUS
                return True

            if event.appeared:
                if rel in self._ignored:
                    return False  # found ignored before (RZG-157)

                self._new_folders.add(rel)
                return True

            return False

        if name == ".gitignore":
            self._rebuild = True
        elif rel in self._ignored:
            return False  # found ignored before: no task, no check-ignore (RZG-157)

        if rel in self._known:
            self._parts |= Refresh.STATUS
        else:
            self._unknown.add(rel)

        return True

    # ---- sending one refresh per burst ------------------------------------------

    def _schedule(self) -> None:
        now = time.monotonic()

        if not self._timer.isActive():
            self._first_change = now

        left = self._max_delay_ms - (now - self._first_change) * 1000
        self._timer.start(int(max(0, min(self._delay_ms, left))))

    def _flush(self) -> None:
        if self._tasks:
            self._flush_waiting = True  # sent when the task is done
            return

        parts, self._parts = self._parts, Refresh(0)
        recount, self._recount = self._recount, False
        unknown, self._unknown = tuple(sorted(self._unknown)), set()
        new, self._new_folders = tuple(sorted(self._new_folders)), set()
        rebuild, self._rebuild = self._rebuild, False

        if not (unknown or new or rebuild):
            if parts:
                self._session.refresh(parts, recount=recount)

            return

        repo, max_folders, clears = self._repo, self._max_folders, self._ignored_clears
        self._start_task(lambda: _check(repo, unknown, new, rebuild, max_folders),
                         lambda result: self._apply_check(result, parts, recount, clears))

    def _forget_ignored(self) -> None:
        """Check every name again: a rule may have changed (RZG-157)."""
        self._ignored.clear()
        self._ignored_clears += 1

    def _apply_check(self, result: _CheckResult, parts: Refresh, recount: bool = False,
                     clears: int = -1) -> None:
        if result.watch_set is not None:
            self._apply_watch_set(result.watch_set)
        elif not self._polling:
            for rel in result.folders:
                if not self._watch(rel):
                    break

        self._known |= result.kept | set(result.folders)

        if clears == self._ignored_clears:  # no rule changed while it ran
            if len(self._ignored) + len(result.ignored) > _MAX_IGNORED:
                self._ignored.clear()  # endless temp names: start over rather than grow

            self._ignored |= result.ignored

        if result.kept or result.folders or result.watch_set is not None:
            parts |= Refresh.STATUS

        if parts:
            self._session.refresh(parts, recount=recount)

    # ---- background tasks (read-only git, so they can't clash with the session) --

    def _start_task(self, work: Callable[[], R], done: Callable[[R], None]) -> None:
        generation, relay = self._generation, self._relay
        self._tasks += 1

        def run() -> None:
            result: R | None
            error: Exception | None

            try:
                result, error = work(), None
            except (GitError, OSError) as exc:
                result, error = None, exc
            except Exception as exc:  # a bug must not stop live updates for good (spec §4.3)
                log.exception("repo watcher task failed", exc_info=exc)
                result, error = None, exc

            relay.done.emit((generation, done, result, error))

        self._pool.start(run)

    def _on_task_done(self, payload: _TaskDone) -> None:
        generation, done, result, error = payload
        self._tasks -= 1

        if generation == self._generation:
            if error is not None:
                log.warning("repo watcher: %s", error)
                self._session.refresh(Refresh.ALL)  # it can't tell what changed
            else:
                done(result)

        if self._flush_waiting and not self._tasks:
            self._flush_waiting = False
            self._flush()


# ---- the worker side --------------------------------------------------------------


def _build(repo: Repo, max_folders: int) -> _WatchSet:
    git_dir, common_dir = repo.git_dirs()
    git_folders = [str(git_dir), str(common_dir)]
    git_folders += [folder for folder, _dirs, _files in os.walk(common_dir / "refs")]
    files = repo.listed_files()
    folders = {""}

    for path in [*files, *(f + "/x" for f in repo.untracked_folders())]:
        folder = path.rpartition("/")[0]

        while folder and folder not in folders:
            folders.add(folder)
            folder = folder.rpartition("/")[0]

    worktree = tuple(sorted(folders)) if len(folders) <= max_folders else None
    return _WatchSet(git_dir=str(git_dir), common_dir=str(common_dir),
                     git_folders=tuple(dict.fromkeys(git_folders)), worktree=worktree,
                     known=frozenset(files) | frozenset(folders))


def _check(repo: Repo | None, unknown: tuple[str, ...], new: tuple[str, ...],
           rebuild: bool, max_folders: int) -> _CheckResult:
    if repo is None:
        return _CheckResult(frozenset(), (), None)

    ignored = repo.ignored(sorted({*unknown, *new}))
    kept = frozenset(p for p in unknown if p not in ignored)
    # Walk the new folders a level at a time, leaving out ignored ones.
    folders: list[str] = []
    level = [p for p in new if p not in ignored and (repo.root / p).is_dir()]

    while level and len(folders) <= max_folders:
        folders += level
        children = []

        for folder in level:
            children += _subfolders(repo.root, folder)

        skip = repo.ignored(children)
        level = [c for c in children if c not in skip]

    watch_set = _build(repo, max_folders) if rebuild else None
    return _CheckResult(kept, tuple(folders), watch_set, frozenset(ignored))


def _subfolders(root: Path, folder: str) -> list[str]:
    try:
        with os.scandir(root / folder) as entries:
            return [f"{folder}/{e.name}" for e in entries
                    if e.name != ".git" and e.is_dir(follow_symlinks=False)]
    except OSError:
        return []
