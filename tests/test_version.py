"""The version: one place, read by pyproject.toml (ARCHITECTURE §11, RZG-178)."""

import tomllib
import unittest
from pathlib import Path

import rzgit

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


class VersionTests(unittest.TestCase):
    def test_pyproject_reads_it_from_the_package(self):
        config = tomllib.loads(PYPROJECT.read_text())
        self.assertNotIn("version", config["project"])  # not written twice
        self.assertIn("version", config["project"]["dynamic"])
        self.assertEqual(config["tool"]["setuptools"]["dynamic"]["version"],
                         {"attr": "rzgit.__version__"})

    def test_it_is_major_minor_patch(self):
        self.assertRegex(rzgit.__version__, r"^\d+\.\d+\.\d+$")
