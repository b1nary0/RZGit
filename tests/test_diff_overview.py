import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest

from rzgit.core.selection import FileSelection, FileSource
from rzgit.ui.panels.diff_overview import MIN_MARK, change_runs
from rzgit.ui.panels.diff_panel import DiffPanel
from rzgit.ui.panels.diff_rows import DiffRow, RowKind
from rzgit.ui.panels.diff_view import DiffView, Numbers
from rzgit.ui.theme.app_theme import DARK_THEME, LIGHT_THEME
from tests.support import commit_file, make_panel_context, make_repo, qt_app, wait_idle

A = FileSelection("a.txt", FileSource.WORKTREE)
K = RowKind


def rows(kinds):
    return [DiffRow(kind, kind.value) for kind in kinds]


class ChangeRunsTests(unittest.TestCase):
    def test_runs_of_each_kind_in_one_side(self):
        kinds = [K.HUNK, K.CONTEXT, K.REMOVED, K.REMOVED, K.ADDED, K.CONTEXT, K.ADDED, K.FOLD]
        self.assertEqual(change_runs([rows(kinds)]),
                         ([(2, 4, False), (4, 5, True), (6, 7, True)], 8))

    def test_side_by_side_takes_removed_from_the_left_and_added_from_the_right(self):
        left = rows([K.HUNK, K.REMOVED, K.REMOVED, K.CONTEXT])
        right = rows([K.HUNK, K.ADDED, K.FILLER, K.CONTEXT, K.CONTEXT])
        self.assertEqual(change_runs([left, right]), ([(1, 3, False), (1, 2, True)], 5))

    def test_nothing_shown(self):
        self.assertEqual(change_runs([]), ([], 0))
        self.assertEqual(change_runs([rows([K.CONTEXT, K.NOTE, K.FILLER])]), ([], 3))


