"""The New Worktree dialog (spec §8): a branch (an existing one, or a new one
from a start point), a folder beside the main repository, and Open it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from rzgit.git.git_models import Branch
from rzgit.ui.theme.style_roles import Role, set_role
from rzgit.ui.widgets.plain_text import plain_label

CREATE = "Create"
NOT_EMPTY = "That folder isn't empty."
NOT_ABSOLUTE = "Give the folder's full path."


def default_folder(main_root: str | Path, branch: str) -> str:
    """``<main repository folder>-<branch>`` beside the main repository; a ``/``
    in the branch becomes ``-``. Empty without a branch."""
    if not branch:
        return ""

    root = Path(main_root)
    return str(root.parent / f"{root.name}-{branch.replace('/', '-')}")


def folder_problem(path: str) -> str | None:
    """Why ``path`` can't take a new worktree, or None: it must be absolute and
    not exist, or be an empty folder. An empty text is a problem with no words."""
    if not path.strip():
        return ""

    folder = Path(path).expanduser()

    if not folder.is_absolute():
        return NOT_ABSOLUTE

    if folder.is_dir():
        try:
            empty = next(folder.iterdir(), None) is None
        except OSError:
            empty = False

        return None if empty else NOT_EMPTY

    return NOT_EMPTY if folder.exists() else None  # a file is in the way


@dataclass(frozen=True)
class NewWorktree:
    """What the New Worktree dialog asked for."""

    path: str
    branch: str  # checked out, or the new branch's name
    start: str | None  # a new branch from here; None: the existing ``branch``
    open: bool


class NewWorktreeDialog(QDialog):
    """A branch (an existing one, or a new one from a start point), a folder,
    and Open it (spec §8)."""

    def __init__(self, parent: QWidget | None, branches: Sequence[Branch],
                 used: Mapping[str, str], main_root: str | Path, head: str | None,
                 start: str = ""):
        """``used``: branch → the name of the worktree it is checked out in.
        ``start``: New Worktree from *X*: X itself if it is free, else a new branch from X."""
        super().__init__(parent)
        self.setWindowTitle("New Worktree")
        self._main_root = main_root
        self._folder_auto = True  # the folder follows the branch until it is edited

        self.existing_radio = QRadioButton("&Existing branch:")
        self.existing_combo = QComboBox()
        model = QStandardItemModel(self.existing_combo)
        self.existing_combo.setModel(model)

        for branch in branches:
            where = used.get(branch.name)
            self.existing_combo.addItem(
                branch.name + (f" (in worktree {where})" if where else ""), branch.name)

            if where:
                model.item(self.existing_combo.count() - 1).setEnabled(False)

        free = [b.name for b in branches if b.name not in used]

        self.new_radio = QRadioButton("&New branch:")
        self.name_edit = QLineEdit()
        self.start_combo = QComboBox()
        self.start_combo.setEditable(True)
        self.start_combo.addItems([b.name for b in branches])
        self.start_combo.setCurrentText(start or head or "HEAD")

        self.folder_edit = QLineEdit()
        browse = QPushButton("&Browse…")
        browse.clicked.connect(self._browse)
        self.problem_label = plain_label()
        set_role(self.problem_label, Role.HINT_WARNING)
        self.open_check = QCheckBox("&Open it")
        self.open_check.setChecked(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create_button = self.buttons.addButton(CREATE, QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        form = QFormLayout()
        form.addRow(self.existing_radio, self.existing_combo)
        form.addRow(self.new_radio, self.name_edit)
        start_label = QLabel("&From:")
        start_label.setBuddy(self.start_combo)
        form.addRow(start_label, self.start_combo)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(browse)
        folder_label = QLabel("Fol&der:")
        folder_label.setBuddy(self.folder_edit)
        form.addRow(folder_label, folder_row)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.problem_label)
        layout.addWidget(self.open_check)
        layout.addWidget(self.buttons)

        # Where it starts: X if free, else a new branch from X; with no X, the first free one.
        self.existing_radio.setEnabled(bool(free))
        pick = start if start in free else (None if start else next(iter(free), None))
        shown = pick or next(iter(free), None)  # never a branch that can't be picked

        if shown is not None:
            self.existing_combo.setCurrentIndex(self.existing_combo.findData(shown))

        if pick is not None:
            self.existing_radio.setChecked(True)
        else:
            self.new_radio.setChecked(True)

        for signal in (self.existing_radio.toggled, self.existing_combo.currentIndexChanged,
                       self.name_edit.textChanged):
            signal.connect(self._branch_changed)

        self.start_combo.currentTextChanged.connect(self._update)
        self.folder_edit.textChanged.connect(self._update)
        self.folder_edit.textEdited.connect(self._folder_edited)
        self._branch_changed()
        self.resize(max(self.sizeHint().width(), 480), self.sizeHint().height())

    def branch(self) -> str:
        """The branch chosen: an existing one, or the new one's name."""
        if self.existing_radio.isChecked():
            index = self.existing_combo.currentIndex()
            model = self.existing_combo.model()

            if index < 0 or not model.item(index).isEnabled():
                return ""

            return self.existing_combo.itemData(index)

        return self.name_edit.text().strip()

    def result_value(self) -> NewWorktree | None:
        """What was asked for, if it can be created; else None."""
        branch, path = self.branch(), self.folder_edit.text().strip()
        new = self.new_radio.isChecked()
        start = self.start_combo.currentText().strip() if new else None

        if not branch or (new and not start) or folder_problem(path) is not None:
            return None

        return NewWorktree(str(Path(path).expanduser()), branch, start,
                           self.open_check.isChecked())

    def _branch_changed(self, *_args: object) -> None:
        new = self.new_radio.isChecked()
        self.existing_combo.setEnabled(not new)
        self.name_edit.setEnabled(new)
        self.start_combo.setEnabled(new)

        if new:
            self.name_edit.setFocus()

        if self._folder_auto:
            self.folder_edit.setText(default_folder(self._main_root, self.branch()))

        self._update()

    def _folder_edited(self, _text: str) -> None:
        self._folder_auto = False

    def _browse(self) -> None:
        start = self.folder_edit.text().strip() or str(Path(self._main_root).parent)
        path = QFileDialog.getExistingDirectory(self, "Worktree Folder", start)

        if path:
            self._folder_auto = False
            self.folder_edit.setText(path)

    def _update(self, *_args: object) -> None:
        problem = folder_problem(self.folder_edit.text())
        self.problem_label.setText(problem or "")
        self.problem_label.setVisible(bool(problem))
        self.create_button.setEnabled(self.result_value() is not None)
