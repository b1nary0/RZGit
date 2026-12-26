"""Value types the git layer returns. Plain, frozen data: no Qt, no I/O."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

SHORT_SHA = 8  # characters of a SHA shown for it


def short_sha(sha: str) -> str:
    """``sha`` as it's shown: its first ``SHORT_SHA`` characters."""
    return sha[:SHORT_SHA]


@dataclass(frozen=True, slots=True)  # 100k loaded (spec §9, RZG-167)
class Commit:
    sha: str
    author: str
    date: datetime
    subject: str
    # The parents' shas, first parent first (History's graph, spec §4.1). Keyword-only,
    # so subclasses add positional fields after it.
    parents: tuple[str, ...] = field(default=(), kw_only=True)

    @property
    def short_sha(self) -> str:
        return short_sha(self.sha)


class HistoryOrder(StrEnum):
    """The order History lists commits in (spec §4.1); the value is git log's option."""

    DATE = "--date-order"
    TOPO = "--topo-order"


@dataclass(frozen=True, slots=True)  # 100k loaded (spec §9, RZG-167)
class Stash(Commit):
    """A stash (spec §4.1). A Commit, so ``selection.commit`` can hold one; it never
    equals a Commit of the same sha (dataclass equality compares the class). Its
    parents are its base commit first (History labels it there), then its index,
    then its untracked part if it has one; its files are its tracked changes against
    the base, then that part's files (``index`` "?"). ``branch`` is the one it was
    made on ("(no branch)" when detached)."""

    index: int  # its place in the list: stash@{index}
    branch: str  # the branch it was made on; "(no branch)" when HEAD was detached
    message: str  # what follows "On <branch>: " (or "WIP on <branch>: ")
    untracked: bool  # it has an untracked part (a third parent)

    @property
    def ref(self) -> str:
        return f"stash@{{{self.index}}}"


@dataclass(frozen=True)
class LastCommit:
    """HEAD's commit, for amending it (spec §4.1)."""

    sha: str
    message: str  # in full, without trailing newlines
    pushed: bool  # on a remote-tracking branch: amending it diverges from the remote


@dataclass(frozen=True)
class CommitDetails:
    """One commit in full, for Commit Details (spec §4.1)."""

    sha: str
    parents: tuple[str, ...]  # none for the first commit, two or more for a merge
    author: str
    author_email: str
    author_date: datetime
    committer: str
    committer_email: str
    committer_date: datetime
    refs: tuple[str, ...]  # as git's %D: "HEAD -> main", "origin/main", "tag: v1.0"
    message: str  # the full message, trailing newlines stripped

    @property
    def summary(self) -> str:
        return self.message.split("\n", 1)[0]

    @property
    def body(self) -> str:
        """The message after the summary, without the blank line between."""
        rest = self.message.split("\n", 1)[1] if "\n" in self.message else ""
        return rest.lstrip("\n")


@dataclass(frozen=True)
class Branch:
    name: str
    is_current: bool
    merged: bool = False  # its tip is in HEAD, so `git branch -d` can delete it
    upstream: str | None = None  # e.g. "origin/main"; None without one (spec §4.1)
    ahead: int | None = None  # commits not in the upstream; None without one, or when it's gone
    behind: int | None = None  # the upstream's commits not in it
    date: datetime | None = None  # its tip's committer date (Branches' Last commit sort)
    remote: str | None = None  # the upstream's remote, "." for a local branch (Pull fetches it)
    sha: str | None = None  # its tip (RZG-154: with HEAD's, what ``merged`` depends on)
    worktree: str | None = None  # the worktree it's checked out in, this one too (RZG-85)


@dataclass(frozen=True)
class Outgoing:
    """The current branch's commits a push would send, newest first: those not in its
    upstream, or with none (or one that's gone) those on no remote (spec §4.1,
    RZG-178). ``commits`` stops at a limit; ``total`` counts them all."""

    commits: tuple[Commit, ...] = ()
    total: int = 0


@dataclass(frozen=True)
class SwitchCheck:
    """Whether ``git switch`` would carry the uncommitted changes to a branch, as a dry
    run found (RZG-180). When it wouldn't, the files in the way: changed ones that
    differ there, and untracked ones it would overwrite."""

    blocked: bool = False
    tracked: tuple[str, ...] = ()
    untracked: tuple[str, ...] = ()


