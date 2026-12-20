"""The session's worker side: one job's work (spec §4.1, RZG-137).

``run_job(SessionJob)`` runs on the session's thread, with no QObject or event
loop, so it runs and is tested without them. It works in two phases:

1. **Commands**, in order. One that fails skips those after it; its error comes
   first in the result, since it happened first.
2. **Loads**: the parts in ``PARTS`` order, then each viewer's asked-for targets
   (the commit's files, its details, the diff), viewer by viewer (``TargetReads``,
   RZG-170). A failing part ends the loads with its error; the targets it left
   unread go to the next job (``Answer.wanted``). A failing target's error is its
   viewer's (``TargetAnswers.error``), for the window that asked.

HEAD's sha is read once per job (RZG-156). The count and ``--merged`` walk the
history only when what they depend on moved (RZG-154).

**History** (RZG-138) never walks what's loaded again:
- HEAD where it was: nothing is read; a page goes on from the parked ``LogReader``.
- HEAD moved by commits that all descend from the newest loaded one, O (each new
  commit's parents are O or new): git lists them above O and then exactly the old
  listing, in both orders and whatever their dates, so they are read alone
  (``O..H``) and put before the very same loaded objects. The reader goes on too.
  The result says so (``HistoryGrowth``): a count made at O grows by as many, with
  no walk (RZG-171).
- Any other move (an amend, a rebase, a checkout, a merge bringing in a side
  branch), or ``reload_history`` (replace refs or a shallow clone's grafts changed,
  RZG-152): a reload from a new reader, down to the oldest commit loaded before (or
  as many whole pages), which leaves that reader where the next page starts.
- ``down_to``, instead of a page: the reader goes on down to a commit in one read
  (``_read_down_to``), so History's filter closing on an old match is one job, one
  append (RZG-165).
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass, field

from rzgit.core.background_worker import error_text
from rzgit.core.diff_request import DiffRequest, load_diff
from rzgit.core.git_commands import GitCommand, PullDiverged, run_command
from rzgit.core.refresh import PARTS, Refresh
from rzgit.core.request_target import Answer
from rzgit.git.git_models import (
    Branch,
    Commit,
    CommitDetails,
    FileDiff,
    FileStatus,
    HistoryOrder,
    Outgoing,
    Ref,
    Stash,
    SwitchCheck,
)
from rzgit.git.log_reader import LogReader
from rzgit.git.repo import GitError, Repo

HISTORY_PAGE = 500  # commits per page of history (spec §4.1)

log = logging.getLogger(__name__)


class ReaderSlot:
    """The session's parked ``LogReader``, between jobs. Only a running job touches
    it, or the session while none runs (``close``)."""

    def __init__(self) -> None:
        self.reader: LogReader | None = None

    def fitting(self, repo: Repo, head: str, order: HistoryOrder,
                position: int) -> LogReader | None:
        """The reader, if its next commit is the ``position``-th of ``head``'s listing."""
        reader = self.reader
        return reader if reader is not None and reader.fits(repo, head, order, position) else None

    def start(self, repo: Repo, head: str, order: HistoryOrder, skip: int = 0) -> LogReader:
        """A new reader in place of the one parked (killed)."""
        self.close()
        self.reader = LogReader(repo, head, order, skip)
        return self.reader

    def close(self) -> None:
        reader, self.reader = self.reader, None

        if reader is not None:
            reader.close()


@dataclass(frozen=True)
class TargetReads:
    """One viewer's targets, as a job reads them (RZG-170); each with the generation
    its answer carries back."""

    diff: DiffRequest | None = None  # read after the parts
    diff_generation: int = 0
    # git's output's digest for the diff request's last value: the same output
    # again isn't parsed, and comes back as unchanged (RZG-160).
    diff_digest: bytes | None = None
    files_sha: str | None = None  # the commit whose files to read, after the parts
    files_generation: int = 0
    files_stash: Stash | None = None  # files_sha's stash, if it is one
    commit_files: tuple[FileStatus, ...] = ()  # the viewer's latest, for a commit file's diff
    details_sha: str | None = None  # the commit to read in full, after its files
    details_generation: int = 0
    # The details target is read only if REFS or HEAD come out different (RZG-156):
    details_if_refs_changed: bool = False

    def asked(self) -> TargetAnswers:
        """The answers before anything is read: what was wanted, at which generation."""
        return TargetAnswers(
            diff=Answer(self.diff_generation, wanted=self.diff is not None),
            files=Answer(self.files_generation, wanted=self.files_sha is not None),
            details=Answer(self.details_generation, wanted=self.details_sha is not None))


