"""mypy and ruff over the code (RZG-115, docs/ARCHITECTURE.md §11).

Both use their settings in pyproject.toml. mypy's errors are counted per module against
mypy_baseline.txt, which only shrinks: more errors than a module's count fail, and so do
fewer, until the count is lowered. ruff must pass on src/ and tests/. Each test skips when
its tool isn't installed; .claude/workflow/verify.md says to install the dev extra.
"""

import importlib.util
import re
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).with_name("mypy_baseline.txt")
_ERROR = re.compile(r"^(?P<path>\S+\.py):\d+: error: ", re.MULTILINE)


def installed(tool: str) -> bool:
    return importlib.util.find_spec(tool) is not None


def read_baseline(text: str) -> dict[str, int]:
    """``path count`` lines; ``#`` starts a comment."""
    counts: dict[str, int] = {}

    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()

        if line:
            path, count = line.split()
            counts[path] = int(count)

    return counts


def error_counts(output: str) -> Counter[str]:
    """mypy's errors per module, from its output (notes aren't errors)."""
    return Counter(m["path"].replace("\\", "/") for m in _ERROR.finditer(output))


def compare(found: Counter[str], baseline: dict[str, int]) -> list[str]:
    """What differs from the baseline, one line per module; empty when nothing does."""
    problems = []

    for path in sorted(set(found) | set(baseline)):
        have, allowed = found.get(path, 0), baseline.get(path, 0)

        if have > allowed:
            problems.append(f"{path}: {have} errors, {allowed} allowed: fix the new ones")
        elif have < allowed:
            fix = f"lower it to {have}" if have else "remove its line"
            problems.append(f"{path}: {have} errors, baseline {allowed}: {fix} in {BASELINE.name}")

    return problems


class BaselineTests(unittest.TestCase):
    """The comparison itself, without running mypy."""

    def test_reads_counts_and_skips_comments(self):
        text = "# header\nsrc/a.py 3\n\nsrc/b.py 1  # why\n"
        self.assertEqual(read_baseline(text), {"src/a.py": 3, "src/b.py": 1})

    def test_counts_errors_not_notes(self):
        output = ("src/a.py:1: error: bad  [x]\nsrc/a.py:2: note: see\n"
                  "src/a.py:9: error: worse  [y]\nsrc/b.py:4: error: also  [z]\nFound 3 errors\n")
        self.assertEqual(error_counts(output), Counter({"src/a.py": 2, "src/b.py": 1}))

    def test_equal_counts_pass(self):
        self.assertEqual(compare(Counter({"src/a.py": 2}), {"src/a.py": 2}), [])

    def test_more_errors_fail(self):
        problems = compare(Counter({"src/a.py": 3, "src/new.py": 1}), {"src/a.py": 2})
        self.assertEqual([p.split(":")[0] for p in problems], ["src/a.py", "src/new.py"])

    def test_fewer_errors_ask_for_a_lower_count(self):
        problems = compare(Counter({"src/a.py": 1}), {"src/a.py": 2, "src/b.py": 1})
        self.assertIn("lower it to 1", problems[0])
        self.assertIn("remove its line", problems[1])

    def test_the_baseline_file_reads(self):
        counts = read_baseline(BASELINE.read_text(encoding="utf-8"))
        self.assertTrue(counts)

        for path, count in counts.items():
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertGreater(count, 0, path)


class MypyTests(unittest.TestCase):
    @unittest.skipUnless(installed("mypy"), "mypy isn't installed (the dev extra; see verify.md)")
    def test_errors_stay_within_the_baseline(self):
        """For each platform RZGit runs on, whichever this is: its own code is checked too."""
        for platform in ("linux", "win32"):
            with self.subTest(platform=platform):
                self.check(platform)

    def check(self, platform):
        # A cache each: one shared would be thrown away at every run.
        proc = subprocess.run([sys.executable, "-m", "mypy", "--platform", platform,
                               "--cache-dir", str(ROOT / ".mypy_cache" / platform)],
                              cwd=ROOT, capture_output=True, text=True, timeout=900)
        # 0: no errors; 1: errors found; anything else: mypy itself failed.
        self.assertIn(proc.returncode, (0, 1), proc.stdout + proc.stderr)
        problems = compare(error_counts(proc.stdout), read_baseline(BASELINE.read_text(encoding="utf-8")))
        over = {p.split(":")[0] for p in problems if "allowed" in p}
        errors = [line for line in proc.stdout.splitlines() if line.split(":")[0].replace("\\", "/") in over]
        self.assertEqual(problems, [], "\n".join([*problems, "", *errors]))


class RuffTests(unittest.TestCase):
    @unittest.skipUnless(installed("ruff"), "ruff isn't installed (the dev extra; see verify.md)")
    def test_src_and_tests_pass(self):
        proc = subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache",
                               "--output-format", "concise", "src", "tests"],
                              cwd=ROOT, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
