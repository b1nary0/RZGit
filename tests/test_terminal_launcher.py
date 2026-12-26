import os
import sys
import unittest
from unittest import mock

from rzgit.core.preferences import Preferences
from rzgit.ui.terminal_launcher import (TERMINAL_COMMAND, TERMINALS, TerminalLauncher, find_terminal,
                                        windows_argv)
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
        self.prefs.set(TERMINAL_COMMAND, "git -c 'exec x'")  # git is always found
        self.assertEqual(self.launcher.command(), ["git", "-c", "exec x"])

    def test_an_empty_setting_falls_back(self):
        with mock.patch.dict("os.environ", {"TERMINAL": "git -l"}):
            self.assertEqual(self.launcher.command(), ["git", "-l"])


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class WindowsTerminalTests(unittest.TestCase):
    def which(self, *found):
        return lambda name: f"C:\\x\\{name}.exe" if name in found else None

    def test_the_first_known_terminal(self):
        self.assertEqual(TERMINALS, ("wt", "pwsh", "powershell", "cmd"))
        self.assertEqual(find_terminal({}, self.which("cmd", "powershell")), ["C:\\x\\powershell.exe"])
        self.assertEqual(find_terminal({"TERMINAL": "nope"}, self.which("wt")), ["C:\\x\\wt.exe"])
        self.assertEqual(find_terminal({"TERMINAL": "wt"}, self.which("wt", "cmd"), command="cmd /k x"),
                         ["cmd", "/k", "x"])
        self.assertIsNone(find_terminal({}, self.which()))

    def test_it_opens_in_the_folder_in_a_window_of_its_own(self):
        self.assertEqual(windows_argv(["C:\\x\\wt.exe"]), ["C:\\x\\wt.exe", "-d", "."])
        self.assertEqual(windows_argv(["wt", "-p", "Git"]), ["wt", "-p", "Git"])  # as the user set it
        argv = windows_argv(["cmd", "/k", "x"])
        self.assertEqual(argv[:5], ["cmd.exe", "/d", "/c", "start", ""])
        self.assertTrue(os.path.isabs(argv[5]))  # never one in the folder
        self.assertEqual(argv[6:], ["/k", "x"])


if __name__ == "__main__":
    unittest.main()
