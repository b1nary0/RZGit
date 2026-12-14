"""RZGit's timing script (spec §9), run by hand after a performance change.

Two kinds of timing, offscreen:

    PYTHONPATH=src .venv/bin/python docs/benchmark.py session [REPO] [--runs N]
    PYTHONPATH=src .venv/bin/python docs/benchmark.py repos          # build R1, R1g, R3, R4 once
    PYTHONPATH=src .venv/bin/python docs/benchmark.py run            # every measurement
    PYTHONPATH=src .venv/bin/python docs/benchmark.py run 4 12 --json after.json
    PYTHONPATH=src .venv/bin/python docs/benchmark.py list

**session** (RZG-139) times the session's main reads on a real repository, the fastest and
the median of N runs, in milliseconds: ``RepoSession.open`` returning (the folder checked,
the job queued); the first load (until every part has been read and emitted); a history
page (``load_more_history`` until the page is in); a status refresh. REPO defaults to the
test repository in this checkout's local settings (``<main checkout>.local.json``, key
``test_repo``). Each run opens a new session.

**repos / run** (RZG-159) take the performance plan's measurements
(RZGit-Review/Perf.md, "Measurement plan") on synthetic repositories, made with
``git fast-import`` and kept in ``~/.cache/rzgit-bench`` (``--dir``). ``--small``
builds and runs everything at a tiny size, for the smoke test (tests/test_benchmark.py).
Measurements run in this process through the app's own objects (``AppWindows``,
``RepoSession``, ``RepoWatcher``, the panels), with settings in a fresh temporary folder.
Whatever writes to a repository works on a copy. git processes are counted with
``GIT_TRACE2_EVENT``; Python time with ``perf_counter`` and ``cProfile``; memory with
``tracemalloc``. Each row prints the value against the plan's thresholds: **confirms**
(worth fixing), **drops** (too small to fix), **between**, or **recorded** (no threshold).

The numbers are wall-clock and noisy, and depend on the machine and its load (``run``
prints both): compare medians made on one machine, with the same load.
"""

from __future__ import annotations

import argparse
import cProfile
import functools
import gc
import json
import os
import platform
import pstats
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import timeit
import tracemalloc
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import dataclasses
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = Path.home() / ".cache" / "rzgit-bench"
T0 = 1_700_000_000  # the first synthetic commit's time


# ---- sizes -----------------------------------------------------------------------


@dataclass(frozen=True)
class Sizes:
    name: str
    commits: int  # R1: a linear history
    deep: int  # how far below the top History's filter finds its match (#15)
    outer: int  # R3: outer × inner tracked folders, a file in each
    inner: int
    big_lines: int  # R3: big.txt, every ``changed_every``th line changed in the worktree
    changed_every: int
    untracked_outer: int  # R3: untracked/ with outer × inner files
    untracked_inner: int
    switch_files: int  # R3: files branch "other" changes
    poll_outer: int  # R4: outer × inner folders, a file in each
    poll_inner: int
    worktrees: int  # R5: linked worktrees of R3
    cap: int  # the watcher's folder cap (polling past it)
    minutes: float  # #26: the scripted session
    poll_seconds: float  # #7: how long polling is watched
    poll_ms: int  # #7: the poll's interval (the app's is 3 s)
    typed: int  # #20: characters typed
    activations: int  # #22
    refreshes: int  # #4


FULL = Sizes("full", commits=100_000, deep=80_000, outer=80, inner=100, big_lines=20_000,
             changed_every=40, untracked_outer=100, untracked_inner=100, switch_files=1_000,
             poll_outer=200, poll_inner=200, worktrees=3, cap=10_000, minutes=10.0,
             poll_seconds=60.0, poll_ms=3000, typed=100, activations=10, refreshes=50)
SMALL = Sizes("small", commits=600, deep=480, outer=4, inner=5, big_lines=400,
              changed_every=40, untracked_outer=5, untracked_inner=6, switch_files=10,
              poll_outer=10, poll_inner=12, worktrees=2, cap=50, minutes=0.02,
              poll_seconds=2.0, poll_ms=200, typed=10, activations=3, refreshes=3)


# What the repositories are built from: the manifest compares these only.
REPO_FIELDS = ("commits", "outer", "inner", "big_lines", "changed_every", "untracked_outer",
               "untracked_inner", "switch_files", "poll_outer", "poll_inner")


def repo_sizes(sizes: Sizes) -> dict[str, int]:
    return {name: getattr(sizes, name) for name in REPO_FIELDS}


# ---- git ---------------------------------------------------------------------------


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                          text=True).stdout


def init(path: Path) -> None:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")

    for key, value in (("user.name", "Bench"), ("user.email", "bench@example.com"),
                       ("commit.gpgsign", "false"), ("gc.auto", "0"),
                       ("gc.writeCommitGraph", "false"), ("fetch.writeCommitGraph", "false")):
        git(path, "config", key, value)


class FastImport:
    """A ``git fast-import`` stream into the repository at ``path``."""

    def __init__(self, path: Path):
        self._proc = subprocess.Popen(["git", "-C", str(path), "fast-import", "--quiet"],
                                      stdin=subprocess.PIPE)
        assert self._proc.stdin is not None
        self._out = self._proc.stdin

    def write(self, text: str) -> None:
        self._out.write(text.encode())

    def data(self, text: str) -> None:
        raw = text.encode()
        self._out.write(b"data %d\n" % len(raw) + raw + b"\n")

    def commit(self, ref: str, mark: int, when: int, message: str, parent: int | None,
               files: dict[str, str]) -> None:
        self.write(f"commit {ref}\nmark :{mark}\ncommitter Bench <bench@example.com> {when} +0000\n")
        self.data(message)

        if parent is not None:
            self.write(f"from :{parent}\n")

        for name, content in files.items():
            self.write(f"M 100644 inline {name}\n")
            self.data(content)

        self.write("\n")

    def close(self) -> None:
        self._out.close()

        if self._proc.wait() != 0:
            raise RuntimeError("git fast-import failed")


# ---- the repositories ----------------------------------------------------------


def build_repos(folder: Path, sizes: Sizes, force: bool = False) -> None:
    """R1 (linear history, no commit-graph), R1g (with one), R3 (a big working tree)
    and R4 (past the watcher's cap) in ``folder``. R5 is made per run from R3, since
    worktrees can't be copied. R2 isn't built: no open issue's measurement needs it."""
    manifest = folder / "sizes.json"

    if manifest.exists() and not force:
        if json.loads(manifest.read_text()) == repo_sizes(sizes):
            return

        raise SystemExit(f"{folder} holds repositories of other sizes: rebuild with --force")

    if folder.exists():
        for name in ("R1", "R1g", "R3", "R4", "sizes.json"):
            target = folder / name

            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()

    folder.mkdir(parents=True, exist_ok=True)
    build_r1(folder / "R1", sizes)
    shutil.copytree(folder / "R1", folder / "R1g", symlinks=True)
    git(folder / "R1g", "commit-graph", "write", "--reachable")
    build_r3(folder / "R3", sizes)
    build_r4(folder / "R4", sizes)
    manifest.write_text(json.dumps(repo_sizes(sizes)))


def subject(n: int) -> str:
    """R1's commit ``n``'s subject (1 is the first commit)."""
    return f"c{n:06d}"


def build_r1(path: Path, sizes: Sizes) -> None:
    init(path)
    stream = FastImport(path)

    for n in range(1, sizes.commits + 1):
        stream.commit("refs/heads/main", n, T0 + n * 60, subject(n) + "\n",
                      n - 1 if n > 1 else None, {"f": f"{n}\n"})

    stream.close()
    git(path, "reset", "-q", "--hard")


def r3_files(sizes: Sizes) -> list[str]:
    return [f"d{a:03d}/e{b:03d}/f.txt" for a in range(sizes.outer) for b in range(sizes.inner)]


