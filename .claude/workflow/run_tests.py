#!/usr/bin/env python3
"""Run RZGit's unittest suite N times, reporting progress for the lane's tab.

From the root of the main checkout or a worktree:
    rz-workflow test --runs 3 [-v] [TEST ...]

It starts itself again with the main checkout's virtualenv, which every worktree shares, and with this worktree's own
src first (the editable install points at the main checkout). `rz-workflow test` puts the limits in config.json around
it (verify.md, "The guard"), and lets it import the rz plugin's test_progress.py. It can't be started directly.

Each run loads the tests afresh and runs them: the whole suite (`-s tests -t .`), or only the
TESTs named, as unittest names them (`tests.test_diff_panel`, `tests.test_diff_panel.DiffPanelTest`,
or one test method), for example for a mutation check. Progress (tests finished out of the total,
across all runs, and the run it's on) goes through test_progress.py, which the
lane watch shows on the lane's tab; outside a lane it just runs the tests. Exit code 0 only if
every run passed.

On Windows each run is split over PARTS processes, since starting git is slow there (RZG-201). Each takes one test
class at a time, the largest first, so which classes share a process differs from run to run. --parts 1 runs everything
in this one process, in order, as on Linux.

The shared workflow's runners have one interface: --runs, -v and test names. --parts is RZGit's own.
"""
import argparse
import io
import multiprocessing
import os
import subprocess
import sys
import time
import unittest
import warnings
from multiprocessing.connection import wait
from pathlib import Path

from test_progress import Progress, exit_code  # the plugin's: `rz-workflow test` puts it on PYTHONPATH

INSIDE = "--inside"  # the first argument of the second process
PARTS = 8 if sys.platform == "win32" else 1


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


