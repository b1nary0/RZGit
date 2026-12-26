"""Shared test helpers, and the tests' composition root (spec §10).

Tests build the app's objects the way app.py and AppWindows do, with every
collaborator given: ``memory_settings()`` stands for the user's settings,
``scratch_folder()`` for the app's data folder, ``make_panel_context(self)`` for a
window's context and ``make_main_window()`` with ``FakeWindows`` for a main window
on its own. No class in ``src/`` has a mode only tests use.
"""

from __future__ import annotations

import functools
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from functools import partial
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING

# Must be set before Qt picks a platform plugin.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if sys.platform == "win32":
    import _winapi

    # Offscreen, Qt looks for fonts in a folder of its own, which PySide doesn't have.
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
    # Git for Windows' own config turns line ends into CRLF: tests compare exact bytes.
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    # Git hides .git files, and Windows refuses to write a hidden file anew.
    os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hideDotFiles",
                      GIT_CONFIG_VALUE_0="false")

# The exit code of a process RZGit stopped: a job's on Windows, else the signal's.
KILLED = 1 if sys.platform == "win32" else -signal.SIGKILL
TERMINATED = 1 if sys.platform == "win32" else -signal.SIGTERM
# What the git runner starts git with, to patch.
POPEN = "rzgit.git.git_runner." + ("JobPopen" if sys.platform == "win32" else "subprocess.Popen")
not_on_windows = partial(unittest.skipIf, sys.platform == "win32")  # @not_on_windows("why")

if TYPE_CHECKING:
    from PySide6.QtCore import QObject
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication

    import unittest

    from rzgit.core.app_settings import AppSettings
    from rzgit.core.repo_session import RepoSession
    from rzgit.ui.layout.layout_model import LayoutNode, LayoutState
    from rzgit.ui.panels.diff_rows import DiffRow
    from rzgit.ui.main_window import MainWindow
    from rzgit.ui.panels.panel import PanelContext


def _as_on_linux() -> None:
    """On Windows, make ``Path`` write and read what it does on Linux, UTF-8 with "\\n",
    link to a folder with a junction, and skip a test that needs a link to a file (Windows
    allows it only with Developer Mode on) or a name Windows doesn't allow."""
    write_text, read_text, symlink_to = Path.write_text, Path.read_text, Path.symlink_to
    write_bytes = Path.write_bytes

    def check_name(self):
        if set(self.name) & set('<>:"|?*\t\n'):
            raise unittest.SkipTest(f"Windows allows no file named {self.name!r}")

    def write_raw(self, data):
        check_name(self)
        return write_bytes(self, data)

    def write(self, data, encoding=None, errors=None, newline=None):
        check_name(self)
        return write_text(self, data, encoding or "utf-8", errors, "\n" if newline is None else newline)

    def read(self, encoding=None, errors=None):
        return read_text(self, encoding or "utf-8", errors)

    def link(self, target, target_is_directory=False):
        if Path(self.parent, target).is_dir():
            _winapi.CreateJunction(str(Path(self.parent, target)), str(self))
            return

        try:
            symlink_to(self, target, target_is_directory)
        except OSError as exc:
            if exc.winerror != 1314:  # a required privilege is not held
                raise

            raise unittest.SkipTest("Windows needs Developer Mode for symlinks") from exc

    Path.write_text, Path.read_text, Path.symlink_to = write, read, link
    Path.write_bytes = write_raw


if sys.platform == "win32":
    _as_on_linux()


def remove_tree(path: str | Path) -> None:
    """``shutil.rmtree`` that also deletes read-only files, as git's objects are:
    Windows refuses to delete those."""
    def writable(function, name, _error):
        os.chmod(name, stat.S_IWRITE)
        function(name)

    shutil.rmtree(path, onerror=writable)


# Removed when the test run ends; every scratch folder is a fresh one inside it.
_SCRATCH = tempfile.TemporaryDirectory(prefix="rzgit-tests-")


def scratch_folder() -> Path:
    """A fresh, empty folder for one test's files, removed when the run ends."""
    return Path(tempfile.mkdtemp(dir=_SCRATCH.name))