@dataclass(frozen=True)
class TargetAnswers:
    """What a job read for one viewer's targets, in its ``TargetReads``' place."""

    diff: Answer[FileDiff] = field(default_factory=Answer)
    files: Answer[tuple[FileStatus, ...]] = field(default_factory=Answer)
    details: Answer[CommitDetails] = field(default_factory=Answer)
    error: str | None = None  # the read that failed, which ended the job's loads


@dataclass(frozen=True)
class SessionJob:
    repo: Repo
    generation: int
    parts: Refresh
    loaded: tuple[Commit, ...]  # history so far; shared safely, it's immutable
    more: bool  # add a page of history
    status: tuple[FileStatus, ...]  # the latest status, for the diffs, unless STATUS loads
    # Add history down to this commit instead: (its sha, its place in HEAD's listing as
    # History's search found it), when the filter closes on it (RZG-165). ``more`` too.
    down_to: tuple[str, int] | None = None
    # git's status output's digest: the same output again isn't parsed (RZG-160).
    status_digest: bytes | None = None
    # Read the history again even if HEAD hasn't moved: replace refs or a shallow clone's
    # grafts changed what git lists (RZG-152).
    reload_history: bool = False
    commands: tuple[GitCommand, ...] = ()  # run first, in order
    targets: tuple[TargetReads, ...] = ()  # each viewer's, read after the parts (RZG-170)
    history_order: HistoryOrder = HistoryOrder.DATE
    count_at: str | None = None  # the HEAD sha the count was made at: not counted again
    known_branches: tuple[Branch, ...] = ()  # their merged flags hold while HEAD and tips do
    refs: tuple[Ref, ...] = ()  # the session's, before the job
    head: tuple[str | None, str | None] = (None, None)
    history: ReaderSlot = field(default_factory=ReaderSlot)  # the session's (RZG-138)


@dataclass(frozen=True)
class HistoryGrowth:
    """HEAD moved from ``old`` to ``head`` by only adding ``added`` commits, each
    descending from ``old`` (History's prepend, RZG-138): ``head``'s count is
    ``old``'s plus ``added`` (RZG-171)."""

    old: str
    head: str
    added: int


@dataclass(frozen=True)
class JobResult:
    generation: int
    values: tuple[tuple[Refresh, object], ...]  # in PARTS order
    history_complete: bool | None = None  # None: history wasn't loaded
    error: str | None = None
    command_failed: bool = False  # ``error`` is a command's; the parts still loaded
    commands: tuple[GitCommand, ...] = ()  # the job's
    commands_ok: int = 0  # how many of them ran without error, from the first
    targets: tuple[TargetAnswers, ...] = ()  # in the job's ``targets`` order
    notices: tuple[str, ...] = ()  # the commands'
    diverged: tuple[tuple[GitCommand, PullDiverged], ...] = ()  # pulls that found it diverged
    checked: tuple[tuple[GitCommand, SwitchCheck], ...] = ()  # CHECK_SWITCH's answers (RZG-180)
    history_order: HistoryOrder = HistoryOrder.DATE  # the job's (history_complete says if it loaded)
    count_sha: str | None = None  # the HEAD sha COUNT was made at, if it's in values
    history_growth: HistoryGrowth | None = None  # history only gained commits on top
    status_digest: bytes | None = None  # git's status output's, if STATUS was read


@dataclass(frozen=True)
class _Ran:
    """What a job's commands did."""

    ok: int  # how many ran without error, from the first
    error: str | None
    notices: tuple[str, ...]
    diverged: tuple[tuple[GitCommand, PullDiverged], ...]
    checked: tuple[tuple[GitCommand, SwitchCheck], ...]


_UNREAD = object()  # a value the job hasn't read yet


