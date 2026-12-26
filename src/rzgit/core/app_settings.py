r"""Typed access to the app's saved settings (spec §6.3).

The only code that touches QSettings. Values are plain Python types; the
layout is stored as a JSON string so its format is ours, not a QVariant tree.

It holds options, settings and general app state (preferences, layout and theme
customisation, the last and the recent repositories, window geometry). State a feature
explicitly preserves as its own result, such as the commit drafts, is in files of its own.
One AppSettings is shared by every window; panels don't get it, only small objects
that hold their part (``ColumnPrefs``, ``SortPrefs``, ``CommitDrafts``, ``FileSaver``).
QSettings is ``~/.config/RZGit/RZGit.conf`` (app.py names organisation and app); on
Windows ``%APPDATA%\RZGit\RZGit.ini``, a file as elsewhere, not the registry.

**Only the user reads it** (RZG-126): it holds repository paths and tool commands.
The folder is made ``0700`` and the file ``0600`` before QSettings first writes it;
QSettings keeps a file's mode when it saves. Windows has no such modes: there the user's
``%APPDATA%`` is already closed to other users.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, TypeVar

from PySide6.QtCore import QByteArray, QCoreApplication, QSettings

from rzgit.git.repo import canonical_path

log = logging.getLogger(__name__)
_J = TypeVar("_J", dict[str, Any], list[Any])  # what AppSettings._json reads

_LAST_REPO = "last_repo"
_LAYOUT = "layout"
_LAYOUT_PRESET = "layout_preset"
_WINDOW_GEOMETRY = "window/geometry"
_COMMIT_WINDOW_GEOMETRY = "commit_window/geometry"  # RZG-84
_DIFF_WINDOW_GEOMETRY = "diff_window/geometry"  # RZG-183
_SIDE_BY_SIDE_DIFF = "diff/side_by_side"
_WHOLE_FILE_DIFF = "diff/whole_file"
_HUNK_HEADERS = "diff/hunk_headers"
_FILE_TREE = "files/tree"
_TOPO_ORDER = "history/topo_order"
_SAVED_LAYOUTS = "layouts/saved"
_COLUMN_PREFS = "columns/prefs"
_SORT_PREFS = "sort/prefs"
_RECENT_REPOS = "recent/repos"
_SAVE_FOLDERS = "save/folders"  # FileSaver's last folder of each kind (spec §8.3)
_TRUSTED_REPOS = "trust/repos"  # TrustGate's trusted common dirs (spec §4.1)
_SAFE_DIRECTORIES = "trust/safe_directories"  # trusted folders of other users (spec §4.1)
_PREFS = "prefs/"  # the Settings window's settings, by key (spec §8.2)


class AppSettings:
    def __init__(self, path: str | Path | None = None):
        """``path``: an INI file to use instead of the user's settings (tests)."""
        if path is not None:
            self._settings = QSettings(str(path), QSettings.Format.IniFormat)
        elif sys.platform == "win32":
            self._settings = QSettings(
                QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                QCoreApplication.organizationName(), QCoreApplication.applicationName())
        else:
            self._settings = QSettings()

        _keep_private(Path(self._settings.fileName()))

    @property
    def last_repo(self) -> str | None:
        """The repository open when the app last closed; saved as its canonical path."""
        return self._str(_LAST_REPO) or None

    @last_repo.setter
    def last_repo(self, path: str | Path | None) -> None:
        self._set(_LAST_REPO, str(canonical_path(path)) if path else None)

    @property
    def layout(self) -> dict[str, Any] | None:
        """The saved layout as ``layout_format.to_dict`` wrote it; ``None`` if
        there is none or it isn't a JSON object (logged)."""
        return self._json(_LAYOUT, dict, "Saved layout")

    @layout.setter
    def layout(self, data: dict[str, Any] | None) -> None:
        self._set_json(_LAYOUT, data)

    @property
    def layout_preset(self) -> str | None:
        """The title of the built-in preset the saved layout is, or None for a
        custom layout (spec §6.3)."""
        return self._str(_LAYOUT_PRESET) or None

    @layout_preset.setter
    def layout_preset(self, title: str | None) -> None:
        self._set(_LAYOUT_PRESET, title)

    @property
    def window_geometry(self) -> QByteArray | None:
        value = self._settings.value(_WINDOW_GEOMETRY)
        return value if isinstance(value, QByteArray) and not value.isEmpty() else None

    @window_geometry.setter
    def window_geometry(self, geometry: QByteArray | None) -> None:
        self._set(_WINDOW_GEOMETRY, geometry)

    @property
    def commit_window_geometry(self) -> QByteArray | None:
        """Where the last commit window closed (spec §8.1, RZG-84)."""
        value = self._settings.value(_COMMIT_WINDOW_GEOMETRY)
        return value if isinstance(value, QByteArray) and not value.isEmpty() else None

    @commit_window_geometry.setter
    def commit_window_geometry(self, geometry: QByteArray | None) -> None:
        self._set(_COMMIT_WINDOW_GEOMETRY, geometry)

    @property
    def diff_window_geometry(self) -> QByteArray | None:
        """Where the last diff window closed (spec §8.1, RZG-183)."""
        value = self._settings.value(_DIFF_WINDOW_GEOMETRY)
        return value if isinstance(value, QByteArray) and not value.isEmpty() else None

    @diff_window_geometry.setter
    def diff_window_geometry(self, geometry: QByteArray | None) -> None:
        self._set(_DIFF_WINDOW_GEOMETRY, geometry)

    @property
    def side_by_side_diff(self) -> bool:
        """Whether the Diff panel shows old and new side by side (default: unified)."""
        return self._bool(_SIDE_BY_SIDE_DIFF, False)

    @side_by_side_diff.setter
    def side_by_side_diff(self, on: bool) -> None:
        self._set(_SIDE_BY_SIDE_DIFF, bool(on))

    @property
    def whole_file_diff(self) -> bool:
        """Whether the Diff panel shows the whole file (default: the changes only)."""
        return self._bool(_WHOLE_FILE_DIFF, False)

    @whole_file_diff.setter
    def whole_file_diff(self, on: bool) -> None:
        self._set(_WHOLE_FILE_DIFF, bool(on))

    @property
    def hunk_headers(self) -> str:
        """The whole-file view's hunk headers: "full", "slim" (default) or "off".
        Anything else stored reads as "slim"."""
        value = self._str(_HUNK_HEADERS, "slim")
        return value if value in ("full", "slim", "off") else "slim"

    @hunk_headers.setter
    def hunk_headers(self, mode: str) -> None:
        self._set(_HUNK_HEADERS, str(mode))

    @property
    def file_tree(self) -> bool:
        """Whether the file panels show a folder tree (default) or flat paths."""
        return self._bool(_FILE_TREE, True)

    @file_tree.setter
    def file_tree(self, on: bool) -> None:
        self._set(_FILE_TREE, bool(on))

    @property
    def topo_order(self) -> bool:
        """Whether History lists commits in topological order (default: date order)."""
        return self._bool(_TOPO_ORDER, False)

    @topo_order.setter
    def topo_order(self, on: bool) -> None:
        self._set(_TOPO_ORDER, bool(on))

    @property
    def saved_layouts(self) -> list[tuple[str, dict[str, Any]]]:
        """The user's named layouts, in the order saved, as ``(name, layout dict)``
        (spec §6.3). Entries that aren't a name and an object are dropped (logged)."""
        data = self._json(_SAVED_LAYOUTS, list, "Saved layouts") or []
        result = []

        for entry in data:
            name = entry.get("name") if isinstance(entry, dict) else None
            layout = entry.get("layout") if isinstance(entry, dict) else None

            if isinstance(name, str) and name and isinstance(layout, dict):
                result.append((name, layout))
            else:
                log.warning("Dropping a malformed saved layout: %.80r", entry)

        return result

    @saved_layouts.setter
    def saved_layouts(self, layouts: list[tuple[str, dict[str, Any]]]) -> None:
        self._set_json(_SAVED_LAYOUTS,
                       [{"name": name, "layout": layout} for name, layout in layouts])

    @property
    def column_prefs(self) -> dict[str, dict[str, Any]]:
        """Each panel's column choices by panel id, as ``ColumnPrefs`` wrote them
        ({} if none, or not a JSON object; spec §6.3). ``ColumnPrefs`` checks the entries."""
        return self._json(_COLUMN_PREFS, dict, "Saved column choices") or {}

    @column_prefs.setter
    def column_prefs(self, prefs: dict[str, dict[str, Any]]) -> None:
        self._set_json(_COLUMN_PREFS, prefs)

    @property
    def sort_prefs(self) -> dict[str, dict[str, Any]]:
        """Each panel's sort order by panel id, as ``SortPrefs`` wrote it ({} if
        none, or not a JSON object; spec §6.3). ``SortPrefs`` checks the entries."""
        return self._json(_SORT_PREFS, dict, "Saved sort orders") or {}

    @sort_prefs.setter
    def sort_prefs(self, prefs: dict[str, dict[str, Any]]) -> None:
        self._set_json(_SORT_PREFS, prefs)

    @property
    def recent_repos(self) -> list[Any]:
        """The recently opened worktrees, newest first, as ``RecentRepos`` wrote them
        ([] if none, or not a JSON list; spec §6.3). ``RecentRepos`` checks the entries."""
        return self._json(_RECENT_REPOS, list, "Saved recent repositories") or []

    @recent_repos.setter
    def recent_repos(self, entries: list[dict[str, Any]]) -> None:
        self._set_json(_RECENT_REPOS, entries)

    @property
    def save_folders(self) -> dict[str, str]:
        """The last folder of each kind of save, as ``FileSaver`` wrote them ({} if none,
        or not a JSON object of strings; spec §8.3)."""
        data = self._json(_SAVE_FOLDERS, dict, "Saved folders") or {}
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}

    @save_folders.setter
    def save_folders(self, folders: dict[str, str]) -> None:
        self._set_json(_SAVE_FOLDERS, folders)

    @property
    def trusted_repos(self) -> list[str]:
        """The repositories the user trusts, by canonical common dir (spec §4.1)."""
        return self._paths(_TRUSTED_REPOS)

    @trusted_repos.setter
    def trusted_repos(self, paths: list[str]) -> None:
        self._set_json(_TRUSTED_REPOS, paths)

    @property
    def safe_directories(self) -> list[str]:
        """Folders owned by another user that the user trusts (spec §4.1)."""
        return self._paths(_SAFE_DIRECTORIES)

    @safe_directories.setter
    def safe_directories(self, paths: list[str]) -> None:
        self._set_json(_SAFE_DIRECTORIES, paths)

    def _paths(self, key: str) -> list[str]:
        """The JSON list of strings at ``key``; [] if none, or not one (a list that
        isn't valid trusts nothing)."""
        data = self._json(key, list, f"Saved {key}") or []
        return [p for p in data if isinstance(p, str)]

    def _json(self, key: str, kind: type[_J], what: str) -> _J | None:
        """The JSON value stored at ``key`` if it is a ``kind`` (a dict or a list);
        None if nothing is stored, or it isn't valid JSON or a ``kind`` (logged as
        ``what``). Callers check the entries."""
        raw = self._str(key)

        if not raw:
            return None

        try:
            data = json.loads(raw)
        except ValueError as exc:
            log.warning("%s: not valid JSON (%s); ignoring it", what, exc)
            return None

        if not isinstance(data, kind):
            log.warning("%s: not a JSON %s; ignoring it", what, kind.__name__)
            return None

        return data

    def _set_json(self, key: str, value: dict[str, Any] | list[Any] | None) -> None:
        """Store ``value`` as JSON at ``key``; an empty or None value removes it."""
        self._set(key, json.dumps(value) if value else None)

    def pref(self, key: str) -> object | None:
        """The stored value of the setting ``key`` (spec §8.2), as QSettings gives it
        back (often a string), or None. ``Preferences`` checks it."""
        value: object = self._settings.value(_PREFS + key)
        return value

    def set_pref(self, key: str, value: object) -> None:
        """Store a setting's value; None removes it (the default)."""
        self._set(_PREFS + key, value)

    def sync(self) -> None:
        """Write pending changes to disk now (Qt also does this on exit)."""
        self._settings.sync()

    def _str(self, key: str, default: str = "") -> str:
        """``key``'s value as a string; ``default`` if it isn't stored, or can't be one."""
        value = self._settings.value(key, default, str)
        return value if isinstance(value, str) else default

    def _bool(self, key: str, default: bool) -> bool:
        """``key``'s value as a bool; ``default`` if it isn't stored, or can't be one."""
        value = self._settings.value(key, default, bool)
        return value if isinstance(value, bool) else default

    def _set(self, key: str, value: object) -> None:
        """Store ``value`` (None removes it); the same value isn't written again
        (RZG-166: each window activation sets the last repository)."""
        if value is None:
            if self._settings.contains(key):
                self._settings.remove(key)
        elif self._settings.value(key) != value:
            self._settings.setValue(key, value)


def _keep_private(file: Path) -> None:
    """Make ``file``'s folder ``0700`` and ``file`` ``0600``, creating them if needed, so
    QSettings' first save is already private. A failure is logged: the app still runs."""
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        file.parent.chmod(0o700)
        os.close(os.open(file, os.O_WRONLY | os.O_CREAT, 0o600))
        file.chmod(0o600)  # one made before this
    except OSError as exc:
        log.warning("Can't make the settings private (%s): %s", file, exc)
