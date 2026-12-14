"""The unfinished commit message of each repository (spec §5.4).

The Commit panel keeps its message here as it is typed, so it comes back
after switching repositories or restarting. Panels don't get AppSettings;
this holds only the drafts.

Each repository's draft is a file of its own: a write replaces only that file,
atomically. One CommitDrafts is shared by every window, and a second app process
can run beside it: none of them can overwrite another repository's draft, or put
back an older copy of one.

**Written once typing pauses** (RZG-166): ``set`` keeps the text in memory and
writes it ``SAVE_DELAY_MS`` after the last change, or at ``flush`` (the app
flushes as it quits). Until then a read in this process gets the waiting text;
any other read goes to the file. Another process sees the text once it's written.

A file is named by the SHA-1 of its key, the root's ``canonical_path`` (so every
path to one repository finds one draft), and holds ``{"root", "text"}``. One that
can't be read or names another root reads as no draft. A draft whose folder is
gone is kept: it may be on a drive not mounted now.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, QTimer

from rzgit.git.repo import canonical_path

log = logging.getLogger(__name__)

SAVE_DELAY_MS = 500  # a draft is written once typing has paused this long


def drafts_folder() -> Path:
    """Where the app keeps the drafts: ``commit-drafts`` in its data folder."""
    location = QStandardPaths.StandardLocation.AppDataLocation
    return Path(QStandardPaths.writableLocation(location)) / "commit-drafts"


class CommitDrafts(QObject):
    def __init__(self, folder: str | Path, parent: QObject | None = None):
        """``folder``: where the draft files are (made when the first is written)."""
        super().__init__(parent)
        self._folder = Path(folder)
        self._keys: dict[str, str] = {}  # each root as given → its key
        self._waiting: dict[str, str] = {}  # each key's text not written yet
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(SAVE_DELAY_MS)
        self._timer.timeout.connect(self.flush)

    def _key(self, root: str | Path) -> str:
        """The canonical ``root``, so every path to a repository is one key (§6.3)."""
        given = str(root)

        if (key := self._keys.get(given)) is None:
            key = self._keys[given] = str(canonical_path(root))

        return key

    def _file(self, key: str) -> Path:
        # surrogateescape: a folder name that isn't UTF-8 (spec §4.1, "Output decoding")
        raw = key.encode("utf-8", "surrogateescape")
        return self._folder / (hashlib.sha1(raw).hexdigest() + ".json")

    def get(self, root: str | Path) -> str:
        """The draft for the repository at ``root`` ("" if none)."""
        key = self._key(root)

        if (text := self._waiting.get(key)) is not None:
            return text if text.strip() else ""  # a blank one is no draft

        return self._read(key)

    def _read(self, key: str) -> str:
        """The draft of ``key`` in its file ("" if none)."""
        path = self._file(key)

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ""
        except (OSError, ValueError) as exc:
            log.warning("Can't read the commit draft %s (%s); ignoring it", path, exc)
            return ""

        text = data.get("text") if isinstance(data, dict) else None

        if not isinstance(data, dict) or data.get("root") != key or not isinstance(text, str):
            log.warning("The commit draft %s isn't for %s; ignoring it", path, key)
            return ""

        return text

    def set(self, root: str | Path, text: str) -> None:
        """Keep ``text`` as the draft for ``root``; a blank text removes it. It is
        written once no change has come for ``SAVE_DELAY_MS``."""
        self._waiting[self._key(root)] = text
        self._timer.start()

    def flush(self) -> None:
        """Write every waiting draft now."""
        self._timer.stop()
        waiting, self._waiting = self._waiting, {}

        for key, text in waiting.items():
            if text.strip() and self._read(key) == text:
                continue

            try:
                self._write(key, text)
            except OSError as exc:
                log.warning("Can't save the commit draft for %s (%s)", key, exc)

    def _write(self, key: str, text: str) -> None:
        """Replace the file of ``key`` with ``text``, or delete it for a blank text."""
        path = self._file(key)

        if not text.strip():
            path.unlink(missing_ok=True)
            return

        self._folder.mkdir(parents=True, exist_ok=True)
        self._replace(path, json.dumps({"root": key, "text": text}))

    @staticmethod
    def _replace(path: Path, content: str) -> None:
        """Write ``path`` whole or not at all: a reader never sees half a file."""
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".draft-", suffix=".tmp")

        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)

            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
