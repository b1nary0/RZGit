"""History's filter: a search of every commit from HEAD, on a worker of its own
(spec §4.1, "History search", RZG-88).

Reading the whole history takes a second or more on a big repository, so it
doesn't run on the session's worker: loads and diffs go on meanwhile. One
search runs at a time; a new one stops the last, whose results are then
dropped. Results are emitted on the main thread.

A commit matches when every pattern finds something in its whole message, its
author's name or email, or its refs (``%D``), or when its SHA starts with the
prefix: a ``HistoryFilter``, made from the find bar's query here in core
(``HistoryFilter.of``), and matched in Python, so case, whole-word and regex mean
what they mean in the diff's find.
Matches go out at most every 100 ms and once at the end, each list starting with
the very same objects as the last (History appends), up to ``MAX_MATCHES``. The
commits are whole, parents included, so the filter doesn't depend on which pages
History loaded. A git error ends the search with what was found.

**Stopping kills its git at once** (RZG-168): the token holds a ``StopHandle``, so a
git still sorting the history before its first record (no commit-graph) doesn't
keep the next search waiting on the one worker.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from rzgit.core.background_worker import BackgroundWorker, error_text
from rzgit.core.find_query import FindQuery, filter_terms, sha_prefix
from rzgit.git.git_models import Commit, HistoryOrder
from rzgit.git.repo import GitError, Repo, StopHandle

MAX_MATCHES = 10_000  # the search stops here
BATCH_INTERVAL = 0.1  # s: at most this often the matches so far go out


@dataclass(frozen=True)
class HistoryFilter:
    """What History's filter looks for (spec §5.4): commits that ``terms`` all find
    something in, or whose SHA starts with ``prefix`` (lowercase)."""

    terms: tuple[re.Pattern[str], ...] = ()
    prefix: str | None = None

    @classmethod
    def of(cls, query: FindQuery) -> HistoryFilter:
        """The filter for the find bar's ``query``: its words (``filter_terms``), and
        the text as a SHA prefix if it can be one. Raises ``ValueError`` for a regex
        that doesn't compile."""
        return cls(filter_terms(query), sha_prefix(query.text.strip()))

    @property
    def empty(self) -> bool:
        """Nothing to look for: History shows every commit."""
        return not self.terms and self.prefix is None


@dataclass(frozen=True)
class HistoryMatches:
    """The commits a search found so far, newest first. Each emit's ``commits``
    starts with the same objects as the last one's. ``capped``: it stopped at
    ``MAX_MATCHES``. ``positions``: each commit's place in HEAD's listing as the
    search read it, so History can load down to one in a single read (RZG-165)."""

    search_id: int
    commits: tuple[Commit, ...]
    done: bool
    capped: bool = False
    positions: tuple[int, ...] = ()

    def position(self, sha: str) -> int:
        """Where the search found ``sha`` in HEAD's listing; -1 if it isn't a match."""
        return next((p for c, p in zip(self.commits, self.positions) if c.sha == sha), -1)


def commit_matches(patterns: Sequence[re.Pattern[str]], prefix: str | None,
                   commit: Commit, email: str, refs: str, message: str) -> bool:
    """Whether a commit matches: every one of ``patterns`` in its message, author,
    email or refs (each in any of them), or its SHA starting with ``prefix``
    (lowercase)."""
    if prefix and commit.sha.startswith(prefix):
        return True
    if not patterns:
        return False

    texts = [text for text in (message, commit.author, email, refs) if text]
    return all(any(pattern.search(text) for text in texts) for pattern in patterns)


class _Token:
    """One search: its id, the flag that stops it, and the handle that kills its git."""

    def __init__(self, search_id: int) -> None:
        self.search_id = search_id
        self.stopped = threading.Event()
        self.git = StopHandle()

    def stop(self) -> None:
        self.stopped.set()
        self.git.kill()  # its read, blocked or not, ends at once


@dataclass(frozen=True)
class _SearchEnd:
    """How a search ended: its last matches, after its git error if it had one."""

    matches: HistoryMatches
    error: str | None = None


class HistorySearch(QObject):
    matches_found = Signal(object)  # HistoryMatches
    error_occurred = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._ids = 0
        self._token: _Token | None = None
        self._sent: HistoryMatches | None = None  # the running search's last matches
        self._worker = BackgroundWorker(self, name="history search")

    def start(self, repo: Repo | None, order: HistoryOrder, wanted: HistoryFilter) -> int:
        """Stop the running search and start one for ``wanted``; its id. With an
        empty filter, nothing is started."""
        self.stop()
        self._ids += 1

        if repo is None or wanted.empty:
            return self._ids

        token = self._token = _Token(self._ids)
        self._sent = None
        patterns, prefix = wanted.terms, wanted.prefix
        self._worker.start(lambda emit: _search(repo, order, patterns, prefix, token, emit),
                           self._on_end, failed=self._on_failed, item=self._on_found)
        return token.search_id

    def stop(self) -> None:
        """Stop the running search; nothing more of it is emitted."""
        if self._token is not None:
            self._token.stop()
            self._token = None
            self._worker.drop()

    def shutdown(self) -> None:
        self.stop()
        self._worker.shutdown()

    def _on_found(self, result: HistoryMatches) -> None:
        self._sent = result
        self.matches_found.emit(result)

    def _on_end(self, end: _SearchEnd) -> None:
        self._token = None

        if end.error is not None:
            self.error_occurred.emit(end.error)  # its last matches follow

        self._on_found(end.matches)

    def _on_failed(self, exc: Exception) -> None:
        """A bug in the search: an error, and the matches it had sent, as its end."""
        token = self._token
        assert token is not None  # a stopped search is dropped
        sent = self._sent
        commits = sent.commits if sent is not None else ()
        self._on_end(_SearchEnd(HistoryMatches(token.search_id, commits, done=True),
                                error_text(exc)))


def _search(repo: Repo, order: HistoryOrder, patterns: tuple[re.Pattern[str], ...],
            prefix: str | None, token: _Token,
            emit: Callable[[HistoryMatches], None]) -> _SearchEnd | None:
    """The worker side: match every commit, emitting the matches so far now and
    then. None: it was stopped."""
    found: list[Commit] = []
    positions: list[int] = []
    sent = 0
    last = time.monotonic()
    capped = False
    error: str | None = None
    records = repo.search_log(order, token.git)

    try:
        for at, (commit, email, refs, message) in enumerate(records):
            if token.stopped.is_set():
                return None

            if commit_matches(patterns, prefix, commit, email, refs, message):
                if len(found) == MAX_MATCHES:
                    capped = True
                    break

                found.append(commit)
                positions.append(at)

            now = time.monotonic()

            if len(found) > sent and now - last >= BATCH_INTERVAL:
                emit(HistoryMatches(token.search_id, tuple(found), done=False,
                                    positions=tuple(positions)))
                sent, last = len(found), now
    except GitError as exc:  # the search ends with what it found (a bug: BackgroundWorker)
        error = str(exc)  # killed by stop(): dropped with the stopped search
    finally:
        records.close()  # kills git if it stopped early

    return _SearchEnd(HistoryMatches(token.search_id, tuple(found), done=True,
                                     capped=capped, positions=tuple(positions)), error)
