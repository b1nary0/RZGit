"""A double-clicked word's other occurrences in the Diff panel (RZG-184, spec §5.4)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtTest import QTest

from rzgit.core.selection import FileSelection, FileSource
from rzgit.ui.panels import diff_occurrences
from rzgit.ui.panels.diff_occurrences import word_pattern
from rzgit.ui.panels.diff_panel import DiffPanel
from rzgit.ui.panels.diff_rows import RowKind, TextPos
from rzgit.ui.theme.app_theme import LIGHT_THEME
from tests.support import commit_file, make_panel_context, make_repo, qt_app, wait_idle

BASE = "count = 1\ncounter = count + 2\nprint(Count, count)\nend\n"
CHANGED = "count = 1\ncounter = count + 3\nprint(Count, count)\nend\n"
A = FileSelection("a.py", FileSource.WORKTREE)
B = FileSelection("b.py", FileSource.WORKTREE)


class WordPatternTests(unittest.TestCase):
    def test_whole_words_case_sensitive(self):
        pattern = word_pattern("count")
        self.assertEqual(pattern.findall("count counter recount Count count_x count."),
                         ["count", "count"])

    def test_only_one_word(self):
        for text in ("", " ", "(", "a b", "a.b"):
            with self.subTest(text):
                self.assertIsNone(word_pattern(text))

        self.assertIsNotNone(word_pattern("snake_case2"))


class DiffOccurrencesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.repo, "a.py", BASE, "first")
        commit_file(self.repo, "b.py", "count\n", "second")
        (self.repo / "a.py").write_text(CHANGED)
        (self.repo / "b.py").write_text("count\ncount = 2\n")
        self.ctx = make_panel_context(self)
        self.session = self.ctx.session
        self.session.open(self.repo)
        wait_idle(self.session)
        self.panel = DiffPanel(self.ctx)
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(self.panel.deleteLater)
        self.panel.resize(700, 300)
        self.panel.show()
        self.select(A)

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def select(self, file):
        self.ctx.selection.file = file
        wait_idle(self.session)
        QCoreApplication.processEvents()

    def row(self, view, text, kind=None):
        return next(n for n, r in enumerate(view.rows)
                    if r.text == text and (kind is None or r.kind is kind))

    def double_click(self, view, row, col):
        """A real double-click on the character at ``col`` of ``view.rows[row]``."""
        cursor = QTextCursor(view.document())
        cursor.setPosition(view.document().findBlockByNumber(row).position() + col)
        rect = view.cursorRect(cursor)
        point = QPoint(rect.right() + 2, rect.center().y())  # inside the character
        QTest.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QCoreApplication.processEvents()

    def spans(self, view):
        return {view.rows[n].text: found for n, found in view.occurrence_spans.items()}

    # ---- what lights up -----------------------------------------------------------

    def test_a_double_clicked_word_lights_up_its_whole_word_occurrences(self):
        view = self.panel.unified_view
        n = self.row(view, "count = 1")
        self.double_click(view, n, 1)
        self.assertEqual(self.panel.diff_occurrences.word, "count")
        self.assertEqual(self.spans(view), {
            "count = 1": ((0, 5),),
            "counter = count + 2": ((10, 15),),  # not "counter"
            "counter = count + 3": ((10, 15),),
            "print(Count, count)": ((13, 18),),  # not "Count"
        })
        marked = [view.rows[r].text for r in view.overview.occurrence_rows]
        self.assertEqual(marked, ["count = 1", "counter = count + 2", "counter = count + 3",
                                  "print(Count, count)"])

    def test_nothing_for_punctuation_or_a_drag(self):
        view = self.panel.unified_view
        n = self.row(view, "print(Count, count)")
        self.double_click(view, n, 5)  # "("
        self.assertEqual((self.panel.diff_occurrences.word, view.occurrence_spans), ("", {}))
        view.select_text(TextPos(n, 13), TextPos(n, 18))  # "count", selected otherwise
        QCoreApplication.processEvents()
        self.assertEqual(view.occurrence_spans, {})

    def test_side_by_side_both_sides_and_one_bar(self):
        self.ctx.actions.side_by_side_diff.setChecked(True)
        wait_idle(self.session)
        QCoreApplication.processEvents()
        left, right = self.panel.shown_views
        self.double_click(left, self.row(left, "counter = count + 2"), 12)
        self.assertEqual(self.spans(left)["counter = count + 2"], ((10, 15),))
        self.assertEqual(self.spans(right)["counter = count + 3"], ((10, 15),))
        self.assertFalse(left.overview.sources)
        self.assertEqual(right.overview.occurrence_rows,  # the rows line up
                         (self.row(right, "count = 1"), self.row(right, "counter = count + 3"),
                          self.row(right, "print(Count, count)")))

    def test_a_folded_occurrence_is_marked_at_its_fold_row(self):
        lines = "".join(f"pad {n}\n" for n in range(40))
        commit_file(self.repo, "a.py", BASE + lines + "count\n", "padded")
        (self.repo / "a.py").write_text(CHANGED + lines + "count\n")
        self.session.refresh()
        wait_idle(self.session)
        self.ctx.actions.whole_file_diff.setChecked(True)
        wait_idle(self.session)
        self.panel.fold_all()
        QCoreApplication.processEvents()
        view = self.panel.unified_view
        fold = next(n for n, r in enumerate(view.rows) if r.kind is RowKind.FOLD)
        self.double_click(view, self.row(view, "count = 1"), 1)
        self.assertIn(fold, view.overview.occurrence_rows)
        self.assertNotIn(fold, view.occurrence_spans)  # filled once unfolded

    # ---- how long -----------------------------------------------------------------

    def test_they_go_when_the_selection_changes(self):
        view = self.panel.unified_view
        n = self.row(view, "count = 1")
        self.double_click(view, n, 1)
        self.assertTrue(view.occurrence_spans)
        view.select_text(TextPos(n, 0), TextPos(n, 3))
        QCoreApplication.processEvents()
        self.assertEqual((self.panel.diff_occurrences.word, view.occurrence_spans), ("", {}))
        self.assertEqual(view.overview.occurrence_rows, ())

    def test_they_go_with_a_click_elsewhere(self):
        view = self.panel.unified_view
        self.double_click(view, self.row(view, "count = 1"), 1)
        cursor = QTextCursor(view.document())
        cursor.setPosition(view.document().findBlockByNumber(self.row(view, "end")).position())
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                         pos=view.cursorRect(cursor).center())
        QCoreApplication.processEvents()
        self.assertEqual(view.occurrence_spans, {})

    def test_another_file_takes_them_away(self):
        view = self.panel.unified_view
        self.double_click(view, self.row(view, "count = 1"), 1)
        self.select(B)
        self.assertEqual((self.panel.diff_occurrences.word, view.occurrence_spans), ("", {}))

    def test_the_same_rows_shown_again_keep_them(self):
        view = self.panel.unified_view
        self.double_click(view, self.row(view, "count = 1"), 1)
        before = dict(view.occurrence_spans)
        view.set_rows(view.rows, keep_scroll=True)  # as a refresh with the same text
        self.panel.diff_occurrences.rows_changed()
        self.assertEqual(dict(view.occurrence_spans), before)
        self.assertEqual(self.panel.diff_occurrences.word, "count")

    # ---- limits and painting --------------------------------------------------------

    def test_at_most_max_matches(self):
        view = self.panel.unified_view

        with mock.patch.object(diff_occurrences, "MAX_MATCHES", 2):
            self.double_click(view, self.row(view, "count = 1"), 1)

        self.assertEqual(sum(len(found) for found in view.occurrence_spans.values()), 2)

    def test_finds_matches_paint_over_them(self):
        view = self.panel.unified_view
        n = self.row(view, "end")
        colours = self.ctx.theme.current.colors
        view.set_occurrence_spans({n: ((0, 3),)})
        view.set_find_spans({n: ((1, 2),)})
        QCoreApplication.processEvents()
        image = view.viewport().grab().toImage()
        rects = view.span_rects(n, ((0, 1), (1, 2)), 0, 0)
        block = view.blockBoundingGeometry(view.document().findBlockByNumber(n))
        y = int(block.translated(view.contentOffset()).top() + 1)

        def at(rect):
            return image.pixelColor(int(rect.left()) + 1, y).name()

        self.assertEqual(at(rects[0]), QColor(colours.diff_occurrence).name())
        self.assertEqual(at(rects[1]), QColor(colours.diff_find_match).name())


class OverviewMarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        # Last: the views go now, not as the interpreter exits.
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def test_marks_span_the_width_and_merge_when_they_meet(self):
        from rzgit.ui.panels.diff_rows import DiffRow
        from rzgit.ui.panels.diff_view import DiffView, Numbers

        view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(LIGHT_THEME)  # as the panel does: painting reads it
        view.resize(300, 400)
        view.set_overview_sources((view,))
        view.set_rows([DiffRow(RowKind.CONTEXT, f"line {n}", n, n) for n in range(1000)])
        view.show()
        QCoreApplication.processEvents()
        bar = view.overview
        bar.set_occurrence_rows([500, 3, 4, 3])
        self.assertEqual(bar.occurrence_rows, (3, 4, 500))
        rects = bar.occurrence_rects()
        self.assertEqual(len(rects), 2)  # rows 3 and 4 meet at this scale
        self.assertTrue(all(r.left() == 0 and r.width() == bar.width() for r in rects))
        self.assertTrue(all(r.height() >= 2 for r in rects))
        bar.set_occurrence_rows(())
        self.assertEqual(bar.occurrence_rects(), [])

    def test_a_ticks_row_mark_still_shows_around_it(self):
        """A short diff keeps its rows' height: each tick is thin, in its row's middle."""
        from rzgit.ui.panels.diff_rows import DiffRow
        from rzgit.ui.panels.diff_view import DiffView, Numbers

        view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(LIGHT_THEME)  # as the panel does: painting reads it
        view.resize(300, 400)
        view.set_overview_sources((view,))
        view.set_rows([DiffRow(RowKind.ADDED, f"line {n}", None, n) for n in range(5)])
        view.show()
        QCoreApplication.processEvents()
        bar = view.overview
        bar.set_occurrence_rows([1, 2])
        ticks = bar.occurrence_rects()
        self.assertEqual(len(ticks), 2)  # neighbours, still apart
        [mark] = [rect for rect, _added in bar.mark_rects()]

        for row, tick in zip((1, 2), ticks):
            self.assertEqual(tick.height(), 2)
            self.assertGreater(tick.top(), bar.y_of(row))
            self.assertLess(tick.bottom(), bar.y_of(row + 1))
            self.assertTrue(mark.contains(tick.left() + mark.left(), tick.top() - 1))

    def test_new_rows_drop_the_old_rows_occurrences(self):
        """They're the old rows' places: a view's new rows start with none."""
        from rzgit.ui.panels.diff_rows import DiffRow
        from rzgit.ui.panels.diff_view import DiffView, Numbers

        view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(LIGHT_THEME)  # as the panel does: painting reads it
        view.set_rows([DiffRow(RowKind.CONTEXT, "count", 1, 1)])
        view.set_occurrence_spans({0: ((0, 5),)})
        view.set_rows([DiffRow(RowKind.CONTEXT, "other", 1, 1)])
        self.assertEqual(view.occurrence_spans, {})


if __name__ == "__main__":
    unittest.main()
