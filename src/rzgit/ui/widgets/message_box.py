"""MessageBox and Prompts: every message box of the app, plain text (spec §8,
RZG-121, RZG-141).

Rich text would load ``<img src=/dev/zero>`` (a crash), make links that open, or
hide words in a confirmation, and QMessageBox's static calls can't be made plain.
``exec`` frees the box afterwards (RZG-134). Controllers never build a box: they ask
``Prompts`` (``ask``, ``confirm``, ``tell``, ``error``, ``ask_line``), the one seam
tests replace. ``error`` shows a long error's last 20 lines, with the whole text in
Show Details.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from rzgit.ui.widgets.plain_text import elide_lines, plain_label

# An error longer than this many lines shows its last ones, the rest in Show Details.
ERROR_LINES = 20

_Button = QMessageBox.StandardButton
ButtonRole = QMessageBox.ButtonRole  # a button's role in ``Prompts.ask``


class MessageBox(QMessageBox):
    """A QMessageBox whose text and informative text are plain: a ref name, file name
    or message in them is never read as HTML (no images, no links, nothing hidden).
    Each line over 500 characters is cut in the middle. Built as a QMessageBox is,
    only by ``Prompts``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.setTextFormat(Qt.TextFormat.PlainText)  # the informative text follows it
        self.setText(super().text())

    def exec(self) -> int:  # Qt's name
        """Show it until it's answered, then free it (RZG-134): deleted once control
        is back in the event loop, so ``clickedButton()`` still reads right after."""
        try:
            return super().exec()
        finally:
            self.deleteLater()

    def setText(self, text: str) -> None:
        super().setText(elide_lines(text))
        self._no_links()

    def setInformativeText(self, text: str) -> None:
        super().setInformativeText(elide_lines(text))
        self._no_links()  # its label is made on first use

    def _no_links(self) -> None:
        for label in self.findChildren(QLabel):
            label.setOpenExternalLinks(False)


class Prompts:
    """Every question and message a controller shows (spec §8, RZG-141), as plain
    message boxes over ``parent``. One is shared by the app (``PanelContext.prompts``);
    controllers keep only their decisions, and tests pass ``fake_prompts()``.

    The rule of §8 lives here once: a box that loses work (``confirm``) has Cancel as
    its default, and every box has Cancel unless it only tells something."""

    def ask(self, parent: QWidget | None, title: str, text: str, info: str = "",
            buttons: Sequence[tuple[str, ButtonRole]] = (), *, default: str | None = None,
            warn: bool = False, disabled: Collection[str] = ()) -> str | None:
        """A box with ``buttons`` and Cancel: the label clicked, or None. Cancel is the
        default unless ``default`` names a button; ``warn``: a warning icon; the
        ``disabled`` buttons are shown greyed out (the text says why, RZG-180)."""
        return self._ask(parent, title, text, info, buttons, default=default, warn=warn,
                         disabled=disabled)[0]

    def confirm_checked(self, parent: QWidget | None, title: str, text: str, info: str = "",
                        *, yes: str, check: str, destructive: bool = True) -> tuple[bool, bool]:
        """``confirm`` with a checkbox labelled ``check``, unticked at first: whether
        ``yes`` was clicked, and whether the box was ticked then (RZG-181)."""
        role = ButtonRole.DestructiveRole if destructive else ButtonRole.AcceptRole
        clicked, checked = self._ask(parent, title, text, info, [(yes, role)], warn=True,
                                     check=check)
        return clicked == yes, checked

    def _ask(self, parent: QWidget | None, title: str, text: str, info: str,
             buttons: Sequence[tuple[str, ButtonRole]], *, default: str | None = None,
             warn: bool = False, disabled: Collection[str] = (),
             check: str = "") -> tuple[str | None, bool]:
        """``ask``, and with ``check`` a checkbox under the text: the label clicked
        (or None) and whether the checkbox was ticked."""
        icon = QMessageBox.Icon.Warning if warn else QMessageBox.Icon.Question
        box = MessageBox(icon, title, text, _Button.NoButton, parent)

        if info:
            box.setInformativeText(info)

        made = {label: box.addButton(label, role) for label, role in buttons}

        for label in disabled:
            made[label].setEnabled(False)

        cancel = box.addButton(_Button.Cancel)
        box.setDefaultButton(made.get(default or "", cancel))
        box.setEscapeButton(cancel)

        tick = QCheckBox(check, box) if check else None  # the box owns it, not Python

        if tick is not None:
            box.setCheckBox(tick)

        box.exec()
        clicked = box.clickedButton()
        checked = tick is not None and tick.isChecked()
        return next((label for label, button in made.items() if button is clicked), None), checked

    def confirm(self, parent: QWidget | None, title: str, text: str, info: str = "", *,
                yes: str, destructive: bool = True) -> bool:
        """A warning with ``yes`` and Cancel, Cancel the default: True for ``yes``.
        ``destructive``: ``yes`` loses work (its button sits apart, as the desktop
        places one)."""
        role = ButtonRole.DestructiveRole if destructive else ButtonRole.AcceptRole
        return self.ask(parent, title, text, info, [(yes, role)], warn=True) == yes

    def tell(self, parent: QWidget | None, title: str, text: str, info: str = "", *,
             warn: bool = False) -> None:
        """A box with OK that only tells: information, or with ``warn`` a warning."""
        icon = QMessageBox.Icon.Warning if warn else QMessageBox.Icon.Information
        box = MessageBox(icon, title, text, _Button.Ok, parent)

        if info:
            box.setInformativeText(info)

        box.exec()

    def error(self, parent: QWidget | None, title: str, text: str) -> None:
        """A warning with a git error: its last ``ERROR_LINES`` lines, the number
        before them, and the whole text in Show Details."""
        box = MessageBox(QMessageBox.Icon.Warning, title, error_text(text), _Button.Ok, parent)

        if len(text.splitlines()) > ERROR_LINES:
            box.setDetailedText(elide_lines(text))

        box.exec()

    def ask_line(self, parent: QWidget | None, title: str, label: str, text: str = "", *,
                 check: tuple[str, bool] | None = None, ok: str = "OK",
                 required: bool = True) -> tuple[str, bool] | None:
        """One line of text (stripped) and, with ``check`` (its label and first
        state), a checkbox's state (else False); None if cancelled. ``required``:
        OK only once the text isn't blank. ``ok``: the OK button's label."""
        dialog = QDialog(parent)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        layout.addWidget(plain_label(label))
        edit = QLineEdit(text)
        edit.selectAll()
        layout.addWidget(edit)
        box = None

        if check is not None:
            box = QCheckBox(check[0])
            box.setChecked(check[1])
            layout.addWidget(box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        accept = buttons.button(QDialogButtonBox.StandardButton.Ok)
        accept.setText(ok)

        if required:
            edit.textChanged.connect(lambda t: accept.setEnabled(bool(t.strip())))
            accept.setEnabled(bool(text.strip()))

        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(max(dialog.sizeHint().width(), 360), dialog.sizeHint().height())

        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            answer = (edit.text().strip(), box.isChecked() if box is not None else False)
        finally:
            dialog.deleteLater()

        return answer if accepted else None


def error_text(text: str) -> str:
    """``text``, or its last ``ERROR_LINES`` lines after a line saying how many
    came before them."""
    lines = text.splitlines()

    if len(lines) <= ERROR_LINES:
        return text

    dropped = len(lines) - ERROR_LINES
    return "\n".join([f"({dropped} earlier lines: Show Details)", *lines[-ERROR_LINES:]])
