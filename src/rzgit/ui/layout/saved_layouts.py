"""The user's named layouts (spec §6.3, RZG-130).

One for the app, made by app.py and passed through AppWindows to every MainWindow:
each window's View → Layout and an open Manage Layouts dialog follow ``changed``, so
a layout saved in one window shows in all. A layout is found by its name, ignoring
case; the name rules are here.
"""

from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import QObject, Signal

from rzgit.core.app_settings import AppSettings
from rzgit.ui.layout.layout_presets import layout_name_problem

Layout = dict[str, Any]  # to_dict of a LayoutState


class SavedLayouts(QObject):
    changed = Signal()

    def __init__(self, settings: AppSettings | None = None, parent: QObject | None = None):
        """``settings``: where the list is saved; in memory if not given (tests)."""
        super().__init__(parent)
        self._settings = settings
        self._entries: list[tuple[str, Layout]] = (
            settings.saved_layouts if settings is not None else [])

    # ---- reading ---------------------------------------------------------------

    def names(self) -> tuple[str, ...]:
        """In the order saved."""
        return tuple(name for name, _ in self._entries)

    def get(self, name: str) -> Layout | None:
        """A copy of the layout saved as ``name`` (ignoring case), if there is one."""
        i = self._find(name)
        return copy.deepcopy(self._entries[i][1]) if i is not None else None

    def existing(self, name: str) -> str | None:
        """How the layout a save of ``name`` would replace is spelled, if there is one."""
        i = self._find(name)
        return self._entries[i][0] if i is not None else None

    # ---- the name rules ------------------------------------------------------------

    def save_problem(self, name: str) -> str | None:
        """Why a layout can't be saved as ``name``, or None. A saved name is no
        problem: the save replaces it."""
        return layout_name_problem(name.strip())

    def rename_problem(self, old: str, new: str) -> str | None:
        """Why the layout ``old`` can't be renamed ``new``, or None. Changing only
        the case is allowed; another saved layout's name is refused."""
        i = self._find(old)

        if i is None:
            return f"No saved layout is called “{old}” now."

        others = [n for j, (n, _) in enumerate(self._entries) if j != i]
        return layout_name_problem(new.strip(), others)

    # ---- changing --------------------------------------------------------------

    def save(self, name: str, layout: Layout) -> None:
        """Save ``layout`` as ``name`` (trimmed). One saved under that name, ignoring
        case, is replaced and keeps its place; a new one goes last."""
        name = name.strip()

        if (problem := self.save_problem(name)) is not None:
            raise ValueError(problem)

        entry = (name, copy.deepcopy(layout))
        i = self._find(name)

        if i is None:
            self._entries.append(entry)
        else:
            self._entries[i] = entry

        self._commit()

    def rename(self, old: str, new: str) -> None:
        """The layout ``old`` is called ``new`` (trimmed), in the same place."""
        new = new.strip()

        if (problem := self.rename_problem(old, new)) is not None:
            raise ValueError(problem)

        i = self._find(old)

        if self._entries[i][0] != new:
            self._entries[i] = (new, self._entries[i][1])
            self._commit()

    def delete(self, name: str) -> None:
        """Take the layout ``name`` off the list; nothing if there is none."""
        i = self._find(name)

        if i is not None:
            del self._entries[i]
            self._commit()

    # ---- internals -------------------------------------------------------------

    def _find(self, name: str) -> int | None:
        folded = name.strip().casefold()
        return next((i for i, (n, _) in enumerate(self._entries) if n.casefold() == folded),
                    None)

    def _commit(self) -> None:
        if self._settings is not None:
            self._settings.saved_layouts = list(self._entries)

        self.changed.emit()
