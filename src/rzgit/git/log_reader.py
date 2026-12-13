"""History's pages from one ``git log`` (spec §4.1, RZG-138). Pure Python.

A ``LogReader`` starts ``git log`` on a sha (never ``HEAD``, which may move under
it) and keeps it open between pages: git writes until its pipe is full, then waits
for the next read. Each page goes on from where the last one ended, so no page walks
the commits before it again (``--skip`` would, in full, for every page).

It holds commits back: one past each page, so a full last page is known to be the
last with no empty page after it; and any a caller gives back (``unread``) when it
read further than it keeps. It ends by itself when git has written every commit,
and ``close()`` kills git sooner.

It is used from one thread at a time: the session's jobs, one after another.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Generator, Sequence
from pathlib import Path

from rzgit.git.git_models import Commit, HistoryOrder
from rzgit.git.repo import Repo


class LogReader:
    """The commits reachable from ``head`` in ``order``, from the ``skip``-th on."""

    def __init__(self, repo: Repo, head: str, order: HistoryOrder, skip: int = 0) -> None:
        self.root: Path = repo.root
        self.head = head
        self.order = order
        self.position = skip  # how many commits the reader has given out, held ones not
        self._commits: Generator[Commit, None, None] | None = repo.stream_log(
            head, order, skip)
        self._held: deque[Commit] = deque()

    @property
    def ended(self) -> bool:
        """Whether it has given out every commit."""
        return self._commits is None and not self._held

    def fits(self, repo: Repo, head: str, order: HistoryOrder, position: int) -> bool:
        """Whether its next commit is the ``position``-th of ``head``'s listing in
        ``order``, in ``repo``."""
        return (not self.ended and self.root == repo.root and self.head == head
                and self.order is order and self.position == position)

    def read(self, count: int) -> tuple[list[Commit], bool]:
        """Up to ``count`` more commits, and whether they are the last. Raises
        GitError if git fails; the reader has ended then."""
        page = [self._held.popleft() for _ in range(min(count, len(self._held)))]

        try:
            while self._commits is not None and len(page) + len(self._held) <= count:
                commit = next(self._commits, None)

                if commit is None:
                    self._commits = None
                elif len(page) < count:
                    page.append(commit)
                else:
                    self._held.append(commit)  # one past the page: there are more
        except BaseException:
            self.close()
            raise

        self.position += len(page)
        return page, self.ended

    def unread(self, commits: Sequence[Commit]) -> None:
        """Give back the last ``commits`` read: the next read starts with them."""
        self._held.extendleft(reversed(commits))
        self.position -= len(commits)

    def moved(self, head: str, added: int) -> None:
        """HEAD moved to ``head`` by ``added`` commits that all go before the ones read
        (a prepend, RZG-138): the next commit is the same one, ``added`` further down."""
        self.head = head
        self.position += added

    def close(self) -> None:
        """Kill git if it's still running. The reader has ended."""
        commits, self._commits = self._commits, None
        self._held.clear()

        if commits is not None:
            commits.close()  # it kills git