def memory_settings() -> AppSettings:
    """A real AppSettings on an INI file of its own in a fresh scratch folder: what
    tests pass where the app passes the user's settings. No two calls share one."""
    from rzgit.core.app_settings import AppSettings

    return AppSettings(scratch_folder() / "settings.ini")


def theme_manager(prefs=None, mode: str = "light"):
    """A ThemeManager as app.py makes one, on ``prefs`` (fresh ones if None) with the
    theme mode set to ``mode`` first: tests start in Light, not the desktop's."""
    from rzgit.core.preferences import Preferences
    from rzgit.ui.theme.theme_manager import THEME_MODE, ThemeManager

    prefs = prefs if prefs is not None else Preferences(memory_settings())
    prefs.set(THEME_MODE, mode)
    return ThemeManager(qt_app(), prefs)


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


def git(cwd: str | Path, *args: str, env: dict[str, str] | None = None) -> str:
    """Run git in ``cwd`` and return its output; raises if it fails. ``env``: variables
    added to this process's environment (a date, an editor)."""
    proc = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
        env={**os.environ, **env} if env else None,
    )
    return proc.stdout


def _configure(path: Path) -> None:
    """A local identity, and no signing: a machine that signs commits globally
    would otherwise fail every commit a test makes."""
    git(path, "config", "user.name", "Test User")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


def make_repo(path: str | Path) -> Path:
    """Initialise an empty repo on ``main`` at ``path`` with a local identity."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    _configure(path)
    return path


def clone_repo(source: str | Path, path: str | Path, *args: str) -> Path:
    """``git clone [args] source path``, configured as ``make_repo`` configures a repo."""
    path = Path(path)
    git(Path(path).parent, "clone", "-q", *args, str(source), str(path))
    _configure(path)
    return path


def add_hook(repo: Path, name: str, script: str) -> None:
    """An executable git hook ``name`` in ``repo`` running the shell ``script``."""
    hook = repo / ".git" / "hooks" / name
    hook.write_text("#!/bin/sh\n" + script)
    hook.chmod(0o755)


def commit_file(repo: str | Path, name: str, content: str, message: str) -> None:
    (Path(repo) / name).write_text(content)
    git(repo, "add", name)
    git(repo, "commit", "-m", message)


def dated(date: str) -> dict[str, str]:
    """``git(env=...)`` for a commit made at ``date`` (author and committer)."""
    return {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}


def make_branched_repo(path: str | Path) -> Path:
    """A repo whose date order and topological order differ (RZG-58): ``a``; then
    ``s1`` on a side branch, ``m1`` on main, ``s2`` on the side branch, each a
    minute later; then ``merge`` of the side branch into main."""
    repo = make_repo(path)
    minute = iter(range(1, 10))

    def commit(name: str, message: str) -> None:
        (repo / name).write_text(message)
        git(repo, "add", name)
        git(repo, "commit", "-q", "-m", message, env=dated(f"2026-01-01T00:0{next(minute)}:00Z"))

    commit("a.txt", "a")
    git(repo, "switch", "-q", "-c", "side")
    commit("s.txt", "s1")
    git(repo, "switch", "-q", "main")
    commit("m.txt", "m1")
    git(repo, "switch", "-q", "side")
    commit("s.txt", "s2")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "side", env=dated("2026-01-01T00:09:00Z"))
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


def wait_network(session: RepoSession, timeout: float = 10.0) -> None:
    """Wait until no network command runs in ``session``, then until it is idle."""
    wait_until(lambda: session.network is None, timeout, "the network command to end")
    wait_idle(session)


def wait_until(predicate: Callable[[], object], timeout: float = 10.0,
               what: str = "the condition") -> None:
    """Process events until ``predicate()`` is true; fails the test after ``timeout``
    seconds, naming ``what`` it waited for."""
    from PySide6.QtCore import QCoreApplication, QThread

    deadline = time.monotonic() + timeout

    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"waited {timeout}s for {what}")

        QCoreApplication.processEvents()
        QThread.msleep(1)


def pump(ms: int) -> None:
    """Process events for ``ms`` milliseconds."""
    from PySide6.QtCore import QCoreApplication, QThread

    deadline = time.monotonic() + ms / 1000

    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        QThread.msleep(1)


class Clones:
    """A mixin for a TestCase: ``self.path`` (repo) and ``self.other``, clones of a bare
    ``origin``; ``other`` pushes. Call ``make_clones()`` in ``setUp``."""

    def make_clones(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        seed = make_repo(self.tmp / "seed")
        commit_file(seed, "a.txt", "1\n2\n3\n", "first")
        git(self.tmp, "clone", "-q", "--bare", str(seed), "origin.git")
        self.path = clone_repo(self.tmp / "origin.git", self.tmp / "repo")
        self.other = clone_repo(self.tmp / "origin.git", self.tmp / "other")

    def push_from_other(self, name: str = "b.txt", content: str = "b",
                        message: str = "theirs") -> None:
        commit_file(self.other, name, content, message)
        git(self.other, "push", "-q", "origin", "main")

    def head(self, rev: str = "HEAD") -> str:
        return git(self.path, "rev-parse", rev).strip()


# ---- signals ---------------------------------------------------------------


class SignalRecorder:
    """Records emissions of several signals of one object (or more, ``listen``), in order.

    ``calls`` is a list of ``(signal_name, args)``, every argument kept;
    ``events`` is the same with only the first argument (None for none).
    """

    def __init__(self, obj: QObject, *names: str):
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.listen(obj, *names)

    def listen(self, obj: QObject, *names: str) -> SignalRecorder:
        """Record ``obj``'s signals ``names`` too, in the same order (a session's and
        its viewer's, RZG-170). Returns the recorder."""
        for name in names:
            getattr(obj, name).connect(lambda *args, name=name: self.calls.append((name, args)))

        return self

    @property
    def events(self) -> list[tuple[str, object]]:
        return [(name, args[0] if args else None) for name, args in self.calls]

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def values(self, name: str) -> list[object]:
        """Each emission's first argument."""
        return [value for n, value in self.events if n == name]

    def args(self) -> list[tuple[object, ...]]:
        """Each emission's arguments, for a recorder of one signal."""
        return [args for _name, args in self.calls]

    def clear(self) -> None:
        self.calls.clear()


