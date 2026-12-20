"""A main window: one repository, its layout and its dialogs (spec §6.3, §8, §8.1).

It builds its layout with ``restore_layout`` and then opens History's tab group on
History when that group is on the Main pane (RZG-55), so a window closed with Diff
in front doesn't open on an empty Diff; other groups keep their saved tab, and a
layout applied later shows as saved. On close it saves the layout (with
``layout_preset`` when the layout is a preset's shape, tab order included) and its
geometry; with several windows the last closed wins.

The last repository is always a main repository (``Repo.main_root``), set on open
and on becoming the active window. At startup it is reopened quietly: if it is
gone, or the user didn't trust it, the status bar says so and the setting is kept
(the drive may be back). Every ``repo_changed`` and every activation touches
``RecentRepos``, so every route to a repository counts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QEvent, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMainWindow,
)

from rzgit.core.app_settings import AppSettings
from rzgit.core.selection import FileSelection
from rzgit.git.git_models import Commit
from rzgit.git.repo import GitError, Repo
from rzgit.ui.app_actions import ViewToggles
from rzgit.ui.branch_dialogs import BranchDialogs
from rzgit.ui.bring_to_front import bring_to_front
from rzgit.ui.commit_window import CommitWindow
from rzgit.ui.diff_window import DiffWindow
from rzgit.ui.discard_dialogs import DiscardDialogs
from rzgit.ui.layout.layout_host import LayoutHost
from rzgit.ui.layout.layout_menu import LayoutMenu
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.layout.layout_format import to_dict
from rzgit.ui.layout.layout_model import Area
from rzgit.ui.layout.layout_presets import DEFAULT_LAYOUT, matching_preset, restore_layout
from rzgit.ui.layout.panels_menu import PanelsMenu
from rzgit.ui.panels.history_panel import HistoryPanel
from rzgit.ui.panels.panel import PanelContext
from rzgit.ui.panels.worktrees_panel import WorktreesPanel
from rzgit.ui.pull_dialogs import PullDialogs
from rzgit.ui.push_dialogs import PushDialogs
from rzgit.ui.recent_repos_menu import RecentReposMenu
from rzgit.ui.stash_dialogs import StashDialogs
from rzgit.ui.trust_dialog import TrustDialog
from rzgit.ui.theme.theme_manager import COLOUR_BLIND, THEME_MODE
from rzgit.ui.window_status_bar import WindowStatusBar
from rzgit.ui.worktree_dialogs import WorktreeDialogs


class WindowDirectory(Protocol):
    """The open main windows (``AppWindows``, spec §8.1), as a window sees them."""

    def window_for(self, root: str | Path) -> MainWindow | None: ...

    def open(self, path: str | Path, *,
             from_window: MainWindow | None = None) -> MainWindow | None: ...

    def show_settings(self) -> None: ...


class MainWindow(QMainWindow):
    closed = Signal()  # after it saved, on a close that was accepted

    def __init__(self, ctx: PanelContext, settings: AppSettings,
                 windows: WindowDirectory, *, layouts: SavedLayouts,
                 restore_geometry: bool = True):
        """``windows``: the app's main windows (§8.1), which own the Settings window
        and open a repository elsewhere. ``layouts``: the app's saved layouts (§6.3).
        ``restore_geometry``: start at the saved size (the first window)."""
        super().__init__()
        self.ctx = ctx
        self.session = session = ctx.session
        # A repository the user doesn't trust is asked about here (spec §4.1).
        session.ask_trust = lambda request: TrustDialog.ask(ctx.prompts, self, request)
        self.settings = settings
        self.windows = windows
        self.layouts = layouts
        self._commit_windows: dict[str, CommitWindow] = {}  # by sha (spec §8.1, RZG-84)
        self._diff_windows: dict[FileSelection, DiffWindow] = {}  # by file (RZG-183)

        self.setWindowTitle("RZGit")
        self.resize(1100, 700)

        if restore_geometry and (geometry := settings.window_geometry) is not None:
            self.restoreGeometry(geometry)

        # Before the panels are built, so the Diff panel starts in the saved view.
        ViewToggles.load(settings).apply(ctx.actions)
        ctx.actions.topo_order.setChecked(settings.topo_order)
        self._check_theme_actions()
        ctx.prefs.changed.connect(self._on_pref_changed)  # any window's choice (§8.1)
        self._build_ui()
        self._build_actions()

        session.repo_changed.connect(self._on_repo_changed)
        session.error_occurred.connect(self._show_error)
        ctx.viewer.error_occurred.connect(self._show_error)  # its own reads' (RZG-170)
        session.notice_occurred.connect(self._show_notice)

    # ---- construction -------------------------------------------------

    def _build_actions(self) -> None:
        actions = self.ctx.actions
        actions.open_repo.triggered.connect(self.choose_repo)
        actions.open_repo_new_window.triggered.connect(self.choose_repo_new_window)
        actions.quit.triggered.connect(QApplication.closeAllWindows)  # every window (§8.1)

        file_menu = self.menuBar().addMenu("&File")
        # First: how a repository is opened most of the time (spec §8, RZG-102).
        file_menu.addMenu(RecentReposMenu(self.ctx.recent, self.open_repo,
                                          self.open_in_window, file_menu))
        file_menu.addSeparator()
        file_menu.addActions([actions.open_repo, actions.open_repo_new_window])
        file_menu.addAction(actions.refresh)
        file_menu.addSeparator()
        file_menu.addAction(actions.quit)

        # Edit, between File and Repository: Settings… alone for now (spec §8, §8.2).
        edit_menu = self.menuBar().addMenu("&Edit")
        edit_menu.addAction(actions.settings)
        actions.settings.triggered.connect(self.show_settings)

        self.discard_dialogs = DiscardDialogs(self, self.session, actions, self.ctx.prompts)
        self.branch_dialogs = BranchDialogs(self, self.session, actions, self.ctx.prompts)
        repo_menu = self.menuBar().addMenu("&Repository")
        repo_menu.addActions([actions.stage, actions.unstage, actions.discard])
        repo_menu.addSeparator()
        repo_menu.addActions([actions.stage_all, actions.unstage_all])
        repo_menu.addSeparator()
        repo_menu.addActions([actions.commit, actions.amend])
        repo_menu.addSeparator()
        repo_menu.addAction(actions.stash_changes)
        repo_menu.addSeparator()
        repo_menu.addActions([actions.fetch, actions.pull, actions.push])
        self.pull_dialogs = PullDialogs(self, self.session, actions, self.ctx.prompts)
        self.push_dialogs = PushDialogs(self, self.session, actions, self.ctx.prompts)
        repo_menu.addSeparator()
        repo_menu.addActions([actions.worktrees, actions.new_worktree])
        actions.worktrees.triggered.connect(self.show_worktrees)
        actions.open_worktree_requested.connect(self.open_in_window)
        actions.open_worktree_here_requested.connect(self.open_repo)
        actions.open_commit_requested.connect(self.open_commit_window)
        actions.open_diff_requested.connect(self.open_diff_window)
        self.stash_dialogs = StashDialogs(self, self.session, actions, self.ctx.prompts)
        self.worktree_dialogs = WorktreeDialogs(
            self, self.session, actions, self.ctx.worktrees,
            open_in_window=self.open_in_window,
            window_for=self.windows.window_for,
            prefs=self.ctx.prefs, prompts=self.ctx.prompts)

        actions.reset_layout.triggered.connect(self.reset_layout)
        view_menu = self.menuBar().addMenu("&View")
        view_menu.addMenu(LayoutMenu(self.layout_host, self.layouts, self.ctx.prompts, view_menu))
        view_menu.addMenu(PanelsMenu(self.layout_host, view_menu))
        view_menu.addSeparator()
        view_menu.addActions([actions.file_tree, actions.side_by_side_diff,
                              actions.whole_file_diff])
        headers_menu = view_menu.addMenu("&Hunk Headers")
        headers_menu.addActions(list(actions.hunk_headers.values()))
        view_menu.addActions([actions.next_difference, actions.previous_difference])
        view_menu.addAction(actions.topo_order)
        view_menu.addSeparator()
        theme_menu = view_menu.addMenu("&Theme")

        for mode, action in actions.theme_modes.items():
            theme_menu.addAction(action)
            action.triggered.connect(lambda _checked=False, mode=mode: self.ctx.theme.set_mode(mode))

        theme_menu.addSeparator()
        theme_menu.addAction(actions.colour_blind)
        actions.colour_blind.toggled.connect(self.ctx.theme.set_colour_blind)
        view_menu.addSeparator()
        view_menu.addAction(actions.reset_layout)

    def _build_ui(self) -> None:
        self.layout_host = LayoutHost(self.ctx)
        settings = self.settings
        state = restore_layout(settings.layout, settings.layout_preset)

        if state.area_of(HistoryPanel.panel_id) is Area.MAIN:  # opens on History (§6.3)
            state = state.with_current_tab(HistoryPanel.panel_id)

        self.layout_host.apply(state)
        self.setCentralWidget(self.layout_host)
        self.status_bar = WindowStatusBar(self.session, self.ctx.saver, self, self.ctx.theme,
                                          self.ctx.updates)
        self.setStatusBar(self.status_bar)

    # ---- behaviour ----------------------------------------------------

    def reset_layout(self) -> None:
        self.layout_host.apply(DEFAULT_LAYOUT)

    def closeEvent(self, event: QCloseEvent) -> None:
        state = self.layout_host.state()
        self.settings.layout = to_dict(state)
        self.settings.layout_preset = matching_preset(state)
        self.settings.window_geometry = self.saveGeometry()
        ViewToggles.of(self.ctx.actions).save(self.settings)
        self.settings.topo_order = self.ctx.actions.topo_order.isChecked()
        super().closeEvent(event)

        if event.isAccepted():
            self.close_commit_windows()
            self.closed.emit()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)

        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self._save_last_repo()
            self._mark_used()

    def _on_pref_changed(self, key: str, _value: object) -> None:
        if key in (THEME_MODE.key, COLOUR_BLIND.key):
            self._check_theme_actions()

    def _check_theme_actions(self) -> None:
        actions, theme = self.ctx.actions, self.ctx.theme
        actions.theme_modes[theme.mode].setChecked(True)
        actions.colour_blind.setChecked(theme.colour_blind)

    def _save_last_repo(self) -> None:
        """The main repository of this window's, even for a linked worktree (§6.3)."""
        if (repo := self.session.repo) is not None:
            self.settings.last_repo = str(repo.main_root)

    def _mark_used(self) -> None:
        """This window's worktree is the one in use: Recently Used (§5.4, §6.3)."""
        if (repo := self.session.repo) is not None:
            self.ctx.recent.touch(repo)

    def open_last_repo(self) -> None:
        """Reopen the last repository, quietly: if it's gone, say so in the status bar
        and keep the setting (its drive may be back next time; spec §6.3). If the user
        didn't trust it (§4.1), say that instead."""
        path = self.settings.last_repo

        if path and not self.session.open(path, report=False):
            if self.session.trust_declined:
                self.status_bar.showMessage(f"Last repository not opened: {path}")
            else:
                self.status_bar.showMessage(f"Last repository not found: {path}")

    def choose_repo(self) -> None:
        if path := self._ask_for_repo():
            self.open_repo(path)

    def choose_repo_new_window(self) -> None:
        """Open a chosen folder in a new window, or raise the one showing it (§8)."""
        if path := self._ask_for_repo():
            self.open_in_window(path)

    def _ask_for_repo(self) -> str:
        repo = self.session.repo
        start = str(repo.root) if repo else ""
        return QFileDialog.getExistingDirectory(self, "Open Git Repository", start)

    def open_repo(self, path: str | Path) -> bool:
        """Open ``path`` here, unless another window shows that worktree: then raise
        that one and leave this window as it is (§8.1). False if it isn't a repo, or
        the user doesn't trust it (§4.1)."""
        gate = self.session.trust_gate

        try:
            repo = Repo(path) if gate is None else gate.repo(path, self.session.ask_trust)
        except GitError as exc:
            self._show_error(str(exc))
            return False

        if repo is None:  # the user didn't trust it (spec §4.1)
            return False

        other = self.windows.window_for(repo.root)

        if other is not None and other is not self:
            bring_to_front(other)
            return True

        return self.session.open(repo)

    def show_settings(self) -> None:
        """Show the app's Settings window, raised (§8.2)."""
        self.windows.show_settings()

    def open_in_window(self, path: str | Path) -> MainWindow | None:
        """The window showing ``path``, raised, or a new one opened on it (§8.1)."""
        return self.windows.open(path, from_window=self)

    def show_worktrees(self) -> None:
        """Show the Worktrees panel if it is hidden, and bring its tab to the front (§8)."""
        self.layout_host.show_panel(WorktreesPanel.panel_id)
        panel = self.layout_host.panels.get(WorktreesPanel.panel_id)

        if panel is not None:
            panel.request_activation()

    @property
    def commit_windows(self) -> tuple[CommitWindow, ...]:
        """This window's open commit windows, in the order opened."""
        return tuple(self._commit_windows.values())

    def open_commit_window(self, commit: Commit) -> CommitWindow | None:
        """Show ``commit`` (or a stash) in a commit window: the one already showing
        it, raised, or a new one (spec §8.1, RZG-84). None with no repository."""
        if (window := self._commit_windows.get(commit.sha)) is None:
            if self.session.repo is None:
                return None

            window = CommitWindow(commit, self.ctx, self.settings)
            self._commit_windows[commit.sha] = window
            # Its Diff's Open in New Window opens a diff window of this one, with its
            # toggles (RZG-183). The connection goes with its actions.
            own = window.ctx.actions
            own.open_diff_requested.connect(
                lambda file, commit, own=own: self.open_diff_window(file, commit,
                                                                    ViewToggles.of(own)))
            window.closed.connect(lambda sha=commit.sha: self._commit_windows.pop(sha, None))

        bring_to_front(window)
        return window

    def close_commit_windows(self) -> None:
        """Close this window's commit and diff windows: it closes, or its repository
        changes."""
        for window in [*self._commit_windows.values(), *self._diff_windows.values()]:
            window.close()

        self._commit_windows.clear()
        self._diff_windows.clear()

    @property
    def diff_windows(self) -> tuple[DiffWindow, ...]:
        """This window's open diff windows, in the order opened (RZG-183)."""
        return tuple(self._diff_windows.values())

    def open_diff_window(self, file: FileSelection, commit: Commit | None = None,
                         toggles: ViewToggles | None = None) -> DiffWindow | None:
        """Show ``file``'s diff alone in a diff window: the one already showing it,
        raised, or a new one (spec §8.1, RZG-183); ``commit``: the commit (or stash) of
        a commit's file; ``toggles``: its view toggles' start (default: this window's).
        None with no repository."""
        window = self._diff_windows.get(file) or next(
            (w for w in self._diff_windows.values() if w.file == file), None)  # moved sides

        if window is None:
            if self.session.repo is None:
                return None

            window = DiffWindow(file, commit, self.ctx, self.settings,
                                toggles or ViewToggles.of(self.ctx.actions))
            self._diff_windows[file] = window
            window.closed.connect(lambda key=file: self._diff_windows.pop(key, None))

        bring_to_front(window)
        return window

    def _on_repo_changed(self, repo: Repo | None) -> None:
        self.close_commit_windows()  # they showed the repository that was open

        if repo is None:
            self.setWindowTitle("RZGit")
        else:
            self.setWindowTitle(f"{repo.worktree_name} — RZGit")
            self._save_last_repo()
            self.ctx.recent.touch(repo)  # every route to opening one (§6.3)


    def _show_error(self, message: str) -> None:
        self.ctx.prompts.error(self, "Git error", message)

    def _show_notice(self, message: str) -> None:
        self.ctx.prompts.tell(self, "RZGit", message)