def build_r3(path: Path, sizes: Sizes) -> None:
    init(path)
    files = r3_files(sizes)
    big = "".join(f"line {k}\n" for k in range(sizes.big_lines))
    stream = FastImport(path)
    stream.commit("refs/heads/main", 1, T0, "tree\n", None, {**dict.fromkeys(files, "x\n"),
                                                            "big.txt": big})
    stream.commit("refs/heads/other", 2, T0 + 60, "other\n", 1,
                  dict.fromkeys(files[:sizes.switch_files], "y\n"))
    stream.close()
    git(path, "reset", "-q", "--hard")
    changed = "".join(f"line {k} changed\n" if k % sizes.changed_every == 0 else f"line {k}\n"
                      for k in range(sizes.big_lines))
    (path / "big.txt").write_text(changed)

    for a in range(sizes.untracked_outer):
        sub = path / "untracked" / f"u{a:03d}"
        sub.mkdir(parents=True)

        for b in range(sizes.untracked_inner):
            (sub / f"n{b:03d}.txt").write_text("u\n")


def build_r4(path: Path, sizes: Sizes) -> None:
    init(path)
    files = {f"p{a:03d}/q{b:03d}/f.txt": "x\n"
             for a in range(sizes.poll_outer) for b in range(sizes.poll_inner)}
    stream = FastImport(path)
    stream.commit("refs/heads/main", 1, T0, "tree\n", None, files)
    stream.close()
    git(path, "reset", "-q", "--hard")


def copy_repo(source: Path, target: Path) -> Path:
    shutil.copytree(source, target, symlinks=True)
    return target


def build_r5(r3: Path, folder: Path, sizes: Sizes) -> list[Path]:
    """A copy of R3 with ``sizes.worktrees`` linked worktrees beside it: the main
    worktree first."""
    main = copy_repo(r3, folder / "main")
    linked = []

    for n in range(1, sizes.worktrees + 1):
        target = folder / f"wt{n}"
        git(main, "worktree", "add", "-q", "-b", f"wt{n}", str(target), "main")
        linked.append(target)

    return [main, *linked]


# ---- measuring helpers ---------------------------------------------------------


@dataclass
class Row:
    id: str
    issue: str
    measure: str
    value: str
    verdict: str
    numbers: dict[str, float] = field(default_factory=dict)
    load: str = ""  # /proc/loadavg when the measurement started


def verdict(value: float, confirms: float | None, drops: float | None) -> str:
    """Against the plan's thresholds: at or over ``confirms``, under ``drops``."""
    if confirms is not None and value >= confirms:
        return "confirms"
    if drops is not None and value < drops:
        return "drops"

    return "between" if confirms is not None or drops is not None else "recorded"


def ms(seconds: float) -> float:
    return round(seconds * 1000, 2)


def median_ms(values: list[float]) -> float:
    return ms(statistics.median(values)) if values else 0.0


class Timings:
    """Wraps a function so each call's duration is kept; set on a class, it wraps
    the method."""

    def __init__(self, fn: Callable[..., Any]):
        self.fn = fn
        self.seconds: list[float] = []

    def __get__(self, obj: object, owner: type | None = None) -> Any:
        return self if obj is None else functools.partial(self, obj)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()

        try:
            return self.fn(*args, **kwargs)
        finally:
            self.seconds.append(time.perf_counter() - start)


@contextmanager
def patched(owner: Any, name: str, value: Any) -> Iterator[None]:
    old = getattr(owner, name)
    setattr(owner, name, value)

    try:
        yield
    finally:
        setattr(owner, name, old)


@dataclass
class GitProcess:
    name: str  # the git command: status, log, …
    argv: list[str]
    start: float  # epoch seconds
    seconds: float


@contextmanager
def traced() -> Iterator[list[GitProcess]]:
    """Every git process started inside the block, from git's trace2 events."""
    fd, path = tempfile.mkstemp(prefix="rzgit-trace2-")
    os.close(fd)
    os.environ["GIT_TRACE2_EVENT"] = path
    found: list[GitProcess] = []

    try:
        yield found
    finally:
        del os.environ["GIT_TRACE2_EVENT"]
        found.extend(read_trace(Path(path)))
        os.unlink(path)


def read_trace(path: Path) -> list[GitProcess]:
    starts: dict[str, dict[str, Any]] = {}
    names: dict[str, str] = {}
    ends: dict[str, float] = {}

    for line in path.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue

        sid, kind = event.get("sid", ""), event.get("event")

        if kind == "start":
            starts[sid] = event
        elif kind == "cmd_name":
            names[sid] = event.get("name", "")
        elif kind in ("exit", "atexit"):
            ends[sid] = max(ends.get(sid, 0.0), float(event.get("t_abs", 0.0)))

    out = []

    for sid, event in starts.items():
        start = datetime.fromisoformat(event["time"].replace("Z", "+00:00")).timestamp()
        out.append(GitProcess(names.get(sid, "?"), event.get("argv", []), start,
                              ends.get(sid, 0.0)))

    return sorted(out, key=lambda p: p.start)


def statuses(processes: list[GitProcess], porcelain: str) -> list[GitProcess]:
    """The ``git status`` runs of one format: v1 is the session's, v2 the
    Worktrees reader's."""
    return [p for p in processes if p.name == "status"
            and any(a.startswith(f"--porcelain={porcelain}") for a in p.argv)]


def pump(seconds: float) -> None:
    from PySide6.QtCore import QCoreApplication, QThread

    deadline = time.monotonic() + seconds

    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        QThread.msleep(1)


def wait_until(condition: Callable[[], bool], timeout: float, what: str) -> None:
    from PySide6.QtCore import QCoreApplication, QThread

    deadline = time.monotonic() + timeout

    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError(f"waited {timeout:.0f} s for {what}")

        QCoreApplication.processEvents()
        QThread.msleep(1)


def load_now() -> str:
    try:
        return Path("/proc/loadavg").read_text().split(" ")[0]
    except OSError:
        return "?"


class App:
    """The app's window manager on a fresh settings folder, as app.py makes it."""

    def __init__(self, folder: Path):
        from PySide6.QtWidgets import QApplication

        from rzgit.core.app_settings import AppSettings
        from rzgit.core.column_prefs import ColumnPrefs
        from rzgit.core.commit_drafts import CommitDrafts
        from rzgit.core.file_saver import FileSaver
        from rzgit.core.preferences import Preferences
        from rzgit.core.recent_repos import RecentRepos
        from rzgit.ui.layout.saved_layouts import SavedLayouts
        from rzgit.core.sort_prefs import SortPrefs
        from rzgit.ui.app_windows import AppWindows
        from rzgit.core.find_query import FindOptions
        from rzgit.ui.save_dialog import SaveDialog
        from rzgit.ui.theme.theme_manager import THEME_MODE, ThemeManager, ThemeMode
        from rzgit.ui.widgets.message_box import Prompts

        qapp = QApplication.instance()
        assert isinstance(qapp, QApplication)
        self.settings_path = folder / "settings.ini"
        self.settings = AppSettings(self.settings_path)
        prefs = Preferences(self.settings)
        prefs.set(THEME_MODE, ThemeMode.LIGHT.value)
        self.theme = ThemeManager(qapp, prefs)
        prompts = Prompts()
        self.windows = AppWindows(qapp, self.settings, self.theme, CommitDrafts(folder / "drafts"),
                                  ColumnPrefs(self.settings), SortPrefs(self.settings),
                                  prefs=prefs, recent=RecentRepos(self.settings),
                                  saver=SaveDialog(FileSaver(self.settings), prompts),
                                  layouts=SavedLayouts(self.settings), find=FindOptions(),
                                  prompts=prompts)

    def open(self, path: Path) -> Any:
        """A window on ``path``, active, once its first load and watch set are done."""
        window = self.windows.open(path)
        assert window is not None, path
        record = self.record(window)
        record.watcher.set_active(True)
        record.worktrees.set_active(True)
        self.settle(window)
        return window

    def record(self, window: Any) -> Any:
        return next(w for w in self.windows._open if w.window is window)

    def settle(self, window: Any, timeout: float = 600) -> None:
        record = self.record(window)
        wait_until(lambda: not (window.session.busy or record.watcher.busy
                                or record.worktrees.busy), timeout, "the window's work")

    def panel(self, window: Any, panel_id: str) -> Any:
        window.layout_host.show_panel(panel_id)
        return window.layout_host.panels[panel_id]

    def close(self) -> None:
        from PySide6.QtCore import QCoreApplication, QEvent

        for window in self.windows.windows():
            window.close()

        self.windows.shutdown()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@dataclass