def failed_job(job: SessionJob, exc: Exception) -> JobResult:
    """The result of a job that raised past its parts' catches (a bug, logged by
    BackgroundWorker): its error, and its commands as failed. Nothing is read again."""
    return JobResult(generation=job.generation, values=(), error=error_text(exc),
                     command_failed=bool(job.commands), commands=job.commands,
                     history_order=job.history_order)


def run_job(job: SessionJob) -> JobResult:
    """The job's commands, then its loads (the module's docstring)."""
    ran = _run_commands(job)
    result = _load(job)

    if not job.commands:
        return result

    result = dataclasses.replace(result, commands=job.commands, commands_ok=ran.ok,
                                 notices=ran.notices, diverged=ran.diverged,
                                 checked=ran.checked)

    if ran.error is not None:  # the command's error comes first: it happened first
        result = dataclasses.replace(result, error=ran.error, command_failed=True)

    return result


def _run_commands(job: SessionJob) -> _Ran:
    notices: list[str] = []
    diverged: list[tuple[GitCommand, PullDiverged]] = []
    checked: list[tuple[GitCommand, SwitchCheck]] = []

    for ran, command in enumerate(job.commands):
        try:
            notice = run_command(job.repo, command)
        except Exception as exc:
            # Skip the commands after it, but load the parts: show what really happened.
            return _Ran(ran, _error(exc, command.kind), tuple(notices), tuple(diverged),
                        tuple(checked))

        if isinstance(notice, PullDiverged):
            diverged.append((command, notice))
        elif isinstance(notice, SwitchCheck):
            checked.append((command, notice))
        elif notice:
            notices.append(notice)

    return _Ran(len(job.commands), None, tuple(notices), tuple(diverged), tuple(checked))


def _load(job: SessionJob) -> JobResult:
    values: list[tuple[Refresh, object]] = []
    complete: bool | None = None
    # What the job was asked to read; each step below adds what it read.
    result = JobResult(generation=job.generation, values=(), history_order=job.history_order,
                       targets=tuple(reads.asked() for reads in job.targets))
    head: str | object | None = _UNREAD  # HEAD's sha, read once per job (RZG-156)

    def head_sha() -> str | None:
        nonlocal head

        if head is _UNREAD:
            head = job.repo.head_sha()

        return head  # type: ignore[return-value]

    for part in PARTS:
        wanted = part in job.parts or (part is Refresh.HISTORY and job.more)

        if not wanted:
            continue

        value: object

        try:
            if part is Refresh.HEAD:
                head_pair = job.repo.head()
                head = head_pair[1]
                value = head_pair
            elif part is Refresh.HISTORY:
                history, complete, growth = load_history(job, head_sha())
                result = dataclasses.replace(result, history_growth=growth)
                value = history
            elif part is Refresh.BRANCHES:
                value = tuple(job.repo.branches(job.known_branches))
            elif part is Refresh.OUTGOING:  # from what this job read before it (RZG-178)
                value = _outgoing(job, dict(values))
            elif part is Refresh.COUNT:
                head = head_sha()

                if head is not None and head == job.count_at:
                    continue  # counted at this commit already: the value stands (RZG-154)

                value = job.repo.commit_count(head) if head is not None else 0
                result = dataclasses.replace(result, count_sha=head)
            elif part is Refresh.STATUS:
                digest, files = job.repo.status_if_changed(job.status_digest)
                result = dataclasses.replace(result, status_digest=digest)

                if files is None:
                    continue  # git's output is the same: the session's status stands (RZG-160)

                value = tuple(files)
            else:
                value = _load_part(job.repo, part)
        except Exception as exc:
            return dataclasses.replace(result, values=tuple(values), history_complete=complete,
                                       error=_error(exc, part))

        values.append((part, value))

    result = dataclasses.replace(result, values=tuple(values), history_complete=complete)
    parts_read = dict(values)
    answers = list(result.targets)

    for i, reads in enumerate(job.targets):
        answers[i], error = _read_targets(job, reads, parts_read)

        if error is not None:  # the viewers after it keep their asked answers: read next job
            answers[i] = dataclasses.replace(answers[i], error=error)
            break

    return dataclasses.replace(result, targets=tuple(answers))


