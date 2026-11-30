"""View → Layout → Manage Layouts…: rename and delete saved layouts (spec §6.3)."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.widgets.message_box import MessageBox


class ManageLayoutsDialog(QDialog):
    """Each change is saved at once. The list follows ``layouts``, so a layout another
    window saves while this is open shows here too."""

    def __init__(self, layouts: SavedLayouts, parent: QWidget | None = None):
        super().__init__(parent)
        self._layouts = layouts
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

        if row >= 0 and (name := self.ask_name(self.names()[row])) is not None:
            self.rename(self.names()[row], name)

    def rename(self, old: str, new: str) -> bool:
        """Rename the saved layout ``old``; ``False`` if the name is refused."""
        if problem := self._layouts.rename_problem(old, new):
            self.show_problem(problem)
            return False

        self._layouts.rename(old, new)  # refills the list, the layout in its place
        return True

    def delete_selected(self) -> None:
        row = self.list.currentRow()

        if row >= 0 and self.confirm_delete(name := self.names()[row]):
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

    # ---- prompts (replaced in tests) ----------------------------------

    def ask_name(self, current: str) -> str | None:
        name, ok = QInputDialog.getText(self, "Rename Layout", "New name of the layout:",
                                        QLineEdit.EchoMode.Normal, current)
        return name if ok else None

    def confirm_delete(self, name: str) -> bool:
        answer = MessageBox.question(
            self, "Delete Layout", f"Delete the saved layout “{name}”?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        return answer == QMessageBox.StandardButton.Yes

    def show_problem(self, text: str) -> None:
        MessageBox.warning(self, "Rename Layout", text)
