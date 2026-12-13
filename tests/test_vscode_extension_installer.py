import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtWidgets import QWidget

from rzgit.core.preferences import Preferences
from rzgit.ui.settings_window import SettingsWindow
from rzgit.ui.theme.app_theme import LIGHT_THEME
from rzgit.ui.theme.theme_manager import ThemeManager
from rzgit.ui.vscode_extension_installer import INSTALLED, VSCodeExtensionInstaller
from rzgit.ui.vscode_launcher import NO_COMMAND
from tests.support import FAKE_CODE, fake_prompts, memory_settings, qt_app, wait_until


class VSCodeExtensionInstallerTests(unittest.TestCase):
    """Installing the extension (spec §8, §8.2, RZG-75)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.script = tmp / "fake_code.py"
        self.script.write_text(FAKE_CODE)
        self.log = tmp / "log"
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.prompts = fake_prompts()

    def tearDown(self):
        self._tmp.cleanup()

    def installer(self, command):
        installer = VSCodeExtensionInstaller(self.window, command, self.prompts)
        results = []
        installer.finished.connect(results.append)
        return installer, results

    @property
    def boxes(self):
        """(warn, text) of each box told."""
        return [(a.options["warn"], a.text) for a in self.prompts.asked]

    def run_install(self, exit_code):
        installer, results = self.installer([sys.executable, str(self.script)])

        with mock.patch.dict("os.environ", {"FAKE_LOG": str(self.log),
                                            "FAKE_EXIT": str(exit_code)}):
            self.assertTrue(installer.install())
            self.assertTrue(installer.running)
            self.assertFalse(installer.install())  # one at a time
            wait_until(lambda: bool(results), what="a result")

        self.assertFalse(installer.running)
        return results

    def test_it_installs_the_packed_extension(self):
        self.assertEqual(self.run_install(0), [True])
        args = json.loads(self.log.read_text().splitlines()[0])
        self.assertEqual(args[0], "--install-extension")
        self.assertTrue(args[1].endswith("rzgit-vscode.vsix"))
        self.assertEqual(args[2:], ["--force"])
        self.assertFalse(Path(args[1]).exists())  # its temporary folder is gone
        self.assertEqual(self.boxes, [(False, INSTALLED)])

    def test_a_failed_install_says_so(self):
        self.assertEqual(self.run_install(1), [False])
        self.assertEqual(self.boxes[0][0], True)

    def test_no_command(self):
        installer, _results = self.installer(None)
        self.assertFalse(installer.install())
        self.assertEqual(self.boxes, [(True, NO_COMMAND)])

    def test_the_settings_tools_page_has_its_button(self):
        window = SettingsWindow(Preferences(memory_settings()), ThemeManager(qt_app(), LIGHT_THEME),
                                prompts=self.prompts)
        self.addCleanup(window.deleteLater)
        button = window.page_buttons["Tools: VS Code extension"]
        self.assertEqual(button.text(), "Install…")

        with mock.patch.object(VSCodeExtensionInstaller, "install") as install:
            button.click()

        install.assert_called_once()
        [installer] = window.findChildren(VSCodeExtensionInstaller)
        self.assertIs(installer._prompts, self.prompts)  # the window's
