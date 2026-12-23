"""A main window's status bar (spec §8, §8.3): the repository, its branch, the
commits loaded and counted and the changed files, once per job that changes them
(RZG-149); "Saved <path>" for a while after a save from the window; and, beside
the summary, "Loading…" while the session works and a network command's
progress; and the app's version, "RZGit <version>", in the bottom-right corner
(RZG-177), with the badge saying whether it's the newest (``UpdateBadge``, RZG-182),
when the app checks (``updates``)."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLabel, QStatusBar, QWidget

from rzgit.core.network_worker import NetworkCommand, NetworkKind
from rzgit.core.refresh import Refresh
from rzgit.core.repo_session import RepoSession
from rzgit.core.update_check import UpdateCheck
from rzgit.ui.display_text import count_phrase, head_label
from rzgit.ui.save_dialog import SaveDialog
from rzgit.ui.theme.theme_manager import ThemeManager
from rzgit.ui.widgets.update_badge import UpdateBadge
from rzgit.ui.widgets.plain_text import plain_label

# What the summary shows: the branch, the commits loaded and counted, the changes.
_SUMMARY_PARTS = Refresh.HEAD | Refresh.HISTORY | Refresh.COUNT | Refresh.STATUS
SAVED_NOTICE_MS = 5000  # how long "Saved <path>" shows (spec §8.3)


def commit_summary(loaded: int, complete: bool, count: int | None) -> str:
    """"2,421 commits" from the exact count; until it's known, "500+ commits" (spec §8)."""
    if count is None:
        count = loaded

        if not complete:
            return f"{count:,}+ commits"

    return count_phrase(count, "commit", "commits")


class WindowStatusBar(QStatusBar):
    def __init__(self, session: RepoSession, saver: SaveDialog, window: QWidget,
                 theme: ThemeManager, updates: UpdateCheck | None = None):
        """``saver``: the app's, whose saves from ``window`` are noticed here;
        ``updates``: the app's check of its version, if it checks (RZG-182)."""
        super().__init__(window)
        self._session, self._window = session, window
        self.showMessage("No repository open")
        self.saved_notice = QTimer(self)  # "Saved <path>" stays this long
        self.saved_notice.setSingleShot(True)
        self.saved_notice.setInterval(SAVED_NOTICE_MS)
        self.saved_notice.timeout.connect(self.update_summary)
        # Beside the summary, not replacing it.
        self.busy_label = QLabel("Loading…")
        self.busy_label.setVisible(session.busy)
        self.addPermanentWidget(self.busy_label)
        # A network command's progress (spec §8), while it runs.
        self.network_label = plain_label()  # a remote's text (spec §8)
        self.network_label.setVisible(False)
        self.addPermanentWidget(self.network_label)
        # Added last, so the corner is always its (RZG-177). The version app.py set.
        self.version_label = plain_label(f"RZGit {QApplication.applicationVersion()}")
        self.addPermanentWidget(self.version_label)
        # Right of the version: whether it's the newest; hidden with no check.
        self.update_badge = UpdateBadge(theme.current)
        self.addPermanentWidget(self.update_badge)
        theme.theme_changed.connect(self.update_badge.set_theme)

        if updates is not None:
            self.update_badge.set_state(updates.state)
            updates.changed.connect(self.update_badge.set_state)
            self.update_badge.clicked.connect(updates.check)  # RZG-185

        session.repo_changed.connect(self.update_summary)
        session.job_applied.connect(self._on_job_applied)
        session.busy_changed.connect(self.busy_label.setVisible)
        session.network_changed.connect(self._on_network_changed)
        session.network_progress_changed.connect(self.network_label.setText)
        saver.saved.connect(self._on_saved)

    def update_summary(self, _value: object = None) -> None:
        """Show the summary, unless "Saved <path>" is still showing."""
        if self.saved_notice.isActive():
            return  # it comes back when the notice ends

        s = self._session

        if s.repo is None:
            self.showMessage("No repository open")
            return

        commits = commit_summary(len(s.history), s.history_complete, s.commit_count)
        files = count_phrase(len(s.status), "changed file", "changed files")
        head = head_label(s.head, s.head_sha)
        self.showMessage(f"{s.repo.root}  ·  {head}  ·  {commits}  ·  {files}")

    def _on_job_applied(self, parts: Refresh) -> None:
        if parts & _SUMMARY_PARTS:  # once per job (RZG-149)
            self.update_summary()

    def _on_saved(self, path: object, origin: object) -> None:
        """A save from this window: say so for a while (spec §8.3)."""
        if isinstance(origin, QWidget) and origin.window() is self._window:
            self.showMessage(f"Saved {path}")
            self.saved_notice.start()  # then the summary again

    def _on_network_changed(self, command: NetworkCommand | None) -> None:
        kind = command.kind if command is not None else NetworkKind.FETCH  # hidden then

        if command is not None and kind is NetworkKind.DELETE:
            self.network_label.setText(f"Deleting {command.branch} from {command.remote}…")
        else:
            self.network_label.setText({NetworkKind.PULL: "Pulling…",
                                        NetworkKind.PUSH: "Pushing…"}.get(kind, "Fetching…"))

        self.network_label.setVisible(command is not None)