def _read_targets(job: SessionJob, reads: TargetReads,
                  parts_read: dict[Refresh, object]) -> tuple[TargetAnswers, str | None]:
    """One viewer's targets, read after the parts; and the error that stopped it."""
    answers = reads.asked()
    commit_files = reads.commit_files
    details_sha = reads.details_sha

    if (details_sha is not None and reads.details_if_refs_changed
            and parts_read.get(Refresh.REFS, job.refs) == job.refs
            and parts_read.get(Refresh.HEAD, job.head) == job.head):
        details_sha = None  # its %D names nothing that changed (RZG-156)
        answers = dataclasses.replace(answers, details=Answer(reads.details_generation))

    # One `git show` for both when they're the same commit's (RZG-156).
    both = details_sha is not None and details_sha == reads.files_sha and reads.files_stash is None

    if reads.files_sha is not None:
        try:
            if reads.files_stash is not None:
                commit_files = tuple(job.repo.stash_files(reads.files_stash))
            elif both:
                files, details = job.repo.commit_files_and_details(reads.files_sha)
                commit_files = tuple(files)
                answers = _answered(answers, "details", details)
                details_sha = None
            else:
                commit_files = tuple(job.repo.commit_files(reads.files_sha))
        except Exception as exc:
            return _answered(answers, "files", None), _error(exc, "the commit's files")

        answers = _answered(answers, "files", commit_files)

    if details_sha is not None:
        try:
            details = job.repo.commit_details(details_sha)
        except Exception as exc:
            return _answered(answers, "details", None), _error(exc, "the commit's details")

        answers = _answered(answers, "details", details)

    if reads.diff is None:
        return answers, None

    status = parts_read.get(Refresh.STATUS, job.status)

    try:
        loaded_diff = load_diff(job.repo, reads.diff, status, commit_files,  # type: ignore[arg-type]
                                unchanged_if=reads.diff_digest)
    except Exception as exc:
        return _answered(answers, "diff", None), _error(exc, "the diff")

    if loaded_diff is None:  # git's output is the same as the value sent's (RZG-160)
        return dataclasses.replace(answers, diff=dataclasses.replace(
            answers.diff, read=True, unchanged=True)), None

    return _answered(answers, "diff", loaded_diff), None


def _answered(answers: TargetAnswers, target: str, value: object) -> TargetAnswers:
    """``answers`` with ``target`` read: ``value`` (None if it failed)."""
    answer = dataclasses.replace(getattr(answers, target), read=True, value=value)
    return dataclasses.replace(answers, **{target: answer})


def _error(exc: Exception, what: object) -> str:
    """The message for a failed load. A bug must not leave the session busy forever."""
    if isinstance(exc, GitError):
        return str(exc)

    log.exception("Loading %s failed", what, exc_info=exc)
    return f"Unexpected error: {exc}"


def _outgoing(job: SessionJob, read: dict[Refresh, object]) -> Outgoing:
    """OUTGOING, from the current branch and the refs this job read (or the session's),
    so it adds no git process to learn either (RZG-178)."""
    branches: tuple[Branch, ...] = read.get(Refresh.BRANCHES, job.known_branches)  # type: ignore[assignment]
    refs: tuple[Ref, ...] = read.get(Refresh.REFS, job.refs)  # type: ignore[assignment]
    current = next((b for b in branches if b.is_current), None)
    return job.repo.outgoing(current, any(r.name.startswith("refs/remotes/") for r in refs))


def _load_part(repo: Repo, part: Refresh) -> object:
    if part is Refresh.HEAD:
        return repo.head()
    if part is Refresh.BRANCHES:
        return tuple(repo.branches())
    if part is Refresh.REFS:
        return tuple(repo.refs())
    if part is Refresh.STASHES:
        return tuple(repo.stashes())
    if part is Refresh.COUNT:
        return repo.commit_count()
    if part is Refresh.REMOTES:
        return repo.remotes_config()
    if part is Refresh.WORKSPACE_FILES:
        return tuple(repo.workspace_files())
    if part is Refresh.LAST_COMMIT:
        return repo.last_commit()

    raise ValueError(f"not a single part: {part!r}")


