"""Shared test helpers (spec §10)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

# Must be set before Qt picks a platform plugin.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if TYPE_CHECKING:
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QApplication

    from rzgit.core.repo_session import RepoSession
    from rzgit.ui.layout.layout_model import LayoutNode, LayoutState
    from rzgit.ui.panels.panel import PanelContext


def qt_app() -> QApplication:
    """The one QApplication shared by every test in the run.

    Qt is imported here, not at module level, so git-only tests never load it.
    """
    from PySide6.QtWidgets import QApplication

    from rzgit.core.gc_on_main_thread import GcOnMainThread

    app = QApplication.instance()

    if app is None:
        app = QApplication([])

    GcOnMainThread.install(app)  # as the app does (spec §4.1)
    return app


# ---- throwaway repositories ------------------------------------------------


def git(cwd: str | Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return proc.stdout


def make_repo(path: str | Path) -> Path:
    """Initialise an empty repo on ``main`` at ``path`` with a local identity."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test User")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")
    return path


def commit_file(repo: str | Path, name: str, content: str, message: str) -> None:
    (Path(repo) / name).write_text(content)
    git(repo, "add", name)
    git(repo, "commit", "-m", message)


def make_branched_repo(path: str | Path) -> Path:
    """A repo whose date order and topological order differ (RZG-58): ``a``; then
    ``s1`` on a side branch, ``m1`` on main, ``s2`` on the side branch, each a
    minute later; then ``merge`` of the side branch into main."""
    repo = make_repo(path)
    minute = iter(range(1, 10))

    def commit(name: str, message: str) -> None:
        date = f"2026-01-01T00:0{next(minute)}:00Z"
        (repo / name).write_text(message)
        env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        subprocess.run(["git", "add", name], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", message], cwd=repo, check=True,
                       capture_output=True, env=env)

    commit("a.txt", "a")
    git(repo, "switch", "-q", "-c", "side")
    commit("s.txt", "s1")
    git(repo, "switch", "-q", "main")
    commit("m.txt", "m1")
    git(repo, "switch", "-q", "side")
    commit("s.txt", "s2")
    git(repo, "switch", "-q", "main")
    date = "2026-01-01T00:09:00Z"
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    subprocess.run(["git", "merge", "-q", "--no-ff", "-m", "merge", "side"], cwd=repo,
                   check=True, capture_output=True, env=env)
    return repo


def wait_idle(session: RepoSession, timeout: float = 10.0) -> None:
    """Process events until the session's git worker has nothing left to do."""
    from PySide6.QtCore import QCoreApplication, QThread

    deadline = time.monotonic() + timeout

    while session.busy:
        if time.monotonic() > deadline:
            raise AssertionError(f"session still busy after {timeout}s")

        QCoreApplication.processEvents()
        QThread.msleep(1)


def pump(ms: int) -> None:
    """Process events for ``ms`` milliseconds."""
    from PySide6.QtCore import QCoreApplication, QThread

    deadline = time.monotonic() + ms / 1000

    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        QThread.msleep(1)


# ---- signals ---------------------------------------------------------------


class SignalRecorder:
    """Records emissions of several signals of one object, in order.

    ``events`` is a list of ``(signal_name, value)``.
    """

    def __init__(self, obj: QObject, *names: str):
        self.events: list[tuple[str, object]] = []

        for name in names:
            getattr(obj, name).connect(
                lambda *args, name=name: self.events.append(
                    (name, args[0] if args else None)
                )
            )

    def names(self) -> list[str]:
        return [name for name, _ in self.events]

    def values(self, name: str) -> list[object]:
        return [value for n, value in self.events if n == name]

    def clear(self) -> None:
        self.events.clear()


# ---- panels ----------------------------------------------------------------


def request_signals(actions) -> dict[str, bool]:
    """Each ``*_requested`` signal of ``actions`` (an AppActions), read from its
    meta-object so a new one is included: whether anything is connected to it."""
    from PySide6.QtCore import QMetaMethod

    meta = actions.metaObject()
    methods = (meta.method(i) for i in range(meta.methodCount()))
    return {bytes(m.name()).decode(): actions.isSignalConnected(m) for m in methods
            if m.methodType() is QMetaMethod.MethodType.Signal
            and bytes(m.name()).decode().endswith("_requested")}


def amend_yes(_last, _parent) -> bool:
    """An amend confirmer that always goes ahead (AppActions needs one)."""
    return True


