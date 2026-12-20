"""Every QAction, defined once (spec §8).

Menus, the Controls panel, context menus and panels all show these same
objects, so text, icon, shortcut and enabled state are set in one place.

The view toggles (Side by Side Diff, Show Files as Tree, Show Whole File, Hunk
Headers, Topological Order, theme and colour-blind) are set by MainWindow from
AppSettings before the panels are built and saved on close, so panels never touch
settings; panels follow ``toggled``. Edit holds only Settings… for now: Copy,
Select All and Find stay the panels' own shortcuts, since window-level actions on
the same keys would clash with them. Each action is enabled only when it has
something to act on; Fetch, Pull and Push turn into Cancel while a network
command runs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QAction, QActionGroup, QIcon, QKeySequence
from PySide6.QtWidgets import QWidget

from rzgit.core.app_settings import AppSettings
from rzgit.core.network_worker import NetworkKind, pushes_to_upstream
from rzgit.core.refresh import Refresh
from rzgit.core.remote_branch import RemoteBranch
from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import FileSource, Selection
from rzgit.git.git_models import Commit, FileDiff, HistoryOrder, LastCommit, Stash
from rzgit.ui.display_text import ahead_text, behind_text
from rzgit.ui.theme.theme_manager import ThemeMode
from rzgit.ui.widgets.plain_text import plain_tip


FETCH_TEXT = "&Fetch"
FETCHING_TEXT = "Fetching…"
PULL_TEXT = "&Pull"
PULLING_TEXT = "Pulling…"
PUSH_TEXT = "Pus&h"  # P, u and s are taken in the Repository menu; Stas&h shares h
PUSHING_TEXT = "Pushing…"
COUNT_PROPERTY = "upstreamCount"  # the ↓n or ↑n on Pull or Push (spec §8, RZG-94)
OPEN_WINDOW_TEXT = "Open in &New Window"  # a commit, stash or branch (spec §5.4, RZG-84, RZG-85)
# The session's parts the actions' states follow (RZG-149).
_ENABLING_PARTS = (Refresh.STATUS | Refresh.HISTORY | Refresh.REMOTES | Refresh.BRANCHES
                   | Refresh.HEAD)


def upstream_count(action: QAction) -> str:
    """The count Pull or Push shows (``↓3``, ``↑1``), "" without one (spec §8, RZG-94).

    The Controls panel draws it in a colour of its own beside the button's icon text,
    which is the text without it; the menu has the whole text."""
    return action.property(COUNT_PROPERTY) or ""


def _set_text(action: QAction, text: str, count: str = "") -> None:
    """``text`` and ``count`` as the menu text; ``text`` alone as the icon text."""
    action.setProperty(COUNT_PROPERTY, count)  # first: setText tells the button
    action.setText(f"{text} {count}" if count else text)
    # Qt's own icon text from ``text``: no "&" mark, no "…" (Pulling… is Pulling).
    action.setIconText(text.replace("&", "").replace("…", "").strip())


class BranchOp(StrEnum):
    """A branch operation the Branches panel asks for (spec §8)."""

    SWITCH = "switch"
    NEW = "new"  # a new branch from it
    RENAME = "rename"
    DELETE = "delete"
    MERGE = "merge"  # it into the current branch
    REBASE = "rebase"  # the current branch onto it


class StashOp(StrEnum):
    """A stash operation the Stash panel asks for (spec §8)."""

    APPLY = "apply"
    POP = "pop"
    DROP = "drop"


class HunkHeaders(StrEnum):
    """The whole-file diff's hunk headers (spec §5.4, §8)."""

    FULL = "full"  # the "@@" rows, where the hunks meet
    SLIM = "slim"  # a row with no text directly above each hunk's first change
    OFF = "off"  # none


