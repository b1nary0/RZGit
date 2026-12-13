"""Reading one file's diff, on the session's worker (spec §4.1).

RepoSession keeps the diff target and queues it; this module is the worker
side: it picks the git source, applies the size limit and cuts git's hunks
back into the hunks it makes at 3 lines of context, for the whole file and
for wider context alike. No Qt objects.

**Why the hunks stay git's at 3 lines:** changes up to 6 lines apart share one
hunk, so Stage Hunk acts on the same changes at any context (``--unified=N``) and
in the whole file (``--unified=WHOLE_CONTEXT``, every line in one hunk). Where
wider context makes git merge two hunks, ``split_hunks`` parts them again in the
middle of the run between them (the larger half above), so each unchanged line
shows once and no hunk takes another's changes.

**Size limit:** over ``DIFF_MAX_BYTES`` or ``DIFF_MAX_LINES`` the diff comes back as
``FileDiff(too_large=True)``, unparsed, unless the request is ``full`` (the
session keeps ``full``, ``whole`` and ``context`` across refreshes; each is part of
what makes a result differ, so toggling always emits).

**The source:** a worktree file the status calls untracked is diffed against
nothing; a staged rename passes its old path, so git shows a rename; a commit
file's diff (``--diff-merges=first-parent``) finds its rename's old path in the
commit's files; a stash's untracked file is diffed from its third parent.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import pairwise

from rzgit.core.selection import FileSelection, FileSource
from rzgit.git.git_models import DiffSource, FileDiff, FileStatus, Hunk, LineKind
from rzgit.git.repo import Repo

DIFF_MAX_BYTES = 1_000_000  # larger diffs come back too_large, unless asked for in full
DIFF_MAX_LINES = 20_000
WHOLE_CONTEXT = 1_000_000_000  # lines of context that take in any file whole
GIT_CONTEXT = 3  # git's own lines of context: the hunks are always those it makes at 3
SPLIT_RUN = 2 * GIT_CONTEXT  # an unchanged run longer than this parts two hunks


@dataclass(frozen=True)
class DiffRequest:
    file: FileSelection
    full: bool = False  # read it however large
    whole: bool = False  # the whole file, not only the changes with some context
    max_lines: int | None = None  # longer comes back too_large unless full; None: DIFF_MAX_LINES
    context: int = GIT_CONTEXT  # unchanged lines above and below a change, unless whole

    @property
    def follows_status(self) -> bool:
        """Its diff can change when the status does (it isn't a commit's)."""
        return self.file.source is not FileSource.COMMIT


def load_diff(repo: Repo, request: DiffRequest, status: tuple[FileStatus, ...],
              commit_files: tuple[FileStatus, ...] = (), *,
              unchanged_if: bytes | None = None) -> FileDiff | None:
    """The diff ``request`` asks for. ``status`` is the latest status: it
    tells an untracked file and a staged rename's old path. ``commit_files``,
    the files of the commit a commit file is from, tell its rename's old path.
    None when git's output has the digest ``unchanged_if``: the last read of the
    same request's (RZG-160)."""
    file = request.file
    changes = commit_files if file.source is FileSource.COMMIT else status
    entry = next((f for f in changes if f.path == file.path), None)
    old_path = None
    commit = file.commit

    match file.source:
        case FileSource.WORKTREE:
            untracked = entry is not None and entry.is_untracked
            source = DiffSource.UNTRACKED if untracked else DiffSource.WORKTREE
        case FileSource.INDEX:
            source = DiffSource.INDEX

            if entry is not None and entry.index in "RC":
                old_path = entry.orig_path
        case FileSource.COMMIT:
            source = DiffSource.COMMIT

            if entry is not None and entry.index in "RC":
                old_path = entry.orig_path
            elif entry is not None and entry.is_untracked:
                commit = f"{file.commit}^3"  # a stash's untracked part (spec §4.1)
        case _:
            raise ValueError(f"not a file source: {file.source!r}")

    limit = {} if request.full else {"max_bytes": DIFF_MAX_BYTES,
                                       "max_lines": request.max_lines or DIFF_MAX_LINES}

    if not request.whole and request.context == GIT_CONTEXT:
        return repo.diff(file.path, source, commit=commit, old_path=old_path,
                         unchanged_if=unchanged_if, **limit)

    context = WHOLE_CONTEXT if request.whole else request.context
    diff = repo.diff(file.path, source, commit=commit, old_path=old_path,
                     context=context, unchanged_if=unchanged_if, **limit)
    return None if diff is None else split_hunks(diff)


def split_hunks(diff: FileDiff) -> FileDiff:
    """``diff`` with each hunk cut in the middle of every unchanged run longer
    than ``SPLIT_RUN`` lines: the pieces cover the same lines without gaps, each
    with its own header, and hold the changes git's hunks at 3 lines of context
    hold. A diff with git's usual context comes back as it is."""
    hunks = tuple(piece for hunk in diff.hunks for piece in _split(hunk))

    if len(hunks) == len(diff.hunks):
        return diff

    return replace(diff, hunks=hunks)


def _split(hunk: Hunk) -> list[Hunk]:
    lines = hunk.lines
    changed = [i for i, line in enumerate(lines) if line.kind is not LineKind.CONTEXT]
    # Between changes a and b: the first half of the run (the larger) stays with a.
    cuts = [a + 1 + (b - a) // 2 for a, b in pairwise(changed) if b - a - 1 > SPLIT_RUN]

    if not cuts:
        return [hunk]

    pieces: list[Hunk] = []
    old_no, new_no = hunk.old_start, hunk.new_start  # the next line's numbers on each side

    for start, end in pairwise([0, *cuts, len(lines)]):
        part = lines[start:end]
        old_count = sum(line.kind is not LineKind.ADDED for line in part)
        new_count = sum(line.kind is not LineKind.REMOVED for line in part)
        # Every piece has unchanged lines, where it was cut, so neither side is empty.
        header = f"@@ -{old_no},{old_count} +{new_no},{new_count} @@"
        pieces.append(Hunk(header, old_no, new_no, part))
        old_no, new_no = old_no + old_count, new_no + new_count

    return pieces
