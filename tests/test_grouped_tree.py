import dataclasses
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QModelIndex, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication

from rzgit.core.sort_options import Group
from rzgit.ui.theme.app_theme import DARK_THEME, LIGHT_THEME
from rzgit.ui.widgets.grouped_model import GroupedItem
from rzgit.ui.widgets.grouped_tree import GroupedTree, heading_key
from tests.support import qt_app


class GroupedTreeTests(unittest.TestCase):
    """Group headings in a list (spec §5.1, RZG-53)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    @classmethod
    def tearDownClass(cls):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def make(self, selectable_headings=False, groups=(("A", ["a1", "a2"]), ("B", ["b1"]))):
        tree = GroupedTree(LIGHT_THEME, selectable_headings)
        self.addCleanup(tree.deleteLater)
        tree.setColumnCount(2)
        self.fill(tree, groups)
        tree.resize(300, 300)
        tree.show()
        QTest.qWaitForWindowExposed(tree)
        return tree

    @staticmethod
    def rows_of(texts):
        return [GroupedItem([t, "x"]) for t in texts]

    def fill(self, tree, groups):
        tree.fill([], [Group("g", name, list(rows)) for name, rows in groups], self.rows_of)

    def key(self, tree, key):
        QApplication.sendEvent(tree, QKeyEvent(QEvent.Type.KeyPress, key,
                                               Qt.KeyboardModifier.NoModifier))
        current = tree.currentItem()
        return current.text(0) if current is not None else None

    def test_rows_are_indented_by_the_theme(self):
        theme = dataclasses.replace(
            LIGHT_THEME, metrics=dataclasses.replace(LIGHT_THEME.metrics, tree_indent=17))
        tree = GroupedTree(theme)
        self.addCleanup(tree.deleteLater)
        self.assertEqual(tree.indentation(), 17)

    def test_a_heading_shows_its_name_and_count_spanning_the_columns(self):
        tree = self.make()
        heading = tree.topLevelItem(0)
        self.assertEqual(heading.text(0), "A (2)")
        self.assertEqual(heading_key(heading), ("g", "A"))
        self.assertIsNone(heading_key(heading.child(0)))
        self.assertTrue(heading.isFirstColumnSpanned())
        self.assertTrue(heading.isExpanded())
        self.assertTrue(heading.font(0).bold())
        self.assertEqual(tree.heading(Group("g", "C", list(range(1234)))).text(0), "C (1,234)")
        self.assertEqual([i.text(0) for i in tree.rows()], ["a1", "a2", "b1"])
        self.assertEqual([i.text(0) for i in tree.headings()], ["A (2)", "B (1)"])

    def test_fill_shows_first_top_the_groups_then_last(self):
        """RZG-148: the one render of ``SortOptions.arrange``'s result."""
        tree = self.make()
        before, after = GroupedItem(["head"]), GroupedItem(["tail"])
        tree.fill(["p"], [Group("g", "A", ["a1"])], self.rows_of, first=[before], last=[after])
        self.assertEqual([tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())],
                         ["head", "p", "A (1)", "tail"])
        self.assertTrue(tree.rootIsDecorated())
        self.assertTrue(tree.topLevelItem(2).isFirstColumnSpanned())
        tree.fill(["b", "a"], None, self.rows_of)  # not grouped: the rows as given
        self.assertEqual([i.text(0) for i in tree.rows()], ["b", "a"])
        self.assertFalse(tree.rootIsDecorated())
        self.assertEqual(tree.headings(), [])

    def test_fill_can_open_every_row_and_keeps_the_folded_headings(self):
        tree = self.make()
        tree.topLevelItem(1).setExpanded(False)  # B, as the user would

        def foldered(texts):
            if not texts:
                return []

            folder = GroupedItem(["dir"])
            folder.addChildren(self.rows_of(texts))
            return [folder]

        groups = [Group("g", "A", ["a1"]), Group("g", "B", ["b1"])]
        tree.fill([], groups, foldered, expand_all=True)
        self.assertEqual([h.isExpanded() for h in tree.headings()], [True, False])
        self.assertTrue(tree.topLevelItem(0).child(0).isExpanded())  # A's folder
        tree.fill(["x"], None, foldered, decorated=True)
        self.assertTrue(tree.rootIsDecorated())
        self.assertFalse(tree.topLevelItem(0).isExpanded())  # not asked to open

    def row_colours(self, tree, item):
        """The colours across ``item``'s row, at its middle, as painted."""
        image = tree.viewport().grab().toImage()
        y = tree.visualItemRect(item).center().y()
        return {image.pixelColor(x, y).name() for x in (1, image.width() // 2, image.width() - 2)}

    def test_the_heading_row_is_painted_from_the_theme_under_the_stylesheet(self):
        """The app's stylesheet ignores an item's background: drawRow paints it,
        under the whole row (its arrow too), and set_theme recolours it."""
        for theme in (LIGHT_THEME, DARK_THEME):
            tree = self.make()
            tree.setStyleSheet(theme.stylesheet())
            tree.set_theme(theme)
            heading = tree.topLevelItem(1)
            self.assertEqual(self.row_colours(tree, heading), {theme.colors.group_header_bg},
                             theme.name)
            self.assertNotIn(theme.colors.group_header_bg,
                             self.row_colours(tree, heading.child(0)), theme.name)
            self.assertEqual(heading.foreground(0).color().name(),
                             theme.colors.group_header_text)

    def test_folded_headings_are_folded_again_until_forgotten(self):
        tree = self.make()
        tree.topLevelItem(1).setExpanded(False)  # as the user would
        self.fill(tree, (("A", ["a1"]), ("B", ["b1", "b2"])))
        self.assertTrue(tree.topLevelItem(0).isExpanded())
        self.assertFalse(tree.topLevelItem(1).isExpanded())
        tree.topLevelItem(1).setExpanded(True)
        tree.topLevelItem(0).setExpanded(False)
        self.fill(tree, (("A", ["a1"]), ("B", ["b1"])))
        self.assertEqual([h.isExpanded() for h in tree.headings()], [False, True])
        tree.clear_folded()
        self.fill(tree, (("A", ["a1"]), ("B", ["b1"])))
        self.assertEqual([h.isExpanded() for h in tree.headings()], [True, True])

    def test_the_arrow_keys_skip_headings_that_cannot_be_selected(self):
        tree = self.make()
        tree.setFocus()
        tree.setCurrentItem(tree.topLevelItem(0).child(1))  # a2
        self.assertEqual(self.key(tree, Qt.Key.Key_Down), "b1")  # past "B"
        self.assertEqual(self.key(tree, Qt.Key.Key_Up), "a2")
        self.assertEqual(self.key(tree, Qt.Key.Key_Home), "a1")  # the first row is "A"
        self.assertEqual(self.key(tree, Qt.Key.Key_Up), "a1")  # nothing above but "A"
        tree.topLevelItem(1).setExpanded(False)
        self.assertEqual(self.key(tree, Qt.Key.Key_End), "a2")  # the last row is "B", folded

    def test_a_click_on_a_heading_that_cannot_be_selected_keeps_the_selection(self):
        tree = self.make()
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        b1 = tree.topLevelItem(1).child(0)
        tree.setCurrentItem(b1)
        self.assertEqual(tree.selectedItems(), [b1])
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton,
                         pos=tree.visualItemRect(tree.topLevelItem(0)).center())
        self.assertEqual(tree.selectedItems(), [b1])
        self.assertFalse(tree.topLevelItem(0).flags() & Qt.ItemFlag.ItemIsSelectable)

    def test_selectable_headings_are_selected_and_not_skipped(self):
        tree = self.make(selectable_headings=True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        heading = tree.topLevelItem(0)
        self.assertTrue(heading.flags() & Qt.ItemFlag.ItemIsSelectable)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton,
                         pos=tree.visualItemRect(heading).center())
        self.assertEqual(tree.selectedItems(), [heading])
        tree.setFocus()
        tree.setCurrentItem(heading.child(1))
        self.assertEqual(self.key(tree, Qt.Key.Key_Down), "B (1)")


class GroupedModelTests(unittest.TestCase):
    """RZG-173: the rows are a model, so Qt reads only those on screen, and a
    selection is a range per parent."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def make(self, count, groups=None):
        tree = GroupedTree(LIGHT_THEME, selectable_headings=True)
        self.addCleanup(tree.deleteLater)
        tree.setColumnCount(2)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        texts = [f"row {i}" for i in range(count)]
        rows_of = GroupedTreeTests.rows_of

        if groups:
            size = count // groups
            tree.fill([], [Group("g", f"G{n}", texts[n * size:(n + 1) * size])
                           for n in range(groups)], rows_of)
        else:
            tree.fill(texts, None, rows_of)

        tree.resize(300, 300)
        tree.show()
        QTest.qWaitForWindowExposed(tree)
        return tree

    def test_qt_reads_only_the_rows_on_screen(self):
        tree = self.make(10)
        tree.fill([f"new {i}" for i in range(10_000)], None, GroupedTreeTests.rows_of)
        reads, real = set(), GroupedItem.data

        def counted(item, column, role):
            reads.add(id(item))
            return real(item, column, role)

        with mock.patch.object(GroupedItem, "data", counted):
            tree.viewport().repaint()
            QCoreApplication.processEvents()

        self.assertTrue(reads)
        self.assertLess(len(reads), 100)  # the visible rows, not 10k

    def test_select_all_reads_back_every_row_once(self):
        tree = self.make(3_000, groups=3)
        tree.selectAll()
        selected = tree.selectedItems()
        self.assertEqual(len(selected), 3_003)  # the rows and the 3 headings, each once
        self.assertEqual({id(i) for i in selected}, {id(i) for i in tree.all_items()})

    def test_select_items_makes_one_range_per_run(self):
        tree = self.make(10)
        rows = tree.rows()
        tree.select_items([rows[i] for i in (7, 1, 2, 3, 8, 5)])
        ranges = [(r.top(), r.bottom()) for r in tree.selectionModel().selection()]
        self.assertEqual(sorted(ranges), [(1, 3), (5, 5), (7, 8)])
        self.assertEqual([i.text(0) for i in tree.selectedItems()],
                         ["row 1", "row 2", "row 3", "row 5", "row 7", "row 8"])

    def test_a_change_to_a_shown_row_is_painted(self):
        tree = self.make(3)
        item = tree.topLevelItem(1)
        changed = []
        tree.model().dataChanged.connect(lambda top, bottom: changed.append((top.row(), top.column())))
        item.setText(1, "y")
        self.assertEqual(changed, [(1, 1)])
        self.assertEqual(tree.model().index(1, 1).data(), "y")

    def test_the_model_s_rows_are_the_tree_s_in_order(self):
        tree = self.make(30, groups=3)
        tree.headings()[1].setExpanded(False)
        tree.headings()[1].setExpanded(True)
        walked, index = [], tree.model().index(0, 0)

        while index.isValid():
            walked.append(tree.itemFromIndex(index))
            index = tree.indexBelow(index)

        self.assertEqual([i.text(0) for i in walked], [i.text(0) for i in tree.all_items()])
        self.assertTrue(all(tree.indexFromItem(i) == tree.model().index(
            i._row, 0, tree.indexFromItem(i.parent()) if i.parent() else QModelIndex())
            for i in walked))

    def test_item_state_is_the_view_s(self):
        tree = self.make(30, groups=3)
        heading, row = tree.headings()[0], tree.rows()[0]
        self.assertTrue(heading.isExpanded())
        self.assertTrue(heading.isFirstColumnSpanned())
        self.assertFalse(row.isFirstColumnSpanned())
        heading.setExpanded(False)
        self.assertFalse(tree.isExpanded(tree.indexFromItem(heading)))
        row.setSelected(True)
        self.assertTrue(row.isSelected())
        self.assertEqual(tree.selectedItems(), [row])
        row.setSelected(False)
        self.assertEqual(tree.selectedItems(), [])

    def test_select_all_leaves_the_rows_of_a_folded_heading_as_qt_does(self):
        tree = self.make(30, groups=3)
        tree.headings()[1].setExpanded(False)
        tree.selectAll()
        folded = tree.headings()[1]
        selected = {id(i) for i in tree.selectedItems()}
        self.assertIn(id(folded), selected)
        self.assertFalse(any(id(folded.child(i)) in selected for i in range(folded.childCount())))
        self.assertEqual(len(selected), 33 - 10)

    def test_select_all_selects_nothing_in_single_selection(self):
        tree = self.make(10)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.selectAll()
        self.assertEqual(tree.selectedItems(), [])

    def test_select_all_reads_only_the_rows_on_screen(self):
        """Every row is as tall as the first: Qt doesn't ask each of 10k rows for its
        size to paint the selection."""
        tree = self.make(10_000)
        reads, real = set(), GroupedItem.data

        def counted(item, column, role):
            reads.add(id(item))
            return real(item, column, role)

        with mock.patch.object(GroupedItem, "data", counted):
            tree.selectAll()
            tree.viewport().repaint()
            QCoreApplication.processEvents()

        self.assertLess(len(reads), 100)

    def test_an_item_s_rect_is_its_whole_row_as_qtreewidget_s(self):
        tree = self.make(3)
        item = tree.topLevelItem(1)
        first, last = (tree.visualRect(tree.indexFromItem(item, c)) for c in (0, 1))
        self.assertEqual(tree.visualItemRect(item), first | last)
        self.assertGreater(tree.visualItemRect(item).width(), first.width())
        tree.header().hideSection(1)  # column 0 then stretches to the end
        self.assertEqual(tree.visualItemRect(item), tree.visualRect(tree.indexFromItem(item)))
        self.assertTrue(tree.visualItemRect(None).isNull())
