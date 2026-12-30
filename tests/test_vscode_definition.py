import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QWidget

from rzgit.core.preferences import Preferences
from rzgit.core.repo_session import RepoSession
from rzgit.core.vscode_socket import socket_path
from rzgit.ui import vscode_definition
from rzgit.ui.vscode import NO_SYMBOL, VSCode
from rzgit.ui.vscode_definition import DefinitionRequest, VSCodeDefinition
from rzgit.ui.vscode_extension_installer import VSCodeExtensionInstaller
from rzgit.ui.vscode_launcher import NO_COMMAND, NO_REPO, VSCODE_COMMAND
from tests.support import (FAKE_CODE, commit_file, fake_prompts, make_repo, memory_settings,
                           not_on_windows, pump, qt_app, wait_idle, wait_until)


SOURCE = "import os\n\n\ndef helper():\n    return 1\n\n\nvalue = helper()\n"


class FakeExtension:
    """A window's extension: listens on its socket, records the requests, and
    answers with ``reply``. With no reply, it hangs up, as a window that closes
    does, or stays connected if it ``holds``."""

    def __init__(self, path: Path, reply: bytes = b'{"ok": true}\n', holds: bool = False):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # as the extension makes it
        self.path, self.reply, self.holds, self.requests = path, reply, holds, []
        self.server = QLocalServer()

    def listen(self) -> None:
        name = str(self.path)

        if sys.platform == "win32":  # a pipe, which the file names
            name = f"\\\\.\\pipe\\rzgit-vscode-{uuid.uuid4().hex}"
            self.path.write_text(name)

        assert self.server.listen(name), self.server.errorString()
        self.server.newConnection.connect(self._on_connection)

    def _on_connection(self) -> None:
        conn = self.server.nextPendingConnection()

        def read():
            data = bytes(conn.readAll().data())

            if data:
                self.requests.append(json.loads(data))

                if self.reply:
                    conn.write(self.reply)
                    conn.flush()

                if not self.holds:
                    conn.disconnectFromServer()
        conn.readyRead.connect(read)

    def close(self) -> None:
        self.server.close()