class Context:
    repos: Path  # the built repositories
    scratch: Path  # this run's temporary folder
    sizes: Sizes

    def folder(self, name: str) -> Path:
        path = self.scratch / name
        path.mkdir()
        return path

    @contextmanager
    def app(self, name: str) -> Iterator[App]:
        app = App(self.folder(name))

        try:
            yield app
        finally:
            app.close()


@dataclass
class Measurement:
    id: str
    issue: str
    what: str
    fn: Callable[[Context], list[Row]]


MEASUREMENTS: list[Measurement] = []


def measurement(id: str, issue: str, what: str) -> Callable[[Callable[[Context], list[Row]]],
                                                             Callable[[Context], list[Row]]]:
    def register(fn: Callable[[Context], list[Row]]) -> Callable[[Context], list[Row]]:
        MEASUREMENTS.append(Measurement(id, issue, what, fn))
        return fn

    return register


def show_big_diff(app: App, window: Any, whole: bool = True) -> tuple[Any, Any]:
    """R3's big.txt in the Diff panel (the whole file by default): the panel and the file."""
    from rzgit.core.selection import FileSelection, FileSource

    panel = app.panel(window, "diff")
    window.ctx.actions.whole_file_diff.setChecked(whole)
    file = FileSelection("big.txt", FileSource.WORKTREE)
    window.ctx.selection.select([file], file)
    wait_until(lambda: panel._shown == file and panel._diff is not None
               and not window.session.busy, 120, "big.txt's diff")

    if panel._diff.too_large:  # past the Large diff limit: Show anyway, as the user would
        panel._load_full()
        wait_until(lambda: panel._diff is not None and not panel._diff.too_large
                   and not window.session.busy, 120, "big.txt's whole diff")

    return panel, file


# ---- the measurements (numbered as in Perf.md's measurement plan) --------------


@measurement("4", "RZG-160", "an unchanged 20k-line whole-file diff, per status refresh")
def m4_unchanged_diff(ctx: Context) -> list[Row]:
    from rzgit.core import session_job

    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m4")

    with ctx.app("m4-app") as app:
        window = app.open(repo)
        show_big_diff(app, window)
        session, target = window.session, window.ctx.viewer._diff  # the window's (RZG-170)
        load = Timings(session_job.load_diff)
        store = Timings(target.store)  # the compare with the last value, and the emit
        other = repo / r3_files(ctx.sizes)[-1]

        with patched(session_job, "load_diff", load), patched(target, "store", store):
            for _ in range(ctx.sizes.refreshes):
                os.utime(other)  # the watcher sees it and refreshes the status
                wait_until(lambda: app.record(window).watcher.busy or session.busy, 10,
                           "the watcher")
                app.settle(window)

    parse, compare = median_ms(load.seconds), median_ms(store.seconds)
    numbers = {"load_diff_ms": parse, "store_diff_ms": compare, "refreshes": len(load.seconds)}

    if parse >= 10 or compare >= 5:
        result = "confirms"
    elif parse < 2 and compare < 2:
        result = "drops"
    else:
        result = "between"

    return [Row("4", "RZG-160", "load_diff (worker) / storing the diff (UI), median per refresh",
                f"{parse} ms / {compare} ms", result, numbers)]


@measurement("6", "RZG-161", "git status runs around a commit, 3 windows on linked worktrees")
def m6_worktree_statuses(ctx: Context) -> list[Row]:
    trees = build_r5(ctx.repos / "R3", ctx.folder("m6"), ctx.sizes)

    with ctx.app("m6-app") as app:
        windows = [app.open(tree) for tree in trees[:3]]
        first = windows[0]
        (trees[0] / "big.txt").write_text("staged\n")
        first.session.stage(["big.txt"])

        for window in windows:
            app.settle(window)

        pump(1.0)

        with traced() as processes:
            first.session.commit("bench")
            app.settle(first)
            pump(2.0)  # the watchers' delay, then the readers

            for window in windows:
                app.settle(window)

    session, reader = statuses(processes, "v1"), statuses(processes, "v2")
    session_ms = ms(sum(p.seconds for p in session))
    reader_ms = ms(sum(p.seconds for p in reader))
    numbers = {"session_statuses": len(session), "session_ms": session_ms,
               "reader_statuses": len(reader), "reader_ms": reader_ms}
    return [Row("6", "RZG-161", "statuses after a commit: sessions' (v1) / readers' (v2)",
                f"{len(session)} in {session_ms} ms / {len(reader)} in {reader_ms} ms",
                "confirms" if reader and reader_ms >= session_ms else "drops", numbers)]


@measurement("7", "RZG-162", "the status poll past the watcher's cap, while active")
def m7_polling(ctx: Context) -> list[Row]:
    from rzgit.core.repo_session import RepoSession
    from rzgit.core.repo_watcher import RepoWatcher

    session = RepoSession()
    watcher = RepoWatcher(session, max_folders=ctx.sizes.cap, poll_ms=ctx.sizes.poll_ms)

    try:
        session.open(ctx.repos / "R4")
        wait_until(lambda: watcher.polling and not session.busy and not watcher.busy, 600,
                   "polling")

        with traced() as processes:
            watcher.set_active(True)
            pump(ctx.sizes.poll_seconds)
            watcher.set_active(False)
            wait_until(lambda: not session.busy, 600, "the last status")
    finally:
        watcher.shutdown()
        session.shutdown()

    runs = statuses(processes, "v1")
    durations = [p.seconds for p in runs]
    gaps = [b.start - (a.start + a.seconds) for a, b in zip(runs, runs[1:])]
    status = median_ms(durations)
    gap = ms(min(gaps)) if gaps else 0.0
    numbers = {"statuses": len(runs), "status_ms": status, "smallest_gap_ms": gap,
               "seconds": ctx.sizes.poll_seconds}

    if gaps and min(gaps) < 0.1:
        result = "confirms"
    elif status < 1000:
        result = "drops"
    else:
        result = "between"

    return [Row("7", "RZG-162", "polled statuses: count, median time, smallest gap between",
                f"{len(runs)} in {ctx.sizes.poll_seconds:.0f} s, {status} ms each, gap {gap} ms",
                result, numbers), _watched_with_the_app_s_cap(ctx)]


def _watched_with_the_app_s_cap(ctx: Context) -> Row:
    """#7's tree under the cap the app uses (``watch_cap()``): watched, or polled."""
    from rzgit.core.repo_session import RepoSession
    from rzgit.core.repo_watcher import RepoWatcher, watch_cap

    cap = watch_cap()
    session = RepoSession()
    watcher = RepoWatcher(session, max_folders=cap)

    try:
        session.open(ctx.repos / "R4")
        wait_until(lambda: not session.busy and not watcher.busy, 600, "the watch set")
        polling, folders = watcher.polling, watcher.folder_count
    finally:
        watcher.shutdown()
        session.shutdown()

    numbers = {"cap": cap, "polling": polling, "watched": folders}
    return Row("7", "RZG-162", "with the app's cap (half of max_user_watches, at most 100k)",
               f"cap {cap:,}: {'polled' if polling else f'{folders:,} folders watched'}",
               "recorded", numbers)


