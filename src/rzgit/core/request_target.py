"""A target the UI asks for: the diff, a commit's files, a commit's details (spec
§4.1, RZG-137).

A ``RequestTarget`` holds what was asked for (its request), whether the next job
should read it (``pending``), and the latest value it sent. Each request bumps its
generation, and a job's ``Answer`` carries the generation it read, so an answer to
an older request is dropped. The three targets differ only in their parameters:

- ``follows``: which parts, when a job loads them, make it read the target again
  (the diff follows ``STATUS``, the details follow ``REFS``, the files nothing);
- ``key``: an equal key skips a request (the files and the details); with none,
  every request is read again (the diff).

No QObject: the session gives it ``emit``, and starts jobs itself.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from rzgit.core.refresh import Refresh

R = TypeVar("R")  # a request
V = TypeVar("V")  # the value sent: what was asked for and what was read
T = TypeVar("T")  # what a job reads


@dataclass(frozen=True)
class Answer(Generic[T]):
    """What a job read for a target."""

    generation: int = 0  # the target's, when the job was made
    wanted: bool = False  # the job was to read it
    read: bool = False  # it tried; ``value`` is None if that failed
    value: T | None = None
    unchanged: bool = False  # read, and the same as the value sent: nothing to send (RZG-160)


def _never(_parts: Refresh, _request: object) -> bool:
    return False


class RequestTarget(Generic[R, V]):
    """``empty``: the value with no request. ``value(request, read)``: the value an
    answer sends. ``emit(value)``: sends it (only when it changed)."""

    def __init__(self, *, empty: V, value: Callable[[R, Any], V],
                 emit: Callable[[V], None],
                 follows: Callable[[Refresh, R], bool] = _never,
                 key: Callable[[R | None], object] | None = None) -> None:
        self._empty = empty
        self._make = value
        self._emit = emit
        self._follows = follows
        self._key = key
        self.request: R | None = None
        self.generation = 0
        self.pending = False  # the next job reads it
        self.value: V = empty

    def ask(self, request: R | None, *, repo_open: bool) -> bool:
        """Make ``request`` the target (``None`` clears it, and sends ``empty`` at once).
        ``repo_open``: a repository is open, so a job can read it. Returns whether a
        job should start for it."""
        if self._key is not None and self._key(request) == self._key(self.request):
            return False

        self.generation += 1
        self.request = request
        self.pending = request is not None and repo_open

        if request is None:
            self.store(self._empty)

        return self.pending

    def take(self, parts: Refresh) -> tuple[R | None, bool]:
        """What a job loading ``parts`` reads: the request, if it was asked for or
        ``parts`` make it read again (None otherwise); and whether it was asked for."""
        asked, self.pending = self.pending, False

        if self.request is not None and (asked or self._follows(parts, self.request)):
            return self.request, asked

        return None, asked

    def settle(self, answer: Answer[T]) -> None:
        """Send what a job read for the current request. If an earlier part failed
        before it was read, the next job reads it by itself."""
        if answer.generation != self.generation or self.request is None:
            return  # an older request's, or cleared meanwhile
        if answer.unchanged:
            return  # the value sent stands (RZG-160)

        if answer.read:
            self.store(self._make(self.request, answer.value))
        elif answer.wanted:
            self.pending = True

    def drop(self) -> None:
        """Forget the request and its value (the repository changes). A late answer
        finds no request and is dropped; the next ``ask`` bumps the generation."""
        self.request = None
        self.pending = False
        self.store(self._empty)

    def store(self, value: V) -> None:
        if value == self.value:
            return

        self.value = value
        self._emit(value)
