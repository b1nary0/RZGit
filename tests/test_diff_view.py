import dataclasses
import unittest
from unittest import mock

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from rzgit.ui.panels import diff_rows
from rzgit.ui.panels.diff_rows import NO_NEWLINE, DiffRow, RowKind, TextPos
from rzgit.ui.panels.diff_gutter import MARKS
from rzgit.ui.panels import diff_view
from rzgit.ui.panels.diff_view import DiffView, Numbers
from rzgit.ui.panels.syntax_colours import lexer_for
from rzgit.ui.theme.app_theme import DARK_THEME, LIGHT_THEME
from tests.support import linked_rows, near, qt_app

LINKED = linked_rows()  # one tuple, so tests can check a row by identity

UNIFIED = (
    DiffRow(RowKind.HUNK, "@@ -1,3 +1,3 @@"),
    DiffRow(RowKind.CONTEXT, "same", 1, 1),
    DiffRow(RowKind.REMOVED, "old", 2, None),
    DiffRow(RowKind.ADDED, "new", None, 2),
    DiffRow(RowKind.FILLER),
    DiffRow(RowKind.NOTE, NO_NEWLINE),
)


class DiffViewMarkTests(unittest.TestCase):
    """+ and − in the gutter (RZG-34, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def make_view(self, numbers=Numbers.BOTH, rows=UNIFIED, theme=LIGHT_THEME):
        view = DiffView(numbers)
        self.addCleanup(view.deleteLater)
        view.set_theme(theme)
        view.resize(400, 200)
        view.set_rows(rows)
        view.show()
        QApplication.processEvents()
        return view

    def painted_marks(self, view, theme=LIGHT_THEME):
        """Per row: "+" or "−" if the mark column holds that mark's colour, else ""."""
        gutter = view.gutter.grab().toImage()
        left = view.gutter.marks_left()
        width = view.gutter.mark_width()
        colours = {MARKS[RowKind.ADDED]: QColor(theme.status.added),
                   MARKS[RowKind.REMOVED]: QColor(theme.status.deleted)}
        found = []

        for _n, _row, top, height in view.visible_rows(view.viewport().rect()):
            seen = ""

            for mark, colour in colours.items():
                if any(near(gutter.pixelColor(x, y), colour)
                       for x in range(left, left + width)
                       for y in range(int(top), int(top + height))):
                    seen += mark

            found.append(seen)

        return found

    def test_added_and_removed_rows_are_marked(self):
        view = self.make_view()
        self.assertEqual(self.painted_marks(view), ["", "", "−", "+", "", ""])

    def test_side_by_side_each_side_has_its_own_mark(self):
        left = self.make_view(Numbers.OLD, (UNIFIED[0], UNIFIED[2], DiffRow(RowKind.FILLER)))
        right = self.make_view(Numbers.NEW, (UNIFIED[0], DiffRow(RowKind.FILLER), UNIFIED[3]))
        self.assertEqual(self.painted_marks(left), ["", "−", ""])
        self.assertEqual(self.painted_marks(right), ["", "", "+"])

    def test_the_marks_follow_the_theme(self):
        view = self.make_view()
        view.set_theme(DARK_THEME)
        QApplication.processEvents()
        self.assertEqual(self.painted_marks(view, DARK_THEME), ["", "", "−", "+", "", ""])

    def test_copied_lines_have_no_marks(self):
        view = self.make_view(rows=LINKED)
        QTest.keyClick(view, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(view, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(QApplication.clipboard().text(), "same\nold\nnew\nmore")

    def test_the_gutter_makes_room_for_the_marks(self):
        view = self.make_view()
        numbers = view.gutter.column_width() * 2
        self.assertGreaterEqual(view.gutter_width(), numbers + view.gutter.mark_width())
        self.assertEqual(view.viewportMargins().left(), view.gutter_width())


class DiffViewLinkTests(unittest.TestCase):
    """Hunk links and the lines a selection covers (RZG-23, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.view = DiffView(Numbers.BOTH)
        self.addCleanup(self.view.deleteLater)
        self.view.set_theme(LIGHT_THEME)
        self.view.resize(500, 200)
        self.view.set_rows(LINKED)
        self.view.show()
        QApplication.processEvents()

    def rows(self):
        return [(row, top, height)
                for _n, row, top, height in self.view.visible_rows(self.view.viewport().rect())]

    def link_centre(self, index):
        _row, top, height = self.rows()[index]
        return self.view._link_rect(top, height).center()

    def test_the_link_is_painted_on_hunk_headers_only(self):
        self.view.set_hunk_link("Stage Hunk")
        QApplication.processEvents()
        image = self.view.viewport().grab().toImage()
        accent = QColor(LIGHT_THEME.colors.accent)

        for index, (row, top, height) in enumerate(self.rows()):
            rect = self.view._link_rect(top, height)
            painted = any(near(image.pixelColor(x, y), accent, 30)
                          for x in range(rect.left(), rect.right())
                          for y in range(rect.top(), rect.bottom()))
            self.assertEqual(painted, row.kind is RowKind.HUNK, index)

    def test_clicking_a_link_sends_its_hunk(self):
        self.view.set_hunk_link("Stage Hunk")
        clicked = []
        self.view.hunk_clicked.connect(clicked.append)
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=self.link_centre(4))
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=self.link_centre(0))
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=self.link_centre(2))
        self.assertEqual(clicked, [1, 0])  # a line's row has no link

    def test_no_link_text_no_link(self):
        self.view.set_hunk_link("", "Renamed")
        self.assertIsNone(self.view.link_at(self.link_centre(0)))

    def test_the_selection_gives_its_changed_lines(self):
        self.view.selection.set_rows(range(1, 6))  # the context line and header aren't taken
        self.assertEqual(self.view.selected_lines(), {(0, 1), (0, 2), (1, 0)})
        self.view.selection.clear()
        self.assertEqual(self.view.selected_lines(), frozenset())

    def test_row_at(self):
        _row, top, height = self.rows()[3]
        self.assertIs(self.view.row_at(QPoint(20, int(top + height / 2))), LINKED[3])


WORDS = (
    DiffRow(RowKind.HUNK, "@@ -1,3 +1,3 @@"),
    DiffRow(RowKind.REMOVED, "count = total + 1", 1, None),
    DiffRow(RowKind.REMOVED, "\tx = old", 2, None),
    DiffRow(RowKind.ADDED, "count = total + 2", None, 1),
    DiffRow(RowKind.ADDED, "\tx = new", None, 2),
    DiffRow(RowKind.CONTEXT, "same", 3, 3),
)
WORD_PARTNERS = {1: WORDS[3].text, 3: WORDS[1].text, 2: WORDS[4].text, 4: WORDS[2].text}


class DiffViewWordTests(unittest.TestCase):
    """Changed words are filled in the word colours (RZG-22, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def make_view(self, rows=WORDS, partners=WORD_PARTNERS, theme=LIGHT_THEME):
        view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(theme)
        view.resize(500, 200)
        view.set_rows(rows, partners=partners)
        view.show()
        QApplication.processEvents()
        return view

    def row_geometry(self, view, n):
        for m, _row, top, height in view.visible_rows(view.viewport().rect()):
            if m == n:
                return top, height

        raise AssertionError(n)

    def test_a_pair_is_compared_once_in_one_view_or_two(self):
        """RZG-166: each row of a pair ran the matcher, in each view showing it."""
        diff_rows.word_spans.cache_clear()

        with mock.patch.object(diff_rows, "SequenceMatcher",
                               wraps=diff_rows.SequenceMatcher) as matcher:
            view = self.make_view()
            spans = [view.word_spans_of(n) for n in (1, 2, 3, 4)]
            other = self.make_view()  # as the other side of side by side would
            again = [other.word_spans_of(n) for n in (1, 2, 3, 4)]

        self.assertEqual(matcher.call_count, 2)  # two pairs
        self.assertEqual(spans, again)
        self.assertTrue(all(spans))

    def test_the_rects_cover_the_changed_word_only(self):
        view = self.make_view()
        top, height = self.row_geometry(view, 1)
        [rect] = view.word_rects(1, top, height)
        cursor = view.textCursor()
        block = view.document().findBlockByNumber(1)
        cursor.setPosition(block.position() + 16)  # before "1"
        self.assertAlmostEqual(rect.left(), view.cursorRect(cursor).left(), delta=1)
        self.assertAlmostEqual(rect.width(), view.fontMetrics().horizontalAdvance("1"), delta=1)
        self.assertEqual((rect.top(), rect.height()), (top, height))

    def test_a_tab_before_the_word_is_allowed_for(self):
        view = self.make_view()
        top, height = self.row_geometry(view, 2)
        [rect] = view.word_rects(2, top, height)
        cursor = view.textCursor()
        cursor.setPosition(view.document().findBlockByNumber(2).position() + 5)  # before "old"
        self.assertAlmostEqual(rect.left(), view.cursorRect(cursor).left(), delta=1)

    def test_the_word_colours_are_painted(self):
        for theme in (LIGHT_THEME, DARK_THEME):
            view = self.make_view(theme=theme)
            image = view.viewport().grab().toImage()

            for n, token in ((1, theme.colors.diff_removed_word),
                             (3, theme.colors.diff_added_word)):
                top, height = self.row_geometry(view, n)
                [rect] = view.word_rects(n, top, height)
                inside = image.pixelColor(int(rect.left()) + 1, int(top + 1))
                outside = image.pixelColor(int(rect.left()) - 20, int(top + 1))
                self.assertTrue(near(inside, QColor(token), 10), (theme.name, n))
                self.assertFalse(near(outside, QColor(token), 10), (theme.name, n))

    def test_selected_rows_keep_their_word_colour(self):
        view = self.make_view()
        view.selection.set_rows([1])
        QApplication.processEvents()
        image = view.viewport().grab().toImage()
        top, height = self.row_geometry(view, 1)
        [rect] = view.word_rects(1, top, height)
        self.assertTrue(near(image.pixelColor(int(rect.left()) + 1, int(top + 2)),
                             QColor(LIGHT_THEME.colors.diff_removed_word), 10))

    def test_unpaired_and_unlike_rows_have_no_words(self):
        view = self.make_view(partners={1: "nothing at all alike here"})
        self.assertEqual(view.word_spans_of(1), ())  # too little in common
        self.assertEqual(view.word_spans_of(3), ())  # no partner
        self.assertEqual(view.word_spans_of(5), ())  # context

    def test_spans_are_worked_out_once_per_set_rows(self):
        view = self.make_view()
        self.assertEqual(view.word_spans_of(1), ((16, 17),))
        self.assertIn(1, view._spans)
        view.set_rows(WORDS)
        self.assertEqual(view._spans, {})
        self.assertEqual(view.word_spans_of(1), ())  # no partners now

    def test_characters_outside_the_bmp_count_twice_for_qt(self):
        rows = (DiffRow(RowKind.REMOVED, "😀 a = 1", 1, None),
                DiffRow(RowKind.ADDED, "😀 a = 2", None, 1))
        view = self.make_view(rows, {0: rows[1].text, 1: rows[0].text})
        top, height = self.row_geometry(view, 0)
        [rect] = view.word_rects(0, top, height)
        cursor = view.textCursor()
        cursor.setPosition(len("😀 a = ".encode("utf-16-le")) // 2)
        self.assertAlmostEqual(rect.left(), view.cursorRect(cursor).left(), delta=1)


WORDS = (
    DiffRow(RowKind.HUNK, "@@ -1,3 +1,3 @@", hunk=0),
    DiffRow(RowKind.CONTEXT, "alpha beta gamma", 1, 1, hunk=0, line=0),
    DiffRow(RowKind.REMOVED, "old line", 2, None, hunk=0, line=1),
    DiffRow(RowKind.ADDED, "new line", None, 2, hunk=0, line=2),
    DiffRow(RowKind.FOLD, "⋯ 2 unchanged lines", fold=(3, 3), hidden=(
        DiffRow(RowKind.CONTEXT, "hidden 1", 3, 3), DiffRow(RowKind.CONTEXT, "hidden 2", 4, 4))),
    DiffRow(RowKind.CONTEXT, "after", 5, 5, hunk=0, line=3),
    DiffRow(RowKind.ADDED, "x\U0001F600y", None, 6, hunk=0, line=4),
)
LEFT = Qt.MouseButton.LeftButton
RIGHT = Qt.MouseButton.RightButton
NONE = Qt.KeyboardModifier.NoModifier
CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier


class DiffViewTextSelectionTests(unittest.TestCase):
    """Selecting and copying text (RZG-73, spec §5.4 "Text selection")."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        view = self.view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(LIGHT_THEME)
        view.resize(500, 220)
        view.set_rows(WORDS)
        view.set_line_buttons("Stage")
        view.show()
        QApplication.processEvents()

    def point(self, row, col):
        view = self.view
        block = view.document().findBlockByNumber(row)
        geometry = view.blockBoundingGeometry(block).translated(view.contentOffset())
        x = geometry.left() + block.layout().lineAt(0).cursorToX(col)[0]
        return QPoint(round(x), int(geometry.center().y()))

    def send(self, kind, pos, modifiers=NONE, button=LEFT, widget=None):
        widget = widget or self.view.viewport()
        buttons = Qt.MouseButton.NoButton if kind is QEvent.Type.MouseButtonRelease else button
        event = QMouseEvent(kind, QPointF(pos), QPointF(widget.mapToGlobal(pos)), button,
                            buttons, modifiers)
        QApplication.sendEvent(widget, event)
        QApplication.processEvents()

    def click(self, pos, modifiers=NONE, button=LEFT, widget=None):
        self.send(QEvent.Type.MouseButtonPress, pos, modifiers, button, widget)
        self.send(QEvent.Type.MouseButtonRelease, pos, modifiers, button, widget)

    def drag(self, a, b, modifiers=NONE):
        self.send(QEvent.Type.MouseButtonPress, a, modifiers)
        self.send(QEvent.Type.MouseMove, b, modifiers)
        self.send(QEvent.Type.MouseButtonRelease, b, modifiers)

    def selected(self):
        return self.view.copied_text() if self.view.text_range() else None

    # ---- the pointer -------------------------------------------------------------

    def test_a_drag_selects_characters_and_copy_is_code_only(self):
        self.drag(self.point(2, 4), self.point(5, 2))
        self.assertEqual(self.view.text_range(), (TextPos(2, 4), TextPos(5, 2)))
        self.assertEqual(self.selected(), "line\nnew line\nhidden 1\nhidden 2\naf")
        QTest.keyClick(self.view, Qt.Key.Key_C, CTRL)
        self.assertEqual(QApplication.clipboard().text(), "line\nnew line\nhidden 1\nhidden 2\naf")

    def test_a_double_click_selects_a_word_and_a_triple_click_the_line(self):
        pos = self.point(1, 7)
        self.click(pos)
        self.send(QEvent.Type.MouseButtonDblClick, pos)
        self.send(QEvent.Type.MouseButtonRelease, pos)
        self.assertEqual(self.selected(), "beta")
        self.click(pos)  # the third click
        self.assertEqual(self.selected(), "alpha beta gamma\n")

    def test_ctrl_drag_selects_word_by_word(self):
        self.send(QEvent.Type.MouseButtonPress, self.point(1, 7), CTRL)
        self.assertEqual(self.selected(), "beta")
        self.send(QEvent.Type.MouseMove, self.point(1, 12), CTRL)
        self.assertEqual(self.selected(), "beta gamma")
        self.send(QEvent.Type.MouseMove, self.point(1, 2), CTRL)
        self.assertEqual(self.selected(), "alpha beta")
        self.send(QEvent.Type.MouseButtonRelease, self.point(1, 2), CTRL)
        self.assertEqual(self.selected(), "alpha beta")

    def test_shift_click_extends(self):
        self.click(self.point(2, 0))
        self.click(self.point(3, 3), SHIFT)
        self.assertEqual(self.selected(), "old line\nnew")

    def test_a_press_inside_the_selection_starts_afresh(self):
        self.drag(self.point(1, 0), self.point(1, 16))
        self.drag(self.point(1, 6), self.point(1, 10))
        self.assertEqual(self.selected(), "beta")

    def test_one_selection_at_a_time(self):
        view = self.view
        self.drag(self.point(2, 0), self.point(3, 3))
        gutter_y = self.point(2, 0).y()
        self.click(QPoint(view.gutter.width() - 4, gutter_y), widget=view.gutter)
        self.assertEqual(sorted(view.selection.rows), [2])
        self.assertIsNone(view.text_range())  # the gutter cleared the text
        self.click(self.point(1, 2))
        self.assertEqual(view.selection.rows, frozenset())  # the text cleared the lines
        self.drag(self.point(1, 0), self.point(1, 5))
        view.selection.set_rows([3])  # as go_to does
        self.assertIsNone(view.text_range())
        view.select_text(TextPos(1, 0), TextPos(1, 5))  # as find will
        self.assertEqual(view.selection.rows, frozenset())
        view.selection.set_rows([3])
        view.setFocus()
        QTest.keyClick(view, Qt.Key.Key_Right, SHIFT)  # from the keyboard too
        self.assertEqual(view.selection.rows, frozenset())
        self.click(QPoint(view.gutter.width() - 4, self.point(1, 0).y()), widget=view.gutter)
        self.assertIsNone(view.text_range())  # a gutter click on a context line too

    def test_a_right_click_keeps_a_selection_or_moves_the_caret(self):
        self.drag(self.point(1, 0), self.point(1, 5))
        self.click(self.point(3, 2), button=RIGHT)
        self.assertEqual(self.selected(), "alpha")
        QTest.keyClick(self.view, Qt.Key.Key_Escape)
        self.click(self.point(3, 2), button=RIGHT)
        self.assertEqual(self.view.text_cursor(), TextPos(3, 2))
        self.assertIsNone(self.view.text_range())

    def test_a_fold_row_still_unfolds_with_a_click(self):
        clicked = []
        self.view.fold_clicked.connect(clicked.append)
        self.click(self.point(4, 3))
        self.assertEqual(clicked, [(3, 3)])
        self.assertIsNone(self.view.text_range())

    # ---- keys ----------------------------------------------------------------------

    def test_keys_move_extend_select_all_and_clear(self):
        view = self.view
        view.setFocus()
        self.click(self.point(2, 0))
        QTest.keyClick(view, Qt.Key.Key_Right, SHIFT)
        QTest.keyClick(view, Qt.Key.Key_Right, SHIFT)
        QTest.keyClick(view, Qt.Key.Key_Down, SHIFT)
        self.assertEqual(self.selected(), "old line\nne")
        QTest.keyClick(view, Qt.Key.Key_Escape)
        self.assertIsNone(view.text_range())
        QTest.keyClick(view, Qt.Key.Key_Down)
        self.assertEqual(view.text_cursor().row, 4)
        QTest.keyClick(view, Qt.Key.Key_A, CTRL)
        self.assertEqual(self.selected(),
                         "alpha beta gamma\nold line\nnew line\nhidden 1\nhidden 2\nafter\nx\U0001F600y")

    def test_with_no_text_selected_copy_copies_the_selected_lines(self):
        self.view.selection.set_rows([2, 3])
        QTest.keyClick(self.view, Qt.Key.Key_C, CTRL)
        self.assertEqual(QApplication.clipboard().text(), "old line\nnew line")

    # ---- the API -------------------------------------------------------------------

    def test_select_text_and_the_cursor(self):
        view = self.view
        view.select_text(TextPos(1, 6), TextPos(1, 10))
        self.assertEqual(view.text_range(), (TextPos(1, 6), TextPos(1, 10)))
        self.assertEqual(view.text_cursor(), TextPos(1, 10))
        view.select_text(TextPos(6, 2), TextPos(6, 3))  # columns are characters
        self.assertEqual(view.copied_text(), "y")
        self.assertEqual(view.text_cursor(), TextPos(6, 3))
        view.select_text(TextPos(1, 5), TextPos(1, 5))
        self.assertIsNone(view.text_range())

    def test_selected_lines_come_from_the_text_when_no_line_is(self):
        view = self.view
        view.select_text(TextPos(1, 3), TextPos(3, 0))  # ends at the start of "new line"
        self.assertEqual(view.selected_lines(), {(0, 1)})
        view.select_text(TextPos(1, 3), TextPos(3, 1))
        self.assertEqual(view.selected_lines(), {(0, 1), (0, 2)})
        view.selection.set_rows([6])
        self.assertEqual(view.selected_lines(), {(0, 4)})

    def test_the_same_rows_again_keep_it_and_others_clear_it(self):
        view = self.view
        view.select_text(TextPos(1, 0), TextPos(2, 3))
        view.set_rows(WORDS, keep_scroll=True)
        self.assertEqual(view.text_range(), (TextPos(1, 0), TextPos(2, 3)))
        view.set_rows(WORDS)
        self.assertIsNone(view.text_range())

    # ---- how it looks --------------------------------------------------------------

    def test_a_fold_row_inside_the_selection_is_filled(self):
        view = self.view
        y = self.point(4, 0).y()
        x = view.viewport().width() - 2

        def colour():
            QApplication.processEvents()
            return view.viewport().grab().toImage().pixelColor(x, y)

        hunk, selected = QColor(LIGHT_THEME.colors.diff_hunk_bg), QColor(
            LIGHT_THEME.colors.text_selection)
        self.assertTrue(near(colour(), hunk, 6))
        view.select_text(TextPos(3, 2), TextPos(5, 1))
        self.assertTrue(near(colour(), selected, 6))
        view.select_text(TextPos(3, 2), TextPos(4, 0))  # ends at its start: not in it
        self.assertTrue(near(colour(), hunk, 6))


class DiffViewRenderTests(unittest.TestCase):
    """What set_rows works out from the rows alone (RZG-163)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def width_for(self, rows):
        view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(LIGHT_THEME)
        view.set_rows(rows)
        return view.gutter_width()

    def test_the_gutter_fits_the_largest_old_or_new_number(self):
        C, R, A = RowKind.CONTEXT, RowKind.REMOVED, RowKind.ADDED
        two, three = self.width_for((DiffRow(C, "x", 10, 10),)), \
            self.width_for((DiffRow(C, "x", 100, 100),))
        self.assertLess(two, three)
        # The new numbers end higher: the last row has no old number.
        self.assertEqual(self.width_for((DiffRow(C, "a", 99, 99), DiffRow(A, "b", None, 100))),
                         three)
        # The old numbers end higher, above the last new number.
        self.assertEqual(self.width_for((DiffRow(C, "a", 98, 98), DiffRow(R, "b", 99, None),
                                         DiffRow(R, "c", 100, None), DiffRow(A, "d", None, 99))),
                         three)

    def test_hunk_headers_and_notes_have_their_colour_and_the_rest_don_t(self):
        view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(LIGHT_THEME)
        view.set_rows(UNIFIED)
        hunk = QColor(LIGHT_THEME.colors.diff_hunk_text)
        doc = view.document()
        colours = [doc.findBlockByNumber(n).begin().fragment().charFormat().foreground().color()
                   for n in range(len(UNIFIED))]
        self.assertEqual(colours[0], hunk)  # the first row: a hunk header
        self.assertNotEqual(colours[1], hunk)
        self.assertEqual(colours[-1], QColor(LIGHT_THEME.colors.text_muted))  # the note

    def blocks(self, view):
        """Each block's text and its first character's colour."""
        doc = view.document()
        return [(b.text(), b.begin().fragment().charFormat().foreground().color().name())
                for b in (doc.findBlockByNumber(n) for n in range(doc.blockCount()))]

    def test_new_rows_sharing_the_ends_replace_only_the_blocks_between(self):
        C, H, N = RowKind.CONTEXT, RowKind.HUNK, RowKind.NOTE
        rows = [DiffRow(H, "@@ 1"), *(DiffRow(C, f"line {n}", n, n) for n in range(1, 9)),
                DiffRow(N, "note")]
        fold = DiffRow(RowKind.FOLD, "⋯ 3 unchanged lines")
        cases = {
            "fold in the middle": [*rows[:3], fold, *rows[6:]],
            "fold at the start": [fold, *rows[3:]],
            "fold at the end": [*rows[:7], fold],
            "insert at the start": [DiffRow(H, "@@ 0"), *rows],
            "insert at the end": [*rows, DiffRow(C, "more", 9, 9)],
            "a repeat at the end": [*rows, rows[-1]],  # the kept ends mustn't overlap
            "delete at the start": rows[2:],
            "delete in the middle": [*rows[:4], *rows[5:]],
            "delete at the end": rows[:-2],
            "the same text, a new kind": [DiffRow(C, "@@ 1", 1, 1), *rows[1:]],
            "a new diff, one line changed": [*(dataclasses.replace(r) for r in rows[:4]),
                                             DiffRow(C, "edited", 4, 4),
                                             *(dataclasses.replace(r) for r in rows[5:])],
            "all new": [DiffRow(C, "other", 1, 1)],
            "none": [],
        }
        fresh = DiffView(Numbers.BOTH)
        self.addCleanup(fresh.deleteLater)
        fresh.set_theme(LIGHT_THEME)

        for name, new in cases.items():
            with self.subTest(name):
                view = DiffView(Numbers.BOTH)
                self.addCleanup(view.deleteLater)
                view.set_theme(LIGHT_THEME)
                view.set_rows(rows)
                full = name in ("all new", "none")

                texts = []

                def set_text(view, text, texts=texts):
                    texts.append(text)
                    QPlainTextEdit.setPlainText(view, text)

                with mock.patch.object(DiffView, "setPlainText", set_text):
                    view.set_rows(new, keep_scroll=True)

                self.assertEqual(bool(texts), full)
                fresh.set_rows(())
                fresh.set_rows(new)
                self.assertEqual(self.blocks(view), self.blocks(fresh))
                self.assertEqual(view.rows, tuple(new))

    def test_rows_shown_afresh_start_at_the_top_even_when_their_ends_are_kept(self):
        rows = [DiffRow(RowKind.CONTEXT, f"line {n}", n, n) for n in range(1, 301)]
        view = DiffView(Numbers.BOTH)
        self.addCleanup(view.deleteLater)
        view.set_theme(LIGHT_THEME)
        view.resize(300, 200)
        view.show()
        view.set_rows(rows)
        view.verticalScrollBar().setValue(100)
        rows[150] = DiffRow(RowKind.CONTEXT, "changed", 151, 151)
        view.set_rows(rows, keep_scroll=True)
        self.assertEqual(view.verticalScrollBar().value(), 100)
        rows[150] = DiffRow(RowKind.CONTEXT, "changed again", 151, 151)
        view.set_rows(rows)
        self.assertEqual(view.verticalScrollBar().value(), 0)


class DiffViewSyntaxTests(unittest.TestCase):
    """Code coloured by its language (RZG-108)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.view = DiffView(Numbers.BOTH)
        self.addCleanup(self.view.deleteLater)
        self.view.set_theme(LIGHT_THEME)
        self.view.resize(600, 300)
        self.view.show()
        self.python = lexer_for("a.py")

    def show(self, rows, lexer="python"):
        self.view.set_syntax(self.python if lexer == "python" else lexer)
        self.view.set_rows(rows)
        self.paint()

    def paint(self):
        self.view.viewport().repaint()
        QApplication.processEvents()

    def colours(self, n):
        """Row ``n``'s block's formats: (start, length, colour)."""
        layout = self.view.document().findBlockByNumber(n).layout()
        return [(r.start, r.length, r.format.foreground().color().name()) for r in layout.formats()]

    def rows(self, count):
        return [DiffRow(RowKind.ADDED, f"def f{n}(x): return x + {n}", None, n + 1)
                for n in range(count)]

    def test_rows_on_screen_get_the_theme_s_colours(self):
        self.show([DiffRow(RowKind.HUNK, "@@ -0,0 +1 @@"),
                   DiffRow(RowKind.ADDED, "def run(): return 1  # one", None, 1)])
        c = LIGHT_THEME.colors
        self.assertEqual(self.colours(1), [(0, 3, c.syntax_keyword), (4, 3, c.syntax_name),
                                           (11, 6, c.syntax_keyword), (18, 1, c.syntax_number),
                                           (21, 5, c.syntax_comment)])
        self.assertEqual(self.colours(0), [])  # a header keeps its own colour
        self.assertEqual(self.view.syntax_spans(0), ())

    def test_a_diff_of_up_to_so_many_rows_is_coloured_in_its_first_paint(self):
        QApplication.processEvents()  # shown: a repaint paints
        self.view.set_syntax(self.python)
        self.view.set_rows(self.rows(diff_view.SYNTAX_DEFER_ROWS))
        self.view.viewport().repaint()  # one paint, no events
        self.assertTrue(self.colours(0))

    def test_a_longer_one_shows_plain_first_and_is_coloured_a_frame_later(self):
        QApplication.processEvents()  # shown: a repaint paints
        self.view.set_syntax(self.python)
        self.view.set_rows(self.rows(diff_view.SYNTAX_DEFER_ROWS + 1))
        self.view.viewport().repaint()
        self.assertTrue(self.view._lex_timer.isActive())  # painted, plain: colours to come
        self.assertEqual(self.colours(0), [])
        self.settle(0)
        self.assertTrue(self.colours(0))

    def test_only_the_rows_on_screen_are_coloured(self):
        self.show(self.rows(3000))
        self.settle(0)
        self.assertTrue(self.colours(0))
        self.assertEqual(self.colours(2500), [])
        self.assertIsNone(self.view.syntax_spans(2500))  # not even lexed
        self.view.verticalScrollBar().setValue(2490)
        self.paint()  # lexes towards it for a budget's time, then the timer goes on
        self.settle(2500)
        self.assertTrue(self.colours(2500))
        self.assertEqual(self.colours(1000), [])  # lexed on the way, but never on screen

    def settle(self, n):
        for _ in range(500):
            QApplication.processEvents()

            if self.colours(n):
                return

    def test_lexing_past_its_budget_carries_on_in_later_paints(self):
        with mock.patch.object(diff_view, "SYNTAX_BUDGET", 0):
            self.view.set_syntax(self.python)
            self.view.set_rows(self.rows(400))
            self.view.viewport().repaint()  # one paint, no events: the timer's are still to come
            last = self.view.visible_rows(self.view.viewport().rect())
            bottom = max(n for n, *_rest in last)
            self.assertEqual(self.colours(bottom), [])  # stopped at once: the timer goes on
            self.settle(bottom)

        self.assertTrue(self.colours(bottom))

    def test_plain_without_a_lexer_and_turning_it_off_takes_the_colours_off(self):
        self.show(self.rows(5), lexer=None)
        self.assertEqual(self.colours(0), [])
        self.view.set_syntax(self.python)
        self.paint()
        self.assertTrue(self.colours(0))
        self.view.set_syntax(None)
        self.assertEqual(self.colours(0), [])

    def test_a_new_theme_paints_them_again_in_its_colours(self):
        self.show(self.rows(3))
        self.view.set_theme(DARK_THEME)
        self.paint()
        self.assertEqual(self.colours(0)[0][2], DARK_THEME.colors.syntax_keyword)

    def test_new_rows_are_lexed_again(self):
        self.show(self.rows(3))
        self.view.set_rows([DiffRow(RowKind.ADDED, "x = 'a'", None, 1), *self.rows(3)[1:]],
                           keep_scroll=True)
        self.paint()
        self.assertEqual([colour for *_span, colour in self.colours(0)],
                         [LIGHT_THEME.colors.syntax_operator, LIGHT_THEME.colors.syntax_string])

    def test_the_text_and_its_copy_are_unchanged(self):
        rows = self.rows(3)
        self.show(rows)
        self.assertEqual(self.view.toPlainText(), "\n".join(r.text for r in rows))
        self.view.selectAll()
        self.assertEqual(self.view.copied_text(), "\n".join(r.text for r in rows))