# ---- diffs -----------------------------------------------------------------


def linked_rows() -> tuple[DiffRow, ...]:
    """Diff rows with two hunks: a removed and an added line paired in the first."""
    from rzgit.ui.panels.diff_rows import DiffRow, RowKind

    return (
        DiffRow(RowKind.HUNK, "@@ -1,2 +1,2 @@", hunk=0),
        DiffRow(RowKind.CONTEXT, "same", 1, 1, hunk=0, line=0),
        DiffRow(RowKind.REMOVED, "old", 2, None, hunk=0, line=1),
        DiffRow(RowKind.ADDED, "new", None, 2, hunk=0, line=2),
        DiffRow(RowKind.HUNK, "@@ -9,1 +9,1 @@", hunk=1),
        DiffRow(RowKind.ADDED, "more", None, 9, hunk=1, line=0),
    )


def near(a: QColor, b: QColor, tolerance: int = 40) -> bool:
    """Whether two colours are within ``tolerance`` in each channel."""
    return all(abs(x - y) <= tolerance for x, y in
               ((a.red(), b.red()), (a.green(), b.green()), (a.blue(), b.blue())))


# ---- VS Code ---------------------------------------------------------------

# A stand-in for `code`: --list-extensions prints $FAKE_EXTENSIONS; anything else
# records its arguments in $FAKE_LOG and exits with $FAKE_EXIT.
FAKE_CODE = """import json, os, sys
if sys.argv[1:] == ["--list-extensions"]:
    print(os.environ.get("FAKE_EXTENSIONS", ""))
    sys.exit(0)
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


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


def fake_prompts(*answers):
    """``Prompts`` with scripted answers and no box (RZG-141). ``answers`` are taken
    in order by ``ask`` (a button label or None), ``confirm`` (a bool) and
    ``ask_line`` ((text, checked) or None); with none left, each says no. Every call,
    ``tell`` and ``error`` too (which take no answer), is recorded in ``asked``."""
    return _fake_prompts_class()(*answers)


@dataclass(frozen=True)
class Asked:
    """One call to a ``fake_prompts``: ``kind`` is the method's name."""

    kind: str
    title: str
    text: str
    info: str = ""
    options: dict = field(default_factory=dict)  # its other arguments, by name
    parent: object = field(default=None, compare=False)  # the box's parent


