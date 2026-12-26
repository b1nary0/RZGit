"""Finding a program on the PATH (spec §4.1).

Windows looks for a program in the current folder before the PATH, and so does
``shutil.which``: RZGit started inside a downloaded folder that holds a ``git.exe`` or a
``code.cmd`` would run it. There, only the PATH's absolute folders are searched, and the
caller starts the full path found. Elsewhere this is ``shutil.which``.
"""

from __future__ import annotations

import os
import shutil
import sys


def find_program(name: str) -> str | None:
    """The program ``name`` (a name, or a path) as a path to start; None if there is none."""
    if sys.platform != "win32":
        return shutil.which(name)

    suffixes = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")

    if os.path.splitext(name)[1].upper() in (s.upper() for s in suffixes):
        suffixes = [""]

    if os.path.dirname(name):  # a path: only a whole one, never relative to the current folder
        folders = [""] if os.path.isabs(name) else []
    else:
        folders = [f.strip('"') for f in os.environ.get("PATH", "").split(os.pathsep)]
        folders = [f for f in folders if os.path.isabs(f)]

    for folder in folders:
        for suffix in suffixes:
            path = os.path.join(folder, name + suffix)

            if os.path.isfile(path) or os.path.islink(path):  # a Store app's alias is a link
                return path

    return None
