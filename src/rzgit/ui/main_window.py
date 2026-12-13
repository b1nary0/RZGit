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

from PySide6.QtCore import QEvent, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QWidget,
)

from rzgit.core.app_settings import AppSettings
from rzgit.core.network_worker import NetworkCommand, NetworkKind
from rzgit.core.selection import FileSource
from rzgit.git.git_models import Commit, FileDiff, LastCommit
from rzgit.git.repo import GitError, Repo
from rzgit.ui.app_actions import ViewToggles
from rzgit.ui.branch_dialogs import BranchDialogs
from rzgit.ui.commit_window import CommitWindow
from rzgit.ui.layout.layout_host import LayoutHost
from rzgit.ui.layout.layout_menu import LayoutMenu
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.layout.layout_model import Area, to_dict
from rzgit.ui.layout.layout_presets import DEFAULT_LAYOUT, matching_preset, restore_layout
from rzgit.ui.layout.panels_menu import PanelsMenu
from rzgit.ui.panels.history_panel import HistoryPanel
from rzgit.ui.panels.panel import PanelContext
from rzgit.ui.panels.worktrees_panel import WorktreesPanel
from rzgit.ui.pull_dialogs import PullDialogs
from rzgit.ui.push_dialogs import PushDialogs
from rzgit.ui.recent_repos_menu import RecentReposMenu
from rzgit.ui.settings_window import SettingsWindow, show_window
from rzgit.ui.stash_dialogs import StashDialogs
from rzgit.ui.trust_dialog import TrustDialog
from rzgit.ui.widgets.message_box import MessageBox
from rzgit.ui.widgets.plain_text import plain_label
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
                 windows: WindowDirectory | None = None, *, restore_geometry: bool = True,
                 layouts: SavedLayouts | None = None):
        """``windows``: the other main windows (§8.1); without it, everything opens
        here. ``restore_geometry``: start at the saved size (the first window).
        ``layouts``: the app's saved layouts (§6.3); a window alone (tests) keeps its
        own in ``settings``."""
        super().__init__()
        self.ctx = ctx
        self.session = session = ctx.session
        # A repository the user doesn't trust is asked about here (spec §4.1).
        session.ask_trust = lambda request: TrustDialog.ask(self, request)
        self.settings = settings
        self.windows = windows
        self.layouts = layouts if layouts is not None else SavedLayouts(settings, self)
        self._settings_window: SettingsWindow | None = None  # without ``windows`` only
        self._commit_windows: dict[str, CommitWindow] = {}  # by sha (spec §8.1, RZG-84)

        self.setWindowTitle("RZGit")
        self.resize(1100, 700)

        if restore_geometry and (geometry := settings.window_geometry) is not None:
            self.restoreGeometry(geometry)

        # Before the panels are built, so the Diff panel starts in the saved view.
        ViewToggles.load(settings).apply(ctx.actions)
        ctx.actions.topo_order.setChecked(settings.topo_order)
        self._check_theme_actions()
        self._build_ui()
        self._build_actions()

        session.repo_changed.connect(self._on_repo_changed)

        for signal in (session.head_changed, session.history_changed, session.status_changed,
                       session.commit_count_changed):
            signal.connect(self._update_status_bar)

        session.error_occurred.connect(self._show_error)
        session.notice_occurred.connect(self._show_notice)
        session.busy_changed.connect(self._busy_label.setVisible)
        session.network_changed.connect(self._on_network_changed)
        session.network_progress_changed.connect(self._network_label.setText)
        ctx.saver.saved.connect(self._on_saved)  # spec §8.3

    # ---- construction -------------------------------------------------

    def _build_actions(self) -> None:
        actions = self.ctx.actions
        actions.open_repo.triggered.connect(self.choose_repo)
        actions.open_repo_new_window.triggered.connect(self.choose_repo_new_window)
        actions.quit.triggered.connect(QApplication.closeAllWindows)  # every window (§8.1)

        file_menu = self.menuBar().addMenu("&File")
        file_menu.addActions([actions.open_repo, actions.open_repo_new_window])
        file_menu.addMenu(RecentReposMenu(self.ctx.recent, self.open_repo,  # spec §8
                                          self.open_in_window, file_menu))
        file_menu.addAction(actions.refresh)
        file_menu.addSeparator()
        file_menu.addAction(actions.quit)

        # Edit, between File and Repository: Settings… alone for now (spec §8, §8.2).
        edit_menu = self.menuBar().addMenu("&Edit")
        edit_menu.addAction(actions.settings)
        actions.settings.triggered.connect(self.show_settings)

        actions.discard.triggered.connect(self.discard_selected)
        actions.discard_lines_requested.connect(self.discard_lines)
        self.branch_dialogs = BranchDialogs(self, self.session, actions)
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
        self.pull_dialogs = PullDialogs(self, self.session, actions)
        self.push_dialogs = PushDialogs(self, self.session, actions)
        repo_menu.addSeparator()
        repo_menu.addActions([actions.worktrees, actions.new_worktree])
        actions.worktrees.triggered.connect(self.show_worktrees)
        actions.open_worktree_requested.connect(self.open_in_window)
        actions.open_worktree_here_requested.connect(self.open_repo)
        actions.open_commit_requested.connect(self.open_commit_window)
        self.stash_dialogs = StashDialogs(self, self.session, actions)
        self.worktree_dialogs = WorktreeDialogs(
            self, self.session, actions, self.ctx.worktrees,
            open_in_window=self.open_in_window,
            window_for=lambda root: self.windows.window_for(root) if self.windows else None,
            prefs=self.ctx.prefs)
        actions.set_amend_confirmer(self.confirm_amend)

        actions.reset_layout.triggered.connect(self.reset_layout)
        view_menu = self.menuBar().addMenu("&View")
        view_menu.addMenu(LayoutMenu(self.layout_host, self.layouts, view_menu))
        view_menu.addMenu(PanelsMenu(self.layout_host, view_menu))
        view_menu.addSeparator()
        view_menu.addActions([actions.file_tree, actions.side_by_side_diff,
                              actions.whole_file_diff])
        headers_menu = view_menu.addMenu("&Hunk Headers")
        headers_menu.addActions(list(actions.hunk_headers.values()))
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
        self.statusBar().showMessage("No repository open")
        self._saved_notice = QTimer(self)  # "Saved <path>" stays this long (spec §8.3)
        self._saved_notice.setSingleShot(True)
        self._saved_notice.setInterval(SAVED_NOTICE_MS)
        self._saved_notice.timeout.connect(self._update_status_bar)
        # Beside the summary, not replacing it.
        self._busy_label = QLabel("Loading…")
        self._busy_label.setVisible(self.session.busy)
        self.statusBar().addPermanentWidget(self._busy_label)
        # A network command's progress (spec §8), while it runs.
        self._network_label = plain_label()  # a remote's text (spec §8)
        self._network_label.setVisible(False)
        self.statusBar().addPermanentWidget(self._network_label)

    # ---- behaviour ----------------------------------------------------

    def _on_network_changed(self, command: NetworkCommand | None) -> None:
        kind = command.kind if command is not None else NetworkKind.FETCH  # hidden then
        self._network_label.setText({NetworkKind.PULL: "Pulling…",
                                     NetworkKind.PUSH: "Pushing…"}.get(kind, "Fetching…"))
        self._network_label.setVisible(command is not None)

    def reset_layout(self) -> None:
        self.layout_host.apply(DEFAULT_LAYOUT)

    def closeEvent(self, event: QCloseEvent) -> None:
        state = self.layout_host.state()
        self.settings.layout = to_dict(state)
        self.settings.layout_preset = matching_preset(state)
        self.settings.window_geometry = self.saveGeometry()
        ViewToggles.of(self.ctx.actions).save(self.settings)
        self.settings.topo_order = self.ctx.actions.topo_order.isChecked()
        self.settings.theme_mode = self.ctx.theme.mode.value
        self.settings.colour_blind = self.ctx.theme.colour_blind
        super().closeEvent(event)

        if event.isAccepted():
            self.close_commit_windows()
            self.closed.emit()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)

        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            # Another window may have changed the shared theme (§8.1).
            self._check_theme_actions()
            self._save_last_repo()
            self._mark_used()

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

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()

        self.show()
        self.raise_()
        self.activateWindow()

    def discard_selected(self) -> None:
        """Discard the unstaged changes of the selected files, once confirmed."""
        paths = self.ctx.actions.selected(FileSource.WORKTREE)

        if paths and self.confirm_discard(paths):
            self.session.discard(paths)

    def discard_lines(self, diff: FileDiff, lines: frozenset[tuple[int, int]]) -> None:
        """Discard chosen lines of a diff from the working tree, once confirmed."""
        if lines and self.confirm_discard_lines(diff.path, len(lines)):
            self.session.discard_lines(diff, lines)

    def confirm_discard_lines(self, path: str, count: int) -> bool:
        lines = "1 changed line" if count == 1 else f"{count:,} changed lines"
        box = MessageBox(QMessageBox.Icon.Warning, "Discard Lines",
                          f"Discard {lines} of {path}?", parent=self)
        box.setInformativeText("They are removed from the file in the working tree. "
                               "This can't be undone.")
        discard = box.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is discard

    def confirm_amend(self, last: LastCommit) -> bool:
        """Amend ``last``? Asked only if it's pushed (spec §8)."""
        if not last.pushed:
            return True

        box = MessageBox(QMessageBox.Icon.Warning, "Amend",
                          f"Amend {last.sha[:8]}, a pushed commit?", parent=self)
        box.setInformativeText(
            "It is already on a remote branch. Amending replaces it here only: the remote "
            "keeps the old commit, so pushing this branch will need a force push.")
        amend = box.addButton("Amend", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is amend

    def confirm_discard(self, paths: tuple[str, ...]) -> bool:
        shown = "\n".join(paths[:_LISTED])

        if len(paths) > _LISTED:
            shown += f"\n… and {len(paths) - _LISTED:,} more"

        files = "1 file" if len(paths) == 1 else f"{len(paths):,} files"
        box = MessageBox(QMessageBox.Icon.Warning, "Discard Changes",
                          f"Discard the unstaged changes to {files}?", parent=self)
        box.setInformativeText(
            f"{shown}\n\nThis can't be undone. Staged changes are kept, and new "
            "(untracked) files are moved to the trash."
        )
        discard = box.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is discard

    def open_last_repo(self) -> None:
        """Reopen the last repository, quietly: if it's gone, say so in the status bar
        and keep the setting (its drive may be back next time; spec §6.3). If the user
        didn't trust it (§4.1), say that instead."""
        path = self.settings.last_repo

        if path and not self.session.open(path, report=False):
            if self.session.trust_declined:
                self.statusBar().showMessage(f"Last repository not opened: {path}")
            else:
                self.statusBar().showMessage(f"Last repository not found: {path}")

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
        if self.windows is None:
            return self.session.open(path)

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
            other.bring_to_front()
            return True

        return self.session.open(repo)

    def show_settings(self) -> None:
        """Show the app's Settings window, raised (§8.2). Without other windows,
        this window has its own."""
        if self.windows is not None:
            self.windows.show_settings()
            return

        if self._settings_window is None:
            self._settings_window = SettingsWindow(self.ctx.prefs, self.ctx.theme)
            self.closed.connect(self._settings_window.close)

        show_window(self._settings_window)

    def open_in_window(self, path: str | Path) -> MainWindow | None:
        """The window showing ``path``, raised, or a new one opened on it (§8.1).
        Without other windows, ``path`` opens here."""
        if self.windows is None:
            return self if self.open_repo(path) else None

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
            window.closed.connect(lambda sha=commit.sha: self._commit_windows.pop(sha, None))

        show_window(window)
        return window

    def close_commit_windows(self) -> None:
        """Close this window's commit windows: it closes, or its repository changes."""
        for window in list(self._commit_windows.values()):
            window.close()

        self._commit_windows.clear()

    def _on_repo_changed(self, repo: Repo | None) -> None:
        self.close_commit_windows()  # they showed the repository that was open

        if repo is None:
            self.setWindowTitle("RZGit")
        else:
            self.setWindowTitle(f"{repo.worktree_name} — RZGit")
            self._save_last_repo()
            self.ctx.recent.touch(repo)  # every route to opening one (§6.3)

        self._update_status_bar()

    def _show_error(self, message: str) -> None:
        MessageBox.error(self, "Git error", message)

    def _show_notice(self, message: str) -> None:
        MessageBox.information(self, "RZGit", message)

    def _on_saved(self, path: object, origin: object) -> None:
        """A save from this window: say so in the status bar for a while (spec §8.3)."""
        if isinstance(origin, QWidget) and origin.window() is self:
            self.statusBar().showMessage(f"Saved {path}")
            self._saved_notice.start()  # then the summary again

    def _update_status_bar(self, _value: object = None) -> None:
        if self._saved_notice.isActive():
            return  # it comes back when the notice ends

        s = self.session

        if s.repo is None:
            self.statusBar().showMessage("No repository open")
            return

        commits = commit_summary(len(s.history), s.history_complete, s.commit_count)
        self.statusBar().showMessage(
            f"{s.repo.root}  ·  {s.head or 'detached HEAD'}  ·  "
            f"{commits}  ·  {len(s.status)} changed files"
        )


_LISTED = 10  # files named in the discard confirmation
SAVED_NOTICE_MS = 5000  # how long "Saved <path>" shows in the status bar (spec §8.3)


def commit_summary(loaded: int, complete: bool, count: int | None) -> str:
    """"2,421 commits" from the exact count; until it's known, "500+ commits" (spec §8)."""
    if count is None:
        count = loaded

        if not complete:
            return f"{count:,}+ commits"

    return f"{count:,} commit" + ("" if count == 1 else "s")
