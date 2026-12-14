import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QRect
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QImage, QPainter, QStandardItem,
                           QStandardItemModel)
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem, QTreeView

from rzgit.ui.panels.sync_count_delegate import COUNTS, SyncCountDelegate
from rzgit.ui.theme.app_theme import DARK_THEME, LIGHT_THEME
from tests.support import qt_app


TEXT = "#00c000"  # a green no theme's counts are near


def setUpModule():
    qt_app()


def columns_of(image: QImage, color: QColor) -> list[int]:
    """The x of every pixel within a small distance of ``color``."""
    found = []

    for x in range(image.width()):
        for y in range(image.height()):
            c = image.pixelColor(x, y)

            distance = (abs(c.red() - color.red()) + abs(c.green() - color.green())
                        + abs(c.blue() - color.blue()))

            if distance < 40:
                found.append(x)
                break

    return found


class SyncCountDelegateTests(unittest.TestCase):
    def setUp(self):
        self.view = QTreeView()
        self.addCleanup(self.view.deleteLater)
        self.model = QStandardItemModel(1, 1)
        self.view.setModel(self.model)

    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def paint(self, delegate: SyncCountDelegate, counts, selected: bool = False) -> QImage:
        item = QStandardItem("▮▮▮▮▮▮")
        item.setForeground(QColor(TEXT))  # how the cell's own text would be drawn
        item.setData(counts, COUNTS)
        self.model.setItem(0, 0, item)
        image = QImage(200, 40, QImage.Format.Format_RGB32)
        image.fill(QColor("white"))
        option = QStyleOptionViewItem()
        option.initFrom(self.view)
        option.rect = QRect(0, 0, 200, 40)
        font = QFont(option.font)
        font.setPointSize(24)  # solid strokes, not just antialiased edges
        option.font = font
        option.fontMetrics = QFontMetrics(font)
        option.widget = self.view

        if selected:
            option.state |= QStyle.StateFlag.State_Selected

        painter = QPainter(image)
        delegate.paint(painter, option, self.model.index(0, 0))
        painter.end()
        return image

    def test_each_count_in_its_colour_ahead_first(self):
        for selected in (False, True):
            delegate = SyncCountDelegate(LIGHT_THEME)
            image = self.paint(delegate, (2, 1), selected)
            ahead = columns_of(image, QColor(LIGHT_THEME.colors.upstream_ahead))
            behind = columns_of(image, QColor(LIGHT_THEME.colors.upstream_behind))
            self.assertTrue(ahead and behind, selected)
            self.assertLess(max(ahead), min(behind), selected)
            self.assertEqual(columns_of(image, QColor(TEXT)), [], selected)  # not under them

    def test_without_counts_the_text_is_drawn(self):
        delegate = SyncCountDelegate(LIGHT_THEME)
        image = self.paint(delegate, None)
        self.assertEqual(columns_of(image, QColor(LIGHT_THEME.colors.upstream_ahead)), [])
        self.assertNotEqual(columns_of(image, QColor(TEXT)), [])

    def test_the_parts_leave_out_a_zero_and_follow_the_theme(self):
        delegate = SyncCountDelegate(LIGHT_THEME)
        ahead = QColor(LIGHT_THEME.colors.upstream_ahead)
        behind = QColor(LIGHT_THEME.colors.upstream_behind)
        self.assertEqual(delegate.parts(2, 1), [("↑2", ahead), ("↓1", behind)])
        self.assertEqual(delegate.parts(0, 1234), [("↓1,234", behind)])
        self.assertEqual(delegate.parts(3, 0), [("↑3", ahead)])
        delegate.set_theme(DARK_THEME)
        self.assertEqual(delegate.parts(1, 0), [("↑1", QColor(DARK_THEME.colors.upstream_ahead))])