@dataclass(frozen=True)
class Remotes:
    """The remotes' names, in git's order, and ``remote.pushDefault`` (spec §4.1)."""

    names: tuple[str, ...] = ()
    push_default: str | None = None  # where a branch with no upstream is pushed first (RZG-72)


@dataclass(frozen=True)
class Ref:
    """A branch or tag, for History's labels (spec §4.1, RZG-77)."""

    name: str  # in full: "refs/heads/main", "refs/remotes/origin/main", "refs/tags/v1.0"
    sha: str  # the commit it points at; an annotated tag's, peeled
    target: str = ""  # a symbolic ref's (origin/HEAD's "refs/remotes/origin/main", RZG-181)


@dataclass(frozen=True)
class FileStatus:
    index: str  # staged status code (X in porcelain XY)
    worktree: str  # unstaged status code (Y in porcelain XY)
    path: str
    orig_path: str | None = None  # source path for renames/copies

    @property
    def is_untracked(self) -> bool:
        return self.index == "?"

    @property
    def is_staged(self) -> bool:
        return self.index not in (" ", "?")

    @property
    def has_unstaged(self) -> bool:
        return self.worktree != " " and not self.is_untracked


class DiffSource(StrEnum):
    """Which two versions of a file a diff compares."""

    WORKTREE = "worktree"  # the index against the working tree (unstaged changes)
    INDEX = "index"  # HEAD against the index (staged changes)
    UNTRACKED = "untracked"  # nothing against a new, untracked file
    COMMIT = "commit"  # a commit against its first parent (nothing, for the root)


class LineKind(StrEnum):
    """A diff line, by its first character in git's output."""

    CONTEXT = " "
    ADDED = "+"
    REMOVED = "-"


@dataclass(frozen=True)
class DiffLine:
    kind: LineKind
    old_no: int | None  # line number in the old file; None for an added line
    new_no: int | None  # line number in the new file; None for a removed line
    text: str  # without the kind character and the newline; a CR is kept
    no_newline: bool = False  # "\ No newline at end of file" follows this line


@dataclass(frozen=True)
class Hunk:
    header: str  # the whole "@@ -1,4 +1,5 @@ def f():" line
    old_start: int
    new_start: int
    lines: tuple[DiffLine, ...]


@dataclass(frozen=True)
class FileDiff:
    path: str
    hunks: tuple[Hunk, ...] = ()
    old_path: str | None = None  # set for a rename or copy
    binary: bool = False
    too_large: bool = False  # over the size limit: not parsed, no hunks
    # Lines of git's output, even when too_large; None when reading stopped at the size limit.
    line_count: int | None = 0
    new_mode: str | None = None  # an added file's mode ("100644"), from git's header
    deleted_mode: str | None = None  # a deleted file's mode
    # git's output's digest (``output_digest``): the next read skips the parse when it's
    # the same (RZG-160). Not part of equality: it says nothing about the content.
    digest: bytes = field(default=b"", compare=False, repr=False)

    @property
    def whole_file(self) -> str | None:
        """"added" or "deleted" when the diff adds or deletes the whole file, else None.

        Told from the hunks alone, so it holds for any source: every hunk has only
        added lines and an old start of 0, or only removed lines and a new start of 0.
        """
        if not self.hunks:
            return None

        for kind, start, name in ((LineKind.ADDED, "old_start", "added"),
                                  (LineKind.REMOVED, "new_start", "deleted")):
            if all(getattr(h, start) == 0 and h.lines
                   and all(line.kind is kind for line in h.lines) for h in self.hunks):
                return name

        return None


@dataclass(frozen=True)
class Worktree:
    """One worktree of a repository, as ``git worktree list`` gives it (spec §4.4)."""

    path: str  # canonical
    head: str | None  # its commit; None before the first
    branch: str | None  # the short name; None when detached
    main: bool = False  # the main worktree (listed first)
    locked: bool = False
    lock_reason: str = ""
    missing: bool = False  # git calls it prunable, or its folder isn't there

    @property
    def name(self) -> str:
        return os.path.basename(self.path.rstrip("/" + os.sep))


@dataclass(frozen=True)
class WorktreeState:
    """What ``git status`` says about a worktree (spec §4.4)."""

    changed: int  # files with staged, unstaged or untracked changes, each once
    upstream: str | None = None  # e.g. "origin/main"; None without one
    ahead: int | None = None  # None without an upstream, or when it's gone
    behind: int | None = None
