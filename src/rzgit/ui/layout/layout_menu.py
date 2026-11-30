"""View → Layout: the built-in presets and the user's saved layouts (spec §6.1, §6.3, §6.4).

It follows ``SavedLayouts.changed``, so a layout saved in another window is listed here too.
"""

from __future__ import annotations

from PySide6.QtWidgets import QInputDialog, QLineEdit, QMenu, QMessageBox, QWidget

from rzgit.ui.layout.layout_host import LayoutHost
from rzgit.ui.layout.layout_model import to_dict
from rzgit.ui.layout.layout_presets import PRESETS, Preset, restore_layout
from rzgit.ui.layout.manage_layouts_dialog import ManageLayoutsDialog
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.widgets.message_box import MessageBox


class LayoutMenu(QMenu):
    def __init__(self, host: LayoutHost, layouts: SavedLayouts, parent: QWidget | None = None):
        super().__init__("&Layout", parent)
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
        name = self.ask_name()

        if name is not None:
            self.save(name)

    def save(self, name: str) -> bool:
        """Save the current layout as ``name``; ``False`` if refused or not confirmed."""
        state = self._host.state()

        if problem := self._layouts.save_problem(name):
            self.show_problem(problem)
            return False

        if (old := self._layouts.existing(name)) is not None and not self.confirm_replace(old):
            return False

        self._layouts.save(name, to_dict(state))
        return True

    def manage(self) -> None:
        dialog = ManageLayoutsDialog(self._layouts, self._host.window())
        dialog.exec()
        dialog.deleteLater()  # else it stays, following every change, until the window goes

    # ---- prompts (replaced in tests) ----------------------------------

    def ask_name(self) -> str | None:
        name, ok = QInputDialog.getText(self._host.window(), "Save Layout",
                                        "Name of the layout:", QLineEdit.EchoMode.Normal)
        return name if ok else None

    def confirm_replace(self, name: str) -> bool:
        answer = MessageBox.question(
            self._host.window(), "Replace Layout",
            f"A saved layout is already called “{name}”. Replace it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        return answer == QMessageBox.StandardButton.Yes

    def show_problem(self, text: str) -> None:
        MessageBox.warning(self._host.window(), "Save Layout", text)
