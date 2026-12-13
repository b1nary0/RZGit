"""Times the session's main reads on a real repository, offscreen (spec §9).

Run it by hand after a performance change, before and after, on the same repository:

    PYTHONPATH=src .venv/bin/python docs/benchmark.py [REPO] [--runs N]

REPO defaults to the test repository in this checkout's local settings
(``<main checkout>.local.json``, key ``test_repo``). It prints, for each step, the
fastest and the median of N runs, in milliseconds:

- open: ``RepoSession.open`` returning (the folder checked, the job queued);
- first load: from then until every part has been read and emitted;
- history page: ``load_more_history`` until the page is in;
- status refresh: ``refresh(Refresh.STATUS)`` until it is in.

Each run opens a new session. The numbers are wall-clock and noisy: compare
medians of the same machine, not single runs.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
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

    from rzgit.core.repo_session import Refresh, RepoSession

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("repo", nargs="?", type=Path, help="the repository to time")
    parser.add_argument("--runs", type=int, default=5, help="runs per step (default 5)")
    args = parser.parse_args(argv)
    repo = args.repo or default_repo()

    if repo is None:
        parser.error("name a repository, or set test_repo in the local settings")

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    runs = [run_once(repo) for _ in range(args.runs)]
    del app
    print(f"{repo}, {args.runs} runs (ms)\n")
    print(f"{'step':<16}{'fastest':>10}{'median':>10}")

    for step in STEPS:
        values = [run[step] for run in runs]
        print(f"{step:<16}{min(values):>10.1f}{statistics.median(values):>10.1f}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
