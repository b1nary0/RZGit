"""One file's diff alone, in a window of its own (spec §8.1, RZG-183).

Opened by the Diff panel's Open in New Window, from a main window or a commit window,
and owned by the main window (``MainWindow.open_diff_window``): it closes when that
window closes or changes repository. It views the main window's session through a
SessionViewer of its own (RZG-170), so it reads only its diff and shows its own read
errors. Its Selection is pinned to the file (``pinned_file``): the file moves between
unstaged and staged with its changes and stays when it has none, so the Diff says so;
a commit's file never changes. Its AppActions are its own, view toggles copied from the
window it came from, then its own; its own Open in New Window is hidden. The rest of
its context is the main window's. A Diff panel and nothing else, in a fixed layout.

One per file and side (``FileSelection``) per main window; the geometry is saved
(``diff_window_geometry``). Later it can grow diff tools of its own.
"""

from __future__ import annotations

import dataclasses
from functools import partial

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QVBoxLayout, QWidget

from rzgit.core.app_settings import AppSettings
from rzgit.core.selection import FileSelection, FileSource, Selection
from rzgit.core.session_viewer import SessionViewer
from rzgit.git.git_models import Commit, Stash
from rzgit.ui.app_actions import AppActions, ViewToggles
from rzgit.ui.layout.layout_host import LayoutHost
from rzgit.ui.layout.layout_model import Area, Arrangement, LayoutState, PanelNode
from rzgit.ui.panels.panel import PanelContext
from rzgit.ui.widgets.amend_box import confirm_pushed_amend

DEFAULT_SIZE = (900, 650)

# The Diff panel, alone (spec §8.1).
DIFF_WINDOW_LAYOUT = LayoutState({Area.MAIN: PanelNode("diff")}, Arrangement.SIDEBAR_LEFT)


class DiffWindow(QWidget):
    closed = Signal()  # after it saved, on a close that was accepted

    def __init__(self, file: FileSelection, commit: Commit | None, main: PanelContext,
                 settings: AppSettings, toggles: ViewToggles):
        """``file`` of the repository open in ``main`` (the main window's context);
        ``commit``: the commit (or stash) it's in, for a commit's file; ``toggles``: the
        view toggles of the window it came from, its start."""
        super().__init__(None)  # top-level, not kept on top of the main window
        repo = main.session.repo

        if repo is None:
            raise ValueError("a diff window needs an open repository")
        if (file.source is FileSource.COMMIT) != (commit is not None):
            raise ValueError("a commit's file comes with its commit, and only then")

        self.settings = settings
        self._repo_name = repo.worktree_name
        self._commit = commit
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self.viewer = viewer = SessionViewer(main.session)  # its own targets (RZG-170)
        self.selection = selection = Selection(main.session, pinned=commit, pinned_file=file)
        actions = AppActions(main.session, selection,
                             confirm_amend=partial(confirm_pushed_amend, main.prompts))
        toggles.apply(actions)
        actions.open_diff_window.setVisible(False)  # it's already alone
        viewer.error_occurred.connect(self._show_error)
        selection.file_changed.connect(self._update_title)
        self.ctx = dataclasses.replace(main, viewer=viewer, selection=selection,
                                       actions=actions)

        self.layout_host = LayoutHost(self.ctx, fixed=True)
        self.layout_host.apply(DIFF_WINDOW_LAYOUT)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.layout_host)

        # Deleted with it, after the panels connected to them.
        for owned in (actions, selection, viewer):
            owned.setParent(self)

        if (geometry := settings.diff_window_geometry) is not None:
            self.restoreGeometry(geometry)
        else:
            self.resize(*DEFAULT_SIZE)

        self._update_title()

    @property
    def file(self) -> FileSelection:
        """The file shown, on the side it's on now."""
        assert self.selection.file is not None  # pinned
        return self.selection.file

    def _update_title(self, _file: object = None) -> None:
        self.setWindowTitle(diff_window_title(self.file, self._commit, self._repo_name))

    def _show_error(self, message: str) -> None:
        self.ctx.prompts.error(self, "Git error", message)

    def closeEvent(self, event: QCloseEvent) -> None:  # Qt's name
        self.settings.diff_window_geometry = self.saveGeometry()
        super().closeEvent(event)

        if event.isAccepted():
            self.viewer.close()  # its target isn't read again
            self.closed.emit()


def diff_window_title(file: FileSelection, commit: Commit | None, repo_name: str) -> str:
    """``<path> (Unstaged) — <worktree>``; Staged, or the commit's short SHA (a stash's
    ``stash@{n}``) for a commit's file."""
    if commit is None:
        side = "Staged" if file.source is FileSource.INDEX else "Unstaged"
    else:
        side = commit.ref if isinstance(commit, Stash) else commit.short_sha

    return f"{file.path} ({side}) — {repo_name}"
