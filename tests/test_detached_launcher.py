"""Starting other programs on Windows (spec §8). Elsewhere: test_worktree_dialogs.py,
test_vscode_launcher.py."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.ui import detached_launcher
from rzgit.ui.detached_launcher import DetachedLauncher, batch_command, found_command
from tests.support import qt_app, remove_tree, wait_until

# What a started program was given, for the test to read.
SAY = "import json, os, sys; json.dump([os.getcwd(), sys.argv[2:]], open(sys.argv[1], 'w'))"
# Names a cloned repository may hold: none may run anything, or change on the way.
AWKWARD = ("a&echo hacked>pwned.txt", "x^y", "(z)", "two words", "a;b,c=d", "!PATH!", "it's")


class BatchCommandTests(unittest.TestCase):
    def test_every_argument_is_quoted(self):
        self.assertEqual(batch_command(r"C:\x\code.cmd", ["a&b", "c d"]),
                         r'/d /v:off /s /c ""C:\x\code.cmd" "a&b" "c d""')

    def test_what_quotes_dont_stop_isnt_started(self):
        for name in ("%PATH%", 'a"b', "a\nb", "a\rb"):
            self.assertIsNone(batch_command("code.cmd", [name]))


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class WindowsLauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(self.delete_folder)
        self.out = self.tmp / "said.json"

    def delete_folder(self):
        """Once the program has ended: Windows doesn't delete a running program's folder."""
        def deleted():
            try:
                remove_tree(self.tmp)
            except PermissionError:
                return False

            return True

        wait_until(deleted, 10, "the program to end")

    def said(self):
        def read():
            try:
                return json.loads(self.out.read_text())
            except (OSError, ValueError):  # not written yet, or not whole
                return None

        wait_until(lambda: read() is not None, 10, "the program")
        return read()

    def test_a_command_with_backslashes_and_spaces(self):
        def which(name):
            return name if name in (r"C:\Program Files\x\code.cmd", r"C:\x\code.cmd") else None

        whole = r"C:\Program Files\x\code.cmd"
        self.assertEqual(found_command(whole, which), [whole])
        self.assertEqual(found_command(f'"{whole}" -n', which), [whole, "-n"])
        self.assertEqual(found_command(r"C:\x\code.cmd --profile 'a b'", which),
                         [r"C:\x\code.cmd", "--profile", "a b"])
        self.assertIsNone(found_command('"C:\\x\\code.cmd', which))
        self.assertIsNone(found_command("  ", which))

    def test_a_program_gets_its_arguments_and_folder(self):
        argv = [sys.executable, "-c", SAY, str(self.out), *AWKWARD]
        self.assertTrue(DetachedLauncher().start_detached(argv, str(self.tmp)))
        self.assertEqual(self.said(), [str(self.tmp), list(AWKWARD)])

    def test_a_batch_file_runs_no_argument(self):
        script = self.tmp / "say.py"
        script.write_text(SAY)
        batch = self.tmp / "my tool.cmd"
        batch.write_text(f'@"{sys.executable}" "{script}" "{self.out}" %*\r\n', newline="")
        self.assertTrue(DetachedLauncher().start_detached([str(batch), *AWKWARD], str(self.tmp)))
        self.assertEqual(self.said(), [str(self.tmp), list(AWKWARD)])
        self.assertFalse((self.tmp / "pwned.txt").exists())
        self.assertFalse(DetachedLauncher().start_detached([str(batch), "%PATH%"], str(self.tmp)))

    def test_vs_codes_program_is_started_not_its_batch_file(self):
        (self.tmp / "bin").mkdir()
        (self.tmp / "Code.exe").touch()
        batch = self.tmp / "bin" / "code.cmd"
        batch.touch()

        with mock.patch.object(detached_launcher, "QProcess") as process:
            process.return_value.startDetached.return_value = (True, 1)
            self.assertTrue(DetachedLauncher().start_detached([str(batch), "%a%.txt"], str(self.tmp)))

        process.return_value.setProgram.assert_called_once_with(str(self.tmp / "Code.exe"))
        process.return_value.setArguments.assert_called_once_with(["%a%.txt"])

    def test_a_missing_program(self):
        self.assertFalse(DetachedLauncher().start_detached(["no-such-program-rzgit"], str(self.tmp)))