@functools.cache
def _fake_prompts_class():
    from rzgit.ui.widgets.message_box import Prompts

    class FakePrompts(Prompts):
        def __init__(self, *answers):
            self.answers, self.asked = list(answers), []

        def _record(self, parent, kind, title, text, info, /, **options):
            self.asked.append(Asked(kind, title, text, info, options, parent))

        def _take(self, parent, kind, title, text, info, none, /, **options):
            self._record(parent, kind, title, text, info, **options)
            return self.answers.pop(0) if self.answers else none

        def ask(self, parent, title, text, info="", buttons=(), *, default=None, warn=False,
                disabled=()):
            answer = self._take(parent, "ask", title, text, info, None, buttons=list(buttons),
                                default=default, warn=warn, disabled=tuple(disabled))
            assert answer not in disabled, f"{answer!r} is disabled: it can't be clicked"
            return answer

        def confirm(self, parent, title, text, info="", *, yes, destructive=True):
            return self._take(parent, "confirm", title, text, info, False, yes=yes,
                              destructive=destructive)

        def confirm_checked(self, parent, title, text, info="", *, yes, check,
                            destructive=True):
            """Script it as ``(clicked yes, ticked)``."""
            return self._take(parent, "confirm_checked", title, text, info, (False, False),
                              yes=yes, check=check, destructive=destructive)

        def tell(self, parent, title, text, info="", *, warn=False):
            self._record(parent, "tell", title, text, info, warn=warn)

        def error(self, parent, title, text):
            self._record(parent, "error", title, text, "")

        def ask_line(self, parent, title, label, text="", *, check=None, ok="OK",
                     required=True):
            return self._take(parent, "ask_line", title, label, "", None, text=text,
                              check=check, ok=ok, required=required)

        def kinds(self):
            """The kinds asked, in order."""
            return [a.kind for a in self.asked]

    return FakePrompts


def amend_yes(_last, _parent) -> bool:
    """An amend confirmer that always goes ahead (AppActions needs one)."""
    return True


def make_panel_context(test: unittest.TestCase, settings: AppSettings | None = None,
                       prompts=None) -> PanelContext:
    """A window's PanelContext, built as AppWindows builds one: a fresh session (no
    repository open), the light theme, and the app's objects on ``settings`` (a fresh
    ``memory_settings()`` if None) with the drafts in a scratch folder. ``prompts``: a
    ``fake_prompts()`` with no answers if None (script it as ``ctx.prompts.answers``).
    The worktree reader is shut down when ``test`` ends (it holds an inotify instance)."""
    from rzgit.core.column_prefs import ColumnPrefs
    from rzgit.core.commit_drafts import CommitDrafts
    from rzgit.core.file_saver import FileSaver
    from rzgit.core.preferences import Preferences
    from rzgit.core.recent_repos import RecentRepos
    from rzgit.core.repo_session import RepoSession
    from rzgit.core.selection import Selection
    from rzgit.core.session_viewer import SessionViewer
    from rzgit.core.sort_prefs import SortPrefs
    from rzgit.core.worktree_reader import WorktreeReader
    from rzgit.ui.app_actions import AppActions
    from rzgit.core.find_query import FindOptions
    from rzgit.ui.panels.panel import PanelContext
    from rzgit.ui.save_dialog import SaveDialog
    from rzgit.ui.vscode import VSCode

    settings = settings if settings is not None else memory_settings()
    prompts = prompts if prompts is not None else fake_prompts()
    session = RepoSession()
    selection = Selection(session)
    prefs = Preferences(settings)
    worktrees = WorktreeReader(session)
    test.addCleanup(worktrees.shutdown)
    return PanelContext(
        session=session,
        viewer=SessionViewer(session),
        selection=selection,
        theme=theme_manager(prefs),
        actions=AppActions(session, selection, confirm_amend=amend_yes),
        drafts=CommitDrafts(scratch_folder() / "drafts"),
        columns=ColumnPrefs(settings),
        sorts=SortPrefs(settings),
        vscode=VSCode(session, prefs, prompts),
        worktrees=worktrees,
        prefs=prefs,
        recent=RecentRepos(settings),
        saver=SaveDialog(FileSaver(settings), prompts),
        find=FindOptions(),
        prompts=prompts,
    )