def next_page(app: App, window: Any) -> float:
    """Seconds until History's next page is in."""
    start = time.perf_counter()
    window.session.load_more_history()
    app.settle(window)
    return time.perf_counter() - start


@measurement("11", "RZG-138", "a late History page, and the reload after a commit, at 100k loaded "
             "(with no count walk: RZG-171)")
def m11_late_page(ctx: Context) -> list[Row]:
    from rzgit.core.session_job import HISTORY_PAGE

    rows = []

    for name in ("R1", "R1g"):  # a fresh clone's case, then with a commit-graph file
        repo = copy_repo(ctx.repos / name, ctx.scratch / f"m11-{name}")

        with ctx.app(f"m11-{name}-app") as app:
            window = app.open(repo)
            app.panel(window, "history")
            session = window.session
            page = functools.partial(next_page, app, window)
            first = page()  # the second page: nothing much loaded yet
            end = ctx.sizes.commits - 3 * HISTORY_PAGE

            while len(session.history) < end and not session.history_complete:
                page()

            with traced() as paging:
                late = [page() for _ in range(3) if not session.history_complete]

            loaded, newest = len(session.history), session.history[0]
            git(repo, "commit", "-q", "--allow-empty", "-m", "m11")

            with traced() as reloading:
                start = time.perf_counter()
                session.refresh()
                app.settle(window)
                reload_s = time.perf_counter() - start

            history = session.history
            prepended = len(history) > 1 and history[1] is newest  # kept, not read again

        first_ms, late_ms = ms(first), median_ms(late)
        page_logs = sum(p.name == "log" for p in paging)
        reload_logs = sum(p.name == "log" for p in reloading)
        count_walks = sum(p.name == "rev-list" for p in reloading)  # the count's (RZG-171)
        numbers = {"loaded": loaded, "first_page_ms": first_ms, "late_page_ms": late_ms,
                   "late_pages": len(late), "page_logs": page_logs, "reload_ms": ms(reload_s),
                   "reload_logs": reload_logs, "count_walks": count_walks,
                   "prepended": float(prepended)}

        if late and (late_ms >= 3 * first_ms or (name == "R1" and late_ms >= 200)):
            result = "confirms"
        elif not late or late_ms < 1.5 * first_ms:
            result = "drops"  # flat
        else:
            result = "between"

        rows.append(Row("11", "RZG-138", f"{name}: first and late page; reload after a commit "
                        f"at {loaded:,} loaded",
                        f"{first_ms} / {late_ms} ms, {page_logs} log starts; "
                        f"reload {ms(reload_s)} ms, {reload_logs} log reads, "
                        f"{count_walks} count walks", result, numbers))

    return rows


def edited(diff: Any) -> Any:
    """``diff`` with its middle hunk's middle line's text changed."""
    hunks = list(diff.hunks)
    k = len(hunks) // 2
    lines = list(hunks[k].lines)
    n = len(lines) // 2
    lines[n] = dataclasses.replace(lines[n], text=lines[n].text + " (edited)")
    hunks[k] = dataclasses.replace(hunks[k], lines=tuple(lines))
    return dataclasses.replace(diff, hunks=tuple(hunks))


def profile_share(fn: Callable[[], Any], name: str) -> tuple[float, float]:
    """``fn``'s time, and the share of it in functions called ``name``."""
    profile = cProfile.Profile()
    start = time.perf_counter()
    profile.runcall(fn)
    total = time.perf_counter() - start
    stats = pstats.Stats(profile)
    # A Qt method shows as "<method 'setPlainText' of … objects>": its own time is all of it.
    inside = sum(v[2] for k, v in stats.stats.items()  # type: ignore[attr-defined]
                 if name in k[2])
    return total, inside / total if total else 0.0


@measurement("12", "RZG-163", "Diff panel renders of a 20k-line whole file")
def m12_diff_render(ctx: Context) -> list[Row]:
    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m12")
    rows = []

    with ctx.app("m12-app") as app:
        window = app.open(repo)
        panel, file = show_big_diff(app, window)
        toggle = window.ctx.actions.side_by_side_diff

        diffs = [panel._diff, edited(panel._diff)]

        def new_diff() -> None:
            """A new diff of the shown file arrives, one line changed (as when it's saved)."""
            diffs.reverse()
            panel._show(file, diffs[0])

        for side_by_side in (False, True):
            toggle.setChecked(side_by_side)
            app.settle(window)
            pump(0.1)
            renders = Timings(new_diff)

            for _ in range(3):
                renders()

            _total, share = profile_share(new_diff, "setPlainText")
            folds = Timings(panel._toggle_fold)

            if panel._stretches:
                key = panel._stretches[0].key

                for _ in range(2):
                    folds(key)

            toggle.setChecked(not side_by_side)  # the other view, then back to this one
            back = Timings(toggle.setChecked)
            back(side_by_side)
            mode = "side by side" if side_by_side else "unified"
            render, fold = median_ms(renders.seconds), median_ms(folds.seconds)
            back_ms = median_ms(back.seconds)
            worst = max(render, fold)
            rows.append(Row("12", "RZG-163",
                            f"new diff / fold click / toggle back, {mode} (setPlainText share)",
                            f"{render} ms / {fold} ms / {back_ms} ms ({share:.0%})",
                            verdict(worst, 50, 20),
                            {"render_ms": render, "fold_ms": fold, "toggle_back_ms": back_ms,
                             "setPlainText_share": round(share, 3)}))

    return rows


@measurement("13", "RZG-164", "the Files list at 10k untracked files")
def m13_file_list(ctx: Context) -> list[Row]:
    from PySide6.QtCore import QCoreApplication, Qt
    from PySide6.QtTest import QTest

    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m13")

    with ctx.app("m13-app") as app:
        window = app.open(repo)
        files = app.panel(window, "files").file_list
        tree = files.tree
        renders = Timings(files.render)

        for _ in range(3):
            renders()

        start = time.perf_counter()
        tree.selectAll()
        QCoreApplication.processEvents()
        selected = time.perf_counter() - start
        kept = Timings(files.render)  # a status change keeps the 10k selected rows

        for _ in range(3):
            kept()

        row = tree.visualItemRect(tree.topLevelItem(5)).center()
        clicks = Timings(lambda: (QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton,
                                                   Qt.KeyboardModifier.NoModifier, row),
                                  QCoreApplication.processEvents()))

        for _ in range(3):
            clicks()

        tree.selectAll()
        QCoreApplication.processEvents()
        session = window.session
        start = time.perf_counter()
        window.ctx.actions.stage.trigger()
        wait_until(lambda: not session.busy
                   and not any(f.is_untracked for f in session.status), 600, "the stage")
        QCoreApplication.processEvents()
        staged = time.perf_counter() - start

    render, kept_ms, click = (median_ms(t.seconds) for t in (renders, kept, clicks))
    numbers = {"render_ms": render, "select_all_ms": ms(selected), "render_selected_ms": kept_ms,
               "click_ms": click, "stage_ms": ms(staged)}
    return [Row("13", "RZG-164", "render / select all / render, all selected / click / Stage",
                f"{render} / {ms(selected)} / {kept_ms} / {click} ms / {ms(staged)} ms",
                verdict(max(render, ms(selected), kept_ms, click), 100, 20), numbers)]


