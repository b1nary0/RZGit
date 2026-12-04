"""One worker thread and its contract, for the five background workers (spec §4.1,
"Background workers", RZG-127).

The session, NetworkWorker, HistorySearch, RepoWatcher and WorktreeReader each own
one. It owns delivery and ``busy`` only: a job always ends in ``done`` or
``failed`` on the main thread, a dropped job delivers nothing, and ``busy`` can't
stick. Each user keeps its own policy (staleness finer than ``drop()``, cancelling).
QtCore only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QThreadPool, Signal

from rzgit.git.repo import GitError

log = logging.getLogger(__name__)


def error_text(exc: BaseException) -> str:
    """The message a failed job shows: git's own, or "Unexpected error: …" for a bug."""
    return str(exc) if isinstance(exc, GitError) else f"Unexpected error: {exc}"


class _Relay(QObject):
    """Carries what a job sends back to the main thread (queued connections)."""

    item = Signal(int, object, object)  # generation, the user's callback, the value
    ended = Signal(int, object, object)  # generation, done or failed, the result or error


class BackgroundWorker(QObject):
    idle = Signal()  # the last queued or running job ended

    def __init__(self, parent: QObject | None = None, *, name: str = "background worker",
                 expected: tuple[type[Exception], ...] = (GitError,)):
        """``expected``: errors a job may raise that aren't bugs, so they're not logged
        with a traceback (the user reports them its own way)."""
        super().__init__(parent)
        self._name, self._expected = name, expected
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)  # one job at a time, in order
        self._relay = _Relay()  # no parent: a job still running when this is deleted can emit on it
        self._relay.item.connect(self._on_item)
        self._relay.ended.connect(self._on_ended)
        self._generation = 0  # bumped by drop(): older jobs deliver nothing
        self._shut = 0  # jobs of a generation below it ended in shutdown()
        self._jobs = 0  # queued or running, dropped ones included

    @property
    def busy(self) -> bool:
        """A job is queued or running, a dropped one included."""
        return self._jobs > 0

    def start(self, work: Callable[..., Any], done: Callable[[Any], None], *,
              failed: Callable[[Exception], None],
              item: Callable[[Any], None] | None = None) -> None:
        """Queue ``work`` on the thread. It ends in ``done(result)`` or, if it raised,
        ``failed(exc)``, on the main thread, unless dropped meanwhile. With ``item``,
        ``work`` is called with an ``emit``: each value it emits reaches ``item`` in
        order, before the end."""
        generation, relay, name, expected = (self._generation, self._relay, self._name,
                                             self._expected)
        self._jobs += 1

        def run() -> None:
            try:
                if item is None:
                    result = work()
                else:
                    result = work(lambda value: relay.item.emit(generation, item, value))
            except Exception as exc:  # a job always ends, a bug's too
                if not isinstance(exc, expected):
                    log.exception("%s: a job failed", name, exc_info=exc)

                relay.ended.emit(generation, failed, exc)
            else:
                relay.ended.emit(generation, done, result)

        self._pool.start(run)

    def drop(self) -> None:
        """Deliver nothing more of the jobs started so far. They still run to their
        end (git can't be interrupted) and count in ``busy`` until then."""
        self._generation += 1

    def shutdown(self) -> None:
        """Drop everything and wait for the running job. Nothing is delivered after
        it, and ``busy`` is False at once."""
        self.drop()
        self._pool.waitForDone()
        self._shut, self._jobs = self._generation, 0

    def _on_item(self, generation: int, callback: Callable[[Any], None], value: object) -> None:
        if generation == self._generation:
            callback(value)

    def _on_ended(self, generation: int, callback: Callable[[Any], None], value: object) -> None:
        if generation < self._shut:
            return  # counted out by shutdown()

        self._jobs -= 1

        try:
            if generation == self._generation:
                callback(value)
        finally:
            if not self._jobs:
                self.idle.emit()
