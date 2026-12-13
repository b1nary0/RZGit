import json
import tempfile
import unittest
from pathlib import Path

from rzgit.core.vscode_socket import (
    Reply,
    definition_request,
    parse_reply,
    socket_folder,
    socket_path,
)


class SocketPathTests(unittest.TestCase):
    """The extension's socket (spec §8, RZG-75)."""

    def test_in_the_runtime_folder_named_by_the_targets_hash(self):
        env = {"XDG_RUNTIME_DIR": "/run/user/1000"}
        path = socket_path("/home/me/repo", env)
        self.assertEqual(path.parent, Path("/run/user/1000/rzgit"))
        self.assertRegex(path.name, r"^vscode-[0-9a-f]{16}\.sock$")
        self.assertEqual(path, socket_path(Path("/home/me/repo"), env))
        self.assertNotEqual(path, socket_path("/home/me/repo.code-workspace", env))

    def test_without_a_runtime_folder_one_of_the_users_own_in_tmp(self):
        folder = socket_folder({})
        self.assertEqual(folder.parent, Path(tempfile.gettempdir()))
        self.assertRegex(folder.name, r"^rzgit-\d+$")


class ProtocolTests(unittest.TestCase):
    def test_the_request_is_one_json_line(self):
        data = definition_request("helper", Path("/r/a.py"), 4, 5)
        self.assertTrue(data.endswith(b"\n"))
        self.assertEqual(data.count(b"\n"), 1)
        self.assertEqual(json.loads(data), {"cmd": "definition", "symbol": "helper",
                                            "file": "/r/a.py", "line": 4, "col": 5})
        self.assertEqual(json.loads(definition_request("x")),
                         {"cmd": "definition", "symbol": "x", "file": None, "line": None,
                          "col": None})

    def test_the_reply(self):
        self.assertEqual(parse_reply(b'{"ok": true, "how": "symbol", "message": ""}\n'),
                         Reply(True, "symbol", ""))
        self.assertEqual(parse_reply(b'{"ok": false, "message": "Not a symbol."}\nmore'),
                         Reply(False, "", "Not a symbol."))

        for bad in (b"", b"not json\n", b"[1]\n", b'{"ok": "yes"}\n', b"\xff\n"):
            self.assertIsNone(parse_reply(bad), bad)