class DiffOverviewViewTests(unittest.TestCase):
    """The bar on a view by itself."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.view = DiffView(Numbers.BOTH)
        self.addCleanup(self.view.deleteLater)
        self.view.set_theme(LIGHT_THEME)
        self.view.resize(500, 300)
        self.view.show()  # laid out: the scroll range follows the viewport's size
        self.bar = self.view.overview

    def test_hidden_without_sources_and_shown_with_them(self):
        self.assertFalse(self.bar.isVisibleTo(self.view))
        self.assertEqual(self.view.viewportMargins().right(), 0)
        self.view.set_overview_sources((self.view,))
        self.assertTrue(self.bar.isVisibleTo(self.view))
        width = LIGHT_THEME.metrics.diff_overview_width
        self.assertEqual(self.bar.width(), width)
        self.assertEqual(self.view.viewportMargins().right(), width)
        self.view.set_overview_sources(())
        self.assertFalse(self.bar.isVisibleTo(self.view))
        self.assertEqual(self.view.viewportMargins().right(), 0)

    def test_new_rows_are_read_again(self):
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows([K.CONTEXT, K.ADDED]))
        self.assertEqual(self.bar.runs(), ([(1, 2, True)], 2))
        self.view.set_rows(rows([K.REMOVED, K.CONTEXT, K.CONTEXT]))
        self.assertEqual(self.bar.runs(), ([(0, 1, False)], 3))

    def test_a_source_left_behind_is_no_longer_read(self):
        other = DiffView(Numbers.OLD)
        self.addCleanup(other.deleteLater)
        self.view.set_overview_sources((other, self.view))
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows([K.ADDED]))
        self.bar.runs()

        with mock.patch.object(self.bar, "update") as update:
            other.set_rows(rows([K.REMOVED]))

        update.assert_not_called()  # not drawn again for it
        self.assertEqual(self.bar.runs(), ([(0, 1, True)], 1))

    def test_a_diff_that_fits_is_level_with_its_lines(self):
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows([K.HUNK, K.CONTEXT, K.REMOVED, K.ADDED, K.CONTEXT]))
        block = self.view.document().findBlockByNumber(3)
        top = self.view.blockBoundingGeometry(block).translated(self.view.contentOffset()).top()
        self.assertEqual(self.bar.y_of(3), int(top))  # the added line's own height
        self.assertEqual(self.bar.row_at(int(top) + 2), 3)
        self.assertEqual(self.bar.row_at(int(top) - 1), 2)  # just above: the line before
        (removed, _), (added, _) = self.bar.mark_rects()
        self.assertEqual((removed.top(), added.top()), (self.bar.y_of(2), self.bar.y_of(3)))
        self.assertEqual(added.height(), self.bar.y_of(4) - self.bar.y_of(3))
        self.assertLess(self.bar.y_of(5), self.bar.height() // 2)  # not stretched down the bar
        image = self.bar.grab().toImage()
        bg = QColor(LIGHT_THEME.colors.diff_overview_bg)
        self.assertEqual(image.pixelColor(0, self.bar.y_of(0) + 1), bg)  # no outline: all shown
        self.view.set_rows(rows([K.CONTEXT] * 500))
        image = self.bar.grab().toImage()
        self.assertEqual(image.pixelColor(0, 1), QColor(LIGHT_THEME.colors.diff_overview_view))

    def test_with_no_rows_everything_is_at_the_top(self):
        self.view.set_overview_sources((self.view,))
        self.assertEqual((self.bar.y_of(3), self.bar.row_at(50)), (0, 0))
        self.assertEqual(self.bar.mark_rects(), [])
        self.view.set_rows(rows([K.ADDED] * 10))
        self.bar.resize(10, 0)  # a view too short for one
        self.assertEqual(self.bar.row_at(5), 0)

    def test_the_outline_stays_on_the_bar_with_a_one_row_page(self):
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows([K.CONTEXT] * 5000))
        self.view.resize(500, self.view.fontMetrics().height() + 4)  # one row on screen
        scroll = self.view.verticalScrollBar()
        scroll.setValue(scroll.maximum())
        rect = self.bar.view_rect()
        self.assertGreater(rect.height(), 0)
        self.assertLessEqual(rect.bottom(), self.bar.height() - 1)

    def test_a_long_diff_draws_a_mark_or_so_per_pixel_row(self):
        kinds = [K.ADDED if n % 3 == 0 else K.REMOVED if n % 3 == 1 else K.CONTEXT
                 for n in range(20_000)]
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows(kinds))
        self.assertGreater(len(self.bar.runs()[0]), 13_000)
        rects = self.bar.mark_rects()
        self.assertLessEqual(len(rects), 2)  # every row a change: one mark down each half

    def test_marks_merge_only_where_they_meet(self):
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows([K.ADDED] + [K.CONTEXT] * 98 + [K.ADDED]))
        self.bar.resize(10, 200)  # 2 px a row
        rects = self.bar.mark_rects()
        self.assertEqual([(r.top(), r.height(), added) for r, added in rects],
                         [(0, 2, True), (198, 2, True)])
        self.assertEqual([r.left() for r, _added in rects], [5, 5])  # the right half

    def test_a_single_row_is_still_seen(self):
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows([K.REMOVED] + [K.CONTEXT] * 999))
        self.bar.resize(10, 200)
        (rect, added), = self.bar.mark_rects()
        self.assertEqual((rect.left(), rect.width(), rect.height(), added), (0, 5, MIN_MARK, False))

    def test_the_theme_sets_its_colours_and_width(self):
        self.view.set_overview_sources((self.view,))
        self.view.set_rows(rows([K.REMOVED] * 50 + [K.ADDED] * 50))
        self.bar.resize(10, 200)

        for theme in (LIGHT_THEME, DARK_THEME):
            self.view.set_theme(theme)
            image = self.bar.grab().toImage()
            c = theme.colors
            self.assertEqual(image.pixelColor(2, 50), QColor(c.diff_overview_removed))
            self.assertEqual(image.pixelColor(7, 150), QColor(c.diff_overview_added))
            self.assertEqual(image.pixelColor(7, 50), QColor(c.diff_overview_bg))


class DiffOverviewPanelTests(unittest.TestCase):
    """The bar in the Diff panel (RZG-105). a.txt: 100 lines, 30 and 70 changed."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        repo = make_repo(Path(self._tmp.name) / "repo")
        base = "".join(f"line {n}\n" for n in range(1, 101))
        commit_file(repo, "a.txt", base, "first")
        (repo / "a.txt").write_text(base.replace("line 30\n", "THIRTY\n")
                                    .replace("line 70\n", "SEVENTY\n"))
        self.ctx = make_panel_context(self)
        self.actions = self.ctx.actions
        self.session = self.ctx.session
        self.addCleanup(self.session.shutdown)
        self.session.open(repo)
        wait_idle(self.session)
        self.panel = DiffPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.panel.resize(700, 300)
        self.panel.show()
        self.ctx.selection.file = A
        self.settle()

    @classmethod
    def tearDownClass(cls):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def settle(self):
        wait_idle(self.session)
        QCoreApplication.processEvents()

    def whole(self, on=True):
        self.actions.whole_file_diff.setChecked(on)
        self.settle()

    def side_by_side(self, on=True):
        self.actions.side_by_side_diff.setChecked(on)
        self.settle()

    def row_of(self, view, text):
        return next(n for n, r in enumerate(view.rows) if r.text == text)

    def test_it_sits_between_the_text_and_the_scroll_bar_as_tall_as_the_view(self):
        view = self.panel.unified_view
        bar, viewport = view.overview, view.viewport()
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.sources, (view,))
        self.assertEqual(bar.geometry().left(), viewport.geometry().right() + 1)
        self.assertEqual(bar.geometry().top(), viewport.geometry().top())
        self.assertEqual(bar.height(), viewport.height())
        scroll = view.verticalScrollBar()
        self.assertEqual(bar.geometry().right() + 1, scroll.mapTo(view, QPoint(0, 0)).x())

    def test_marks_are_where_the_changed_rows_are_in_the_whole_file(self):
        self.whole()
        view = self.panel.unified_view
        bar = view.overview
        self.assertEqual(bar.runs()[1], len(view.rows))  # the rows shown, folds included
        removed, added = self.row_of(view, "line 30"), self.row_of(view, "THIRTY")
        marks = {(r.top(), is_added) for r, is_added in bar.mark_rects()}
        self.assertIn((bar.y_of(removed), False), marks)
        self.assertIn((bar.y_of(added), True), marks)
        seventy = self.row_of(view, "SEVENTY")
        self.assertIn((bar.y_of(seventy), True), marks)
        self.assertGreater(bar.y_of(seventy), bar.y_of(added) + bar.height() // 4)

    def test_a_fold_changes_what_it_maps(self):
        self.whole()
        view = self.panel.unified_view
        whole = len(view.rows)
        self.panel.fold_all()
        self.settle()
        self.assertLess(len(view.rows), whole)
        self.assertEqual(view.overview.runs()[1], len(view.rows))
        marks = {(r.top(), a) for r, a in view.overview.mark_rects()}
        self.assertIn((view.overview.y_of(self.row_of(view, "SEVENTY")), True), marks)

    def test_side_by_side_one_bar_on_the_right_marks_both_sides(self):
        self.whole()
        self.side_by_side()
        left, right = self.panel.side_views
        self.assertFalse(left.overview.isVisible())  # its scroll bar is hidden too
        self.assertEqual(left.viewportMargins().right(), 0)
        bar = right.overview
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.sources, (left, right))
        removed, added = self.row_of(left, "line 30"), self.row_of(right, "THIRTY")
        marks = {(r.top(), a) for r, a in bar.mark_rects()}
        self.assertIn((bar.y_of(removed), False), marks)
        self.assertIn((bar.y_of(added), True), marks)

    def test_the_outline_follows_scrolling(self):
        self.whole()
        view = self.panel.unified_view
        bar, scroll = view.overview, view.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 2)
        scroll.setValue(1)  # each value below moves it

        for value in (0, scroll.maximum() // 2, scroll.maximum()):
            with mock.patch.object(bar, "update") as update:
                scroll.setValue(value)

            update.assert_called()  # drawn again
            rect = bar.view_rect()
            self.assertEqual(rect.top(), bar.y_of(value))
            self.assertEqual(rect.bottom() + 1, min(bar.y_of(value + scroll.pageStep()), bar.height()))

    def test_a_click_scrolls_there_and_a_drag_scrolls_with_it(self):
        self.whole()
        view = self.panel.unified_view
        bar, scroll = view.overview, view.verticalScrollBar()
        seventy = self.row_of(view, "SEVENTY")
        y = bar.y_of(seventy) + 1
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=QPoint(7, y))
        self.assertEqual(scroll.value(), min(bar.row_at(y) - scroll.pageStep() // 2, scroll.maximum()))
        self.assertLessEqual(scroll.value(), seventy)
        self.assertLess(seventy, scroll.value() + scroll.pageStep())  # on screen
        QTest.mouseMove(bar, QPoint(7, 2))
        self.assertEqual(scroll.value(), 0)  # dragged back up to the top
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=QPoint(7, 2))
        QTest.mousePress(bar, Qt.MouseButton.RightButton, pos=QPoint(7, 2))
        QTest.mouseMove(bar, QPoint(7, y))
        self.assertEqual(scroll.value(), 0)  # the right button doesn't scroll
        QTest.mouseRelease(bar, Qt.MouseButton.RightButton, pos=QPoint(7, y))

    def test_a_new_context_count_reads_the_new_rows(self):
        view = self.panel.unified_view
        before = view.overview.runs()[1]
        self.panel.context_box.setValue(self.panel.context_box.value() + 5)
        self.settle()
        self.assertGreater(len(view.rows), before)
        self.assertEqual(view.overview.runs()[1], len(view.rows))