def make_app_windows(settings: AppSettings, theme, **objects):
    """AppWindows as app.py makes it: every app-wide object on ``settings``, the
    drafts in a scratch folder, and a ``fake_prompts()``. ``objects`` replaces any of
    them by its keyword (``drafts``, ``columns``, ``sorts``, ``prefs``, ``recent``,
    ``saver``, ``layouts``, ``find``, ``prompts``, ``updates``: none unless given), for a
    test that holds its own."""
    from rzgit.core.column_prefs import ColumnPrefs
    from rzgit.core.commit_drafts import CommitDrafts
    from rzgit.core.file_saver import FileSaver
    from rzgit.core.preferences import Preferences
    from rzgit.core.recent_repos import RecentRepos
    from rzgit.core.sort_prefs import SortPrefs
    from rzgit.ui.app_windows import AppWindows
    from rzgit.ui.layout.saved_layouts import SavedLayouts
    from rzgit.core.find_query import FindOptions
    from rzgit.ui.save_dialog import SaveDialog

    prompts = objects.get("prompts") or fake_prompts()
    made = {"drafts": lambda: CommitDrafts(scratch_folder() / "drafts"),
            "columns": lambda: ColumnPrefs(settings), "sorts": lambda: SortPrefs(settings),
            "prefs": lambda: Preferences(settings), "recent": lambda: RecentRepos(settings),
            "saver": lambda: SaveDialog(FileSaver(settings), prompts),
            "layouts": lambda: SavedLayouts(settings), "find": FindOptions,
            "prompts": lambda: prompts, "updates": lambda: None}
    unknown = set(objects) - set(made)
    assert not unknown, f"not an AppWindows object: {unknown}"
    o = {name: objects[name] if name in objects else make() for name, make in made.items()}
    return AppWindows(qt_app(), settings, theme, o["drafts"], o["columns"], o["sorts"],
                      prefs=o["prefs"], recent=o["recent"], saver=o["saver"],
                      layouts=o["layouts"], find=o["find"], prompts=o["prompts"],
                      updates=o["updates"])


class FakeWindows:
    """The app's windows (``AppWindows``) for a main window on its own: no other
    window is open, so a repository opens in the window that asked, and the
    Settings window is only counted."""

    def __init__(self) -> None:
        self.settings_shown = 0

    def window_for(self, root: str | Path) -> MainWindow | None:
        return None

    def open(self, path: str | Path, *,
             from_window: MainWindow | None = None) -> MainWindow | None:
        assert from_window is not None, "only a window opens through FakeWindows"
        return from_window if from_window.open_repo(path) else None

    def show_settings(self) -> None:
        self.settings_shown += 1


def make_main_window(test: unittest.TestCase, settings: AppSettings | None = None,
                     ctx: PanelContext | None = None, **kwargs) -> MainWindow:
    """A main window on its own, as AppWindows makes one: on ``settings`` (a fresh
    ``memory_settings()`` if None) and ``ctx`` (``make_panel_context`` on the same
    settings if None), with ``FakeWindows`` and saved layouts in ``settings``."""
    from rzgit.ui.layout.saved_layouts import SavedLayouts
    from rzgit.ui.main_window import MainWindow

    settings = settings if settings is not None else memory_settings()
    ctx = ctx if ctx is not None else make_panel_context(test, settings)
    return MainWindow(ctx, settings, FakeWindows(), layouts=SavedLayouts(settings), **kwargs)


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
