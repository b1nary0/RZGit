import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from rzgit.core.commit_drafts import CommitDrafts
from tests.support import commit_file, make_repo, not_on_windows

SRC = Path(__file__).resolve().parent.parent / "src"
TYPED = "Typed just before the signal"

# The real app.main, with a draft waiting as the window shows. "ready" once the
# event loop runs; SIGUSR1 then has a Python handler, as SIGINT has by default.
APP = f"""
import os, signal, sys
from PySide6.QtCore import QSettings, QTimer
import rzgit.app as app_module

if sys.platform == "win32":  # never the user's own settings and drafts
    home = os.environ["XDG_DATA_HOME"]
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, home)
    app_module.drafts_folder = lambda: os.path.join(home, "commit-drafts")

class Typed(app_module.CommitDrafts):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set(sys.argv[1], {TYPED!r})
        QTimer.singleShot(0, ready)

def ready():
    if sys.platform != "win32":
        signal.signal(signal.SIGUSR1, lambda *_: None)

    print("ready", flush=True)

app_module.CommitDrafts = Typed
sys.exit(app_module.main(["rzgit", sys.argv[1]]))
"""


class QuitOnSignalTests(unittest.TestCase):
    """RZG-166: drafts are written as the app quits; a logout or ``systemctl stop``
    must quit it, not kill it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.repo = make_repo(self.tmp / "repo")
        commit_file(self.repo, "a.txt", "1", "first")
        self.addCleanup(self._tmp.cleanup)

    def start(self, name):
        home = self.tmp / name
        env = {**os.environ, "PYTHONPATH": str(SRC), "QT_QPA_PLATFORM": "offscreen",
               "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "data")}
        # Ctrl+Break can only be sent to a group: not the tests' own.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        proc = subprocess.Popen([sys.executable, "-c", APP, str(self.repo)], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                creationflags=flags)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        return proc, home

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_ctrl_break_quits_and_writes_the_waiting_draft(self):
        proc, home = self.start("break")
        proc.send_signal(signal.CTRL_BREAK_EVENT)
        self.assertEqual(proc.wait(30), 0)
        self.assertIn("[window]", (home / "data" / "RZGit" / "RZGit.ini").read_text())
        self.assertEqual(CommitDrafts(home / "data" / "commit-drafts").get(self.repo), TYPED)

    @not_on_windows("no signal can be sent there but Ctrl+Break")
    def test_sigterm_and_sighup_quit_and_write_the_waiting_draft(self):
        for number in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number.name):
                proc, home = self.start(number.name)
                proc.send_signal(signal.SIGUSR1)  # another signal: not a quit
                time.sleep(0.5)
                self.assertIsNone(proc.poll())
                proc.send_signal(number)
                self.assertEqual(proc.wait(60), 0)
                folder = next((home / "data").rglob("commit-drafts"))
                self.assertEqual(CommitDrafts(folder).get(self.repo), TYPED)
                config = next((home / "config").rglob("*.conf")).read_text()
                self.assertIn("[window]", config)  # closed as by Quit: its layout saved


if __name__ == "__main__":
    unittest.main()