@measurement("15", "RZG-165", "closing History's filter on a match deep in history")
def m15_filter_exit(ctx: Context) -> list[Row]:
    r1 = ctx.repos / "R1"
    target = git(r1, "rev-parse", f"main~{ctx.sizes.deep}").strip()

    with ctx.app("m15-app") as app:
        window = app.open(r1)
        panel = app.panel(window, "history")
        selection = window.ctx.selection
        panel.open_find()
        panel.find_bar.field.setText(subject(ctx.sizes.commits - ctx.sizes.deep))
        panel.find_bar.flush()
        wait_until(lambda: selection.commit is not None and selection.commit.sha == target, 600,
                   "the match")

        appends: list[object] = []  # History's updates on the way (RZG-165: one)
        window.session.history_changed.connect(appends.append)

        with traced() as processes:
            start = time.perf_counter()
            panel.find_bar.close_bar()
            wait_until(lambda: panel._restore_sha is None and not window.session.busy, 600,
                       "the match loaded")
            seconds = time.perf_counter() - start

        found = panel._model.row_of(target) >= 0

    logs = [p for p in processes if p.name == "log"]
    numbers = {"seconds": round(seconds, 3), "log_reads": len(logs), "selected": float(found),
               "appends": len(appends)}
    result = "confirms" if seconds > 2 or len(logs) > 50 else "recorded"
    return [Row("15", "RZG-165", f"Esc to selected, match {ctx.sizes.deep:,} deep",
                f"{seconds:.2f} s, {len(logs)} log reads, {len(appends)} appends", result,
                numbers)]


@measurement("18", "RZG-166", "git status runs around a Switch of 1k files")
def m18_switch(ctx: Context) -> list[Row]:
    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m18")

    with ctx.app("m18-app") as app:
        window = app.open(repo)
        pump(0.5)

        with traced() as processes:
            window.session.switch_branch("other")
            app.settle(window)
            pump(1.5)  # the watcher's delay
            app.settle(window)

    runs = statuses(processes, "v1")
    result = "confirms" if len(runs) >= 2 else "drops"
    return [Row("18", "RZG-166", "the session's statuses for one Switch", str(len(runs)), result,
                {"statuses": len(runs)})]


@measurement("20", "RZG-166", "typing a commit message; action updates; activations")
def m20_typing(ctx: Context) -> list[Row]:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtTest import QTest

    from rzgit.ui.app_actions import AppActions

    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m20")
    updates = Timings(AppActions._update_enabled)
    writes = Timings(os.replace)

    with ctx.app("m20-app") as app, patched(AppActions, "_update_enabled", updates):
        window = app.open(repo)
        panel = app.panel(window, "commit")
        window.session.stage(["big.txt"])  # the message fields show once something is staged
        app.settle(window)
        wait_until(lambda: panel._summary is not None, 60, "the message fields")
        summary = panel._summary
        summary.setFocus()
        updates.seconds.clear()
        keystrokes = []

        with patched(os, "replace", writes):
            for ch in ("benchmark message " * 10)[:ctx.sizes.typed]:
                start = time.perf_counter()
                QTest.keyClick(summary, ch)
                QCoreApplication.processEvents()
                keystrokes.append(time.perf_counter() - start)

            while_typing = len(writes.seconds)
            pump(1.0)  # typing has paused: a draft waiting is written (RZG-166)

        typed_updates = list(updates.seconds)
        window._save_last_repo()  # the first activation stores them: a real change
        window._mark_used()
        # What changeEvent does on each activation, one step at a time.
        rewrites = {"last_repo": rewritten(app, window._save_last_repo, ctx.sizes.activations),
                    "recent": rewritten(app, window._mark_used, ctx.sizes.activations)}

    key = median_ms(keystrokes)
    numbers = {"keystroke_ms": key, "draft_writes": len(writes.seconds),
               "writes_while_typing": while_typing,
               "action_updates": len(typed_updates), "update_ms": median_ms(typed_updates),
               "last_repo_rewrites": rewrites["last_repo"],
               "recent_rewrites": rewrites["recent"], "activations": ctx.sizes.activations}
    return [
        Row("20", "RZG-166", f"per keystroke, {ctx.sizes.typed} typed: time / draft writes",
            f"{key} ms / {len(writes.seconds)} writes ({while_typing} while typing)",
            verdict(key, 1, None), numbers),
        Row("21", "RZG-166", "_update_enabled while typing: calls / median",
            f"{len(typed_updates)} / {median_ms(typed_updates)} ms", "recorded", numbers),
        Row("22", "RZG-166", "settings file rewrites per activation: last repo / recent list",
            f"{rewrites['last_repo']} / {rewrites['recent']} of {ctx.sizes.activations}",
            "confirms" if rewrites["last_repo"] else "drops", numbers),
    ]


def rewritten(app: App, step: Callable[[], None], times: int) -> int:
    """How many of ``times`` calls of ``step`` rewrite the settings file."""
    count = 0

    for _ in range(times):
        app.settings.sync()
        before = os.stat(app.settings_path).st_mtime_ns
        time.sleep(0.01)
        step()
        app.settings.sync()
        count += os.stat(app.settings_path).st_mtime_ns != before

    return count


IMPORT_CHAIN = ("xml.sax.saxutils", "zipfile", "PySide6.QtNetwork")


def chain_import_ms(importtime: str) -> float:
    """The cumulative import time of ``IMPORT_CHAIN`` from ``-X importtime``'s
    output, each module once: one imported inside another isn't counted again.
    The output lists a module after the ones it imports, indented less."""
    lines: list[tuple[int, str, int]] = []  # depth, name, cumulative µs
    found: dict[int, int] = {}  # line index → cumulative µs, of the chain's modules

    for text in importtime.splitlines():
        parts = text.removeprefix("import time:").split("|")

        if len(parts) != 3 or not parts[1].strip().isdigit():
            continue

        name = parts[2].rstrip()
        depth = (len(name) - len(name.lstrip())) // 2
        name = name.strip()
        index = len(lines)
        lines.append((depth, name, int(parts[1])))

        if name not in IMPORT_CHAIN:
            continue

        below = index - 1

        while below >= 0 and lines[below][0] > depth:  # what this one imported: in its time
            found.pop(below, None)
            below -= 1

        found[index] = int(parts[1])

    return sum(found.values()) / 1000


@measurement("23", "RZG-166", "startup import time of the VS Code helpers' modules")
def m23_imports(ctx: Context) -> list[Row]:
    import rzgit  # the code being measured: the one this run imports

    env = {**os.environ, "PYTHONPATH": str(Path(rzgit.__file__).parent.parent)}
    runs = []

    for _ in range(5):
        proc = subprocess.run([sys.executable, "-X", "importtime", "-c",
                               "import rzgit.ui.app_windows"],
                              env=env, capture_output=True, text=True, check=True)
        runs.append(chain_import_ms(proc.stderr))

    chain = round(statistics.median(runs), 2)
    return [Row("23", "RZG-166", "cumulative import of " + ", ".join(IMPORT_CHAIN),
                f"{chain} ms", verdict(chain, 30, 10), {"chain_ms": chain})]


def long_lines(seed: int = 1) -> tuple[str, str]:
    """Two 900-character lines that differ in a few words."""
    rng = random.Random(seed)
    words = [rng.choice(["alpha", "beta", "gamma", "delta", "value", "item", "x1", "y22"])
             for _ in range(200)]
    old = " ".join(words)[:900]
    new_words = [w.upper() if i % 17 == 0 else w for i, w in enumerate(words)]
    return old, " ".join(new_words)[:900]


@measurement("24", "RZG-166", "word_spans on a pair of 900-character lines")
def m24_word_spans(ctx: Context) -> list[Row]:
    from rzgit.ui.panels.diff_rows import word_spans

    old, new = long_lines()
    clear = getattr(word_spans, "cache_clear", lambda: None)  # kept per pair since RZG-166

    def shown() -> None:
        """A pair on screen: each of its two rows asks for the spans."""
        clear()
        word_spans(old, new)
        word_spans(old, new)

    number = 20
    seconds = min(timeit.repeat(shown, number=number, repeat=5)) / number
    pair = ms(seconds)
    return [Row("24", "RZG-166", "per pair shown, both rows asking", f"{pair} ms",
                "recorded", {"pair_ms": pair})]


