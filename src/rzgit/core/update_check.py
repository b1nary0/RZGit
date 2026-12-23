"""Whether the running RZGit is the newest version (ARCHITECTURE §11, RZG-182).

One for the app, made by ``app.py`` only (screenshots and tests have none), and shared
by every window's status bar. ``start()`` checks at once; each check runs on a
``BackgroundWorker`` of its own (§4.1) and ends in ``changed``. The next one is an hour
after it ends (RZG-185), sooner if ``check()`` is called: the badge's click, and a fetch,
pull or push that succeeds in any window (the SSH agent may only now hold the key). A
``check()`` while one runs follows it, so it always gets a check that starts after it.

**A check:** find RZGit's own checkout, the git work tree whose
``src/rzgit/__init__.py`` is the module running; fetch ``main`` from its ``origin``
(``Repo.fetch_quietly``: never a prompt, at most ``FETCH_TIMEOUT``); read
``__version__`` from ``origin/main``; compare it with the running version, as numbers
(0.10.0 is newer than 0.9.0). The running version is the one imported at start, not
the checkout's file, which may have moved since.

**The answer** (``UpdateState``): NEWEST when the running version is the same or newer
(newer: bumped and not pushed yet, ``ahead``); BEHIND when ``origin/main`` has a newer
one; UNKNOWN when there's no answer yet, or the check failed: the fetch failed (no
network, no key in the SSH agent yet), or a version can't be read. Its ``reason`` says
which, in a line, and ``next_check`` when the timer checks again. A failed check drops an
earlier answer: the icon shows only what was just confirmed. INSTALLED when RZGit isn't
run from a git checkout: that can never answer, so it isn't checked again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
import re

from PySide6.QtCore import QObject, QTimer, Signal

from rzgit.core.background_worker import BackgroundWorker
from rzgit.git.repo import GitError, Repo, StopHandle

CHECK_INTERVAL_MS = 60 * 60 * 1000  # an hour (RZG-185)
FETCH_TIMEOUT = 60.0  # s: a fetch that takes longer is stopped (no answer)
REMOTE, BRANCH = "origin", "main"
VERSION_FILE = "src/rzgit/__init__.py"  # where __version__ is, from the checkout's top

_VERSION = re.compile(r'^__version__ = "([^"\n]+)"', re.MULTILINE)


class Status(StrEnum):
    NEWEST = "newest"  # the running version is the same as origin/main's, or newer
    BEHIND = "behind"  # origin/main has a newer one
    UNKNOWN = "unknown"  # no answer, yet or from the last check
    INSTALLED = "installed"  # not run from a git checkout: never an answer (RZG-185)


@dataclass(frozen=True)
class UpdateState:
    status: Status = Status.UNKNOWN
    running: str = ""  # the running version
    latest: str | None = None  # origin/main's, once read
    checked: datetime | None = None  # when the last check ended
    reason: str = ""  # why there's no answer, in a line (UNKNOWN, INSTALLED)
    next_check: datetime | None = None  # when the timer checks again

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


def short_reason(exc: Exception) -> str:
    """A failed check's error in a line: its first, as git's first line names the
    cause (``Permission denied (publickey).``); the rest is advice."""
    lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
    return lines[0] if lines else type(exc).__name__


def read_latest(module: Path, stop: StopHandle, timeout: float = FETCH_TIMEOUT) -> str | None:
    """The worker side of a check: origin/main's version in the checkout ``module``
    (the running ``rzgit/__init__.py``) is in, after fetching main; None if ``module``
    isn't that checkout's VERSION_FILE (an installed copy, in a git work tree or not).
    Raises GitError: the fetch failed, or origin/main sets no version."""
    try:
        repo = Repo(module.parent)
    except GitError:  # not in a git work tree
        return None

    if (repo.root / VERSION_FILE).resolve() != module.resolve():
        return None

    try:
        repo.fetch_quietly(REMOTE, BRANCH, stop=stop, timeout=timeout)
    except GitError as exc:
        raise GitError(f"fetching {REMOTE}/{BRANCH} failed: {short_reason(exc)}",
                       exc.returncode) from exc

    version = version_in(repo.file_at(f"{REMOTE}/{BRANCH}", VERSION_FILE))

    if version is None:
        raise GitError(f"{REMOTE}/{BRANCH}'s {VERSION_FILE} sets no __version__")

    return version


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
        self._again = False  # check() was called while one ran: another follows it
        self._stopped = False  # after shutdown()
        self._timer = QTimer(self)  # the next check, started as each one ends
        self._timer.setSingleShot(True)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.check)

    @property
    def state(self) -> UpdateState:
        return self._state

    def start(self) -> None:
        """Check now; each check starts the timer for the next as it ends."""
        self.check()

    def check(self) -> None:
        """Check in the background now; while one runs, once it ends. Never for an
        installed copy, nor after ``shutdown()``."""
        if self._stopped or self._state.status is Status.INSTALLED:
            return

        if self._stop is not None:
            self._again = True
            return

        self._timer.stop()
        stop = self._stop = StopHandle()
        module, timeout = self._module, self._timeout
        self._worker.start(lambda: read_latest(module, stop, timeout), self._on_read,
                           failed=self._on_failed)

    def shutdown(self) -> None:
        """Stop the running check and the timer (on quit). Nothing is emitted after it."""
        self._stopped = True
        self._timer.stop()

        if self._stop is not None:
            self._stop.kill()

        self._worker.shutdown()
        self._stop = None

    def _on_read(self, latest: str | None) -> None:
        if latest is None:
            self._finish(Status.INSTALLED, None, "RZGit isn't run from a git checkout")
            return

        status = compare(self._running, latest)
        reason = (f"{self._running} or {REMOTE}/{BRANCH}'s {latest} isn't a version"
                  if status is Status.UNKNOWN else "")
        self._finish(status, latest, reason)

    def _on_failed(self, exc: Exception) -> None:
        self._finish(Status.UNKNOWN, None, short_reason(exc))

    def _finish(self, status: Status, latest: str | None, reason: str) -> None:
        self._stop = None
        now = datetime.now()
        next_check = None

        if status is not Status.INSTALLED:
            self._timer.start()
            next_check = now + timedelta(milliseconds=self._timer.interval())

        self._state = UpdateState(status=status, running=self._running, latest=latest,
                                  checked=now, reason=reason, next_check=next_check)
        self.changed.emit(self._state)

        if self._again:
            self._again = False
            self.check()  # nothing for an installed copy
