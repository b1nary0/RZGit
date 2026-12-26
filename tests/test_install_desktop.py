"""packaging/linux/install-desktop.sh, run into a temporary data folder (spec §3)."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from rzgit.ui.app_icon import ICON_SIZES, icon_file
from tests.support import not_on_windows

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging" / "linux" / "install-desktop.sh"
TEMPLATE = ROOT / "packaging" / "linux" / "rzgit.desktop"


XDG_UTILS = bool(shutil.which("xdg-desktop-menu") and shutil.which("xdg-icon-resource"))


@not_on_windows("Linux's desktop entry")
class InstallDesktopTests(unittest.TestCase):
    """With xdg-utils if it's installed (RZG-152), told not to refresh the caches."""

    path = os.environ.get("PATH", "")
    with_xdg_utils = XDG_UTILS

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.data = base / "data"
        self.exec_path = base / "bin dir" / "rzgit"  # a space, which Exec must quote
        self.exec_path.parent.mkdir()
        self.exec_path.write_text("#!/bin/sh\n")
        self.exec_path.chmod(self.exec_path.stat().st_mode | stat.S_IXUSR)

    def run_script(self, *args, exec_path=None):
        env = dict(os.environ, XDG_DATA_HOME=str(self.data), RZGIT_NO_CACHE_REFRESH="1",
                   XDG_CONFIG_HOME=str(self.config), PATH=self.path,
                   RZGIT_EXEC=str(exec_path or self.exec_path))
        return subprocess.run([shutil.which("bash"), str(SCRIPT), *args], env=env,
                              capture_output=True, text=True)

    @property
    def config(self):
        return Path(self._tmp.name) / "config"  # xdg-desktop-menu writes a menu stub there

    @property
    def entry(self):
        return self.data / "applications" / "rzgit.desktop"

    def icon(self, size):
        return self.data / "icons" / "hicolor" / f"{size}x{size}" / "apps" / "rzgit.png"

    def installed_files(self):
        return sorted(p for p in self.data.rglob("*") if p.is_file())

    def test_install_writes_the_entry_and_every_icon(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.entry.read_text()
        self.assertIn(f'Exec="{self.exec_path}" %f\n', text)
        self.assertIn("Icon=rzgit\n", text)
        self.assertNotIn("@EXEC@", text)

        for size in ICON_SIZES:
            self.assertEqual(self.icon(size).read_bytes(), icon_file(size).read_bytes(), size)

    def test_installs_with_xdg_utils_only_where_they_are(self):
        self.assertEqual(self.run_script().returncode, 0)
        stub = self.config / "menus" / "applications-merged" / "xdg-desktop-menu-dummy.menu"
        self.assertEqual(stub.exists(), self.with_xdg_utils)

    def test_reinstall_is_clean(self):
        self.run_script()
        first = self.installed_files()
        # A file an older install listed (a size since dropped) goes; Exec is rewritten.
        stale = self.icon(18)
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"old")
        manifest = self.data / "applications" / ".rzgit-installed"
        manifest.write_text(manifest.read_text() + f"{stale}\n")
        moved = self.exec_path.parent / "rzgit-moved"
        shutil.copy2(self.exec_path, moved)
        result = self.run_script(exec_path=moved)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        self.assertEqual(self.installed_files(), first)
        self.assertIn(f'Exec="{moved}" %f\n', self.entry.read_text())

    def test_uninstall_removes_everything_it_installed(self):
        self.run_script()
        keep = self.data / "applications" / "other.desktop"  # not ours: left alone
        keep.write_text("[Desktop Entry]\n")
        result = self.run_script("--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed_files(), [keep])

    def test_uninstall_with_nothing_installed(self):
        self.assertEqual(self.run_script("--uninstall").returncode, 0)

    def test_manifest_cannot_delete_other_files(self):
        self.run_script()
        other = self.data / "applications" / "other.desktop"
        other.write_text("[Desktop Entry]\n")
        manifest = self.data / "applications" / ".rzgit-installed"
        manifest.write_text(manifest.read_text() + f"{other}\n")
        self.run_script("--uninstall")
        self.assertTrue(other.exists())

    def test_refuses_a_missing_program(self):
        result = self.run_script(exec_path=self.exec_path.parent / "missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.data.exists())

    def program_in(self, folder_name):
        program = Path(self._tmp.name) / folder_name / "rzgit"
        program.parent.mkdir()
        shutil.copy2(self.exec_path, program)
        return program

    def test_an_ampersand_and_a_percent_in_the_path(self):
        # bash 5.2 read an unquoted & as the matched text; Exec writes % as %% (RZG-126).
        program = self.program_in("a&b 100%u")
        result = self.run_script(exec_path=program)
        self.assertEqual(result.returncode, 0, result.stderr)
        field = str(program).replace("%", "%%")
        self.assertIn(f'Exec="{field}" %f\n', self.entry.read_text())

        if shutil.which("desktop-file-validate"):
            check = subprocess.run(["desktop-file-validate", str(self.entry)],
                                   capture_output=True, text=True)
            self.assertEqual((check.returncode, check.stdout), (0, ""))

    def test_refuses_a_path_with_a_newline(self):
        result = self.run_script(exec_path=self.program_in("two\nlines"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("newline", result.stderr)
        self.assertFalse(self.data.exists())

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate not installed")
    def test_entries_validate(self):
        self.run_script()

        for path in (TEMPLATE, self.entry):
            result = subprocess.run(["desktop-file-validate", str(path)], capture_output=True,
                                    text=True)
            self.assertEqual((result.returncode, result.stdout), (0, ""), path)


@not_on_windows("Linux's desktop entry")
class InstallDesktopWithoutXdgUtilsTests(InstallDesktopTests):
    """The same where xdg-utils isn't installed: the files are only copied (RZG-152)."""

    with_xdg_utils = False

    def setUp(self):
        super().setUp()
        tools = Path(self._tmp.name) / "tools"  # only what the script runs
        tools.mkdir()

        for tool in ("basename", "cp", "dirname", "mkdir", "mktemp", "rm", "rmdir"):
            (tools / tool).symlink_to(shutil.which(tool))

        self.path = str(tools)