def load_history(job: SessionJob, head: str | None,
                 ) -> tuple[tuple[Commit, ...], bool | None, HistoryGrowth | None]:
    """The commits to show, whether they reach the first commit (None: as they
    were), and how HEAD's move grew them if it only added commits on top. ``head``:
    HEAD's sha, as the job read it (None before the first commit). The module's
    docstring says how."""
    loaded, slot = job.loaded, job.history
    growth: HistoryGrowth | None = None

    if head is None:
        slot.close()
        return (), True, None  # no commits yet

    if job.reload_history:
        return *_reload(job, head), None

    if loaded and head != loaded[0].sha:
        added = _added(job, loaded[0].sha, head)

        if added is None:
            return *_reload(job, head), None

        reader = slot.fitting(job.repo, loaded[0].sha, job.history_order, len(loaded))

        if reader is not None:
            reader.moved(head, len(added))

        growth = HistoryGrowth(loaded[0].sha, head, len(added))
        loaded = added + loaded

    if not loaded:
        return *_reload(job, head), None
    if not job.more:
        return loaded, None, growth

    reader = (slot.fitting(job.repo, head, job.history_order, len(loaded))
              or slot.start(job.repo, head, job.history_order, skip=len(loaded)))

    if job.down_to is None:
        page, complete = reader.read(HISTORY_PAGE)
    else:
        page, complete = _read_down_to(job.repo, reader, head, len(loaded), *job.down_to)

    if complete:
        slot.close()

    return loaded + tuple(page), complete, growth


def _read_down_to(repo: Repo, reader: LogReader, head: str, loaded: int, sha: str,
                  index: int) -> tuple[list[Commit], bool]:
    """The commits after the ``loaded`` ones down to ``sha``, in whole pages: one read
    down to ``index``, where the search found it. Not there: if ``head`` still reaches
    it, on down to it a page at a time; if not, what was read (RZG-165)."""
    wanted = max(index + 1 - loaded, 1)
    commits, complete = reader.read(-(-wanted // HISTORY_PAGE) * HISTORY_PAGE)
    at = index - loaded

    if complete or (0 <= at < len(commits) and commits[at].sha == sha):
        return commits, complete
    if not repo.is_ancestor(sha, head):
        return commits, complete  # gone: History selects nothing

    found = any(c.sha == sha for c in commits)

    while not found and not complete:
        page, complete = reader.read(HISTORY_PAGE)
        commits += page
        found = any(c.sha == sha for c in page)

    return commits, complete


def _added(job: SessionJob, old: str, head: str) -> tuple[Commit, ...] | None:
    """The commits HEAD's move from ``old`` to ``head`` added, in ``job``'s order, if
    each of them descends from ``old``: its parents are ``old`` or added. Then git
    lists them before ``old`` and below it exactly as before (RZG-138). None if not."""
    added = job.repo.log_range(old, head, job.history_order)
    shas = {c.sha for c in added}

    if not added or not all(c.parents and all(p == old or p in shas for p in c.parents)
                            for c in added):
        return None  # a reset to an older commit, a rewrite, a side branch merged in

    return tuple(added)


def _reload(job: SessionJob, head: str) -> tuple[tuple[Commit, ...], bool]:
    """Read again from ``head``: a page more than was loaded, for commits that are new
    on top, then keep everything down to the oldest commit loaded before, so what the
    user scrolled to and selected is still there. With ``reload_history``, at least the
    pages that were loaded: a deepened shallow clone's old oldest commit may be near
    the top (RZG-152). The reader is left where the next page starts."""
    loaded, page = job.loaded, HISTORY_PAGE
    pages = max(1, -(-len(loaded) // page)) * page  # loaded, in whole pages
    extra = page if job.more else 0
    want = pages + (page if loaded else 0) + extra
    reader = job.history.start(job.repo, head, job.history_order)
    commits, complete = reader.read(want)
    keep = pages + extra

    if loaded:
        oldest = loaded[-1].sha
        found = next((i for i, c in enumerate(commits) if c.sha == oldest), -1)

        if found >= 0:
            least = pages if job.reload_history else 0
            keep = min(want, max(found + 1, least) + extra)

    if keep < len(commits):
        reader.unread(commits[keep:])
        complete = False
    elif complete:
        job.history.close()

    return tuple(commits[:keep]), complete
