"""View → Layout → Manage Layouts…: rename and delete saved layouts (spec §6.3)."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.widgets.message_box import Prompts


class ManageLayoutsDialog(QDialog):
    """Each change is saved at once. The list follows ``layouts``, so a layout another
    window saves while this is open shows here too."""

    def __init__(self, layouts: SavedLayouts, prompts: Prompts, parent: QWidget | None = None):
        super().__init__(parent)
        self._layouts, self._prompts = layouts, prompts
        self.setWindowTitle("Manage Layouts")

        self.list = QListWidget()
        self.rename_button = QPushButton("&Rename…")
        self.delete_button = QPushButton("&Delete")
        self.rename_button.clicked.connect(self.rename_selected)
        self.delete_button.clicked.connect(self.delete_selected)
        self.list.currentRowChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(self.rename_selected)

        buttons = QVBoxLayout()
        buttons.addWidget(self.rename_button)
        buttons.addWidget(self.delete_button)
        buttons.addStretch()
        body = QHBoxLayout()
        body.addWidget(self.list)
        body.addLayout(buttons)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(body)
        layout.addWidget(close)

        self._fill(0)
        layouts.changed.connect(self._refill)

    def names(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def rename_selected(self) -> None:
        row = self.list.currentRow()

        if row < 0:
            return

        old = self.names()[row]
        answer = self._prompts.ask_line(self, "Rename Layout", "New name of the layout:", old,
                                        ok="Rename")

        if answer is not None:
            self.rename(old, answer[0])

    def rename(self, old: str, new: str) -> bool:
        """Rename the saved layout ``old``; ``False`` if the name is refused."""
        if problem := self._layouts.rename_problem(old, new):
            self._prompts.tell(self, "Rename Layout", problem, warn=True)
            return False

        self._layouts.rename(old, new)  # refills the list, the layout in its place
        return True

    def delete_selected(self) -> None:
        row = self.list.currentRow()

        if row < 0:
            return

        name = self.names()[row]

        if self._prompts.confirm(self, "Delete Layout", f"Delete the saved layout “{name}”?",
                                 yes="Delete"):
            self.delete(name)

    def delete(self, name: str) -> None:
        self._layouts.delete(name)

    def _refill(self) -> None:
        """The list changed: keep the selected layout while it exists, else its row."""
        row = self.list.currentRow()
        current = self.names()[row].casefold() if row >= 0 else None
        names = [n.casefold() for n in self._layouts.names()]
        self._fill(names.index(current) if current in names else min(max(row, 0), len(names) - 1))

    def _fill(self, current: int) -> None:
        self.list.clear()
        self.list.addItems(list(self._layouts.names()))
        self.list.setCurrentRow(current)
        self._update_buttons()

    def _update_buttons(self) -> None:
        selected = self.list.currentRow() >= 0
        self.rename_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)