def make_panel_context() -> PanelContext:
    """A PanelContext with a fresh session (no repo open), the light theme and
    commit drafts, column choices, sort orders and settings kept in memory, and
    the window's VS Code service on that session."""
    from rzgit.core.column_prefs import ColumnPrefs
    from rzgit.core.commit_drafts import CommitDrafts
    from rzgit.core.preferences import Preferences
    from rzgit.core.repo_session import RepoSession
    from rzgit.core.selection import Selection
    from rzgit.core.sort_prefs import SortPrefs
    from rzgit.ui.app_actions import AppActions
    from rzgit.ui.panels.panel import PanelContext
    from rzgit.ui.theme.app_theme import LIGHT_THEME
    from rzgit.ui.theme.theme_manager import ThemeManager
    from rzgit.ui.vscode import VSCode

    session = RepoSession()
    selection = Selection(session)
    prefs = Preferences()
    return PanelContext(
        session=session,
        selection=selection,
        theme=ThemeManager(qt_app(), LIGHT_THEME),
        actions=AppActions(session, selection, confirm_amend=amend_yes),
        drafts=CommitDrafts(),
        columns=ColumnPrefs(),
        sorts=SortPrefs(),
        vscode=VSCode(session, prefs),
        prefs=prefs,
    )


def record_vscode(test, vscode, *, problem: str | None = None,
                  definition_problem: str | None = None) -> tuple[list, list]:
    """For ``test``, ``vscode``'s (a ``VSCode``) checks give ``problem`` (for paths)
    and ``definition_problem``, and what it would open or look up is recorded
    instead: returns ``(opened, looked_up)``, lists of ``(paths, line)`` and
    ``(symbol, path, line)``."""
    from unittest import mock

    opened: list = []
    looked_up: list = []
    test.enterContext(mock.patch.object(vscode.launcher, "problem", return_value=problem))
    test.enterContext(mock.patch.object(
        vscode.launcher, "open", side_effect=lambda paths, line=None, parent=None:
        opened.append((paths, line))))
    test.enterContext(mock.patch.object(vscode.definition, "problem",
                                        return_value=definition_problem))
    test.enterContext(mock.patch.object(
        vscode.definition, "go", side_effect=lambda symbol, path, line, parent=None:
        looked_up.append((symbol, path, line))))
    return opened, looked_up


def drag_column_edge(header, logical: int, by: int) -> None:
    """Drag the right edge of ``header``'s column ``logical`` by ``by`` pixels, as
    the user would (press, move, release on its viewport)."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    viewport = header.viewport()
    x = header.sectionViewportPosition(logical) + header.sectionSize(logical) - 1
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton

    for kind, at, button, buttons in ((QEvent.Type.MouseButtonPress, x, left, left),
                                      (QEvent.Type.MouseMove, x + by, none, left),
                                      (QEvent.Type.MouseButtonRelease, x + by, left, none)):
        pos = QPointF(at, viewport.height() / 2)
        QApplication.sendEvent(viewport, QMouseEvent(kind, pos, viewport.mapToGlobal(pos), button,
                                                     buttons, Qt.KeyboardModifier.NoModifier))


def click_column_label(header, logical: int) -> None:
    """Click the middle of ``header``'s label ``logical``, as the user would."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    x = header.sectionViewportPosition(logical) + header.sectionSize(logical) // 2
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, header.height() // 2))


def flatten(state: LayoutState) -> LayoutNode | None:
    """``state`` as one tree, the shape LayoutHost builds (spec §6.1): Controls above
    the Sidebar and the Main pane, empty areas left out."""
    from rzgit.ui.layout.layout_model import (
        Area,
        Orientation,
        SplitNode,
        area_order,
        area_orientation,
    )

    order = area_order(state.arrangement)
    sizes = state.sizes

    if sizes is not None and order[0] is Area.MAIN:
        sizes = (sizes[1], sizes[0])

    body = [t for a in order if (t := state.areas[a]) is not None]
    below: LayoutNode | None

    if len(body) == len(order):
        below = SplitNode(area_orientation(state.arrangement), tuple(body), sizes)
    else:
        below = body[0] if body else None

    parts = tuple(t for t in (state.areas[Area.CONTROLS], below) if t is not None)

    if len(parts) <= 1:
        return parts[0] if parts else None

    return SplitNode(Orientation.VERTICAL, parts)
