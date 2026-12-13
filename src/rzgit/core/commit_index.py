"""Each loaded commit's position by sha (RZG-153). Plain Python, no Qt.

The session keeps one for its history (``RepoSession.history_index``), so finding a
commit never walks the loaded commits: History's rows, a selected commit that may be
gone (``CommitPresence``) and the details panel's parent links all look it up here.
The dict is built on first use, carried on by an appended page or by commits put
before the loaded ones (a HEAD move that only added commits, RZG-138), and built
again (in one pass at C speed) on a reset. Positions are kept against a base that a
prepend moves, so the commits already indexed keep their entries.
"""

from __future__ import annotations

from operator import attrgetter

from rzgit.git.git_models import Commit

_sha = attrgetter("sha")


def is_append(old: tuple[Commit, ...], new: tuple[Commit, ...]) -> bool:
    """Whether ``new`` only adds to the end of ``old``: a page. A page's first part is
    the very same objects (spec §4.1) and a reload parses every commit again, so the
    ends of ``old`` tell the two apart without walking it."""
    n = len(old)
    return len(new) >= n and (n == 0 or (new[0] is old[0] and new[n - 1] is old[-1]))


def is_prepend(old: tuple[Commit, ...], new: tuple[Commit, ...]) -> bool:
    """Whether ``new`` only adds commits before ``old`` (RZG-138): it ends with the very
    same objects. A reload parses every commit again, so the ends tell them apart."""
    n, k = len(old), len(new) - len(old)
    return n > 0 and k > 0 and new[k] is old[0] and new[-1] is old[-1]


class CommitIndex:
    """The position of each of ``commits`` by its sha."""

    def __init__(self, commits: tuple[Commit, ...] = ()):
        self._commits = commits
        self._rows: dict[str, int] | None = None  # built on first use: sha -> base + position
        self._base = 0

    @property
    def commits(self) -> tuple[Commit, ...]:
        return self._commits

    def update(self, commits: tuple[Commit, ...]) -> None:
        """Index ``commits`` instead: carried on for a page or commits put before,
        started again otherwise."""
        old, rows = self._commits, self._rows
        self._commits = commits

        if rows is None or commits is old:
            return

        if is_append(old, commits):
            start = self._base + len(old)
            rows.update(zip(map(_sha, commits[len(old):]), range(start, start + len(commits) - len(old))))
        elif is_prepend(old, commits):
            k = len(commits) - len(old)
            self._base -= k
            rows.update(zip(map(_sha, commits[:k]), range(self._base, self._base + k)))
        else:
            self._rows = None  # built again on first use, from base 0

    def position(self, sha: str) -> int:
        """Where the commit ``sha`` is in ``commits``, or -1."""
        rows = self._rows

        if rows is None:
            rows = self._rows = dict(zip(map(_sha, self._commits), range(len(self._commits))))
            self._base = 0

        stored = rows.get(sha)
        return -1 if stored is None else stored - self._base

    def get(self, sha: str) -> Commit | None:
        """The commit ``sha``, if it's in ``commits``."""
        i = self.position(sha)
        return self._commits[i] if i >= 0 else None

    def __contains__(self, sha: object) -> bool:
        return isinstance(sha, str) and self.position(sha) >= 0


def index_of(commits: tuple[Commit, ...], index: CommitIndex) -> CommitIndex:
    """``index`` if it indexes ``commits`` (the session's, for its own history), or a
    new one."""
    return index if index.commits is commits else CommitIndex(commits)
