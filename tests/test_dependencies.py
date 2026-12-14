"""The runtime dependencies pyproject.toml pins are installed at their versions."""

import re
import tomllib
import unittest
from importlib import metadata
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


class DependencyTests(unittest.TestCase):
    def test_each_pinned_dependency_is_installed_at_its_pin(self):
        dependencies = tomllib.loads(PYPROJECT.read_text())["project"]["dependencies"]
        pins = [m.groups() for d in dependencies if (m := re.fullmatch(r"(\S+)==(\S+)", d))]
        self.assertIn(("Pygments", "2.21.0"), pins)  # the Diff panel's code colours (RZG-108)

        for name, version in pins:
            try:
                installed = metadata.version(name)
            except metadata.PackageNotFoundError:
                self.fail(f"{name} isn't installed: pip install -e . installs {name}=={version}")

            self.assertEqual(installed, version, f"{name}: pyproject.toml pins {version}")
