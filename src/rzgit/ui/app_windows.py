"""The open main windows (spec §8.1).

Made once by app.py. Each main window gets its own RepoSession, RepoWatcher,
WorktreeReader, Selection and AppActions; the settings, theme, commit drafts, column
choices, sort orders and recent repositories are shared.
A worktree is shown in at most one window: opening it again raises that one.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QApplication, QStyle, QWidget

from rzgit.core.app_settings import AppSettings
from rzgit.core.column_prefs import ColumnPrefs
from rzgit.core.commit_drafts import CommitDrafts
from rzgit.core.preferences import Preferences
from rzgit.core.recent_repos import RecentRepos
from rzgit.core.repo_session import RepoSession
from rzgit.core.repo_watcher import RepoWatcher, watch_cap
from rzgit.core.selection import Selection
from rzgit.core.session_viewer import SessionViewer
from rzgit.core.sort_prefs import SortPrefs
from rzgit.core.trust_gate import TrustGate
from rzgit.core.update_check import UpdateCheck
from rzgit.core.worktree_reader import WorktreeReader
from rzgit.git.repo import GitError, canonical_path
from rzgit.ui.app_actions import AppActions
from rzgit.ui.bring_to_front import bring_to_front
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.main_window import MainWindow
from rzgit.core.find_query import FindOptions
from rzgit.ui.panels.panel import PanelContext
from rzgit.ui.save_dialog import SaveDialog
from rzgit.ui.settings_window import SettingsWindow
from rzgit.ui.theme.theme_manager import ThemeManager
from rzgit.ui.trust_dialog import TrustDialog
from rzgit.ui.vscode import VSCode
from rzgit.ui.widgets.amend_box import confirm_pushed_amend
from rzgit.ui.widgets.message_box import Prompts


@dataclass(eq=False)
class _Window:
    """One main window and the objects that are its own."""

    window: MainWindow
    session: RepoSession
    watcher: RepoWatcher
    worktrees: WorktreeReader
    selection: Selection
    actions: AppActions
    stopped: bool = False

    def shutdown(self) -> None:
        """Stop its work: the session waits for a git command still running."""
        if not self.stopped:
            self.stopped = True
            self.watcher.shutdown()
            self.worktrees.shutdown()
            self.session.shutdown()


class AppWindows(QObject):
    def __init__(self, app: QApplication, settings: AppSettings, theme: ThemeManager,
                 drafts: CommitDrafts, columns: ColumnPrefs, sorts: SortPrefs,
                 parent: QObject | None = None, *, prefs: Preferences,
                 recent: RecentRepos, saver: SaveDialog, layouts: SavedLayouts,
                 find: FindOptions, prompts: Prompts, updates: UpdateCheck | None = None):
        """``prefs``: the app's settings (§8.2); ``recent``: the repositories opened
        recently (§6.3); ``saver``: saving files (§8.3); ``layouts``: the saved layouts
        (§6.3); ``find``: the find bars' toggles (§5.4); ``prompts``: every box (§8);
        ``updates``: whether RZGit is the newest version (§11, RZG-182), app.py's only.
        app.py makes one of each."""
        super().__init__(parent)
        self._prefs, self._recent, self._saver = prefs, recent, saver
        self._layouts, self._find, self._prompts = layouts, find, prompts
        self._updates = updates
        self._settings_window: SettingsWindow | None = None
        self._app = app
        self._settings = settings
        self._theme = theme
        self._drafts = drafts
        self._columns = columns
        self._sorts = sorts
        # One for the app: no window opens a repository the user doesn't trust (§4.1).
        self.gate = TrustGate(settings)
        self._open: list[_Window] = []
        # Every window follows its repository while the app is active (spec §4.3).
        app.applicationStateChanged.connect(self._on_app_state)

    # ---- the API (spec §8.1) --------------------------------------------------

    def windows(self) -> tuple[MainWindow, ...]:
        """The open main windows, in the order opened."""
        return tuple(w.window for w in self._open)

    def window_for(self, root: str | Path) -> MainWindow | None:
        """The window showing the worktree at ``root``, if one does."""
        root = canonical_path(root)

        for w in self._open:
            repo = w.session.repo

            if repo is not None and repo.root == root:
                return w.window

        return None

    def open(self, path: str | Path, *,
             from_window: MainWindow | None = None) -> MainWindow | None:
        """The window showing the worktree at ``path``, raised; else a new window
        opened on it. None if ``path`` isn't a repository (the error is shown), or
        the user doesn't trust it (spec §4.1)."""
        try:
            repo = self.gate.repo(
                path, lambda request: TrustDialog.ask(self._prompts, from_window, request))
        except GitError as exc:
            self._prompts.error(from_window, "Git error", str(exc))
            return None

        if repo is None:
            return None

        if (window := self.window_for(repo.root)) is not None:
            bring_to_front(window)
            return window

        placed = (from_window or self._anchor()) is not None  # beside another window
        window = self.new_window(from_window=from_window)
        window.session.open(repo)
        window.show()

        if placed:  # its minimum can grow once shown, so its size too
            keep_on_screen(window, window.screen().availableGeometry())

        return window

    def new_window(self, *, from_window: MainWindow | None = None) -> MainWindow:
        """A main window with no repository open, not shown yet. The first one
        starts at the saved geometry; later ones are placed by the window they're
        opened from (``from_window``, else the active one)."""
        anchor = from_window or self._anchor()
        session = RepoSession()
        session.trust_gate = self.gate  # every route that opens a repository asks (§4.1)
        watcher = RepoWatcher(session, max_folders=watch_cap())
        worktrees = WorktreeReader(session)
        viewer = SessionViewer(session)
        selection = Selection(session)
        actions = AppActions(session, selection,
                             confirm_amend=partial(confirm_pushed_amend, self._prompts))
        vscode = VSCode(session, self._prefs, self._prompts)  # its commit windows share it
        ctx = PanelContext(session=session, viewer=viewer, selection=selection, theme=self._theme,
                           actions=actions, drafts=self._drafts, columns=self._columns,
                           sorts=self._sorts, vscode=vscode, worktrees=worktrees,
                           prefs=self._prefs, recent=self._recent, saver=self._saver,
                           find=self._find, prompts=self._prompts, updates=self._updates)
        window = MainWindow(ctx, self._settings, self, restore_geometry=anchor is None,
                            layouts=self._layouts)
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        # Its own objects are deleted with it (after its panels, which are connected
        # to them), the session last.
        for owned in (vscode, watcher, worktrees, actions, selection, viewer, session):
            owned.setParent(window)

        if anchor is not None:
            place_beside(window, anchor)

        if self._updates is not None:  # the agent may only now hold the key (RZG-185)
            session.network_succeeded.connect(self._updates.check)

        record = _Window(window=window, session=session, watcher=watcher, worktrees=worktrees,
                         selection=selection, actions=actions)
        self._open.append(record)
        window.closed.connect(lambda: self._on_closed(record))
        active = self._app.applicationState() == Qt.ApplicationState.ApplicationActive
        watcher.set_active(active)
        worktrees.set_active(active)
        return window

    def show_settings(self) -> None:
        """Show the app's one Settings window, raised (spec §8.2)."""
        if self._settings_window is None:
            self._settings_window = SettingsWindow(self._prefs, self._theme,
                                                   prompts=self._prompts)

        bring_to_front(self._settings_window)

    @property
    def settings_window(self) -> SettingsWindow | None:
        """The Settings window, once it has been shown."""
        return self._settings_window

    def shutdown(self) -> None:
        """Stop every window's work, and write the drafts still waiting (app.py, after
        the event loop)."""
        for w in self._open:
            w.shutdown()

        self._drafts.flush()

    # ---- internals ------------------------------------------------------------

    def _anchor(self) -> MainWindow | None:
        active = self._app.activeWindow()

        for w in self._open:
            if w.window is active:
                return w.window

        return self._open[-1].window if self._open else None

    def _on_app_state(self, state: Qt.ApplicationState) -> None:
        active = state == Qt.ApplicationState.ApplicationActive

        for w in self._open:
            w.watcher.set_active(active)
            w.worktrees.set_active(active)

    def _on_closed(self, record: _Window) -> None:
        if record not in self._open:
            return

        self._open.remove(record)
        record.shutdown()  # then deleted with the window (WA_DeleteOnClose)

        if not self._open and self._settings_window is not None:
            self._settings_window.close()  # it doesn't outlive the main windows (§8.2)