def tests_in(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from tests_in(test)
        else:
            yield test


def by_class(suite):
    """(the ids of each class's tests, the largest class first; a suite of what has no name to load it by: unittest's
    stand-ins for a module that can't be imported, or that skips itself)."""
    classes, stand_ins = {}, unittest.TestSuite()
    for test in tests_in(suite):
        if type(test).__module__.startswith("unittest."):
            stand_ins.addTest(test)
        else:
            classes.setdefault(type(test), []).append(test.id())
    return sorted(classes.values(), key=len, reverse=True), stand_ins


class PartResult(unittest.TextTestResult):
    """Sends each test's start and end, and what unittest would have printed for it, to ``send``."""

    def __init__(self, send, verbosity):
        self.text = io.StringIO()
        super().__init__(unittest.runner._WritelnDecorator(self.text), True, verbosity)
        self.send = send

    def startTest(self, test):
        self.send(("start", test.id()))
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        self.send(("stop", self.printed()))

    def printed(self):
        text = self.text.getvalue()
        self.text.seek(0)
        self.text.truncate()
        return text

    def finish(self):
        """What's left to print (a class that couldn't be set up has no test to belong to), and the results."""
        bad = [(kind, self.getDescription(test), trace) for kind, found in
               (("ERROR", self.errors), ("FAIL", self.failures)) for test, trace in found]
        bad += [("UNEXPECTED SUCCESS", self.getDescription(test), "") for test in self.unexpectedSuccesses]
        self.send(("finish", self.printed(), bad, self.testsRun, len(self.skipped), len(self.expectedFailures)))


def run_suite(suite, send, verbosity):
    result = PartResult(send, verbosity)
    with warnings.catch_warnings():
        if not sys.warnoptions:
            warnings.simplefilter("default")  # as unittest's own runner does
        suite.run(result)
    result.finish()


def part(connection, verbosity):
    """A worker process: runs the classes it's sent, until it's sent None."""
    own_source()
    while ids := connection.recv():
        run_suite(unittest.defaultTestLoader.loadTestsFromNames(ids), connection.send, verbosity)


class SplitRun:
    """One run of the tests, split over several processes. Only this process prints and reports the progress."""

    def __init__(self, suite, parts, verbosity, progress):
        self.waiting, self.stand_ins = by_class(suite)
        self.parts, self.verbosity, self.progress = min(parts, len(self.waiting)), verbosity, progress
        self.bad, self.ran, self.skipped, self.expected = [], 0, 0, 0
        self.running = {}  # connection: the test it's on, in the order they started
        self.last = {}     # connection: the test it finished last

    def run(self):
        """Whether every test passed."""
        started = time.perf_counter()
        run_suite(self.stand_ins, lambda message: self.receive(None, message), self.verbosity)
        context = multiprocessing.get_context("spawn")  # a fresh process: Qt doesn't survive a fork
        self.processes = {}
        try:
            for _ in range(self.parts):
                ours, theirs = context.Pipe()
                process = context.Process(target=part, args=(theirs, self.verbosity), daemon=True)
                process.start()
                theirs.close()  # so that ours ends when the process does
                self.processes[ours] = process
                self.next_class(ours)
            while self.processes:
                for connection in wait(list(self.processes)):
                    try:
                        message = connection.recv()
                    except (EOFError, OSError):
                        self.ended(connection)
                    else:
                        self.receive(connection, message)
        finally:
            for process in self.processes.values():
                process.kill()
        self.report(time.perf_counter() - started)
        return not self.bad

    def next_class(self, connection):
        try:
            connection.send(self.waiting.pop(0) if self.waiting else None)
        except OSError:
            pass  # it has crashed: its connection ends too, and ended() says so

    def receive(self, connection, message):
        kind, *rest = message
        if kind == "start":
            self.running[connection] = rest[0]
        elif kind == "stop":
            self.last[connection] = self.running.pop(connection)
            self.progress.step(name=self.last[connection])
            self.show(rest[0])
        else:
            text, bad, ran, skipped, expected = rest
            self.show(text)
            self.bad += bad
            self.ran, self.skipped, self.expected = self.ran + ran, self.skipped + skipped, self.expected + expected
            if connection:
                self.next_class(connection)
        # The one that has run longest: if a test hangs, that's the one the limits name
        self.progress.start_test(next(iter(self.running.values()), ""))

    def ended(self, connection):
        """A process has ended. If it crashed, so does the whole run, with its exit code and at its test."""
        process = self.processes.pop(connection)
        process.join()
        if process.exitcode == 0 and connection not in self.running:
            return
        test, last = self.running.get(connection, ""), self.last.get(connection, "")
        self.progress.last = last
        self.progress.start_test(test)
        print(f"\n=== a test process ended with exit code {process.exitcode:#x}, "
              + (f"in {test}" if test else f"after {last or 'it started'}"), flush=True)
        self.print_bad()
        sys.exit(exit_code(process.exitcode) or 1)

    @staticmethod
    def show(text):
        sys.stderr.write(text)
        sys.stderr.flush()

    def print_bad(self):
        for kind, name, trace in self.bad:
            self.show(f"\n{'=' * 70}\n{kind}: {name}\n{'-' * 70}\n{trace}")

    def report(self, seconds):
        self.show("\n")
        self.print_bad()
        kinds = [kind for kind, *_ in self.bad]
        counts = {"failures": kinds.count("FAIL"), "errors": kinds.count("ERROR"), "skipped": self.skipped,
                  "expected failures": self.expected, "unexpected successes": kinds.count("UNEXPECTED SUCCESS")}
        listed = ", ".join(f"{name}={count}" for name, count in counts.items() if count)
        self.show(f"\n{'-' * 70}\nRan {self.ran} tests in {seconds:.3f}s, in {self.parts} processes\n\n"
                  + ("FAILED" if self.bad else "OK") + (f" ({listed})" if listed else "") + "\n")


def second_process(file, arguments):
    """(command, environment) that run the file again in the shared virtualenv, with this worktree's src first."""
    git = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True).stdout.strip()
    if not git or not Path("src", "rzgit").is_dir():
        sys.exit("run this from the root of the main checkout or a worktree")

    python = Path(git).parent / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        sys.exit(f"{python} isn't there: make the virtualenv first (.claude/workflow/SETUP.md)")

    # What's on PYTHONPATH already has test_progress.py
    path = os.pathsep.join(filter(None, (str(Path("src").resolve()), os.environ.get("PYTHONPATH"))))
    # A crash inside Qt would otherwise end the run without a word
    env = {**os.environ, "PYTHONPATH": path, "PYTHONFAULTHANDLER": "1"}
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
    parser.add_argument("--parts", type=int, default=PARTS,
                        help=f"how many processes share each run (here {PARTS}, unless you say)")
    parser.add_argument("tests", nargs="*", metavar="TEST",
                        help="only these tests (unittest names); the whole suite without any")
    args = parser.parse_args(arguments)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.parts < 1:
        parser.error("--parts must be at least 1")
    if not inside:
        command, env = second_process(__file__, arguments)
        sys.exit(exit_code(subprocess.run(command, env=env).returncode))

    own_source()

    # Run as a script, the worktree root isn't on sys.path (python -m unittest adds it), and named
    # tests import from it (tests.test_x). After PYTHONPATH's src, so the lane's own src still wins.
    if os.getcwd() not in sys.path:
        sys.path.insert(1, os.getcwd())
    suite = load(args.tests)
    per_run, split = suite.countTestCases(), args.parts > 1 and len(by_class(suite)[0]) > 1
    verbosity = 2 if args.verbose else 1
    failed = []
    with Progress(total=per_run * args.runs, runs=args.runs) as progress:
        for run in range(1, args.runs + 1):
            progress.start_run(run)
            print(f"=== run {run} of {args.runs} ({per_run} tests)", flush=True)
            if split:
                passed = SplitRun(load(args.tests), args.parts, verbosity, progress).run()
            else:
                runner = unittest.TextTestRunner(verbosity=verbosity, resultclass=result_class(progress))
                passed = runner.run(load(args.tests)).wasSuccessful()
            if not passed:
                failed.append(run)
    print(f"=== {args.runs - len(failed)} of {args.runs} runs passed"
          + (f"; failed: {', '.join(map(str, failed))}" if failed else ""), flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