@dataclass(frozen=True)
class ViewToggles:
    """The diff and file view toggles of a window (spec §8.1): Side by Side Diff,
    Show Whole File, Hunk Headers, Show Files as Tree. Topological Order isn't one:
    it is the main window's alone, as only History uses it."""

    side_by_side: bool = False
    whole_file: bool = False
    hunk_headers: HunkHeaders = HunkHeaders.SLIM
    file_tree: bool = True

    @classmethod
    def of(cls, actions: AppActions) -> ViewToggles:
        """The toggles ``actions`` has checked."""
        return cls(actions.side_by_side_diff.isChecked(), actions.whole_file_diff.isChecked(),
                   actions.hunk_headers_mode(), actions.file_tree.isChecked())

    def apply(self, actions: AppActions) -> None:
        actions.side_by_side_diff.setChecked(self.side_by_side)
        actions.whole_file_diff.setChecked(self.whole_file)
        actions.hunk_headers[self.hunk_headers].setChecked(True)
        actions.file_tree.setChecked(self.file_tree)

    @classmethod
    def load(cls, settings: AppSettings) -> ViewToggles:
        return cls(settings.side_by_side_diff, settings.whole_file_diff,
                   HunkHeaders(settings.hunk_headers), settings.file_tree)

    def save(self, settings: AppSettings) -> None:
        settings.side_by_side_diff = self.side_by_side
        settings.whole_file_diff = self.whole_file
        settings.hunk_headers = self.hunk_headers.value
        settings.file_tree = self.file_tree


class WorktreeOp(StrEnum):
    """A worktree operation the Worktrees or Branches panel asks for (spec §8)."""

    NEW = "new"  # target: the branch to start from, or "" for none
    REMOVE = "remove"  # target: the worktree's path, as for the rest
    PRUNE = "prune"  # the missing worktrees' records; no target
    OPEN_FOLDER = "open_folder"
    OPEN_TERMINAL = "open_terminal"


# Asks whether to amend a commit that is already pushed, with its box over the widget
# (spec §8): given to AppActions at construction, so no window can leave it out.
AmendConfirmer = Callable[[LastCommit, QWidget], bool]


