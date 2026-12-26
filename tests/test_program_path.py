"""Finding a program: on Windows, never in the current folder (spec §4.1)."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.git.program_path import find_program


class FindProgramTests(unittest.TestCase):
    def test_git_is_found_by_its_whole_path(self):
        self.assertTrue(os.path.isabs(find_program("git")))
        self.assertIsNone(find_program("no-such-program-rzgit"))

    @unittest.skipIf(sys.platform == "win32", "Windows has its own search")
    def test_elsewhere_as_which(self):
        self.assertEqual(find_program("sh"), shutil.which("sh"))


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class WindowsSearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.here, self.bin = Path(tmp.name, "here"), Path(tmp.name, "bin")

        for folder in (self.here, self.bin):
            folder.mkdir()

        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.here)
        patch = mock.patch.dict(os.environ, {"PATH": f".;{self.bin}", "PATHEXT": ".EXE;.CMD"})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_program_in_the_current_folder_is_never_found(self):
        (self.here / "tool.exe").touch()
        self.assertIsNone(find_program("tool"))
        self.assertIsNone(find_program("tool.exe"))
        self.assertIsNone(find_program(".\\tool.exe"))
        (self.bin / "tool.cmd").touch()
        self.assertEqual(find_program("tool").lower(), str(self.bin / "tool.cmd").lower())

    def test_with_its_suffix_or_as_a_whole_path(self):
        (self.bin / "tool.exe").touch()
        whole = str(self.bin / "tool.exe")
        self.assertEqual(find_program("tool.exe"), whole)
        self.assertEqual(find_program(whole), whole)
        self.assertEqual(find_program(whole.removesuffix(".exe")).lower(), whole.lower())
