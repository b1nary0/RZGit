"""Every QAction, defined once (spec §8).

Menus, the Controls panel, context menus and panels all show these same
objects, so text, icon, shortcut and enabled state are set in one place.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from enum import StrEnum

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QAction, QActionGroup, QIcon, QKeySequence

from rzgit.core.network_worker import NetworkKind, pushes_to_upstream
from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import FileSource, Selection
from rzgit.git.git_models import Commit, FileDiff, HistoryOrder, LastCommit, Stash
from rzgit.ui.theme.theme_manager import ThemeMode


FETCH_TEXT = "&Fetch"
FETCHING_TEXT = "Fetching…"
PULL_TEXT = "&Pull"
PULLING_TEXT = "Pulling…"
PUSH_TEXT = "Pus&h"  # P, u and s are taken in the Repository menu; Stas&h shares h
PUSHING_TEXT = "Pushing…"
COUNT_PROPERTY = "upstreamCount"  # the ↓n or ↑n on Pull or Push (spec §8, RZG-94)
OPEN_IN_VSCODE_TEXT = "Open with &VS Code"  # a context menu entry (spec §8, RZG-96)
OPEN_COMMIT_TEXT = "Open in &New Window"  # History's and Stashes' menus (spec §5.4, RZG-84)
NO_FILE_TO_OPEN = "Select a file to open, not a folder."
NO_VSCODE_CHECK = "VS Code isn't set up."  # before MainWindow's VSCodeLauncher sets the check
GO_TO_DEFINITION_TEXT = "Go to &Definition in VS Code"  # the Diff panel's (spec §8, RZG-75)
NO_SYMBOL = "No symbol here."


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


class WorktreeOp(StrEnum):
    """A worktree operation the Worktrees or Branches panel asks for (spec §8)."""

    NEW = "new"  # target: the branch to start from, or "" for none
    REMOVE = "remove"  # target: the worktree's path, as for the rest
    PRUNE = "prune"  # the missing worktrees' records; no target
    OPEN_FOLDER = "open_folder"
    OPEN_TERMINAL = "open_terminal"


class AppActions(QObject):
    """Holds the actions and their enabled state. Window-level handlers (the
    Open dialog, closing the window, resetting the layout, confirming a
    discard) are connected by MainWindow; Commit by the Commit panel, which
    holds the message."""

    # The Diff panel asks to discard lines; MainWindow confirms, then discards (spec §8).
    discard_lines_requested = Signal(object, object)  # FileDiff, frozenset[(hunk, line)]
    # The Branches panel asks for a branch operation; BranchDialogs asks, then runs it.
    branch_requested = Signal(object, str)  # BranchOp, branch name
    # The Stash panel asks for a stash operation; StashDialogs asks if need be, then runs it.
    stash_requested = Signal(object, object)  # StashOp, Stash
    # The Worktrees panel asks to open a worktree; MainWindow opens it in a window (§8.1),
    # a window of its own or this one.
    open_worktree_requested = Signal(str)  # the worktree's path
    open_worktree_here_requested = Signal(str)
    # History or Stashes asks to show a commit in a window of its own; MainWindow shows it
    # in a commit window (spec §8.1, RZG-84).
    open_commit_requested = Signal(object)  # Commit or Stash
    # A worktree operation; WorktreeDialogs asks if need be, then runs it (spec §8).
    worktree_requested = Signal(object, str)  # WorktreeOp, path or branch ("" for none)
    # Pull, when not cancelling one; PullDialogs asks about changes, then pulls (spec §8).
    pull_requested = Signal()
    # Push, when not cancelling one; PushDialogs asks where if need be, then pushes (spec §8).
    push_requested = Signal()
    # Open with VS Code; VSCodeLauncher starts it (spec §8, RZG-96).
    open_in_vscode_requested = Signal(object, object)  # tuple[str, ...] paths, int | None line
    # Go to Definition in VS Code; VSCodeDefinition does it (spec §8, RZG-75).
    definition_requested = Signal(str, object, object)  # symbol, path | None, line | None

    def __init__(self, session: RepoSession, selection: Selection,
                 parent: QObject | None = None):
        super().__init__(parent)
        self._session, self._selection = session, selection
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
        self.file_tree = self._action("view-list-tree", "Show Files as &Tree")
        self.file_tree.setCheckable(True)
        self.file_tree.setChecked(True)
        # History's order (spec §4.1): date order unless checked.
        self.topo_order = self._action("view-sort", "&Topological Order")
        self.topo_order.setCheckable(True)
        self.topo_order.toggled.connect(lambda on: session.set_history_order(
            HistoryOrder.TOPO if on else HistoryOrder.DATE))
        # View → Theme: one of three, checked by MainWindow (spec §8).
        self._theme_group = QActionGroup(self)
        self.theme_modes: dict[ThemeMode, QAction] = {}

        for mode, text in ((ThemeMode.LIGHT, "&Light"), (ThemeMode.DARK, "&Dark"),
                           (ThemeMode.SYSTEM, "&System")):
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
        self.amend.toggled.connect(self._on_amend_toggled)
        self._amend_sha: str | None = None
        self._confirm_amend: Callable[[LastCommit], bool] = lambda _last: True
        self._vscode_check: Callable[[tuple[str, ...]], str | None] = (
            lambda _paths: NO_VSCODE_CHECK)
        self._definition_check: Callable[[], str | None] = lambda: NO_VSCODE_CHECK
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
        # Another repository: its history isn't loaded yet, so don't wait for it.
        session.repo_changed.connect(lambda _repo: self.amend.setChecked(False))

        for signal in (session.repo_changed, session.status_changed, session.history_changed,
                       selection.files_changed, session.remotes_changed,
                       session.network_changed, session.branches_changed,
                       session.head_changed):
            signal.connect(self._update_enabled)

        self._update_enabled()

    def set_commit_ready(self, ready: bool) -> None:
        """The Commit panel says whether its message can be committed now."""
        self._commit_ready = ready
        self._update_enabled()

    @Slot()
    def clear_commit_ready(self) -> None:
        """Not ready: for the Commit panel's ``destroyed``. A bound slot, so Qt
        drops the connection if these actions go first (at exit)."""
        self.set_commit_ready(False)

    def set_amend_confirmer(self, ask: Callable[[LastCommit], bool]) -> None:
        """MainWindow's question before amending ``last`` (spec §8)."""
        self._confirm_amend = ask

    def confirm_amend(self, last: LastCommit) -> bool:
        """Whether to go ahead and amend ``last``: True without a confirmer."""
        return self._confirm_amend(last)

    def _on_amend_toggled(self, checked: bool) -> None:
        history = self._session.history
        self._amend_sha = history[0].sha if checked and history else None
        self._update_enabled()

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

    def set_vscode_check(self, check: Callable[[tuple[str, ...]], str | None]) -> None:
        """Why Open with VS Code can't open paths (relative to the root), or None
        if it can: VSCodeLauncher's."""
        self._vscode_check = check

    def open_in_vscode(self, paths: Sequence[str], parent: QObject,
                       line: int | None = None) -> QAction:
        """A context menu's Open with VS Code entry for ``paths`` (relative to the
        root): one per menu, as its files are the menu's. With ``line``, the first
        opens there. Disabled with no paths, or when the check says why, in its tooltip."""
        paths = tuple(paths)
        action = QAction(QIcon.fromTheme("vscode", QIcon.fromTheme("document-edit")),
                         OPEN_IN_VSCODE_TEXT, parent)
        why = self._vscode_check(paths) if paths else NO_FILE_TO_OPEN
        action.setEnabled(why is None)

        if why is not None:
            action.setToolTip(why)

        action.triggered.connect(lambda: self.open_in_vscode_requested.emit(paths, line))
        return action

    def set_definition_check(self, check: Callable[[], str | None]) -> None:
        """Why Go to Definition in VS Code can't run, or None if it can:
        VSCodeDefinition's (RZG-75)."""
        self._definition_check = check

    def definition_problem(self, symbol: str) -> str | None:
        return self._definition_check() if symbol else NO_SYMBOL

    def go_to_definition(self, symbol: str, path: str | None, line: int | None,
                         parent: QObject) -> QAction:
        """The Diff panel's Go to Definition in VS Code entry, for ``symbol`` seen
        in ``path`` (relative to the root) at its new-side ``line``. Disabled with
        no symbol, or when the check says why, in its tooltip."""
        action = QAction(QIcon.fromTheme("vscode", QIcon.fromTheme("go-jump")),
                         GO_TO_DEFINITION_TEXT + "\tF12", parent)  # the panel's QShortcut
        why = self.definition_problem(symbol)
        action.setEnabled(why is None)

        if why is not None:
            action.setToolTip(why)

        action.triggered.connect(lambda: self.request_definition(symbol, path, line))
        return action

    def request_definition(self, symbol: str, path: str | None, line: int | None) -> bool:
        """F12's: ask for ``symbol``'s definition, unless the check says no."""
        if self.definition_problem(symbol) is not None:
            return False

        self.definition_requested.emit(symbol, path, line)
        return True

    def request_discard_lines(self, diff: FileDiff, lines: Iterable[tuple[int, int]]) -> None:
        """Ask for the chosen lines of ``diff`` to be discarded, once confirmed."""
        chosen = frozenset(lines)

        if chosen:
            self.discard_lines_requested.emit(diff, chosen)

    def request_branch(self, op: BranchOp, name: str) -> None:
        """Ask for ``op`` on branch ``name``, once confirmed (spec §8)."""
        self.branch_requested.emit(op, name)

    def request_stash(self, op: StashOp, stash: Stash) -> None:
        """Ask for ``op`` on ``stash``, once confirmed where it loses work (spec §8)."""
        self.stash_requested.emit(op, stash)

    def request_open_worktree(self, path: str) -> None:
        """Show the worktree at ``path`` in a main window of its own (spec §8)."""
        self.open_worktree_requested.emit(path)

    def request_open_commit(self, commit: Commit) -> None:
        """Show ``commit`` (or a stash) in a commit window of its own (spec §8.1)."""
        self.open_commit_requested.emit(commit)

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

    def _update_enabled(self, *_args: object) -> None:
        session = self._session
        self.refresh.setEnabled(session.repo is not None)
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
        history = session.history
        self.amend.setEnabled(session.repo is not None and bool(history))

        if self.amend.isChecked() and (not self.amend.isEnabled()
                                       or history[0].sha != self._amend_sha):
            self.amend.setChecked(False)  # another repo, or HEAD moved: calls back here
            return

        self.commit.setEnabled((staged or self.amend.isChecked()) and self._commit_ready
                               and session.repo is not None)

    def _update_pull(self, pulling: bool, idle: bool) -> None:
        """Pull's text and state (spec §8): ↓n when behind; Pulling… while it fetches."""
        session = self._session
        branch = next((b for b in session.branches if b.is_current), None)

        if session.repo is None or branch is None or branch.name != session.head:
            branch = None

        can_pull = branch is not None and bool(branch.remote) and branch.behind is not None
        self.pull.setEnabled(pulling or (idle and can_pull))

        if pulling:
            _set_text(self.pull, PULLING_TEXT)
            self.pull.setToolTip("Pulling… Click to cancel")
        elif can_pull:
            behind = branch.behind  # type: ignore[union-attr]
            _set_text(self.pull, PULL_TEXT, f"↓{behind}" if behind else "")
            self.pull.setToolTip(f"Pull {branch.upstream} into {branch.name}")  # type: ignore[union-attr]
        else:
            _set_text(self.pull, PULL_TEXT)
            self.pull.setToolTip("Pull: the current branch has no upstream")

    def _update_push(self, pushing: bool, idle: bool) -> None:
        """Push's text and state (spec §8): ↑n when ahead; Pushing… while it runs."""
        session = self._session
        branch = next((b for b in session.branches if b.is_current), None)

        if session.repo is None or branch is None or branch.name != session.head:
            branch = None  # detached, or before the first commit

        can_push = branch is not None and bool(session.remotes)
        self.push.setEnabled(pushing or (idle and can_push))

        if pushing:
            _set_text(self.push, PUSHING_TEXT)
            self.push.setToolTip("Pushing… Click to cancel")
        elif branch is not None and pushes_to_upstream(branch):
            ahead = branch.ahead
            _set_text(self.push, PUSH_TEXT, f"↑{ahead}" if ahead else "")
            self.push.setToolTip(f"Push {branch.name} to {branch.upstream}")
        elif can_push:
            _set_text(self.push, PUSH_TEXT)
            self.push.setToolTip(f"Push {branch.name} to a remote and track it")  # type: ignore[union-attr]
        else:
            _set_text(self.push, PUSH_TEXT)
            self.push.setToolTip("Push: no remote, or no branch with commits")
