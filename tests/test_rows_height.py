import unittest

from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem

from rzgit.ui.theme.app_theme import ThemeMetrics
from rzgit.ui.widgets.rows_height import one_row, rows_height
from tests.support import qt_app


class RowsHeightTests(unittest.TestCase):
    """RZG-90: the height a panel fitted to its rows asks for."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self.view = QTreeWidget()
        self.view.setHeaderHidden(True)
        self.view.resize(200, 300)
        self.addCleanup(self.view.deleteLater)

    def rows(self, count, parent=None):
        items = [QTreeWidgetItem([f"row {i}"]) for i in range(count)]

        if parent is None:
            self.view.addTopLevelItems(items)
        else:
            parent.addChildren(items)

        return items

    def test_shown_rows_add_up_and_folded_ones_dont(self):
        heading, = self.rows(1)
        self.rows(3, heading)
        row = self.view.visualRect(self.view.indexFromItem(heading)).height()
        self.assertEqual(rows_height(self.view, 10_000, 99), row)  # folded: its rows hidden
        heading.setExpanded(True)
        self.assertEqual(rows_height(self.view, 10_000, 99), 4 * row)

    def test_counting_stops_at_the_limit(self):
        self.rows(500)
        row = self.view.visualRect(self.view.indexFromItem(self.view.topLevelItem(0))).height()
        self.assertEqual(rows_height(self.view, 10 * row, 0), 10 * row)

    def test_an_empty_view_asks_for_one_row_by_the_theme(self):
        self.assertEqual(rows_height(self.view, 10_000, 37), 37)
        metrics = ThemeMetrics()
        self.assertGreaterEqual(one_row(self.view, metrics), metrics.row_min_height)
        tall = ThemeMetrics(row_min_height=90)
        self.assertEqual(one_row(self.view, tall), 90)


if __name__ == "__main__":
    unittest.main()
