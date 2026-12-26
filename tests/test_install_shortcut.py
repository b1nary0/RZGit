"""packaging/windows/install-shortcut.ps1, into a throwaway Start menu (README, "Start menu")."""

import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import qt_app

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging" / "windows" / "install-shortcut.ps1"


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class InstallShortcutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.link, self.icon = self.tmp / "RZGit.lnk", self.tmp / "icons" / "rzgit.ico"

    def run_script(self, *args):
        return subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
             "-StartMenu", str(self.tmp), "-IconFolder", str(self.icon.parent), *args],
            capture_output=True, text=True, timeout=60)

    def test_install_again_and_uninstall(self):
        for _ in range(2):
            done = self.run_script("-Target", sys.executable)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        link = self.link.read_bytes()
        self.assertIn("RZGit.RZGit".encode("utf-16-le"), link)  # as app.py names the process
        self.assertIn('"RZGit.RZGit"', (ROOT / "src/rzgit/app.py").read_text())
        self.assertIn(Path(sys.executable).name.encode("utf-16-le"), link)
        self.assertEqual(self.run_script("-Uninstall").returncode, 0)
        self.assertFalse(self.link.exists() or self.icon.exists())

    def test_the_icon_holds_every_size(self):
        self.run_script("-Target", sys.executable)
        data = self.icon.read_bytes()
        kind, count = struct.unpack_from("<HH", data, 2)
        self.assertEqual((kind, count), (1, 8))
        qt_app()
        from PySide6.QtGui import QIcon

        sizes = {s.width() for s in QIcon(str(self.icon)).availableSizes()}
        self.assertEqual(sizes, {16, 20, 24, 32, 48, 64, 128, 256})

    def test_nothing_is_added_without_the_program(self):
        done = self.run_script("-Target", str(self.tmp / "missing.exe"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("missing.exe", done.stdout)
        self.assertFalse(self.link.exists())