class AppActions(QObject):
    """Holds the actions and their enabled state. Window-level handlers (the
    Open dialog, closing the window, resetting the layout, confirming a
    discard) are connected by MainWindow; Commit by the Commit panel, which
    holds the message. The question before amending a pushed commit is given at
    construction (``confirm_amend``), and what can run is asked of the session
    (``can_pull``, ``can_push``, ``amend_target``)."""

    # The Diff panel asks to discard lines; MainWindow confirms, then discards (spec §8).
    discard_lines_requested = Signal(object, object)  # FileDiff, frozenset[(hunk, line)]
    # The Branches panel asks for a branch operation; BranchDialogs asks, then runs it.
    # object, not str, for names and paths: a str signal drops a byte that isn't UTF-8
    # (spec §4.1, "Output decoding").
    branch_requested = Signal(object, object)  # BranchOp, branch name
    # The branch button and History ask to check out a remote branch; BranchDialogs asks.
    remote_checkout_requested = Signal(object)  # RemoteBranch
    # History asks to delete a remote branch on its remote; BranchDialogs asks, then
    # deletes it (RZG-181).
    remote_delete_requested = Signal(object)  # RemoteBranch
    # History asks to delete a tag; BranchDialogs asks, then deletes it.
    tag_delete_requested = Signal(object)  # the tag's name
    # The Stash panel asks for a stash operation; StashDialogs asks if need be, then runs it.
    stash_requested = Signal(object, object)  # StashOp, Stash
    # The Worktrees panel asks to open a worktree; MainWindow opens it in a window (§8.1),
    # a window of its own or this one.
    open_worktree_requested = Signal(object)  # the worktree's path
    open_worktree_here_requested = Signal(object)
    # History or Stashes asks to show a commit in a window of its own; MainWindow shows it
    # in a commit window (spec §8.1, RZG-84).
    open_commit_requested = Signal(object)  # Commit or Stash
    # The Diff panel asks to show its file's diff alone; MainWindow shows it in a diff
    # window (spec §8.1, RZG-183); a commit window passes it on to its main window.
    open_diff_requested = Signal(object, object)  # FileSelection, its Commit (None: uncommitted)
    # A worktree operation; WorktreeDialogs asks if need be, then runs it (spec §8).
    worktree_requested = Signal(object, object)  # WorktreeOp, path or branch ("" for none)
    # Pull, when not cancelling one; PullDialogs asks about changes, then pulls (spec §8).
    pull_requested = Signal()
    # Push, when not cancelling one; PushDialogs asks where if need be, then pushes (spec §8).
    push_requested = Signal()

    def __init__(self, session: RepoSession, selection: Selection, *,
                 confirm_amend: AmendConfirmer, parent: QObject | None = None):
        super().__init__(parent)
        self._session, self._selection = session, selection
        self._confirm_amend = confirm_amend
        self.open_repo = self._action(
            "document-open", "&Open Repository…", QKeySequence.StandardKey.Open
        )
        self.open_repo_new_window = self._action(  # RZG-52, spec §8
            "window-new", "Open Repository in &New Window…", "Ctrl+Shift+O"
        )
        self.refresh = self._action(
            "view-refresh", "&Refresh", QKeySequence.StandardKey.Refresh
        )
        self.quit = self._action(
            "application-exit", "&Quit", QKeySequence.StandardKey.Quit
        )
        # Edit → Settings… (spec §8.2, RZG-89): connected by MainWindow.
        self.settings = self._action("configure", "Se&ttings…", "Ctrl+,")
        self.reset_layout = self._action("view-restore", "&Reset Layout")
        self.side_by_side_diff = self._action("view-split-left-right", "&Side by Side Diff")
        self.side_by_side_diff.setCheckable(True)
        # The whole file, not only the changes (spec §8); its hunk headers are one of three.
        self.whole_file_diff = self._action("document-preview", "Show &Whole File")
        self.whole_file_diff.setCheckable(True)
        self._hunk_headers_group = QActionGroup(self)
        self.hunk_headers: dict[HunkHeaders, QAction] = {}

        for headers, text in ((HunkHeaders.FULL, "&Full"), (HunkHeaders.SLIM, "&Slim"),
                              (HunkHeaders.OFF, "&Off")):
            action = QAction(text, self._hunk_headers_group)
            action.setCheckable(True)
            self.hunk_headers[headers] = action

        self.hunk_headers[HunkHeaders.SLIM].setChecked(True)
        # The Diff panel's next and previous block of changes (spec §5.4, RZG-106); the
        # panel steps, and says whether each way has one (set_differences).
        self.next_difference = self._action("go-down", "&Next Difference", "F7")
        self.previous_difference = self._action("go-up", "Pre&vious Difference", "Shift+F7")

        for action, arrow, tip in ((self.next_difference, "↓", "Next difference (F7)"),
                                   (self.previous_difference, "↑", "Previous difference (Shift+F7)")):
            action.setIconText(arrow)  # a bar button's text without an icon theme
            action.setToolTip(plain_tip(tip))
            action.setEnabled(False)

        # The Diff panel's file alone in a window (spec §8.1, RZG-183): enabled with a
        # file shown; a diff window hides its own.
        self.open_diff_window = self._action("window-new", OPEN_WINDOW_TEXT)
        self.open_diff_window.setToolTip(plain_tip("Show this diff alone in a window of its own"))
        self.open_diff_window.triggered.connect(self._on_open_diff)
        self.file_tree = self._action("view-list-tree", "Show Files as &Tree")
        self.file_tree.setCheckable(True)
        self.file_tree.setChecked(True)
        # History's order (spec §4.1): date order unless checked.
        self.topo_order = self._action("view-sort", "&Topological Order")
        self.topo_order.setCheckable(True)
        self.topo_order.toggled.connect(lambda on: session.set_history_order(
            HistoryOrder.TOPO if on else HistoryOrder.DATE))
        # View → Theme: one of three, in ThemeMode's order, checked by MainWindow (spec §8).
        self._theme_group = QActionGroup(self)
        self.theme_modes: dict[ThemeMode, QAction] = {}

        for mode, text in ((ThemeMode.SYSTEM, "&System"), (ThemeMode.LIGHT, "&Light"),
                           (ThemeMode.DARK, "&Dark")):
            action = QAction(text, self._theme_group)
            action.setCheckable(True)
            self.theme_modes[mode] = action

        # ... and below them, colour-blind friendly colours for whichever it is.
        self.colour_blind = QAction("Colour-blind &Friendly Colours", self)
        self.colour_blind.setCheckable(True)

        # Staging (spec §8): on the selected rows of their kind, or on everything.
        self.stage = self._action("list-add", "&Stage", "Ctrl+S")
        self.unstage = self._action("list-remove", "&Unstage", "Ctrl+U")
        self.discard = self._action("edit-undo", "&Discard Changes…", "Ctrl+Backspace")
        self.stage_all = self._action("list-add", "Stage &All", "Ctrl+Shift+S")
        self.unstage_all = self._action("list-remove", "U&nstage All", "Ctrl+Shift+U")
        self.commit = self._action("vcs-commit", "&Commit", "Ctrl+Return")
        self.commit.setShortcuts([QKeySequence("Ctrl+Return"), QKeySequence("Ctrl+Enter")])
        self._commit_ready = False
        # Amend (spec §8): checked on HEAD's commit; unchecked when HEAD moves.
        self.amend = self._action("edit-redo", "&Amend Last Commit")
        self.amend.setCheckable(True)
        self.amend.toggled.connect(self._update_enabled)
        # Stash Changes… (spec §8): connected by StashDialogs, which asks for the message.
        self.stash_changes = self._action("document-save", "Stas&h Changes…")
        # Show Worktrees (spec §8): MainWindow shows the Worktrees panel and raises it.
        self.worktrees = self._action("view-list-details", "Show &Worktrees", "Ctrl+Shift+W")
        # New Worktree… (spec §8): WorktreeDialogs asks for the branch and folder.
        self.new_worktree = self._action("folder-new", "New Wor&ktree…")
        self.new_worktree.triggered.connect(lambda: self.request_worktree(WorktreeOp.NEW))
        # Fetch (spec §8): every remote; while a network command runs, it cancels it.
        self.fetch = self._action("download", FETCH_TEXT)
        self.fetch.triggered.connect(self._on_fetch)
        # Pull (spec §8): the current branch's upstream; while its fetch runs, it cancels it.
        self.pull = self._action("vcs-pull", PULL_TEXT)
        self.pull.triggered.connect(self._on_pull)
        # Push (spec §8): the current branch; while it runs, it cancels it.
        self.push = self._action("vcs-push", PUSH_TEXT)
        self.push.triggered.connect(self._on_push)

        # triggered(bool) would land in refresh's `parts` argument.
        self.refresh.triggered.connect(lambda: session.refresh())
        self.stage.triggered.connect(lambda: self.move(self.selected(FileSource.WORKTREE),
                                                       FileSource.INDEX))
        self.unstage.triggered.connect(lambda: self.move(self.selected(FileSource.INDEX),
                                                         FileSource.WORKTREE))
        self.stage_all.triggered.connect(lambda: session.stage_all())
        self.unstage_all.triggered.connect(lambda: session.unstage_all())
        # Bound methods, not lambdas, on the session: a commit window's actions are
        # deleted before the main window's session, and Qt drops only the connections
        # of a receiver that is gone (RZG-170).
        # Another repository, or HEAD moved (session.amend_target): Amend turns off.
        session.repo_changed.connect(self._amend_off)
        session.head_sha_changed.connect(self._amend_off)
        # The session's parts once per job (RZG-149); the rest as they happen.
        session.job_applied.connect(self._on_job_applied)

        for signal in (session.repo_changed, selection.files_changed, selection.file_changed,
                       session.network_changed):
            signal.connect(self._update_enabled)

        self._update_enabled()

    def set_commit_ready(self, ready: bool) -> None:
        """The Commit panel says whether its message can be committed now."""
        self._commit_ready = ready
        self._update_enabled()

    def set_differences(self, before: bool, after: bool) -> None:
        """The Diff panel says whether it has a difference before and after where you
        are (RZG-106)."""
        self.previous_difference.setEnabled(before)
        self.next_difference.setEnabled(after)

    @Slot()
    def clear_differences(self) -> None:
        """None: for the Diff panel's ``destroyed``, a bound slot as ``clear_commit_ready``."""
        self.set_differences(False, False)

    @Slot()
    def clear_commit_ready(self) -> None:
        """Not ready: for the Commit panel's ``destroyed``. A bound slot, so Qt
        drops the connection if these actions go first (at exit)."""
        self.set_commit_ready(False)

    def confirm_amend(self, last: LastCommit, parent: QWidget) -> bool:
        """Whether to go ahead and amend ``last``: the confirmer given at
        construction answers, with its box over ``parent`` (spec §8)."""
        return self._confirm_amend(last, parent)

    def _on_fetch(self) -> None:
        network = self._session.network

        if network is not None and network.kind is NetworkKind.FETCH:
            self._session.cancel_network()
        elif network is None:
            self._session.fetch()

    def _on_pull(self) -> None:
        network = self._session.network

        if network is not None and network.kind is NetworkKind.PULL:
            self._session.cancel_network()
        elif network is None:
            self.pull_requested.emit()

    def _on_push(self) -> None:
        network = self._session.network

        if network is not None and network.kind is NetworkKind.PUSH:
            self._session.cancel_network()
        elif network is None:
            self.push_requested.emit()

    def move(self, paths: tuple[str, ...], to: FileSource) -> None:
        """Stage ``paths`` (``to`` the index) or unstage them, and have their new
        rows selected once they arrive (spec §4.2)."""
        if not paths:
            return

        self._selection.follow(paths, to)

        if to is FileSource.INDEX:
            self._session.stage(paths)
        else:
            self._session.unstage(paths)

    def request_discard_lines(self, diff: FileDiff, lines: Iterable[tuple[int, int]]) -> None:
        """Ask for the chosen lines of ``diff`` to be discarded, once confirmed."""
        chosen = frozenset(lines)

        if chosen:
            self.discard_lines_requested.emit(diff, chosen)

    def request_branch(self, op: BranchOp, name: str) -> None:
        """Ask for ``op`` on branch ``name``, once confirmed (spec §8)."""
        self.branch_requested.emit(op, name)

    def request_check_out_remote(self, branch: RemoteBranch) -> None:
        """Ask for a local branch tracking remote ``branch``, switched to, once
        confirmed (spec §8, RZG-67)."""
        self.remote_checkout_requested.emit(branch)

    def request_delete_remote(self, branch: RemoteBranch) -> None:
        """Ask for remote ``branch`` to be deleted on its remote, once confirmed
        (spec §8, RZG-181)."""
        self.remote_delete_requested.emit(branch)

    def request_delete_tag(self, name: str) -> None:
        """Ask for tag ``name`` to be deleted, once confirmed (spec §8)."""
        self.tag_delete_requested.emit(name)

    def request_stash(self, op: StashOp, stash: Stash) -> None:
        """Ask for ``op`` on ``stash``, once confirmed where it loses work (spec §8)."""
        self.stash_requested.emit(op, stash)

    def request_open_worktree(self, path: str) -> None:
        """Show the worktree at ``path`` in a main window of its own (spec §8)."""
        self.open_worktree_requested.emit(path)

    def request_open_commit(self, commit: Commit) -> None:
        """Show ``commit`` (or a stash) in a commit window of its own (spec §8.1)."""
        self.open_commit_requested.emit(commit)

    def _on_open_diff(self) -> None:
        file = self._selection.file

        if file is not None:
            self.open_diff_requested.emit(file, self._selection.commit)

    def request_open_worktree_here(self, path: str) -> None:
        """Show the worktree at ``path`` in this window (spec §8)."""
        self.open_worktree_here_requested.emit(path)

    def request_worktree(self, op: WorktreeOp, target: str = "") -> None:
        """Ask for ``op`` on the worktree at ``target`` (for NEW, the branch to
        start from), once confirmed where it loses work (spec §8)."""
        self.worktree_requested.emit(op, target)

    def selected(self, source: FileSource) -> tuple[str, ...]:
        """Paths of the selected rows from ``source`` (Stage, Unstage, Discard)."""
        return tuple(f.path for f in self._selection.files if f.source is source)

    def hunk_headers_mode(self) -> HunkHeaders:
        """The checked one of ``hunk_headers``."""
        return next((h for h, a in self.hunk_headers.items() if a.isChecked()), HunkHeaders.SLIM)

    def _action(
        self, icon: str, text: str, shortcut: QKeySequence.StandardKey | str | None = None
    ) -> QAction:
        action = QAction(QIcon.fromTheme(icon), text, self)

        if isinstance(shortcut, str):
            action.setShortcut(QKeySequence(shortcut))
        elif shortcut is not None:
            action.setShortcuts(shortcut)  # every platform binding, e.g. F5 and the Refresh key

        return action

    def _amend_off(self, _value: object = None) -> None:
        self.amend.setChecked(False)

    def _on_job_applied(self, parts: Refresh) -> None:
        if parts & _ENABLING_PARTS:
            self._update_enabled()

    def _update_enabled(self, *_args: object) -> None:
        session = self._session
        self.refresh.setEnabled(session.repo is not None)
        self.open_diff_window.setEnabled(self._selection.file is not None)
        self.worktrees.setEnabled(session.repo is not None)
        self.new_worktree.setEnabled(session.repo is not None)
        network = session.network
        fetching = network is not None and network.kind is NetworkKind.FETCH
        self.fetch.setEnabled(fetching or (network is None and session.repo is not None
                                           and bool(session.remotes)))
        self.fetch.setText(FETCHING_TEXT if fetching else FETCH_TEXT)
        self.fetch.setToolTip("Fetching… Click to cancel" if fetching else "Fetch every remote")
        self._update_pull(network is not None and network.kind is NetworkKind.PULL,
                          network is None)
        self._update_push(network is not None and network.kind is NetworkKind.PUSH,
                          network is None)
        worktree = bool(self.selected(FileSource.WORKTREE))
        self.stage.setEnabled(worktree)
        self.discard.setEnabled(worktree)
        self.unstage.setEnabled(bool(self.selected(FileSource.INDEX)))
        self.stage_all.setEnabled(any(f.has_unstaged or f.is_untracked for f in session.status))
        staged = any(f.is_staged for f in session.status)
        self.unstage_all.setEnabled(staged)
        self.stash_changes.setEnabled(session.repo is not None and bool(session.status))
        self.amend.setEnabled(session.amend_target is not None)

        if self.amend.isChecked() and not self.amend.isEnabled():
            self.amend.setChecked(False)  # nothing to amend: calls back here
            return

        self.commit.setEnabled((staged or self.amend.isChecked()) and self._commit_ready
                               and session.repo is not None)

    def _update_pull(self, pulling: bool, idle: bool) -> None:
        """Pull's text and state (spec §8): ↓n when behind; Pulling… while it fetches."""
        session = self._session
        branch = session.current_branch
        can_pull = session.can_pull
        self.pull.setEnabled(pulling or (idle and can_pull))

        if pulling:
            _set_text(self.pull, PULLING_TEXT)
            self.pull.setToolTip("Pulling… Click to cancel")
        elif can_pull and branch is not None:
            behind = branch.behind
            _set_text(self.pull, PULL_TEXT, behind_text(behind) if behind else "")
            self.pull.setToolTip(plain_tip(f"Pull {branch.upstream} into {branch.name}"))
        else:
            _set_text(self.pull, PULL_TEXT)
            self.pull.setToolTip("Pull: the current branch has no upstream")

    def _update_push(self, pushing: bool, idle: bool) -> None:
        """Push's text and state (spec §8): ↑n when ahead; Pushing… while it runs."""
        session = self._session
        branch = session.current_branch  # None: detached, or before the first commit
        can_push = session.can_push
        self.push.setEnabled(pushing or (idle and can_push))

        if pushing:
            _set_text(self.push, PUSHING_TEXT)
            self.push.setToolTip("Pushing… Click to cancel")
        elif branch is not None and pushes_to_upstream(branch):
            ahead = branch.ahead
            _set_text(self.push, PUSH_TEXT, ahead_text(ahead) if ahead else "")
            self.push.setToolTip(plain_tip(f"Push {branch.name} to {branch.upstream}"))
        elif can_push and branch is not None:
            _set_text(self.push, PUSH_TEXT)
            self.push.setToolTip(plain_tip(f"Push {branch.name} to a remote and track it"))
        else:
            _set_text(self.push, PUSH_TEXT)
            self.push.setToolTip("Push: no remote, or no branch with commits")
