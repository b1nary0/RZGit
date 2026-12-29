#!/usr/bin/env python3
"""Run RZGit's unittest suite N times, reporting progress for the lane's tab.

From the root of the main checkout or a worktree, with any Python:
    rz-workflow test --runs 3 [-v] [TEST ...]

It starts itself again with the main checkout's virtualenv, which every worktree shares, and with this worktree's own
src first (the editable install points at the main checkout). `rz-workflow test` puts the limits in config.json around
it (verify.md, "The guard"). Started directly, it has none.

Each run loads the tests afresh and runs them: the whole suite (`-s tests -t .`), or only the
TESTs named, as unittest names them (`tests.test_diff_panel`, `tests.test_diff_panel.DiffPanelTest`,
or one test method), for example for a mutation check. Progress (tests finished out of the total,
across all runs, and the run it's on) goes through test_progress.py, beside this file, which the
lane watch shows on the lane's tab; outside a lane it just runs the tests. Exit code 0 only if
every run passed.

The shared workflow's runners have one interface: --runs, -v and test names.
"""
import argparse
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_progress import Progress, exit_code  # noqa: E402

INSIDE = "--inside"  # the first argument of the second process


def result_class(progress):
    class ProgressResult(unittest.TextTestResult):
        def startTest(self, test):
            progress.start_test(test.id())
            super().startTest(test)

        def stopTest(self, test):
            super().stopTest(test)
            progress.step()
    return ProgressResult


def load(names):
    """The whole suite, or only the named tests."""
    loader = unittest.defaultTestLoader
    return loader.loadTestsFromNames(names) if names else loader.discover("tests", top_level_dir=".")


def second_process(file, arguments):
    """(command, environment) that run the file again in the shared virtualenv, with this worktree's src first."""
    git = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True).stdout.strip()
    if not git or not Path("src", "rzgit").is_dir():
        sys.exit("run this from the root of the main checkout or a worktree")

    python = Path(git).parent / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        sys.exit(f"{python} isn't there: make the virtualenv first (.claude/workflow/SETUP.md)")

    # A crash inside Qt would otherwise end the run without a word
    env = {**os.environ, "PYTHONPATH": str(Path("src").resolve()), "PYTHONFAULTHANDLER": "1"}
    return [str(python), str(Path(file).resolve()), INSIDE, *arguments], env


def own_source():
    """Stop unless rzgit is this worktree's."""
    import rzgit
    if not Path(rzgit.__file__).resolve().is_relative_to(Path.cwd().resolve()):
        sys.exit(f"rzgit comes from {rzgit.__file__}, not from this worktree")


def main():
    arguments = sys.argv[1:]
    inside = arguments[:1] == [INSIDE]
    if inside:
        arguments = arguments[1:]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=1, help="how many times to run the tests")
    parser.add_argument("-v", "--verbose", action="store_true", help="name each test as it runs")
    parser.add_argument("tests", nargs="*", metavar="TEST",
                        help="only these tests (unittest names); the whole suite without any")
    args = parser.parse_args(arguments)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if not inside:
        command, env = second_process(__file__, arguments)
        sys.exit(exit_code(subprocess.run(command, env=env).returncode))

    own_source()

    # Run as a script, the worktree root isn't on sys.path (python -m unittest adds it), and named
    # tests import from it (tests.test_x). After PYTHONPATH's src, so the lane's own src still wins.
    if os.getcwd() not in sys.path:
        sys.path.insert(1, os.getcwd())
    per_run = load(args.tests).countTestCases()
    failed = []
    with Progress(total=per_run * args.runs, runs=args.runs) as progress:
        for run in range(1, args.runs + 1):
            progress.start_run(run)
            print(f"=== run {run} of {args.runs} ({per_run} tests)", flush=True)
            runner = unittest.TextTestRunner(verbosity=2 if args.verbose else 1,
                                             resultclass=result_class(progress))
            if not runner.run(load(args.tests)).wasSuccessful():
                failed.append(run)
    print(f"=== {args.runs - len(failed)} of {args.runs} runs passed"
          + (f"; failed: {', '.join(map(str, failed))}" if failed else ""), flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
