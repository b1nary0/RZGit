"""MessageBox: every message box of the app, plain text (spec §8, RZG-121).

Rich text would load ``<img src=/dev/zero>`` (a crash), make links that open, or
hide words in a confirmation, and QMessageBox's static calls can't be made plain.
``exec`` frees the box afterwards (RZG-134); ``error`` shows a long error's last
20 lines, with the whole text in Show Details.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QMessageBox, QWidget

from rzgit.ui.widgets.plain_text import elide_lines

# An error longer than this many lines shows its last ones, the rest in Show Details.
ERROR_LINES = 20

_Button = QMessageBox.StandardButton


class MessageBox(QMessageBox):
    """A QMessageBox whose text and informative text are plain: a ref name, file name
    or message in them is never read as HTML (no images, no links, nothing hidden).
    Each line over 500 characters is cut in the middle. Built as a QMessageBox is.

    Its static ``warning``, ``information`` and ``question`` replace QMessageBox's,
    which can't be made plain."""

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

    @staticmethod
    def warning(parent: QWidget | None, title: str, text: str,
                buttons: _Button = _Button.Ok, default: _Button = _Button.NoButton) -> _Button:
        return MessageBox._show(QMessageBox.Icon.Warning, parent, title, text, buttons, default)

    @staticmethod
    def information(parent: QWidget | None, title: str, text: str,
                    buttons: _Button = _Button.Ok,
                    default: _Button = _Button.NoButton) -> _Button:
        return MessageBox._show(QMessageBox.Icon.Information, parent, title, text, buttons,
                                default)

    @staticmethod
    def question(parent: QWidget | None, title: str, text: str,
                 buttons: _Button = _Button.Yes | _Button.No,
                 default: _Button = _Button.NoButton) -> _Button:
        return MessageBox._show(QMessageBox.Icon.Question, parent, title, text, buttons, default)

    @staticmethod
    def error(parent: QWidget | None, title: str, text: str) -> None:
        """A warning with a git error: its last ``ERROR_LINES`` lines, the number
        before them, and the whole text in Show Details."""
        box = MessageBox(QMessageBox.Icon.Warning, title, error_text(text), _Button.Ok, parent)

        if len(text.splitlines()) > ERROR_LINES:
            box.setDetailedText(elide_lines(text))

        box.exec()

    @staticmethod
    def _show(icon: QMessageBox.Icon, parent: QWidget | None, title: str, text: str,
              buttons: _Button, default: _Button) -> _Button:
        box = MessageBox(icon, title, text, buttons, parent)

        if default != _Button.NoButton:
            box.setDefaultButton(default)

        return _Button(box.exec())


def error_text(text: str) -> str:
    """``text``, or its last ``ERROR_LINES`` lines after a line saying how many
    came before them."""
    lines = text.splitlines()

    if len(lines) <= ERROR_LINES:
        return text

    dropped = len(lines) - ERROR_LINES
    return "\n".join([f"({dropped} earlier lines: Show Details)", *lines[-ERROR_LINES:]])