def bytes_per(build: Callable[[], Any], count: Callable[[Any], int]) -> tuple[float, int]:
    gc.collect()
    tracemalloc.start()

    try:
        before = tracemalloc.take_snapshot()
        value = build()
        after = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()

    grown = sum(s.size_diff for s in after.compare_to(before, "filename"))
    n = count(value)
    return (round(grown / n, 1) if n else 0.0), n


@measurement("25", "RZG-167", "memory per diff row and per loaded commit")
def m25_memory(ctx: Context) -> list[Row]:
    from rzgit.git.git_models import HistoryOrder
    from rzgit.git.repo import Repo
    from rzgit.ui.panels.diff_rows import unified_rows

    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m25")

    with ctx.app("m25-app") as app:
        window = app.open(repo)
        panel, _file = show_big_diff(app, window)
        diff = panel._diff
        per_row, rows = bytes_per(lambda: unified_rows(diff), len)

    r1 = Repo(ctx.repos / "R1")
    per_commit, commits = bytes_per(lambda: r1.log(ctx.sizes.commits, order=HistoryOrder.DATE),
                                    len)
    numbers = {"bytes_per_row": per_row, "rows": rows, "bytes_per_commit": per_commit,
               "commits": commits}
    return [
        Row("24", "RZG-166", f"unified_rows: bytes per row ({rows:,} rows)", f"{per_row} B",
            "recorded", numbers),
        Row("25", "RZG-167", f"repo.log: bytes per commit ({commits:,} commits)",
            f"{per_commit} B", "recorded", numbers),
    ]


@measurement("26", "RZG-167", "garbage collection pauses in a session at 100k loaded")
def m26_gc(ctx: Context) -> list[Row]:
    from PySide6.QtCore import QCoreApplication

    from rzgit.core.gc_on_main_thread import GcOnMainThread
    from rzgit.core.refresh import Refresh

    repo = copy_repo(ctx.repos / "R1g", ctx.scratch / "m26")
    every = max(ctx.sizes.minutes * 60 / 20, 0.5)  # a commit from a terminal, 20 a session

    with ctx.app("m26-app") as app:
        window = app.open(repo)
        session = window.session

        while not session.history_complete:
            session.load_more_history()
            app.settle(window)

        loaded = len(session.history)
        view = app.panel(window, "history")._view
        rng = random.Random(26)
        before = gc.get_stats()
        deadline = time.monotonic() + ctx.sizes.minutes * 60
        next_commit = time.monotonic() + every
        step = commits = 0

        while time.monotonic() < deadline:
            step += 1
            history = session.history
            window.ctx.selection.commit = history[rng.randrange(len(history))]
            view.verticalScrollBar().setValue(rng.randrange(view.verticalScrollBar().maximum() + 1))

            if step % 4 == 0:
                session.refresh(Refresh.ALL)

            if time.monotonic() >= next_commit:  # the watcher sees it: History reloads
                git(repo, "commit", "-q", "--allow-empty", "-m", f"terminal {commits}")
                commits += 1
                next_commit += every

            pump(0.25)

        after = gc.get_stats()
        counts = [a["collections"] - b["collections"] for a, b in zip(after, before)]
        spent = [a.get("duration", 0.0) - b.get("duration", 0.0) for a, b in zip(after, before)]
        # The collector's check once the oldest generation is over its threshold, with
        # little new since the last full pass (RZG-167: CPython's rule then waits).
        collector = GcOnMainThread.install(QCoreApplication.instance())
        over_checks: list[tuple[float, int | None]] = []

        for _ in range(4):  # the first may be the session's first full pass
            while gc.get_count()[2] <= gc.get_threshold()[2]:
                gc.collect(1)

            start = time.perf_counter()
            generation = collector.check()
            over_checks.append((time.perf_counter() - start, generation))
            pump(0.05)  # the collector counts what a full pass kept

        over_checks = over_checks[1:]
        # How long a full collection takes now, when one runs (§4.1's collector forces it).
        forced = []

        for _ in range(3):
            start = time.perf_counter()
            gc.collect(2)
            forced.append(time.perf_counter() - start)

    gen2_ms = ms(spent[2] / counts[2]) if counts[2] else 0.0
    full_ms = median_ms(forced)
    check_ms = median_ms([t for t, _ in over_checks])
    full_checks = sum(g == 2 for _, g in over_checks)
    numbers = {"loaded": loaded, "minutes": ctx.sizes.minutes, "commits": commits,
               "gen0": counts[0], "gen1": counts[1], "gen2": counts[2],
               "gen2_mean_ms": gen2_ms, "full_collection_ms": full_ms,
               "over_check_ms": check_ms, "over_full_checks": full_checks}

    if full_ms >= 50 and counts[2]:
        result = "confirms"
    elif full_ms < 10:
        result = "drops"
    else:
        result = "between"

    return [Row("26", "RZG-167", f"collections in {ctx.sizes.minutes:g} min at {loaded:,} "
                f"loaded, {commits} outside commits: gen 0/1/2; one full collection",
                f"{counts[0]}/{counts[1]}/{counts[2]} (gen-2 mean {gen2_ms} ms); {full_ms} ms",
                result, numbers),
            Row("26", "RZG-167", "the collector's check with generation 2 over, little new: "
                "median / full passes of 3", f"{check_ms} ms / {full_checks}",
                verdict(check_ms, 50, 10), numbers)]


@measurement("27", "RZG-82", "History's line labels per scroll step at 100k loaded, 8 lanes")
def m27_line_labels(ctx: Context) -> list[Row]:
    repo = copy_repo(ctx.repos / "R1g", ctx.scratch / "m27")
    total = int(git(repo, "rev-list", "--count", "HEAD"))
    tree, head = git(repo, "rev-parse", "HEAD^{tree}").strip(), git(repo, "rev-parse", "HEAD").strip()

    def commit(tree: str, parents: list[str], minute: int, message: str) -> str:
        date = f"2030-01-01T00:{minute:02}:00Z"
        args = [a for p in parents for a in ("-p", p)]
        return subprocess.run(["git", "-C", str(repo), "commit-tree", tree, *args, "-m", message],
                              check=True, capture_output=True, text=True,
                              env={**os.environ, "GIT_AUTHOR_DATE": date,
                                   "GIT_COMMITTER_DATE": date}).stdout.strip()

    sides = []

    for k in range(1, 8):  # side branches forked deep down, each with its branch
        fork = git(repo, "rev-parse", f"HEAD~{total * (8 + k) // 16}").strip()
        sides.append(commit(f"{fork}^{{tree}}", [fork], k, f"side {k}"))
        git(repo, "update-ref", f"refs/heads/side-{k}", sides[-1])

    for k, side in enumerate(sides, 1):  # merged at the top: 8 lanes down to the forks
        head = commit(tree, [head, side], 10 + k, f"merge side {k}")

    git(repo, "update-ref", "refs/heads/main", head)

    with ctx.app("m27-app") as app:
        window = app.open(repo)
        session = window.session

        while not session.history_complete:
            session.load_more_history()
            app.settle(window)

        loaded = len(session.history)
        view = app.panel(window, "history")._view
        view.horizontalHeader().resizeSection(0, 800)  # the graph column: room for every label
        pump(0.2)
        labels = getattr(view, "line_labels", None)  # none before RZG-82
        bar, rng = view.verticalScrollBar(), random.Random(27)
        top = loaded // 2  # above the forks
        steps, places, shown = [], [], 0

        for _ in range(300):
            start = time.perf_counter()
            bar.setValue(rng.randrange(1, top))
            view.viewport().repaint()
            steps.append(time.perf_counter() - start)

            if labels is not None:
                start = time.perf_counter()
                labels.place()
                places.append(time.perf_counter() - start)
                shown = max(shown, len(labels._shown))

    step_ms, place_ms = median_ms(steps), median_ms(places)
    worst = ms(max(places)) if places else 0.0
    numbers = {"loaded": loaded, "step_ms": step_ms, "place_ms": place_ms,
               "place_max_ms": worst, "labels": shown}
    return [Row("27", "RZG-82", f"a scroll step with its repaint at {loaded:,} loaded: median; "
                "the line labels' layout: median / max, labels shown",
                f"{step_ms} ms; {place_ms} / {worst} ms, {shown}", verdict(worst, 4, 1), numbers)]


