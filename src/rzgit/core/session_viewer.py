"""One window's view of a RepoSession: its asked-for targets (spec §4.1, RZG-170).

The session holds what every window shares (HEAD, history, status, ...). What a
window asks to read — the diff, a commit's files, a commit's details — belongs to
its ``SessionViewer``, so two windows on one session ask for different commits at
once and each gets its own answers. A main window and its commit windows (§8.1)
are viewers of the main window's session.

A request makes the viewer's target current and has the session read it in its
next job, after the parts (``session_job.py``); the answer goes out on the viewer's
own signal, only when it differs. The rules per target are ``RequestTarget``'s
(``request_target.py``): the diff is read again by every job that loads STATUS (a
worktree or index target); a commit's files never change, so they aren't; its
details are read again when a job's REFS or HEAD came out different (``%D`` names
both). A selection asks for a commit's files and details one after the other, so
those requests start their job from a zero-delay timer and share it (one
``git show``). Opening a repository drops every viewer's targets.

A target that can't be read sends ``error_occurred`` here, for the window that
asked; the session's ``error_occurred`` is for its parts and commands.

``close()`` drops the viewer's targets and leaves the session: a window closing
calls it, and it is never asked again.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Signal, Slot

from rzgit.core.diff_request import GIT_CONTEXT, DiffRequest
from rzgit.core.refresh import Refresh
from rzgit.core.request_target import Answer, RequestTarget
from rzgit.core.selection import FileSelection
from rzgit.core.session_job import TargetAnswers, TargetReads
from rzgit.git.git_models import Commit, CommitDetails, FileDiff, FileStatus, Stash

if TYPE_CHECKING:
    from rzgit.core.repo_session import RepoSession


class SessionViewer(QObject):
    diff_changed = Signal(object, object)  # FileSelection | None, FileDiff | None
    commit_files_changed = Signal(object, object)  # sha | None, tuple[FileStatus, ...] | None
    commit_details_changed = Signal(object, object)  # sha | None, CommitDetails | None
    error_occurred = Signal(str)  # one of its targets couldn't be read

    def __init__(self, session: RepoSession, parent: QObject | None = None):
        super().__init__(parent)
        self.session = session
        # The diff's value: its file, its diff, whether it was read whole, and its
        # context lines (None when whole); read again when the status loads, if its
        # request follows the status.
        self._diff: RequestTarget[DiffRequest, _DiffValue] = RequestTarget(
            empty=(None, None, False, None), value=_diff_value,
            emit=lambda v: self.diff_changed.emit(v[0], v[1]),
            follows=lambda parts, request: Refresh.STATUS in parts and request.follows_status)
        # A commit's files: (sha, its stash if it is one). The same sha is skipped,
        # unless it turns into a stash or back.
        self._files: RequestTarget[_FilesRequest, _FilesValue] = RequestTarget(
            empty=(None, None), value=lambda request, files: (request[0], files),
            emit=lambda v: self.commit_files_changed.emit(*v),
            key=lambda r: None if r is None else (r[0], r[1] is None))
        # A commit's details: read again when the refs load, for its own (its %D).
        self._details: RequestTarget[str, _DetailsValue] = RequestTarget(
            empty=(None, None), value=lambda sha, details: (sha, details),
            emit=lambda v: self.commit_details_changed.emit(*v),
            follows=lambda parts, _sha: Refresh.REFS in parts, key=lambda sha: sha)
        # git's output's digest for the diff, with the value it gave (the same object):
        # a job sends the digest only while that value stands, so the same output
        # again comes back as unchanged, unparsed (RZG-160).
        self._diff_digest: tuple[DiffRequest, bytes, _DiffValue] | None = None
        self._closed = False
        session.add_viewer(self)

    # ---- reads -----------------------------------------------------------------

    @property
    def diff_file(self) -> FileSelection | None:
        """The file the latest ``diff_changed`` was for."""
        return self._diff.value[0]

    @property
    def diff(self) -> FileDiff | None:
        """The latest diff, of ``diff_file``; None if it couldn't be read."""
        return self._diff.value[1]

    @property
    def diff_whole(self) -> bool:
        """Whether the latest diff was read as the whole file (spec §4.1)."""
        return self._diff.value[2]

    @property
    def diff_context(self) -> int | None:
        """The context lines the latest diff was read with; None when whole (spec §4.1)."""
        return self._diff.value[3]

    @property
    def commit_files_sha(self) -> str | None:
        """The commit the latest ``commit_files_changed`` was for."""
        return self._files.value[0]

    @property
    def commit_files(self) -> tuple[FileStatus, ...] | None:
        """The files ``commit_files_sha`` changed; None if they couldn't be read."""
        return self._files.value[1]

    @property
    def commit_details_sha(self) -> str | None:
        """The commit the latest ``commit_details_changed`` was for."""
        return self._details.value[0]

    @property
    def commit_details(self) -> CommitDetails | None:
        """``commit_details_sha`` in full; None if it couldn't be read."""
        return self._details.value[1]

    @property
    def pending(self) -> bool:
        """A target waits for the session's next job."""
        return self._diff.pending or self._files.pending or self._details.pending

    # ---- requests ----------------------------------------------------------------

    def request_diff(self, file: FileSelection | None, full: bool = False,
                     whole: bool = False, max_lines: int | None = None,
                     context: int = GIT_CONTEXT) -> None:
        """Make ``file`` the diff target and read its diff in the background.

        The result comes as ``diff_changed``; results of older requests are
        dropped. ``None`` clears the target. ``full`` reads a diff over the
        size limit anyway; ``whole`` reads the whole file, not only the changes.
        ``max_lines``: the size limit's lines (a setting, spec §8.2; None: the default).
        ``context``: unchanged lines above and below a change, unless ``whole``
        (a setting, spec §8.2).
        Jobs that load the status read the target again.
        """
        request = (DiffRequest(file=file, full=full, whole=whole, max_lines=max_lines,
                               context=context)
                   if file is not None else None)

        if self._ask(self._diff, request):
            self.session.read_targets()

    @Slot()
    def clear_diff(self) -> None:
        """No diff target: for a Diff panel's ``destroyed``, so no diff is read while
        none is shown (RZG-160). A bound slot, so Qt drops the connection if the
        viewer goes first."""
        self.request_diff(None)

    def request_commit_files(self, commit: Commit | None) -> None:
        """Make ``commit`` the commit files target and read the files it changed in
        the background; a ``Stash``'s include its untracked part (spec §4.1). The
        result comes as ``commit_files_changed(sha, files)``; results of older
        requests are dropped. ``None`` clears the target."""
        request = None if commit is None else (
            commit.sha, commit if isinstance(commit, Stash) else None)

        if self._ask(self._files, request):
            self.session.read_targets(soon=True)

    def request_commit_details(self, sha: str | None) -> None:
        """Make ``sha`` the commit details target and read it in full in the
        background. The result comes as ``commit_details_changed``; results of
        older requests are dropped. ``None`` clears the target. Jobs whose REFS or
        HEAD come out different read it again, for its refs."""
        if self._ask(self._details, sha):
            self.session.read_targets(soon=True)

    def close(self) -> None:
        """Drop the targets and leave the session (the window closes)."""
        if not self._closed:
            self._closed = True
            self.drop()
            self.session.remove_viewer(self)

    def _ask(self, target: RequestTarget[Any, Any], request: Any) -> bool:
        return not self._closed and target.ask(request, repo_open=self.session.repo is not None)

    # ---- the session's side ------------------------------------------------------

    def take(self, parts: Refresh) -> TargetReads:
        """What a job loading ``parts`` reads for this viewer (the session's
        ``parts``, with REFS added where a branch or HEAD may move)."""
        diff, _ = self._diff.take(parts)
        files, _ = self._files.take(parts)
        files_sha, files_stash = files if files is not None else (None, None)
        # A ref read again may be a new tag on the commit shown: its %D (RZG-154). Unless
        # asked for, it is read only if REFS or HEAD come out different (RZG-156).
        details_sha, asked = self._details.take(parts)
        return TargetReads(diff=diff, diff_generation=self._diff.generation,
                           diff_digest=self._known_diff_digest(diff),
                           files_sha=files_sha, files_generation=self._files.generation,
                           files_stash=files_stash, commit_files=self.commit_files or (),
                           details_sha=details_sha,
                           details_generation=self._details.generation,
                           details_if_refs_changed=details_sha is not None and not asked)

    def settle(self, answers: TargetAnswers) -> None:
        """Send what a job read for this viewer (after the session's parts: a
        listener of ``status_changed`` may have changed the diff target)."""
        self._files.settle(answers.files)
        self._details.settle(answers.details)
        self._diff.settle(answers.diff)
        self._note_diff_digest(answers.diff)

        if answers.error is not None:
            self.error_occurred.emit(answers.error)

    def drop(self) -> None:
        """Forget the targets and their values (the repository changes)."""
        for target in (self._diff, self._files, self._details):
            target.drop()

    def unpend(self) -> None:
        """Nothing waits for a job (none will run: the queue emptied or shut down)."""
        for target in (self._diff, self._files, self._details):
            target.pending = False

    def _known_diff_digest(self, request: DiffRequest | None) -> bytes | None:
        """The digest a job may skip ``request``'s diff for: the one its value sent was
        read from, while that value is still the one sent."""
        known = self._diff_digest

        if known is None or request is None:
            return None

        asked, digest, value = known
        return digest if asked == request and value is self._diff.value else None

    def _note_diff_digest(self, answer: Answer[FileDiff]) -> None:
        if (answer.generation == self._diff.generation and self._diff.request is not None
                and isinstance(answer.value, FileDiff)):
            self._diff_digest = (self._diff.request, answer.value.digest, self._diff.value)


_DiffValue = tuple[FileSelection | None, FileDiff | None, bool, int | None]
_FilesRequest = tuple[str, Stash | None]
_FilesValue = tuple[str | None, tuple[FileStatus, ...] | None]
_DetailsValue = tuple[str | None, CommitDetails | None]


def _diff_value(request: DiffRequest, diff: FileDiff | None) -> _DiffValue:
    """What ``diff_changed`` sends for a diff read for ``request``."""
    return request.file, diff, request.whole, None if request.whole else request.context
