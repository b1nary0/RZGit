"""The open repository and its latest data (spec §4.1).

RepoSession is the single owner of "the open repository". It pushes each kind
of data to whoever listens through its own signal, emitted only when the value
changes. Git runs on one worker thread, one job at a time; signals are emitted
on the main thread.

This is the QObject: signals, latest values, queueing and the public commands. A
job's work is ``run_job`` (``session_job.py``); what each command reloads is
``reloads()`` (``refresh.py``); each target the UI asks for is a ``RequestTarget``
(``request_target.py``) (RZG-137).

**Opening.** A failed ``open()`` leaves the current repository open. A successful
one forgets the stored values first, so every signal fires for the new repository
even when its data equals the old one's, ``repo_changed`` first. It drops the
commands that haven't run (they were for the repository that was open), cancels a
network command and stops a search. A session never goes back to no repository: a
window shows one until it closes.

**A job** merges the refreshes asked for while it waits, runs its commands, then
loads its parts and emits them in ``PARTS`` order (``refresh.py``). It stops at the first part
that fails and sends one error: parts already loaded keep their new values, the
rest their old ones. Results of a repository closed or replaced meanwhile are
dropped (``_generation``). After its parts' signals, one ``job_applied(parts)`` names
the parts whose values changed (none: no signal), for listeners that combine parts:
they render once per job (RZG-149). Opening stores nothing itself: the values it
forces arrive in its first job, whose ``job_applied`` names every part it loaded.

**Parts:**
- HEAD is two values read in one process: ``head_changed`` and
  ``head_sha_changed`` each fire only for their own change (a commit fires only the
  sha; a switch between two branches at one commit only the name). The job keeps
  the sha, so HISTORY and COUNT don't resolve HEAD again.
- History loads in pages of ``HISTORY_PAGE``, asking git for one commit more than
  it keeps, to know whether it reached the end. **Paging relies on HEAD:** while
  HEAD is the newest loaded commit, a refresh runs no ``git log`` and a page
  continues where the last ended; when HEAD moved, the job reloads, so ``--skip``
  never repeats or misses commits. A reload keeps everything down to the oldest
  commit loaded before (or as many whole pages, if it is gone), so scrolling and
  the selection survive new commits. A page's tuple starts with the very same
  objects as before, so a listener can tell it's an append. ``history_index`` is
  brought up to date just before ``history_changed``.
- The commit count never runs in the same job as HISTORY (the first page isn't
  delayed by the walk), and is counted once per HEAD: the job carries the sha of
  the last count. ``refresh(recount=True)`` drops it, and the ``--merged`` key:
  replace refs and shallow grafts change both without moving HEAD.
- REFS load with every job that loads BRANCHES or HISTORY, so whatever moves a ref
  reads them again. They don't come from ``git log``'s ``%D``: History runs no
  ``git log`` while HEAD hasn't moved, so a new tag would never show.
- LAST_COMMIT isn't in ``Refresh.ALL``: only Amend's ``refresh(LAST_COMMIT)``
  reads it, never the watcher.
- Worktrees aren't a part: each window's WorktreeReader reads them (§4.4).

**Asked-for targets** (the diff, a commit's files, its details): a request makes
the target current, queues it on the same worker (so it is never read between two
parts of a refresh), and its result is emitted after the job's parts, only when it
differs. A newer request and ``open()`` make older results stale;
``None`` clears the target. The diff is read again by every job that loads
STATUS (a worktree or index target); a commit's files never change, so they
aren't; its details are read again when a job's REFS or HEAD came out different
(``%D`` names both). A target whose job failed before it is queued again by
itself. A selection asks for a commit's files and details one after the other,
so those requests start their job from a zero-delay timer and share it (one
``git show``).

**Commands** go on the same worker as loads, so they never overlap and run in
the order asked for. Each adds the parts it changes, ``reloads(command)``, to its
job, which loads them after the commands (and the diff target with them). A failing command sends its
error and the job skips the commands after it, but still loads its parts, so the
window shows what really happened. ``command_finished(command, ok)`` goes out for
each, after the parts, the error and any notice: the object is the one the method
returned, so a panel tells its own command by identity. ``commands_in_flight``
holds them until then; the watcher uses it to tell the app's own changes.

**Network commands** run on the NetworkWorker: Fetch and Push refresh BRANCHES
when they end, ok or not (the upstream counts); Pull's fetch, when it ends ok,
queues the PULL command here (a local upstream skips the fetch).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import logging
from pathlib import Path
import re

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from rzgit.core.background_worker import BackgroundWorker
from rzgit.core.commit_index import CommitIndex
from rzgit.core.diff_patch import Line
from rzgit.core.diff_request import GIT_CONTEXT, DiffRequest
from rzgit.core.git_commands import CommandKind, GitCommand, PullMode
from rzgit.core.history_search import HistorySearch
from rzgit.core.network_worker import (
    NetworkCommand,
    NetworkKind,
    NetworkResult,
    NetworkWorker,
    pushes_to_upstream,
)
from rzgit.core.refresh import EMPTY, PARTS, RESET, Refresh, reloads
from rzgit.core.request_target import Answer, RequestTarget
from rzgit.core.selection import FileSelection
from rzgit.core.session_job import JobResult, ReaderSlot, SessionJob, failed_job, run_job
from rzgit.core.trust_gate import Ask, TrustGate
from rzgit.git.git_models import (
    Branch,
    Commit,
    CommitDetails,
    FileDiff,
    FileStatus,
    HistoryOrder,
    LastCommit,
    Ref,
    Stash,
)
from rzgit.git.repo import GitError, Repo

log = logging.getLogger(__name__)


class RepoSession(QObject):
    repo_changed = Signal(object)  # Repo | None
    head_changed = Signal(object)  # str | None  (None = detached, or no repo)
    head_sha_changed = Signal(object)  # str | None  (None before the first commit, or no repo)
    branches_changed = Signal(object)  # tuple[Branch, ...]
    refs_changed = Signal(object)  # tuple[Ref, ...]: branches and tags (RZG-77)
    history_changed = Signal(object)  # tuple[Commit, ...]
    status_changed = Signal(object)  # tuple[FileStatus, ...]
    stashes_changed = Signal(object)  # tuple[Stash, ...], newest first
    commit_count_changed = Signal(object)  # int | None  (None: not counted yet)
    diff_changed = Signal(object, object)  # FileSelection | None, FileDiff | None
    commit_files_changed = Signal(object, object)  # sha | None, tuple[FileStatus, ...] | None
    last_commit_changed = Signal(object)  # LastCommit | None  (asked for: Refresh.LAST_COMMIT)
    commit_details_changed = Signal(object, object)  # sha | None, CommitDetails | None
    command_finished = Signal(object, bool)  # GitCommand, whether it ran without error
    error_occurred = Signal(str)
    notice_occurred = Signal(str)  # a command worked, but not quite as asked
    busy_changed = Signal(bool)  # True while git work is queued or running
    remotes_changed = Signal(object)  # tuple[str, ...]: the remotes' names
    workspace_files_changed = Signal(object)  # tuple[str, ...]: tracked *.code-workspace files
    # Network commands, on a worker of their own (spec §4.1).
    network_changed = Signal(object)  # NetworkCommand | None: the one running
    network_progress_changed = Signal(str)  # its latest progress line
    network_finished = Signal(object, bool)  # NetworkCommand, whether it ran without error
    pull_diverged = Signal(object, object)  # GitCommand (the PULL), PullDiverged
    history_matches_changed = Signal(object)  # HistoryMatches: History's filter, as it's found (RZG-88)
    job_applied = Signal(object)  # Refresh: the parts a job changed, after their own signals (RZG-149)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._repo: Repo | None = None
        # Who may open (spec §4.1, RZG-122): the app's gate and the window's question.
        # A session without a gate (tests, a commit window) opens as before.
        self.trust_gate: TrustGate | None = None
        self.ask_trust: Ask | None = None
        self.trust_declined = False  # the last open() was one the user didn't trust
        # Bumped by open(); results of older jobs are dropped.
        self._generation = 0
        self._pending = Refresh(0)  # parts waiting for the next job
        self._running = False
        self._busy = False
        self._history_complete = True  # nothing to page in until a load says otherwise
        self._more_pending = False  # a history page waits for the next job
        self._loading_more = False  # the running job loads a history page
        self._history_order = HistoryOrder.DATE  # how history is listed (spec §4.1)
        self._loaded_order: HistoryOrder | None = None  # the order ``history`` was read in
        # The targets the UI asks for (spec §4.1). The diff's value: its file, its diff,
        # whether it was read whole, and its context lines (None when whole); read
        # again when the status loads, if its request follows the status.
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
        # git's output's digest for the status and the diff, each with the value it gave
        # (the same object): a job sends the digest only while that value stands, so
        # the same output again comes back as unchanged, unparsed (RZG-160).
        self._status_digest: tuple[bytes, object] | None = None
        self._diff_digest: tuple[DiffRequest, bytes, _DiffValue] | None = None
        self._commands: list[GitCommand] = []  # waiting for the next job, in order
        self._job_commands: tuple[GitCommand, ...] = ()  # the running job's
        # One thread: git commands on a repo can clash on index.lock, and
        # in-order jobs can't deliver results out of order. Its results are
        # never dropped there: the generations below say which are current.
        self._worker = BackgroundWorker(self, name="session")
        self._kick = QTimer(self)  # starts a job requests made together share (RZG-156)
        self._kick.setSingleShot(True)
        self._kick.setInterval(0)
        self._kick.timeout.connect(self._on_kick)
        self._values: dict[Refresh, object] = dict(EMPTY)
        self._history_index = CommitIndex()  # history's commits by sha (RZG-153)
        # History's parked git log between pages (RZG-138): jobs read it; the session
        # closes it only while no job runs (_close_history_reader).
        self._history_reader = ReaderSlot()
        # Parts that must emit on their next store even if the value is equal:
        # after switching repos, equal data still belongs to a different repo.
        self._forced = Refresh(0)
        # RZG-154: the HEAD sha the count was made at (None: count next time), and the
        # parts whose skip a ``recount`` turned off until they load (COUNT, BRANCHES).
        # Neither is reset with the repository: a forced part (after open) is walked
        # anyway, and a count made at the same commit is the same count.
        self._count_sha: str | None = None
        self._recount = Refresh(0)
        self._signals = {
            Refresh.HEAD: self.head_changed,
            Refresh.BRANCHES: self.branches_changed,
            Refresh.REFS: self.refs_changed,
            Refresh.HISTORY: self.history_changed,
            Refresh.STATUS: self.status_changed,
            Refresh.STASHES: self.stashes_changed,
            Refresh.COUNT: self.commit_count_changed,
            Refresh.REMOTES: self.remotes_changed,
            Refresh.WORKSPACE_FILES: self.workspace_files_changed,
            Refresh.LAST_COMMIT: self.last_commit_changed,
        }
        # Network commands (spec §4.1): their own worker, so loads go on meanwhile.
        self._network = NetworkWorker(self)
        self._network_generation = 0  # the repo generation the running one is for
        self._network.started.connect(self.network_changed)
        self._network.progress_changed.connect(lambda _command, line: self.network_progress_changed.emit(line))
        self._network.finished.connect(self._on_network_done)
        # History's filter (spec §4.1, "History search"): a worker of its own, too.
        self._search = HistorySearch(self)
        self._search.matches_found.connect(self.history_matches_changed)
        self._search.error_occurred.connect(self.error_occurred)

    # ---- latest values --------------------------------------------------

    @property
    def repo(self) -> Repo | None:
        return self._repo

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def head(self) -> str | None:
        return self._values[Refresh.HEAD][0]  # type: ignore[index]

    @property
    def head_sha(self) -> str | None:
        """The commit HEAD points at; None before the first commit, or with no repo."""
        return self._values[Refresh.HEAD][1]  # type: ignore[index]

    @property
    def branches(self) -> tuple[Branch, ...]:
        return self._values[Refresh.BRANCHES]  # type: ignore[return-value]

    @property
    def refs(self) -> tuple[Ref, ...]:
        """The branches, remote-tracking branches and tags, with their commits (RZG-77)."""
        return self._values[Refresh.REFS]  # type: ignore[return-value]

    @property
    def history(self) -> tuple[Commit, ...]:
        return self._values[Refresh.HISTORY]  # type: ignore[return-value]

    @property
    def history_index(self) -> CommitIndex:
        """Each commit in ``history`` by sha: a lookup that never walks the history.
        Always the same object, brought up to date just before ``history_changed``;
        check its ``commits`` against the history you show before trusting it."""
        return self._history_index

    def history_commit(self, sha: str) -> Commit | None:
        """The commit ``sha`` if it's loaded in ``history``."""
        return self._history_index.get(sha)

    @property
    def history_order(self) -> HistoryOrder:
        return self._history_order

    @property
    def status(self) -> tuple[FileStatus, ...]:
        return self._values[Refresh.STATUS]  # type: ignore[return-value]

    @property
    def stashes(self) -> tuple[Stash, ...]:
        """The stashes, newest first."""
        return self._values[Refresh.STASHES]  # type: ignore[return-value]

    @property
    def commit_count(self) -> int | None:
        """Commits reachable from HEAD, however much history is loaded; None until counted."""
        return self._values[Refresh.COUNT]  # type: ignore[return-value]

    @property
    def remotes(self) -> tuple[str, ...]:
        """The remotes' names, in git's order."""
        return self._values[Refresh.REMOTES].names  # type: ignore[attr-defined]

    @property
    def push_default(self) -> str | None:
        """``remote.pushDefault``, or None if unset (RZG-72)."""
        return self._values[Refresh.REMOTES].push_default  # type: ignore[attr-defined]

    @property
    def workspace_files(self) -> tuple[str, ...]:
        """Tracked ``*.code-workspace`` files, relative to the root (RZG-96)."""
        return self._values[Refresh.WORKSPACE_FILES]  # type: ignore[return-value]

    @property
    def current_branch(self) -> Branch | None:
        """The branch HEAD is on, from ``branches``; None with no repository, on a
        detached HEAD, or before the first commit (spec §4.1)."""
        if self.repo is None:
            return None

        return next((b for b in self.branches if b.is_current and b.name == self.head), None)

    @property
    def can_pull(self) -> bool:
        """Whether the current branch has an upstream to pull from that isn't gone.
        ``pull()`` also needs no network command running."""
        branch = self.current_branch
        return branch is not None and bool(branch.remote) and branch.behind is not None

    @property
    def can_push(self) -> bool:
        """Whether there is a current branch with commits and a remote to push it
        to. ``push()`` also needs no network command running."""
        return self.current_branch is not None and bool(self.remotes)

    @property
    def amend_target(self) -> str | None:
        """The commit Amend replaces: HEAD's (``head_sha``); None before the first
        commit or with no repository."""
        return self.head_sha if self.repo is not None else None

    @property
    def network(self) -> NetworkCommand | None:
        """The network command running, until ``network_changed(None)``."""
        return self._network.running

    @property
    def last_commit(self) -> LastCommit | None:
        """HEAD's commit as last read by ``refresh(Refresh.LAST_COMMIT)``."""
        return self._values[Refresh.LAST_COMMIT]  # type: ignore[return-value]

    @property
    def history_complete(self) -> bool:
        """True once ``history`` reaches the first commit (and with no repo)."""
        return self._history_complete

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
    def commands_in_flight(self) -> tuple[GitCommand, ...]:
        """Commands queued or running, a job's until its ``command_finished``
        signals have gone out (the watcher tells the app's own changes by it)."""
        return self._job_commands + tuple(self._commands)

    # ---- opening and closing ------------------------------------------------

    def open(self, path: str | Path | Repo, *, report: bool = True,
             load: Refresh = Refresh.ALL) -> bool:
        """Open the repository containing ``path`` (or ``path`` itself, a ``Repo``
        already read: the window manager reads it first to find its window, §8.1).

        Checks the folder now; the data loads in the background. On failure,
        reports through ``error_occurred`` (unless not ``report``), keeps the
        current repository open and returns False. ``load``: the parts read at
        once; a commit window reads none (spec §8.1, RZG-84). The others aren't
        emitted for the new repository: they keep their values (empty in a new session).

        With a ``trust_gate``, a repository the user doesn't trust isn't opened: the
        gate asks first (``ask_trust``), and no is a False with no error (spec §4.1).
        """
        gate = self.trust_gate
        self.trust_declined = False

        try:
            repo: Repo | None

            if isinstance(path, Repo):
                trusted = gate is None or gate.check(path, self.ask_trust)
                repo = path if trusted else None
            else:
                repo = Repo(path) if gate is None else gate.repo(path, self.ask_trust)
        except GitError as exc:
            if report:
                self.error_occurred.emit(str(exc))

            return False

        if repo is None:  # the user didn't trust it
            self.trust_declined = True
            return False

        self._repo = repo
        self._generation += 1
        self._network.cancel()  # it was for the repository that was open
        self._search.stop()
        self._close_history_reader()  # it was for the repository that was open
        self._pending = Refresh(0)
        self._more_pending = False
        self._history_complete = True
        self._forced = RESET if load == Refresh.ALL else load
        self._commands = []
        self._drop_targets()
        self.repo_changed.emit(repo)

        if load:
            self.refresh(load)

        return True

    def shutdown(self) -> None:
        """Drop queued work and wait for the running git command (on quit)."""
        self._generation += 1
        self._pending = Refresh(0)
        self._more_pending = False
        self._unpend_targets()
        self._commands = []
        self._network.shutdown()  # cancelled: quitting doesn't wait minutes for a fetch
        self._search.shutdown()
        self._worker.shutdown()  # the running job's result is dropped with it
        self._running, self._job_commands = False, ()
        self._history_reader.close()
        self._set_busy(False)

    # ---- network commands (spec §4.1) --------------------------------------

    def fetch(self) -> NetworkCommand | None:
        """Fetch every remote in the background (``git fetch --all --prune``).

        None with no repository, or while a network command runs. The end comes
        as ``network_changed(None)``, then any error, then ``network_finished``.
        """
        if self._repo is None or self._network.running is not None:
            return None

        command = NetworkCommand(NetworkKind.FETCH)
        self._network_generation = self._generation
        self._network.start(self._repo, command)
        return command

    def pull(self, stash: bool = False) -> NetworkCommand | GitCommand | None:
        """Pull the upstream's commits into the current branch (spec §4.1): fetch
        its remote in the background, then integrate (``--ff-only`` first; a
        diverged branch comes back as ``pull_diverged``). With ``stash``, the
        changes are stashed while integrating. An upstream on ``.`` needs no
        fetch: the command is queued at once. None with no repository, no
        current branch, no upstream, or while a network command runs."""
        branch = self.current_branch

        if self._repo is None or self._network.running is not None or not self.can_pull:
            return None

        assert branch is not None and branch.remote is not None  # can_pull says so

        if branch.remote == ".":
            return self.pull_integrate(PullMode.FF_ONLY, stash)

        command = NetworkCommand(NetworkKind.PULL, remote=branch.remote, branch=branch.name,
                                 stash=stash)
        self._network_generation = self._generation
        self._network.start(self._repo, command)
        return command

    def pull_integrate(self, mode: PullMode, stash: bool = False) -> GitCommand | None:
        """Integrate the current branch's upstream as ``mode`` says, with nothing
        fetched (after ``pull_diverged``, or for an upstream on ``.``)."""
        if self.head is None:
            return None

        return self._command(GitCommand(CommandKind.PULL, branch=self.head, mode=mode,
                                        stash=stash))

    def push(self, remote: str | None = None) -> NetworkCommand | None:
        """Push the current branch in the background (spec §4.1): with no
        ``remote``, to its upstream; with one, to ``remote``/branch, which it
        then tracks (``-u``). Never forced. None with no repository, while a
        network command runs, with no remotes, no current branch with commits,
        or with no ``remote`` and no upstream to push to."""
        branch = self.current_branch

        if self._repo is None or self._network.running is not None or branch is None:
            return None

        if remote is None:
            if not pushes_to_upstream(branch):
                return None

            command = NetworkCommand(NetworkKind.PUSH, remote=branch.remote or "",
                                     branch=branch.name)
        elif remote in self.remotes:
            command = NetworkCommand(NetworkKind.PUSH, remote=remote, branch=branch.name,
                                     track=True)
        else:
            return None

        self._network_generation = self._generation
        self._network.start(self._repo, command)
        return command

    def cancel_network(self) -> None:
        """Kill the running network command, if any; it reports no error."""
        self._network.cancel()

    def _on_network_done(self, result: NetworkResult) -> None:
        self.network_changed.emit(None)

        if self._network_generation != self._generation or self._repo is None:
            return  # for a repository closed meanwhile

        command = result.command

        if result.ok and command.kind is NetworkKind.PULL:
            # Integrate: it reloads everything, the upstream counts too.
            self._command(GitCommand(CommandKind.PULL, branch=command.branch,
                                     stash=command.stash))
        else:
            self.refresh(Refresh.BRANCHES)  # the upstream counts; ok or not, some may have changed

        if result.cancelled:
            return

        if result.error is not None:
            self.error_occurred.emit(result.error)

        self.network_finished.emit(command, result.ok)

    # ---- loading ------------------------------------------------------------

    def refresh(self, parts: Refresh = Refresh.ALL, *, recount: bool = False) -> None:
        """Reload ``parts`` from git in the background; changed ones are emitted.

        A request made while another job is waiting merges into it. A job
        stops at the first part that fails and sends one ``error_occurred``.
        Parts already loaded keep their new values; the rest keep the old.
        History reloads as many commits as are loaded, in whole pages.
        The count and the branches' ``merged`` aren't walked again while HEAD and
        the tips are where they were (RZG-154); ``recount`` walks them anyway, for
        what changes them without moving those (replace refs, a shallow clone's grafts).
        """
        if self._repo is None:
            return

        self._pending |= parts

        if recount:
            self._recount |= Refresh.COUNT | Refresh.BRANCHES

        if not self._running:
            self._start_next()

    def load_more_history(self) -> None:
        """Load the next page of history in the background.

        Does nothing when history is complete or a page is already on its way.
        """
        if (self._repo is None or self._history_complete
                or self._more_pending or self._loading_more):
            return

        self._more_pending = True

        if not self._running:
            self._start_next()

    def set_history_order(self, order: HistoryOrder) -> None:
        """List history in ``order`` from now on, reloading it from the top."""
        if order is self._history_order:
            return

        self._history_order = order
        self._close_history_reader()
        self.refresh(Refresh.HISTORY)

    def search_history(self, patterns: Sequence[re.Pattern[str]] | None,
                       sha_prefix: str | None = None) -> int:
        """Search every commit from HEAD for History's filter, in the background
        (spec §4.1, "History search"): the commits every one of ``patterns`` finds
        something in; the search's id. The matches come as ``history_matches_changed``. A new
        search stops the last one; with neither patterns nor a prefix (or no repo),
        none is started."""
        if self._repo is None:
            patterns, sha_prefix = None, None

        return self._search.start(self._repo, self._history_order, patterns or (), sha_prefix)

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

        if self._diff.ask(request, repo_open=self._repo is not None) and not self._running:
            self._start_next()

    @Slot()
    def clear_diff(self) -> None:
        """No diff target: for a Diff panel's ``destroyed``, so no diff is read while
        none is shown (RZG-160). A bound slot, so Qt drops the connection if the
        session goes first."""
        self.request_diff(None)

    def request_commit_files(self, commit: Commit | None) -> None:
        """Make ``commit`` the commit files target and read the files it changed in
        the background; a ``Stash``'s include its untracked part (spec §4.1). The
        result comes as ``commit_files_changed(sha, files)``; results of older
        requests are dropped. ``None`` clears the target."""
        request = None if commit is None else (
            commit.sha, commit if isinstance(commit, Stash) else None)

        if self._files.ask(request, repo_open=self._repo is not None) and not self._running:
            self._start_soon()

    def request_commit_details(self, sha: str | None) -> None:
        """Make ``sha`` the commit details target and read it in full in the
        background. The result comes as ``commit_details_changed``; results of
        older requests are dropped. ``None`` clears the target. Jobs that load
        the branches or history read it again, for its refs."""
        if self._details.ask(sha, repo_open=self._repo is not None) and not self._running:
            self._start_soon()

    def _start_soon(self) -> None:
        """Start the next job from the event loop, not now: a selection asks for its
        commit's files and details one after the other, and so they share one job and
        one ``git show`` (RZG-156). ``busy`` says so at once."""
        self._set_busy(True)
        self._kick.start()

    def _on_kick(self) -> None:
        if self._running:
            return  # the job that started meanwhile took the requests, or the next will

        if self._repo is not None and self._has_work():
            self._start_next()
        else:
            self._set_busy(False)

    def _has_work(self) -> bool:
        return bool(self._pending or self._more_pending or self._diff.pending
                    or self._files.pending or self._details.pending)

    # ---- commands (spec §4.1) ------------------------------------------------
    # Each returns the queued command, which ``command_finished`` reports, or
    # None with no repo.

    def stage(self, paths: Iterable[str]) -> GitCommand | None:
        """Stage ``paths`` (changes, new files, deletions) in the background."""
        return self._command(GitCommand(CommandKind.STAGE, tuple(paths)))

    def unstage(self, paths: Iterable[str]) -> GitCommand | None:
        """Unstage ``paths``; the working tree keeps its changes."""
        return self._command(GitCommand(CommandKind.UNSTAGE, tuple(paths)))

    def stage_all(self) -> GitCommand | None:
        return self._command(GitCommand(CommandKind.STAGE_ALL))

    def unstage_all(self) -> GitCommand | None:
        return self._command(GitCommand(CommandKind.UNSTAGE_ALL))

    def discard(self, paths: Iterable[str]) -> GitCommand | None:
        """Throw away the unstaged changes to ``paths``; staged ones are kept.
        Untracked files are moved to the trash. Callers confirm first."""
        return self._command(GitCommand(CommandKind.DISCARD, tuple(paths)))

    def stage_lines(self, diff: FileDiff, lines: Iterable[Line]) -> GitCommand | None:
        """Stage the chosen ``(hunk, line)`` lines of ``diff``, the shown worktree diff."""
        return self._lines(CommandKind.STAGE_LINES, diff, lines)

    def unstage_lines(self, diff: FileDiff, lines: Iterable[Line]) -> GitCommand | None:
        """Unstage the chosen lines of ``diff``, the shown index diff."""
        return self._lines(CommandKind.UNSTAGE_LINES, diff, lines)

    def discard_lines(self, diff: FileDiff, lines: Iterable[Line]) -> GitCommand | None:
        """Throw away the chosen lines of ``diff`` from the working tree. No
        undo: callers confirm first."""
        return self._lines(CommandKind.DISCARD_LINES, diff, lines)

    def _lines(self, kind: CommandKind, diff: FileDiff,
               lines: Iterable[Line]) -> GitCommand | None:
        return self._command(GitCommand(kind, (diff.path,), diff=diff, lines=frozenset(lines)))

    def commit(self, message: str) -> GitCommand | None:
        """Commit the staged changes with ``message``."""
        return self._command(GitCommand(CommandKind.COMMIT, message=message))

    def switch_branch(self, name: str, stash: bool = False) -> GitCommand | None:
        """Switch to ``name``; with ``stash``, stash every change first."""
        return self._command(GitCommand(CommandKind.SWITCH, branch=name, stash=stash))

    def create_branch(self, name: str, start: str, switch: bool = False) -> GitCommand | None:
        """A new branch ``name`` at ``start``; ``switch`` to it too."""
        return self._command(
            GitCommand(CommandKind.CREATE_BRANCH, branch=start, new_name=name, switch=switch))

    def rename_branch(self, old: str, new: str) -> GitCommand | None:
        return self._command(GitCommand(CommandKind.RENAME_BRANCH, branch=old, new_name=new))

    def delete_branch(self, name: str, force: bool = False) -> GitCommand | None:
        """Delete ``name``; git refuses an unmerged one unless ``force``.
        Callers confirm first."""
        return self._command(GitCommand(CommandKind.DELETE_BRANCH, branch=name, force=force))

    def merge(self, name: str) -> GitCommand | None:
        """Merge ``name`` into the current branch; a conflict aborts it."""
        return self._command(GitCommand(CommandKind.MERGE, branch=name))

    def rebase(self, onto: str) -> GitCommand | None:
        """Rebase the current branch onto ``onto``; a conflict aborts it.
        Callers confirm first: it rewrites commits."""
        return self._command(GitCommand(CommandKind.REBASE, branch=onto))

    def stash_changes(self, message: str, untracked: bool = True) -> GitCommand | None:
        """Stash the changes, with ``untracked`` files too; "" for git's own message."""
        return self._command(GitCommand(CommandKind.STASH_PUSH, message=message,
                                        untracked=untracked))

    def apply_stash(self, sha: str, pop: bool = False) -> GitCommand | None:
        """Apply stash ``sha`` to the clean working tree, rolled back if it fails;
        with ``pop``, drop it once applied."""
        return self._command(GitCommand(CommandKind.STASH_APPLY, sha=sha, pop=pop))

    def drop_stash(self, sha: str) -> GitCommand | None:
        """Drop stash ``sha``. No undo: callers confirm first."""
        return self._command(GitCommand(CommandKind.STASH_DROP, sha=sha))
    # only the branches.
    def add_worktree(self, path: str, branch: str,
                     start: str | None = None) -> GitCommand | None:
        """A worktree at ``path`` on a new branch ``branch`` from ``start``, or
        on the existing ``branch`` without ``start``."""
        return self._command(GitCommand(CommandKind.WORKTREE_ADD, path=str(path),
                                        branch=branch, start=start))

    def remove_worktree(self, path: str, force: bool = False) -> GitCommand | None:
        """Delete the worktree at ``path``; git refuses one with changes unless
        ``force``. Callers confirm first."""
        return self._command(GitCommand(CommandKind.WORKTREE_REMOVE, path=str(path),
                                        force=force))

    def prune_worktrees(self) -> GitCommand | None:
        """Drop the records of missing worktrees. Callers confirm first."""
        return self._command(GitCommand(CommandKind.WORKTREE_PRUNE))

    def amend(self, message: str) -> GitCommand | None:
        """Replace HEAD's commit with the staged changes, if any, and ``message``."""
        return self._command(GitCommand(CommandKind.AMEND, message=message))

    def _command(self, command: GitCommand) -> GitCommand | None:
        """Queue ``command``; its job then loads ``reloads(command)``, what it changes."""
        if self._repo is None:
            return None

        self._commands.append(command)
        self.refresh(reloads(command))
        return command

    def _close_history_reader(self) -> None:
        """Close the parked git log now if no job runs; a running job's reader is
        closed when it ends (``_on_done``), or replaced by the next job's."""
        if not self._running:
            self._history_reader.close()

    def _drop_targets(self) -> None:
        """Forget the targets and their values (the repo changes)."""
        for target in (self._diff, self._files, self._details):
            target.drop()

    def _unpend_targets(self) -> None:
        for target in (self._diff, self._files, self._details):
            target.pending = False

    def _start_next(self) -> None:
        assert self._repo is not None  # each caller starts a job only while a repo is open
        parts, self._pending = self._pending, Refresh(0)
        more, self._more_pending = self._more_pending, False
        diff, _ = self._diff.take(parts)
        files, _ = self._files.take(parts)
        files_sha, files_stash = files if files is not None else (None, None)

        if parts & (Refresh.BRANCHES | Refresh.HISTORY):
            parts |= Refresh.REFS  # whatever moves a branch or HEAD may move a ref (spec §4.1)

        # A ref read again may be a new tag on the commit shown: its %D (RZG-154). Unless
        # asked for, it is read only if REFS or HEAD come out different (RZG-156).
        details_sha, asked = self._details.take(parts)
        details_if_refs_changed = details_sha is not None and not asked
        commands, self._commands = tuple(self._commands), []
        self._job_commands = commands

        if Refresh.COUNT in parts and (Refresh.HISTORY in parts or more):
            # Count in the next job, so it doesn't delay the history.
            parts &= ~Refresh.COUNT
            self._pending |= Refresh.COUNT

        # Walk the count and --merged again unless what they depend on is known (RZG-154).
        walk = (self._recount | self._forced) & parts
        self._recount &= ~parts
        count_at = None if Refresh.COUNT in walk else self._count_sha
        branches = () if Refresh.BRANCHES in walk else self.branches

        # The first load of a repo starts from nothing, not the old repo's history;
        # so does the first in another order.
        fresh = Refresh.HISTORY in self._forced or self._loaded_order is not self._history_order
        loaded = () if fresh else self.history
        known = self.commit_files or ()
        job = SessionJob(repo=self._repo, generation=self._generation, parts=parts,
                         loaded=loaded, more=more, diff=diff,
                         diff_generation=self._diff.generation, status=self.status,
                         status_digest=self._known_status_digest(),
                         diff_digest=self._known_diff_digest(diff),
                         commands=commands, files_sha=files_sha,
                         files_generation=self._files.generation, commit_files=known,
                         details_sha=details_sha, details_generation=self._details.generation,
                         files_stash=files_stash, history_order=self._history_order,
                         count_at=count_at, known_branches=branches,
                         details_if_refs_changed=details_if_refs_changed, refs=self.refs,
                         head=self._values[Refresh.HEAD],  # type: ignore[arg-type]
                         history=self._history_reader)
        self._running = True
        self._loading_more = more
        self._set_busy(True)
        self._worker.start(lambda: run_job(job), self._on_done,
                           failed=lambda exc: self._on_done(failed_job(job, exc)))

    def _on_done(self, result: JobResult) -> None:
        # _running stays True while the results are emitted: a listener that
        # asks for more (a refresh, the next page) only queues it, and it
        # starts below. Otherwise it would start mid-way and busy would lie.
        self._loading_more = False  # this page has arrived; the next may be asked for

        if result.generation == self._generation:
            if result.history_complete is not None:  # before history_changed fires
                self._history_complete = result.history_complete
                self._loaded_order = result.history_order

            changed = Refresh(0)

            for part, value in result.values:
                if part is Refresh.COUNT:
                    self._count_sha = result.count_sha

                if self._store(part, value):
                    changed |= part

            if result.status_digest is not None:
                self._status_digest = (result.status_digest, self._values[Refresh.STATUS])

            self._files.settle(result.files)
            self._details.settle(result.details)
            # After the parts: a listener of status_changed may have changed the target.
            self._diff.settle(result.diff)
            self._note_diff_digest(result.diff)

            if result.error is not None:
                self.error_occurred.emit(result.error)

                if not result.command_failed:
                    # A count queued behind a failed load would fail too: one error is enough.
                    self._pending &= ~Refresh.COUNT

            changed |= self._store_forced_as_empty()  # parts a failed first load left behind

            if changed:
                self.job_applied.emit(changed)

            for notice in result.notices:
                self.notice_occurred.emit(notice)

            for command, diverged in result.diverged:
                self.pull_diverged.emit(command, diverged)

            for i, command in enumerate(result.commands):
                self.command_finished.emit(command, i < result.commands_ok)

        if result.generation != self._generation:
            self._history_reader.close()  # read for the repository open before

        self._job_commands = ()
        self._running = False

        if self._has_work() and self._repo is not None:
            self._start_next()
        else:
            self._pending = Refresh(0)
            self._more_pending = False
            self._unpend_targets()
            self._set_busy(False)

    def _known_status_digest(self) -> bytes | None:
        """The digest a job may skip the status for: the stored status's, unless a
        forced load must send it whatever it is."""
        known = self._status_digest

        if known is None or Refresh.STATUS in self._forced:
            return None

        digest, value = known
        return digest if value is self._values[Refresh.STATUS] else None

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

    def _set_busy(self, busy: bool) -> None:
        if busy != self._busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    def _store(self, part: Refresh, value: object) -> bool:
        """Keep ``value`` and emit ``part``'s signal, if it changed or was forced.
        Returns whether it did."""
        forced = part in self._forced
        self._forced &= ~part
        old = self._values[part]

        if not forced and old == value:
            return False

        self._values[part] = value

        if part is Refresh.HISTORY:  # before history_changed, which listeners look up in
            self._history_index.update(value)  # type: ignore[arg-type]

        if part is Refresh.HEAD:
            # (branch, sha): each has its own signal, emitted only for its own change.
            for i, signal in enumerate((self.head_changed, self.head_sha_changed)):
                if forced or old[i] != value[i]:  # type: ignore[index]
                    signal.emit(value[i])  # type: ignore[index]
        elif part is Refresh.REMOTES:
            self.remotes_changed.emit(value.names)  # type: ignore[attr-defined]
        else:
            self._signals[part].emit(value)

        return True

    def _store_forced_as_empty(self) -> Refresh:
        """Store the empty value of each part still forced and not queued. Returns them."""
        stored = Refresh(0)

        for part in PARTS:
            if part in self._forced and part not in self._pending:  # queued: still coming
                if part is Refresh.HISTORY:
                    self._history_complete = True

                self._store(part, EMPTY[part])
                stored |= part

        return stored


_DiffValue = tuple[FileSelection | None, FileDiff | None, bool, int | None]
_FilesRequest = tuple[str, Stash | None]
_FilesValue = tuple[str | None, tuple[FileStatus, ...] | None]
_DetailsValue = tuple[str | None, CommitDetails | None]


def _diff_value(request: DiffRequest, diff: FileDiff | None) -> _DiffValue:
    """What ``diff_changed`` sends for a diff read for ``request``."""
    return request.file, diff, request.whole, None if request.whole else request.context
