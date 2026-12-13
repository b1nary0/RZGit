import unittest
from unittest import mock

from rzgit.core.preferences import Preferences
from rzgit.ui.terminal_launcher import TERMINAL_COMMAND, TerminalLauncher
from tests.support import fake_prompts, memory_settings, qt_app


class TerminalLauncherTests(unittest.TestCase):
    """The terminal command setting picks what Open in Terminal starts (spec §8.2)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self.prefs = Preferences(memory_settings())
        self.launcher = TerminalLauncher(self.prefs, fake_prompts())

    def test_the_setting_is_the_command(self):
        self.prefs.set(TERMINAL_COMMAND, "sh -c 'exec x'")  # sh is always found
        self.assertEqual(self.launcher.command(), ["sh", "-c", "exec x"])

    def test_an_empty_setting_falls_back(self):
        with mock.patch.dict("os.environ", {"TERMINAL": "sh -l"}):
            self.assertEqual(self.launcher.command(), ["sh", "-l"])


if __name__ == "__main__":
    unittest.main()
