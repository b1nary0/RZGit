"""View → Layout: the built-in presets and the user's saved layouts (spec §6.1, §6.3, §6.4).

It follows ``SavedLayouts.changed``, so a layout saved in another window is listed here too.
"""

from __future__ import annotations

from PySide6.QtWidgets import QMenu, QWidget

from rzgit.ui.layout.layout_host import LayoutHost
from rzgit.ui.layout.layout_format import to_dict
from rzgit.ui.layout.layout_presets import PRESETS, Preset, restore_layout
from rzgit.ui.layout.manage_layouts_dialog import ManageLayoutsDialog
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.widgets.message_box import Prompts


class LayoutMenu(QMenu):
    def __init__(self, host: LayoutHost, layouts: SavedLayouts, prompts: Prompts,
                 parent: QWidget | None = None):
        super().__init__("&Layout", parent)
        self._prompts = prompts
        self._host = host
        self._layouts = layouts
        layouts.changed.connect(self.rebuild)
        self.rebuild()

    def rebuild(self) -> None:
        """List the presets and the saved layouts as they are now."""
        self.clear()

        for preset in PRESETS:
            action = self.addAction(preset.title)
            action.triggered.connect(lambda _checked=False, p=preset: self.apply(p))

        saved = self._layouts.names()

        if saved:
            self.addSeparator()

        for name in saved:
            action = self.addAction(name)
            action.triggered.connect(lambda _checked=False, n=name: self.open_saved(n))

        self.addSeparator()
        self.addAction("&Save Layout As…").triggered.connect(self.save_as)
        manage = self.addAction("&Manage Layouts…")
        manage.setEnabled(bool(saved))
        manage.triggered.connect(self.manage)

    def apply(self, preset: Preset) -> None:
        """Show ``preset``. Presets show every panel, so nothing stays hidden."""
        self._host.apply(preset.state)

    def open_saved(self, name: str) -> None:
        """Show the saved layout ``name``, normalised like the layout at startup (its
        hidden panels stay hidden)."""
        if (data := self._layouts.get(name)) is not None:
            self._host.apply(restore_layout(data))

    def save_as(self) -> None:
        answer = self._prompts.ask_line(self._host.window(), "Save Layout", "Name of the layout:",
                                        ok="Save")

        if answer is not None:
            self.save(answer[0])

    def save(self, name: str) -> bool:
        """Save the current layout as ``name``; ``False`` if refused or not confirmed."""
        state = self._host.state()

        if problem := self._layouts.save_problem(name):
            self._prompts.tell(self._host.window(), "Save Layout", problem, warn=True)
            return False

        if (old := self._layouts.existing(name)) is not None and not self._prompts.confirm(
                self._host.window(), "Replace Layout",
                f"A saved layout is already called “{old}”. Replace it?", yes="Replace"):
            return False

        self._layouts.save(name, to_dict(state))
        return True

    def manage(self) -> None:
        dialog = ManageLayoutsDialog(self._layouts, self._prompts, self._host.window())
        dialog.exec()
        dialog.deleteLater()  # else it stays, following every change, until the window goes
