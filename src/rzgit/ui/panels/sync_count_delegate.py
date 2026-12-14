"""SyncCountDelegate: the Worktrees panel's ↑↓ cell, each count in its colour (RZG-100).

``↑n`` is drawn in ``upstream_ahead`` and ``↓n`` in ``upstream_behind``, the colours
of the counts on Push and Pull (RZG-94), also in a selected row (the theme keeps them
readable on the selection). The counts come from the cell's ``COUNTS`` data, an
(ahead, behind) pair; the cell's text, the same counts in one colour, is what the
column is fitted to and what a screen reader reads.
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRect, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QWidget

from rzgit.ui.display_text import ahead_text, behind_text
from rzgit.ui.theme.app_theme import AppTheme

COUNTS = Qt.ItemDataRole.UserRole + 1  # (ahead, behind): the cell's counts


class SyncCountDelegate(QStyledItemDelegate):
    def __init__(self, theme: AppTheme, parent: QWidget | None = None):
        super().__init__(parent)
        self.set_theme(theme)

    def set_theme(self, theme: AppTheme) -> None:
        self._ahead = QColor(theme.colors.upstream_ahead)
        self._behind = QColor(theme.colors.upstream_behind)

    def parts(self, ahead: int, behind: int) -> list[tuple[str, QColor]]:
        """The counts that aren't 0, each with its colour, in the text's order."""
        shown = [(ahead_text(ahead), self._ahead)] if ahead else []
        return shown + ([(behind_text(behind), self._behind)] if behind else [])

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        counts = index.data(COUNTS)

        if not counts:
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""  # the cell as Qt draws it (selection, hover), without its text
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        space = opt.fontMetrics.horizontalAdvance(" ")
        painter.save()
        painter.setClipRect(rect)
        painter.setFont(opt.font)
        x = rect.left()

        for text, color in self.parts(*counts):
            painter.setPen(color)
            painter.drawText(QRect(x, rect.top(), rect.right() - x + 1, rect.height()),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
            x += opt.fontMetrics.horizontalAdvance(text) + space

        painter.restore()