def place_beside(window: MainWindow, anchor: MainWindow) -> None:
    """Half the width and height of the screen's available area (a quarter of a
    maximized window), or the window's minimum size if larger, down and right of
    ``anchor`` by a title bar's height, kept on the screen. Where windows can't be
    placed (Wayland) only the size applies. Its minimum can grow once shown (panels
    fill in): the one opening it keeps it on the screen again then."""
    screen = anchor.screen()
    area = screen.availableGeometry()
    # No smaller than its minimum, which applies once shown: keep that on the screen.
    window.resize(QSize(area.width() // 2, area.height() // 2)
                  .expandedTo(window.minimumSizeHint()))
    step = anchor.style().pixelMetric(QStyle.PixelMetric.PM_TitleBarHeight)
    window.move(anchor.pos() + QPoint(step, step))
    keep_on_screen(window, area)


def keep_on_screen(window: QWidget, area: QRect) -> None:
    """Move ``window`` up and left as far as needed to have it all in ``area``, and
    down and right to have its top-left corner in it. Its size is the one it's about
    to have: it grows to a larger minimum at the next layout."""
    size, pos = window.size().expandedTo(window.minimumSizeHint()), window.pos()
    x = max(area.left(), min(pos.x(), area.right() + 1 - size.width()))
    y = max(area.top(), min(pos.y(), area.bottom() + 1 - size.height()))

    if (x, y) != (pos.x(), pos.y()):
        window.move(x, y)
