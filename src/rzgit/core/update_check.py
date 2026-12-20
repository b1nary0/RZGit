"""Whether the running RZGit is the newest version (ARCHITECTURE §11, RZG-182).

One for the app, made by ``app.py`` only (screenshots and tests have none), and shared
by every window's status bar. ``start()`` checks at once, then every 6 hours; each
check runs on a ``BackgroundWorker`` of its own (§4.1) and ends in ``changed``.

**A check:** find RZGit's own checkout, the git work tree whose
``src/rzgit/__init__.py`` is the module running; fetch ``main`` from its ``origin``
(``Repo.fetch_quietly``: never a prompt, at most ``FETCH_TIMEOUT``); read
``__version__`` from ``origin/main``; compare it with the running version, as numbers
(0.10.0 is newer than 0.9.0). The running version is the one imported at start, not
the checkout's file, which may have moved since.

**The answer** (``UpdateState``): NEWEST when the running version is the same or newer
(newer: bumped and not pushed yet, ``ahead``); BEHIND when ``origin/main`` has a newer
one; UNKNOWN when there's no answer: RZGit isn't run from a git checkout, the fetch
failed (no network, no credentials an agent can give) or a version can't be read. A
failed check drops an earlier answer: the icon shows only what was just confirmed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
import re

from PySide6.QtCore import QObject, QTimer, Signal

from rzgit.core.background_worker import BackgroundWorker
from rzgit.git.repo import Repo, StopHandle

CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000  # 6 hours
FETCH_TIMEOUT = 60.0  # s: a fetch that takes longer is stopped (no answer)
REMOTE, BRANCH = "origin", "main"
VERSION_FILE = "src/rzgit/__init__.py"  # where __version__ is, from the checkout's top

_VERSION = re.compile(r'^__version__ = "([^"\n]+)"', re.MULTILINE)


class Status(StrEnum):
    NEWEST = "newest"  # the running version is the same as origin/main's, or newer
    BEHIND = "behind"  # origin/main has a newer one
    UNKNOWN = "unknown"  # no answer


@dataclass(frozen=True)
class UpdateState:
    status: Status = Status.UNKNOWN
    running: str = ""  # the running version
    latest: str | None = None  # origin/main's, once read
    checked: datetime | None = None  # when the last check ended

    @property
    def ahead(self) -> bool:
        """The running version is newer than origin/main's (bumped, not pushed yet)."""
        running, latest = version_key(self.running), version_key(self.latest or "")
        return running is not None and latest is not None and running > latest


def version_key(text: str) -> tuple[int, ...] | None:
    """``"0.10.2"`` as ``(0, 10, 2)``, to compare as numbers; None if it isn't
    numbers and dots."""
    parts = text.strip().split(".")
    return tuple(int(p) for p in parts) if all(p.isdigit() for p in parts) else None


def version_in(source: str) -> str | None:
    """The ``__version__ = "…"`` that ``source`` (an ``__init__.py``) sets, or None."""
    match = _VERSION.search(source)
    return match.group(1) if match else None


def compare(running: str, latest: str) -> Status:
    """``running`` against ``latest``: NEWEST if the same or newer, BEHIND if older,
    UNKNOWN if either isn't a version."""
    ours, theirs = version_key(running), version_key(latest)

    if ours is None or theirs is None:
        return Status.UNKNOWN

    return Status.NEWEST if ours >= theirs else Status.BEHIND


def read_latest(module: Path, stop: StopHandle, timeout: float = FETCH_TIMEOUT) -> str | None:
    """The worker side of a check: origin/main's version in the checkout ``module``
    (the running ``rzgit/__init__.py``) is in, after fetching main; None if ``module``
    isn't that checkout's VERSION_FILE (an installed copy). Raises GitError."""
    repo = Repo(module.parent)

    if (repo.root / VERSION_FILE).resolve() != module.resolve():
        return None

    repo.fetch_quietly(REMOTE, BRANCH, stop=stop, timeout=timeout)
    return version_in(repo.file_at(f"{REMOTE}/{BRANCH}", VERSION_FILE))


class UpdateCheck(QObject):
    changed = Signal(object)  # UpdateState, after each check

    def __init__(self, running: str, module: Path, parent: QObject | None = None, *,
                 interval_ms: int = CHECK_INTERVAL_MS, timeout: float = FETCH_TIMEOUT):
        """``running``: the version running; ``module``: the running
        ``rzgit/__init__.py`` (``rzgit.__file__``). Nothing runs until ``start()``."""
        super().__init__(parent)
        self._running, self._module, self._timeout = running, module, timeout
        self._state = UpdateState(running=running)
        self._worker = BackgroundWorker(self, name="update check")
        self._stop: StopHandle | None = None  # the running check's
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.check)

    @property
    def state(self) -> UpdateState:
        return self._state

    def start(self) -> None:
        """Check now, then every interval."""
        self._timer.start()
        self.check()

    def check(self) -> None:
        """Check in the background, unless a check is running."""
        if self._stop is not None:
            return

        stop = self._stop = StopHandle()
        module, timeout = self._module, self._timeout
        self._worker.start(lambda: read_latest(module, stop, timeout), self._on_read,
                           failed=lambda _exc: self._on_read(None))

    def shutdown(self) -> None:
        """Stop the running check and the timer (on quit). Nothing is emitted after it."""
        self._timer.stop()

        if self._stop is not None:
            self._stop.kill()

        self._worker.shutdown()
        self._stop = None

    def _on_read(self, latest: str | None) -> None:
        self._stop = None
        status = Status.UNKNOWN if latest is None else compare(self._running, latest)
        self._state = UpdateState(status, self._running, latest, datetime.now())
        self.changed.emit(self._state)