@measurement("28", "RZG-105", "the Diff view's overview bar on a 20k-line whole-file diff")
def m28_diff_overview(ctx: Context) -> list[Row]:
    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m28")

    with ctx.app("m28-app") as app:
        window = app.open(repo)
        window.ctx.actions.side_by_side_diff.setChecked(False)
        panel, _file = show_big_diff(app, window)
        panel.unfold_all()  # every row: the most the bar maps
        pump(0.2)
        view = panel.unified_view
        bar = view.overview
        reads, paints = [], []

        for _ in range(30):
            view.rows_changed.emit()  # as new rows would: read again at the next paint
            start = time.perf_counter()
            runs, count = bar.runs()
            reads.append(time.perf_counter() - start)
            start = time.perf_counter()
            bar.repaint()
            paints.append(time.perf_counter() - start)

        marks = len(bar.mark_rects())

    read_ms, paint_ms = median_ms(reads), median_ms(paints)
    numbers = {"rows": count, "runs": len(runs), "marks": marks, "read_ms": read_ms,
               "paint_ms": paint_ms}
    return [Row("28", "RZG-105", f"{count:,} rows, {len(runs):,} runs, {marks} marks drawn: "
                "reading the rows; a paint (medians)", f"{read_ms} ms; {paint_ms} ms",
                verdict(read_ms + paint_ms, 8, 2), numbers)]


def python_lines(count: int, changed: bool) -> str:
    """``count`` lines of Python: functions with strings, comments, numbers and a
    docstring; ``changed`` changes every 50th function."""
    lines: list[str] = []
    k = 0

    while len(lines) < count:
        tweak = changed and k % 50 == 0
        lines += [f"def handle_{k}(value, limit={k % 97}):",
                  f'    """Handle the {k}th value, up to its limit."""',
                  f"    # step {k}: {'scaled' if tweak else 'checked'} against the limit",
                  f"    if value > limit * {3 if tweak else 2} and not value % {k % 7 + 1}:",
                  f"        return f'{{value}} over {k}' + str(limit)",
                  "    return [value, limit, None]", ""]
        k += 1

    return "\n".join(lines[:count]) + "\n"


@measurement("34", "RZG-108", "a 20k-line and a 200-line Python diff with and without syntax colours")
def m34_syntax_colours(ctx: Context) -> list[Row]:
    from rzgit.core.selection import FileSelection, FileSource
    from rzgit.ui.panels import diff_panel

    repo = copy_repo(ctx.repos / "R3", ctx.scratch / "m34")
    lines = ctx.sizes.big_lines
    sizes = {"big.py": lines, "small.py": 200}

    for path, count in sizes.items():
        (repo / path).write_text(python_lines(count, False))

    git(repo, "add", *sizes)
    git(repo, "commit", "-q", "-m", "python")

    for path, count in sizes.items():
        (repo / path).write_text(python_lines(count, True))

    numbers: dict[str, float] = {}
    syntax = getattr(diff_panel, "SYNTAX", None)  # none before RZG-108

    with ctx.app("m34-app") as app:
        window = app.open(repo)
        window.ctx.actions.side_by_side_diff.setChecked(False)
        window.ctx.actions.whole_file_diff.setChecked(True)
        panel = app.panel(window, "diff")
        other = FileSelection("big.txt", FileSource.WORKTREE)

        def show(path: str) -> Any:
            """Open ``path``'s diff (from another's): the times to its first paint and
            until its top is coloured (0 without colours), and its view."""
            window.ctx.selection.select([other], other)  # away, and back: opened again
            wait_until(lambda: panel._shown == other and not window.session.busy, 120,
                       "big.txt's diff")
            pump(0.1)
            file = FileSelection(path, FileSource.WORKTREE)
            start = time.perf_counter()
            window.ctx.selection.select([file], file)
            wait_until(lambda: panel._shown == file and panel._diff is not None
                       and not window.session.busy, 120, f"{path}'s diff")

            if panel._diff.too_large:  # past the Large diff limit: Show anyway
                panel._load_full()
                wait_until(lambda: panel._diff is not None and not panel._diff.too_large
                           and not window.session.busy, 120, f"{path}'s whole diff")

            view = panel.unified_view
            view.viewport().repaint()  # the first paint
            opened = time.perf_counter() - start
            top = view.document().findBlockByNumber(
                next(k for k, row in enumerate(view.rows) if row.text.startswith("def")))

            if not view.syntax_spans(0) and syntax is not None and window.ctx.prefs.value(syntax):
                wait_until(lambda: bool(top.layout().formats()), 10, f"{path}'s colours")

            coloured = time.perf_counter() - start if top.layout().formats() else 0.0
            return opened, coloured, view

        for on in (False, True):
            name = "on" if on else "off"

            if syntax is not None:
                window.ctx.prefs.set(syntax, on)

            for path, key in (("small.py", "small"), ("big.py", "big")):
                times = [show(path) for _ in range(5)]
                numbers[f"{key}_open_{name}_ms"] = median_ms([t[0] for t in times])
                numbers[f"{key}_coloured_{name}_ms"] = median_ms([t[1] for t in times])

            view = times[-1][2]
            bar, rng = view.verticalScrollBar(), random.Random(34)
            pump(0.5)  # the timer's paints: the top is coloured
            steps = []

            for _ in range(200):  # a step down a page, as a wheel or Page Down would
                start = time.perf_counter()
                bar.setValue(min(bar.value() + rng.randrange(3, 40), bar.maximum()))
                view.viewport().repaint()
                steps.append(time.perf_counter() - start)

            numbers[f"step_{name}_ms"] = median_ms(steps)
            numbers[f"step_{name}_max_ms"] = ms(max(steps))

            if on and syntax is not None:  # a jump to the end: how long until it's coloured
                bar.setValue(bar.maximum())
                start = time.perf_counter()
                last = max(k for k, row in enumerate(view.rows) if row.text.startswith("def"))
                wait_until(functools.partial(view.syntax_spans, last), 60, "the end's colours")
                numbers["jump_coloured_ms"] = ms(time.perf_counter() - start)

    n = numbers
    extra = n["big_open_on_ms"] - n["big_open_off_ms"]
    return [Row("34", "RZG-108", "200 lines, then {lines:,} lines: opening, and until the top is "
                "coloured (medians), colours off → on".format(lines=lines),
                f"small {n['small_open_off_ms']} → {n['small_open_on_ms']} ms, coloured at "
                f"{n['small_coloured_on_ms']} ms; big {n['big_open_off_ms']} → "
                f"{n['big_open_on_ms']} ms, coloured at {n['big_coloured_on_ms']} ms",
                verdict(extra, 8, 2), numbers),
            Row("34", "RZG-108", f"{lines:,} lines: a scroll step (median / max), colours off → "
                "on; a jump to the end until it's coloured",
                f"step {n['step_off_ms']} / {n['step_off_max_ms']} → {n['step_on_ms']} / "
                f"{n['step_on_max_ms']} ms; jump {n.get('jump_coloured_ms', 0.0)} ms",
                verdict(n["step_on_max_ms"] - n["step_off_max_ms"], 16, 4), numbers)]


