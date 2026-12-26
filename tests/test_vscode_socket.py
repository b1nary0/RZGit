import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.core.vscode_socket import (
    Reply,
    definition_request,
    parse_reply,
    server_name,
    socket_folder,
    socket_path,
    unsafe_folder,
)
from tests.support import not_on_windows


class SocketPathTests(unittest.TestCase):
    """The extension's socket (spec §8, RZG-75)."""

    @not_on_windows("WindowsPipeTests")
    def test_in_the_runtime_folder_named_by_the_targets_hash(self):
        env = {"XDG_RUNTIME_DIR": "/run/user/1000"}
        path = socket_path("/home/me/repo", env)
        self.assertEqual(path.parent, Path("/run/user/1000/rzgit"))
        self.assertRegex(path.name, r"^vscode-[0-9a-f]{16}\.sock$")
        self.assertEqual(path, socket_path(Path("/home/me/repo"), env))
        self.assertNotEqual(path, socket_path("/home/me/repo.code-workspace", env))

    @not_on_windows("WindowsPipeTests")
    def test_without_a_runtime_folder_one_of_the_users_own_in_tmp(self):
        folder = socket_folder({})
        self.assertEqual(folder.parent, Path(tempfile.gettempdir()))
        self.assertRegex(folder.name, r"^rzgit-\d+$")


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class WindowsPipeTests(unittest.TestCase):
    """A file in the user's own folder names the pipe (spec §8)."""

    PIPE = "\\\\.\\pipe\\rzgit-vscode-" + "0123456789abcdef" * 2

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"LOCALAPPDATA": tmp.name}
        self.path = socket_path("C:\\dev\\Repo", self.env)
        self.path.parent.mkdir()

    def test_the_file_is_the_users_whatever_the_drive_letters_case(self):
        self.assertEqual(self.path.parent, Path(self.env["LOCALAPPDATA"]) / "rzgit")
        self.assertRegex(self.path.name, r"^vscode-[0-9a-f]{16}\.pipe$")
        self.assertEqual(self.path, socket_path("c:\\dev\\Repo", self.env))
        self.assertNotEqual(self.path, socket_path("C:\\dev\\other", self.env))

    def test_the_pipe_it_names(self):
        self.assertIsNone(server_name(self.path))  # no window yet
        self.path.write_text(self.PIPE)
        self.assertEqual(server_name(self.path), self.PIPE)

    def test_only_a_pipe_of_the_extensions(self):
        for other in ("", "\\\\server\\pipe\\rzgit-vscode-" + "0" * 32, "\\\\.\\pipe\\other", self.PIPE + "\\x",
                      "caf\u00e9"):
            with self.subTest(other=other):
                self.path.write_text(other)
                self.assertIsNone(server_name(self.path))


class ProtocolTests(unittest.TestCase):
    def test_the_request_is_one_json_line(self):
        data = definition_request("helper", Path("/r/a.py"), 4, 5)
        self.assertTrue(data.endswith(b"\n"))
        self.assertEqual(data.count(b"\n"), 1)
        self.assertEqual(json.loads(data), {"cmd": "definition", "symbol": "helper",
                                            "file": str(Path("/r/a.py")), "line": 4, "col": 5})
        self.assertEqual(json.loads(definition_request("x")),
                         {"cmd": "definition", "symbol": "x", "file": None, "line": None,
                          "col": None})

    def test_the_reply(self):
        self.assertEqual(parse_reply(b'{"ok": true, "message": ""}\n'), Reply(True, ""))
        # An extension before 0.2.0 also sends "how": ignored.
        self.assertEqual(parse_reply(b'{"ok": true, "how": "symbol", "message": ""}\n'), Reply(True, ""))
        self.assertEqual(parse_reply(b'{"ok": false, "message": "Not a symbol."}\nmore'),
                         Reply(False, "Not a symbol."))

        for bad in (b"", b"not json\n", b"[1]\n", b'{"ok": "yes"}\n', b"\xff\n"):
            self.assertIsNone(parse_reply(bad), bad)


class UnsafeFolderTests(unittest.TestCase):
    """Only a real folder of the user's own, 0700, holds the socket (RZG-126)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "rzgit"

    def test_a_folder_not_made_yet_is_waited_for(self):
        self.assertIsNone(unsafe_folder(self.folder))

    def test_the_users_own_0700_folder(self):
        self.folder.mkdir(mode=0o700)
        self.assertIsNone(unsafe_folder(self.folder))

    @not_on_windows("it has no such modes")
    def test_one_other_users_can_open(self):
        self.folder.mkdir(mode=0o700)
        self.folder.chmod(0o755)
        self.assertIn("other users", unsafe_folder(self.folder))

    def test_a_link_or_a_file(self):
        elsewhere = Path(self._tmp.name) / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        self.folder.symlink_to(elsewhere)
        self.assertIn("isn't a folder", unsafe_folder(self.folder))
        self.folder.unlink()
        self.folder.write_text("")
        self.assertIn("isn't a folder", unsafe_folder(self.folder))

    @not_on_windows("the folder is in the user's own")
    def test_another_users_folder(self):
        self.folder.mkdir(mode=0o700)

        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            self.assertIn("another user", unsafe_folder(self.folder))
