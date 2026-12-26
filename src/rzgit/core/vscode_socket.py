r"""Talking to the RZGit VS Code extension (spec §8, RZG-75).

Each VS Code window's extension listens on a Unix socket named after its
workspace (``VSCodeTarget.target``). The extension's ``socketPath`` computes the
same path: keep the two in step (tests/test_vscode_extension.py runs both).
One JSON line goes each way. Plain Python.

The path is ``<base>/vscode-<h>.sock``: ``<base>`` is ``$XDG_RUNTIME_DIR/rzgit``
(else ``<tmp>/rzgit-<uid>``), made ``0700`` so no other user can connect, and
``<h>`` the first 16 hex digits of the SHA-256 of the target. Both sides use the
folder only if it is a real folder, the user's own and ``0700`` (``unsafe_folder``):
another user could make ``/tmp/rzgit-<uid>`` first, listen there, read the paths and
symbols sent, and answer ``ok`` so the ``--goto`` fallback never runs (RZG-126). A
reply is at most ``MAX_REPLY`` bytes. RZGit sends
``{"cmd": "definition", "symbol", "file", "line", "col"}`` (``col`` in UTF-16
units, 1-based); the extension accepts nothing else, and no file outside its
workspace folders.

**On Windows** Node and Qt use named pipes, whose names any user can see or take first. So the
extension makes a pipe with a random name and writes that name in the file ``socket_path``
gives, under ``%LOCALAPPDATA%\rzgit``, which other users can't open: only what this user
started can say where to connect (``server_name``). The target is hashed in lower case, since
VS Code and git write a drive's letter differently.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

EXTENSION_ID = "rzgit.rzgit-vscode"  # publisher.name, in assets/vscode/package.json
MAX_REPLY = 64 * 1024  # a longer reply isn't one
_PIPE = re.compile(r"\\\\\.\\pipe\\rzgit-vscode-[0-9a-f]{32}")  # what the extension names its pipe


def socket_folder(env: Mapping[str, str] | None = None) -> Path:
    """``$XDG_RUNTIME_DIR/rzgit``, else ``<tmp>/rzgit-<uid>``; on Windows
    ``%LOCALAPPDATA%\\rzgit``."""
    env = os.environ if env is None else env

    if sys.platform == "win32":
        local = env.get("LOCALAPPDATA")
        return (Path(local) if local else Path.home() / "AppData" / "Local") / "rzgit"

    runtime = env.get("XDG_RUNTIME_DIR")

    if runtime:
        return Path(runtime) / "rzgit"

    return Path(tempfile.gettempdir()) / f"rzgit-{os.getuid()}"


def unsafe_folder(folder: Path) -> str | None:
    """Why the socket folder can't be used, or None: it is a real folder (not a
    link), the user's own, and ``0700``; or it doesn't exist yet (a window opening)."""
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"{folder}: {exc.strerror or exc}"

    if not stat.S_ISDIR(info.st_mode):
        return f"{folder} isn't a folder"

    if sys.platform == "win32":  # it's in the user's own folder, closed to others
        junction = info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        return f"{folder} isn't a folder" if junction else None

    if info.st_uid != os.getuid():
        return f"{folder} belongs to another user"
    if stat.S_IMODE(info.st_mode) != 0o700:
        return f"{folder} can be opened by other users (mode {stat.S_IMODE(info.st_mode):o})"

    return None


def socket_path(target: Path | str, env: Mapping[str, str] | None = None) -> Path:
    """The socket of the VS Code window whose workspace is ``target``."""
    text = str(target).lower() if sys.platform == "win32" else str(target)
    raw = text.encode("utf-8", "surrogateescape")  # a folder name that isn't UTF-8
    digest = hashlib.sha256(raw).hexdigest()[:16]
    return socket_folder(env) / f"vscode-{digest}.{'pipe' if sys.platform == 'win32' else 'sock'}"


def server_name(path: Path) -> str | None:
    """What to connect to for ``socket_path``'s ``path``: itself, or on Windows the pipe
    it names (None if no window wrote one)."""
    if sys.platform != "win32":
        return str(path)

    try:
        with open(path, encoding="ascii") as file:
            name = file.read(100).strip()
    except (OSError, ValueError):
        return None

    return name if _PIPE.fullmatch(name) else None


def definition_request(symbol: str, file: Path | str | None = None,
                       line: int | None = None, col: int | None = None) -> bytes:
    """The request line: go to ``symbol``'s definition, looked up at ``file``,
    ``line`` and ``col`` (1-based; col in UTF-16 units) if given."""
    request = {"cmd": "definition", "symbol": symbol,
               "file": str(file) if file is not None else None, "line": line, "col": col}
    return (json.dumps(request) + "\n").encode("utf-8")


@dataclass(frozen=True)
class Reply:
    ok: bool
    message: str = ""


def parse_reply(data: bytes) -> Reply | None:
    """The extension's reply line; None if it isn't one."""
    try:
        reply = json.loads(data.decode("utf-8").splitlines()[0])
    except (UnicodeDecodeError, IndexError, ValueError):
        return None

    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
        return None

    return Reply(reply["ok"], str(reply.get("message") or ""))
