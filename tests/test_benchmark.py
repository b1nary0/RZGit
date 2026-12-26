"""docs/benchmark.py, the timing script (spec §9, RZG-159): every measurement runs
at a tiny size, so a change to the app that breaks the script fails here."""

import importlib.util
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import qt_app

SCRIPT = Path(__file__).resolve().parents[1] / "docs" / "benchmark.py"
VERDICTS = {"confirms", "drops", "between", "recorded"}


def load_script():
    spec = importlib.util.spec_from_file_location("rzgit_benchmark", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


bench = load_script()


class SmallRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()
        cls._tmp = tempfile.TemporaryDirectory()
        folder = Path(cls._tmp.name) / "small"
        bench.build_repos(folder, bench.SMALL)
        cls.rows = bench.run(folder, bench.SMALL)
        cls.by_id = {}

        for row in cls.rows:
            cls.by_id.setdefault(row.id, []).append(row)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def numbers(self, id):
        return self.by_id[id][0].numbers

    def test_every_measurement_gives_rows(self):
        self.assertLessEqual({m.id for m in bench.MEASUREMENTS}, set(self.by_id))

        for row in self.rows:
            self.assertIn(row.verdict, VERDICTS, row)
            self.assertTrue(row.numbers, row)
            self.assertTrue(all(math.isfinite(v) for v in row.numbers.values()), row)

    def test_the_rows_measure_what_they_say(self):
        self.assertEqual(self.numbers("4")["refreshes"], bench.SMALL.refreshes)
        self.assertGreater(self.numbers("4")["load_diff_ms"], 0)
        self.assertGreater(self.numbers("6")["session_statuses"], 0)
        self.assertGreater(self.numbers("6")["reader_statuses"], 0)
        self.assertGreaterEqual(self.numbers("7")["statuses"], 2)
        self.assertFalse(self.by_id["7"][1].numbers["polling"])  # the app's cap watches it
        self.assertEqual(len(self.by_id["12"]), 2)  # unified, then side by side
        self.assertTrue(all(r.numbers["fold_ms"] > 0 for r in self.by_id["12"]))
        self.assertEqual(len(self.by_id["11"]), 2)  # R1, then R1g
        self.assertTrue(all(r.numbers["loaded"] == bench.SMALL.commits for r in self.by_id["11"]))
        self.assertTrue(all(r.numbers["first_page_ms"] > 0 for r in self.by_id["11"]))
        self.assertTrue(all(r.numbers["prepended"] == 1.0 for r in self.by_id["11"]))
        self.assertTrue(all(r.numbers["reload_logs"] == 1 for r in self.by_id["11"]))
        self.assertTrue(all(r.numbers["count_walks"] == 0 for r in self.by_id["11"]))  # RZG-171
        self.assertGreater(self.numbers("13")["stage_ms"], 0)
        self.assertEqual(self.numbers("15")["selected"], 1.0)
        self.assertLessEqual(self.numbers("15")["log_reads"], 1)  # pages stream (RZG-138)
        self.assertEqual(self.numbers("15")["appends"], 1)  # one read down to it (RZG-165)
        self.assertGreaterEqual(self.numbers("18")["statuses"], 1)
        self.assertEqual(self.numbers("20")["writes_while_typing"], 0)  # once paused (RZG-166)
        self.assertEqual(self.numbers("20")["draft_writes"], 1)
        self.assertGreater(self.numbers("21")["action_updates"], 0)
        self.assertGreater(self.numbers("23")["chain_ms"], 0)
        self.assertGreater(self.numbers("24")["pair_ms"], 0)
        self.assertEqual(self.numbers("25")["commits"], bench.SMALL.commits)
        self.assertGreater(self.numbers("25")["bytes_per_commit"], 0)
        self.assertEqual(self.numbers("26")["loaded"], bench.SMALL.commits)
        self.assertGreater(self.numbers("26")["full_collection_ms"], 0)
        self.assertEqual(self.numbers("26")["over_full_checks"], 0)  # CPython's rule (RZG-167)
        self.assertGreater(self.numbers("33")["behind_ms"], 0)

    def test_session_times_each_step_on_a_repository(self):
        times = bench.run_once(Path(self._tmp.name) / "small" / "R1")
        self.assertEqual(set(times), set(bench.STEPS))
        self.assertTrue(all(t > 0 for t in times.values()), times)

    def test_the_repositories_are_kept_and_checked(self):
        folder = Path(self._tmp.name) / "small"
        self.assertEqual(json.loads((folder / "sizes.json").read_text(encoding="utf-8")),
                         bench.repo_sizes(bench.SMALL))
        bench.build_repos(folder, bench.SMALL)  # already built: nothing to do

        with self.assertRaises(SystemExit):
            bench.build_repos(folder, bench.FULL)  # other sizes need --force

        with self.assertRaises(SystemExit):
            bench.run(folder, bench.FULL)


class ParsingTests(unittest.TestCase):
    def test_verdict(self):
        self.assertEqual(bench.verdict(50, 50, 20), "confirms")
        self.assertEqual(bench.verdict(19.9, 50, 20), "drops")
        self.assertEqual(bench.verdict(20, 50, 20), "between")
        self.assertEqual(bench.verdict(5, None, None), "recorded")

    def test_trace2_events_become_processes(self):
        events = [
            {"event": "start", "sid": "a", "time": "2026-12-12T10:00:00.500000Z",
             "argv": ["git", "status", "--porcelain=v1"]},
            {"event": "cmd_name", "sid": "a", "name": "status"},
            {"event": "exit", "sid": "a", "t_abs": 0.25},
            {"event": "start", "sid": "b", "time": "2026-12-12T10:00:00.100000Z",
             "argv": ["git", "status", "--porcelain=v2", "--branch"]},
            {"event": "cmd_name", "sid": "b", "name": "status"},
            {"event": "atexit", "sid": "b", "t_abs": 0.5},
        ]

        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.json"
            trace.write_text("\n".join(json.dumps(e) for e in events) + "\nnot json\n")
            found = bench.read_trace(trace)

        self.assertEqual([p.argv[2] for p in found], ["--porcelain=v2", "--porcelain=v1"])
        self.assertEqual([p.seconds for p in found], [0.5, 0.25])
        self.assertEqual(len(bench.statuses(found, "v1")), 1)
        self.assertEqual(bench.statuses(found, "v2")[0].seconds, 0.5)

    def test_a_module_imported_inside_another_of_the_chain_counts_once(self):
        output = "\n".join([
            "import time: self [us] | cumulative | imported package",
            "import time:      2000 |       2000 |         PySide6.QtNetwork",
            "import time:       100 |        100 |         zipfile",
            "import time:       200 |        200 |           ssl",
            "import time:       300 |        500 |         xml.sax.saxutils",
            "import time:        50 |       2650 |       rzgit.core.vsix_builder",
        ])
        self.assertEqual(bench.chain_import_ms(output), 2.6)  # zipfile, saxutils, QtNetwork
        nested = output.replace("|         zipfile", "|             zipfile")  # inside ssl
        self.assertEqual(bench.chain_import_ms(nested), 2.5)  # in saxutils' time already