class VSCodeDefinitionTests(unittest.TestCase):
    """Go to Definition in VS Code (spec §8, RZG-75)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.path = make_repo(tmp / "repo")
        commit_file(self.path, "a.py", SOURCE, "first")
        self.env = {"XDG_RUNTIME_DIR": str(tmp / "run"), "LOCALAPPDATA": str(tmp / "run")}
        self.session = RepoSession()
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.prefs = Preferences(memory_settings())
        self.prefs.set(VSCODE_COMMAND, sys.executable)  # found: an absolute path
        self.prompts = fake_prompts()
        self.vscode = VSCode(self.session, self.prefs, self.prompts, self.env)
        self.launcher = self.vscode.launcher
        self.started = []
        self.launcher.start_detached = lambda argv, folder: self.started.append(argv) or True
        self.definition = self.vscode.definition
        self.installed = True  # what --list-extensions says (None: it couldn't run)
        self.definition.list_extensions = lambda done: done(self.installed)

        for name, value in (("CONNECT_MS", 1500), ("RETRY_MS", 50), ("REPLY_MS", 1500)):
            patch = mock.patch.object(vscode_definition, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def open_repo(self):
        self.assertTrue(self.session.open(self.path))
        wait_idle(self.session)
        self.root = self.session.repo.root
        self.file = self.root / "a.py"

    def extension(self, **kwargs) -> FakeExtension:
        fake = FakeExtension(socket_path(self.root, self.env), **kwargs)
        self.addCleanup(fake.close)
        return fake

    def raised(self) -> list[str]:
        """The command that raises the window."""
        return [sys.executable, str(self.root)]

    def opened(self, at: str = "8:9") -> list[str]:
        """The command that opens the file in the window."""
        return [*self.raised(), "--goto", f"{self.file}:{at}"]

    def exchanging(self) -> bool:
        """Whether a request to an extension is still open: each exchange deletes itself
        once it has its answer and has acted on it (deferred deletes run here)."""
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return bool(self.definition.findChildren(vscode_definition._Exchange))

    def wait_exchanged(self, timeout=5.0):
        wait_until(lambda: not self.exchanging(), timeout, "the exchange with the extension")

    def test_the_check(self):
        self.assertEqual(self.definition.problem(), NO_REPO)
        self.open_repo()
        self.assertIsNone(self.definition.problem())
        self.assertIsNone(self.vscode.definition_problem("helper"))
        self.assertEqual(self.vscode.definition_problem(""), NO_SYMBOL)
        self.prefs.set(VSCODE_COMMAND, "/no/such/code")
        self.assertEqual(self.vscode.definition_problem("helper"), NO_COMMAND)

    def test_the_request_finds_the_symbol_near_the_diffs_line(self):
        self.open_repo()
        request = self.definition.request
        self.assertEqual(request("helper", "a.py", 8), DefinitionRequest("helper", self.file, 8, 9))
        self.assertEqual(request("helper", "a.py", 6), DefinitionRequest("helper", self.file, 4, 5))
        # Not near the line: no column, so the extension looks for it by name.
        self.assertEqual(request("missing", "a.py", 6),
                         DefinitionRequest("missing", self.file, 6, None))
        # Not in the working tree (deleted, or only in a commit): by name only.
        self.assertEqual(request("helper", "gone.py", 6),
                         DefinitionRequest("helper", None, None, None))
        self.assertEqual(request("helper", None, None), DefinitionRequest("helper", None, None, None))

    def test_it_raises_the_window_and_asks_its_extension(self):
        self.open_repo()
        fake = self.extension()
        fake.listen()
        self.assertTrue(self.vscode.go_to_definition("helper", "a.py", 8))
        self.wait_exchanged()
        self.assertEqual(self.started, [self.raised()])  # answered: no --goto
        self.assertEqual(fake.requests, [{"cmd": "definition", "symbol": "helper",
                                          "file": str(self.file), "line": 8, "col": 9}])
        self.assertEqual(self.prompts.asked, [])

    def test_a_window_that_is_opening_is_waited_for(self):
        self.open_repo()
        fake = self.extension()
        self.vscode.go_to_definition("helper", "a.py", 8)
        pump(300)  # a few failed tries
        self.assertTrue(self.exchanging())
        fake.listen()
        self.wait_exchanged()
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(self.started, [self.opened()])  # once, with the file

    def test_no_window_listens_the_file_opens_at_the_symbol_once(self):
        # A window closed before its extension listened was opened again (RZG-189).
        self.open_repo()
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.assertEqual(self.started, [self.opened()])  # at once, not after the wait
        self.wait_exchanged()
        self.assertEqual(self.started, [self.opened()])

    def test_a_window_closed_during_the_lookup_isnt_opened_again(self):
        self.open_repo()  # RZG-189
        fake = self.extension(reply=b"")
        fake.listen()
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.wait_exchanged()
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(self.started, [self.raised()])

    def test_an_open_window_that_doesnt_answer_gets_the_file(self):
        self.open_repo()
        fake = self.extension(reply=b"", holds=True)
        fake.listen()
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.wait_exchanged()
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(self.started, [self.raised(), self.opened()])

    def test_a_new_window_that_doesnt_answer_has_the_file_already(self):
        self.open_repo()
        fake = self.extension(reply=b"", holds=True)
        self.vscode.go_to_definition("helper", "a.py", 8)
        fake.listen()
        self.wait_exchanged()
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(self.started, [self.opened()])

    def test_an_answer_that_isnt_one_counts_as_none(self):
        self.open_repo()
        fake = self.extension(reply=b"what?\n")
        fake.listen()
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.wait_exchanged()
        self.assertEqual(self.started, [self.raised(), self.opened()])

    def test_a_new_request_drops_one_waiting_for_a_window(self):
        self.open_repo()
        fake = self.extension()
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.vscode.go_to_definition("helper", "a.py", 4)
        self.assertEqual(self.started, [self.opened(), self.opened("4:5")])  # once each
        fake.listen()
        self.wait_exchanged()
        self.assertEqual([r["line"] for r in fake.requests], [4])
        self.assertEqual(len(self.started), 2)

    def test_a_new_request_leaves_one_the_window_has(self):
        self.open_repo()
        fake = self.extension(reply=b"", holds=True)
        fake.listen()
        self.vscode.go_to_definition("helper", "a.py", 8)
        wait_until(lambda: len(fake.requests) == 1, what="the first request")
        self.vscode.go_to_definition("helper", "a.py", 4)
        self.wait_exchanged()
        self.assertEqual([r["line"] for r in fake.requests], [8, 4])
        self.assertEqual(self.started, [self.raised(), self.raised(),
                                        self.opened(), self.opened("4:5")])

    @not_on_windows("it has no such modes")
    def test_a_socket_folder_other_users_can_open_isnt_used(self):
        # Another user could listen there and answer ok, so --goto never ran (RZG-126).
        self.open_repo()
        fake = self.extension()
        fake.listen()
        fake.path.parent.chmod(0o755)

        with self.assertLogs("rzgit.ui.vscode_definition", "WARNING") as logs:
            self.vscode.go_to_definition("helper", "a.py", 8)
            self.wait_exchanged()

        self.assertIn("other users", logs.output[0])
        self.assertEqual(fake.requests, [])
        self.assertEqual(self.started, [self.opened()])

    def test_a_reply_over_the_cap_counts_as_none(self):
        self.open_repo()
        message = "x" * vscode_definition.MAX_REPLY
        fake = self.extension(reply=json.dumps({"ok": True, "message": message}).encode() + b"\n")
        fake.listen()
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.wait_exchanged()
        self.assertEqual(self.started, [self.raised(), self.opened()])

    def test_without_the_extension_the_file_opens_and_installing_is_offered_once(self):
        self.open_repo()
        self.installed = False
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.assertFalse(self.exchanging())  # not asked: the file opens
        self.assertEqual(self.started, [[sys.executable, str(self.root), "--goto",
                                         f"{self.file}:8:9"]])
        self.vscode.go_to_definition("missing", "a.py", 6)
        self.assertEqual(self.started[-1][-1], f"{self.file}:6")  # no column
        self.vscode.go_to_definition("helper", "gone.py", 6)
        self.assertEqual(self.started[-1], [sys.executable, str(self.root)])  # the window only
        [offer] = self.prompts.asked
        self.assertEqual((offer.kind, offer.text, offer.options["default"]),
                         ("ask", vscode_definition.OFFER, vscode_definition.INSTALL))
        self.assertEqual(offer.info, vscode_definition.OFFER_INFO)

    def test_installing_when_offered(self):
        self.open_repo()
        self.installed = False
        self.prompts.answers = [vscode_definition.INSTALL]

        with mock.patch.object(VSCodeExtensionInstaller, "install") as install:
            self.vscode.go_to_definition("helper", "a.py", 8)

        install.assert_called_once()
        self.definition._installer.finished.emit(True)
        self.installed = None  # not asked again: installed
        self.definition.list_extensions = lambda done: self.fail("asked again")
        fake = self.extension()
        fake.listen()
        self.vscode.go_to_definition("helper", "a.py", 8)
        self.wait_exchanged()
        self.assertEqual(len(fake.requests), 1)
        self.assertNotIn("--goto", self.started[-1])  # answered

    def test_list_extensions_runs_the_command(self):
        self.open_repo()
        script = Path(self._tmp.name) / "fake_code.py"
        script.write_text(FAKE_CODE)
        self.prefs.set(VSCODE_COMMAND, f"'{sys.executable}' '{script}'")
        definition = VSCodeDefinition(self.launcher, self.env)

        for listed, expected in (("ms-python.python\nRZGit.rzgit-vscode", True),
                                 ("ms-python.python", False)):
            answers = []

            with mock.patch.dict("os.environ", {"FAKE_EXTENSIONS": listed}):
                definition.list_extensions(answers.append)
                wait_until(lambda answers=answers: bool(answers), what="an answer")

            self.assertEqual(answers, [expected])

        self.prefs.set(VSCODE_COMMAND, "/no/such/code")
        answers = []
        definition.list_extensions(answers.append)
        self.assertEqual(answers, [None])