@measurement("33", "RZG-168", "a new History search while the old one's git still sorts")
def m33_search_stop(ctx: Context) -> list[Row]:
    from rzgit.core.history_search import HistoryFilter
    from rzgit.core.repo_session import RepoSession

    session = RepoSession()
    first: dict[int, float] = {}
    session.history_matches_changed.connect(lambda m: first.setdefault(m.search_id, time.perf_counter()))

    try:
        session.open(ctx.repos / "R1")
        wait_until(lambda: not session.busy, 600, "the first load")
        start = time.perf_counter()
        alone = session.search_history(HistoryFilter((re.compile("c0"),)))
        wait_until(lambda: alone in first, 600, "a search's first batch")
        alone_s = first[alone] - start
        session.search_history(None)
        pump(0.2)
        session.search_history(HistoryFilter((re.compile("c0"),)))
        pump(0.05)
        start = time.perf_counter()
        second = session.search_history(HistoryFilter((re.compile("c1"),)))
        wait_until(lambda: second in first, 600, "the new search's first batch")
        behind_s = first[second] - start
    finally:
        session.shutdown()

    numbers = {"alone_ms": ms(alone_s), "behind_ms": ms(behind_s)}
    return [Row("33", "RZG-168", "first batch: a search alone / one started behind another",
                f"{ms(alone_s)} ms / {ms(behind_s)} ms",
                "confirms" if behind_s > 1.5 * alone_s else "drops", numbers)]


# ---- session: the session's main reads on a real repository (RZG-139) ----------

STEPS = ("open", "first load", "history page", "status refresh")


def default_repo() -> Path | None:
    """The test repository named in the local settings beside the main checkout
    (a lane's worktree shares them), if any."""
    common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute",
                             "--git-common-dir"], capture_output=True, text=True).stdout.strip()
    main = Path(common).parent if common else ROOT
    settings = main.parent / f"{main.name}.local.json"

    try:
        value = json.loads(settings.read_text()).get("test_repo")
    except (OSError, ValueError, AttributeError):
        return None

    return Path(value) if isinstance(value, str) else None


def run_once(repo: Path) -> dict[str, float]:
    """One session's timings, in milliseconds."""
    from PySide6.QtCore import QCoreApplication, QThread

    from rzgit.core.refresh import Refresh
    from rzgit.core.repo_session import RepoSession

    session = RepoSession()

    def until_idle() -> None:
        deadline = time.monotonic() + 120

        while session.busy:
            if time.monotonic() > deadline:
                raise SystemExit("the session was still busy after 120 s")

            QCoreApplication.processEvents()
            QThread.usleep(200)

    def timed(step: Callable[[], object], wait: bool = True) -> float:
        start = time.perf_counter()
        step()

        if wait:
            until_idle()

        return (time.perf_counter() - start) * 1000

    times = {}

    try:
        times["open"] = timed(lambda: session.open(repo), wait=False)

        if session.repo is None:
            raise SystemExit(f"not a repository RZGit can open: {repo}")

        times["first load"] = timed(lambda: None)
        times["history page"] = (timed(session.load_more_history)
                                 if not session.history_complete else float("nan"))
        times["status refresh"] = timed(lambda: session.refresh(Refresh.STATUS))
    finally:
        session.shutdown()

    return times


def time_session(repo: Path, runs: int) -> int:
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    results = [run_once(repo) for _ in range(runs)]
    del app
    print(f"{repo}, {runs} runs (ms)\n")
    print(f"{'step':<16}{'fastest':>10}{'median':>10}")

    for step in STEPS:
        values = [result[step] for result in results]
        print(f"{step:<16}{min(values):>10.1f}{statistics.median(values):>10.1f}")

    return 0


# ---- running -------------------------------------------------------------------


def machine() -> dict[str, str]:
    cpu = "?"

    try:
        cpu = next(line.split(":", 1)[1].strip() for line in
                   Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name"))
    except (OSError, StopIteration):
        pass

    from PySide6 import __version__ as pyside

    return {"cpu": cpu, "cores": str(os.cpu_count()), "python": platform.python_version(),
            "pyside6": pyside, "git": git(ROOT, "--version").strip(),
            "commit": git(ROOT, "rev-parse", "--short", "HEAD").strip(),
            "load": load_now(), "when": datetime.now().isoformat(timespec="seconds")}


def run(repos: Path, sizes: Sizes, ids: list[str] | None = None,
        report: Callable[[Row], None] = lambda row: None) -> list[Row]:
    """Run the measurements ``ids`` (every one if None) on the repositories in
    ``repos``, built at ``sizes``."""
    from PySide6.QtWidgets import QApplication

    from rzgit.core.gc_on_main_thread import GcOnMainThread

    manifest = repos / "sizes.json"

    if not manifest.exists() or json.loads(manifest.read_text()) != repo_sizes(sizes):
        raise SystemExit(f"no {sizes.name} repositories in {repos}: run 'repos' first")

    app = QApplication.instance() or QApplication([])
    GcOnMainThread.install(app)  # as the app does (spec §4.1)
    chosen = [m for m in MEASUREMENTS if ids is None or m.id in ids]
    rows: list[Row] = []

    with tempfile.TemporaryDirectory(prefix="rzgit-bench-") as tmp:
        for m in chosen:
            load = load_now()

            scratch = Path(tmp) / m.id
            scratch.mkdir()

            for row in m.fn(Context(repos, scratch, sizes)):
                row.load = load
                rows.append(row)
                report(row)

    return rows


def print_row(row: Row) -> None:
    print(f"{row.id:>3}  {row.issue:<8} {row.verdict:<9} {row.value:<44} {row.measure}"
          f"  [load {row.load}]", flush=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    session = commands.add_parser("session", help="time the session's reads on a real repository")
    session.add_argument("repo", nargs="?", type=Path, help="the repository to time")
    session.add_argument("--runs", type=int, default=5, help="runs per step (default 5)")
    repos = commands.add_parser("repos", help="build the synthetic repositories")
    measure = commands.add_parser("run", help="take the plan's measurements")
    measure.add_argument("ids", nargs="*", help="measurements to run (default: all)")
    measure.add_argument("--json", type=Path, help="also write the results here")
    measure.add_argument("--minutes", type=float, help="#26's session length")
    commands.add_parser("list", help="list the measurements")

    for sub in (repos, measure):
        sub.add_argument("--dir", type=Path, default=DEFAULT_DIR)
        sub.add_argument("--small", action="store_true", help="tiny sizes, for the smoke test")

    repos.add_argument("--force", action="store_true", help="rebuild the repositories")
    args = parser.parse_args(argv)

    if args.command == "session":
        repo = args.repo or default_repo()

        if repo is None:
            parser.error("name a repository, or set test_repo in the local settings")

        return time_session(repo, args.runs)

    if args.command == "list":
        for m in MEASUREMENTS:
            print(f"{m.id:>3}  {m.issue:<8} {m.what}")

        return 0

    sizes = SMALL if args.small else FULL
    folder = args.dir / sizes.name

    if args.command == "repos":
        start = time.perf_counter()
        build_repos(folder, sizes, args.force)
        print(f"repositories in {folder} ({time.perf_counter() - start:.0f} s)")
        return 0

    if args.minutes is not None:
        sizes = Sizes(**{**asdict(sizes), "minutes": args.minutes})

    info = machine()
    print(" · ".join(f"{k} {v}" for k, v in info.items()), flush=True)
    rows = run(folder, sizes, args.ids or None, print_row)

    if args.json is not None:
        args.json.write_text(json.dumps({"machine": info, "sizes": asdict(sizes),
                                         "rows": [asdict(r) for r in rows]}, indent=1))

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
