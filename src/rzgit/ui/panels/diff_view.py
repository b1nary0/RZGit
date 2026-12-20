"""Read-only diff text beside a DiffGutter (spec §5.4).

The text goes in with one ``setPlainText``: QPlainTextEdit lays out lazily,
so a long diff costs little until it's scrolled to. New rows that share their
start and end with the shown ones (a fold, an unfold, a file saved again) only
replace the blocks between (RZG-163). Row backgrounds are
painted for the visible rows only, under the text, from each row's kind,
and so are the changed words of a paired removed and added line, a double-clicked
word's other occurrences (RZG-184) and, over those, Find's matches.
Hunk headers can show a link at the right edge. The text is selectable, with a
caret, and copies as code only (``copy_text``); the gutter selects whole changed
lines (a LineSelection), for staging. Only one of the two is there at a time.
In the whole-file view, a click on a fold row or on a fold mark in the gutter asks
the panel to fold or unfold.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QClipboard,
    QColor,
    QCursor,
    QGuiApplication,
    QHelpEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QTextCharFormat,
    QTextCursor,
    QTextLayout,
)
from PySide6.QtWidgets import QFrame, QPlainTextEdit, QToolTip, QWidget

from rzgit.ui.panels.diff_gutter import DiffGutter
from rzgit.ui.panels.diff_overview import DiffOverview
from rzgit.ui.panels.diff_rows import (
    DiffRow,
    FoldKey,
    RowKind,
    Spans,
    TextPos,
    copy_text,
    touched_rows,
    word_spans,
)
from rzgit.ui.panels.line_selection import LineSelection
from rzgit.ui.panels.syntax_colours import Syntax, SyntaxColours, SyntaxSpans
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.theme.style_roles import Role, set_role
from rzgit.ui.widgets.plain_text import plain_tip

if TYPE_CHECKING:  # Pygments is imported when a file's lexer is first looked for
    from pygments.lexer import Lexer

_LINK_PADDING = 8  # px around a hunk header's link
TAB_WIDTH = 4  # in spaces, unless set (a setting, spec §8.2)
_FIND_OUTLINE = 1  # px: the current Find match's outline
SYNTAX_BUDGET = 0.004  # s of lexing per paint (RZG-108), so a scroll step stays in one frame;
# a timer paints again for the rest
# More rows than this are shown plain at first, and coloured a frame later: finding
# their texts takes about 0.35 µs a row (RZG-108), so fewer cost under a millisecond.
SYNTAX_DEFER_ROWS = 2000


class Numbers(Enum):
    """Which line numbers the gutter shows."""

    BOTH = ("old", "new")  # unified
    OLD = ("old",)  # the left side
    NEW = ("new",)  # the right side


class DiffView(QPlainTextEdit):
    hunk_clicked = Signal(int)  # the index of the hunk whose header link was clicked
    lines_clicked = Signal(object)  # frozenset of (hunk, line): a gutter button was clicked
    fold_clicked = Signal(object)  # the FoldKey of a fold row or fold mark that was clicked
    rows_changed = Signal()  # set_rows showed new rows (the overview bar reads them)
    word_double_clicked = Signal()  # a double-click selected a word (RZG-184)

    def __init__(self, numbers: Numbers, parent: QWidget | None = None):
        super().__init__(parent)
        self._tab_width = TAB_WIDTH
        self._link = ""  # the hunk headers' link text; "" for none
        self._hunk_tooltip = ""  # shown on hunk headers instead, saying why there's none
        self._link_color = QColor()
        self._rows: tuple[DiffRow, ...] = ()
        self._backgrounds: dict[RowKind, QColor] = {}
        self._text_colors: dict[RowKind, QColor] = {}
        self._base = QColor()
        self._selected_bg: dict[RowKind, QColor] = {}
        self._outline: dict[RowKind, QColor] = {}
        self._word_bg: dict[RowKind, QColor] = {}
        self._partners: Mapping[int, str] = {}  # paired row → its partner's text
        self._spans: dict[int, Spans] = {}  # changed words per row, worked out when painted
        self._find_spans: Mapping[int, Spans] = {}  # Find's matches per row (RZG-74)
        self._occurrence_spans: Mapping[int, Spans] = {}  # a word's occurrences (RZG-184)
        self._occurrence_bg = QColor()
        self._find_bg = QColor()
        self._find_current: tuple[int, int, int] | None = None  # (row, start, end)
        self._find_outline = QColor()
        self._fold_marks: Mapping[int, FoldKey] = {}  # row → the stretch it starts
        self._has_folds = False  # a fold row is filled while the text selection covers it
        self._text_selection_bg = QColor()
        self._words: tuple[int, int] | None = None  # the first word of a Ctrl-drag
        # Syntax colours (RZG-108): the lexer (None: plain), the rows' spans, the rows
        # whose blocks have their formats, and a timer that paints again while the
        # rows on screen aren't all lexed.
        self._lexer: Lexer | None = None
        self._old_side = numbers is Numbers.OLD
        self._syntax: SyntaxColours | None = None
        self._syntax_formats: dict[Syntax, QTextCharFormat] = {}
        self._formatted: set[int] = set()
        self._lex_timer = QTimer(self)
        self._lex_timer.setSingleShot(True)
        self._lex_timer.setInterval(0)
        self._lex_timer.timeout.connect(self._on_lex_timer)
        self.selection = LineSelection(self)
        self.selection.changed.connect(self._selection_changed)
        self.selectionChanged.connect(self._text_selection_changed)
        set_role(self, Role.DIFF_VIEW)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.gutter = DiffGutter(self, numbers.value)
        self.gutter.button_clicked.connect(self._on_button)
        self.overview = DiffOverview(self)  # hidden until it has sources
        self.updateRequest.connect(self._scroll_gutter)
        self.viewport().setMouseTracking(True)  # for the hand over a link
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    @property
    def rows(self) -> tuple[DiffRow, ...]:
        return self._rows

    @property
    def fold_marks(self) -> Mapping[int, FoldKey]:
        return self._fold_marks

    def set_rows(self, rows: Sequence[DiffRow], keep_scroll: bool = False, *,
                 partners: Mapping[int, str] | None = None,
                 fold_marks: Mapping[int, FoldKey] | None = None) -> None:
        """Show ``rows``; with ``keep_scroll``, stay where the view was scrolled to (and
        keep the selection, if the rows are the same). ``partners`` maps a paired
        changed row to the other line's text, for word highlights; ``fold_marks``
        a row that starts a foldable stretch to the stretch."""
        v, h = self.verticalScrollBar().value(), self.horizontalScrollBar().value()
        rows = tuple(rows)
        same = keep_scroll and rows == self._rows
        cursor = self.textCursor()
        caret = (cursor.anchor(), cursor.position()) if same else None

        if not same:
            self.selection.clear()

        old = self._rows
        start, old_end, new_end = _changed_span(old, rows)
        self._rows = rows
        self._partners = partners or {}
        self._fold_marks = fold_marks or {}
        self._syntax = None  # the new rows' spans are worked out as they're painted
        self._formatted = set()
        self._has_folds = any(r.kind is RowKind.FOLD for r in rows)
        self._spans = {}
        self._find_spans = {}  # for the old rows: the panel finds them again
        self._occurrence_spans = {}
        self._find_current = None

        if start == 0 and old_end == len(old):  # nothing kept: all new text
            self.setCurrentCharFormat(QTextCharFormat())  # not the caret's colour
            self.setPlainText("\n".join(r.text for r in rows))
            self._color_text(0, len(rows))
        else:
            self._replace_blocks(start, old_end, len(old), rows[start:new_end])
            self._color_text(start, new_end)

        self.gutter.set_digits(len(str(_largest_number(self._rows))))
        self._update_margins()
        cursor = QTextCursor(self.document())  # at the start, as new text leaves it

        if caret is not None:  # the same text: the same caret and text selection
            cursor.setPosition(caret[0])
            cursor.setPosition(caret[1], QTextCursor.MoveMode.KeepAnchor)

        self.setTextCursor(cursor)

        if not keep_scroll:  # from the top, as new text is shown
            v = h = 0

        self.verticalScrollBar().setValue(v)
        self.horizontalScrollBar().setValue(h)
        self.rows_changed.emit()

    def _replace_blocks(self, start: int, end: int, count: int, rows: Sequence[DiffRow]) -> None:
        """Put ``rows``' text in place of blocks ``start`` to ``end`` of the ``count``
        there are, in plain format (``_color_text`` colours them)."""
        doc = self.document()
        cursor = QTextCursor(doc)

        if end < count:  # whole lines, each with its line break, before block ``end``
            cursor.setPosition(doc.findBlockByNumber(start).position())
            cursor.setPosition(doc.findBlockByNumber(end).position(),
                               QTextCursor.MoveMode.KeepAnchor)
            text = "".join(r.text + "\n" for r in rows)
        else:  # to the end, which has no line break: from the one before ``start``
            before = doc.findBlockByNumber(start - 1)
            cursor.setPosition(before.position() + before.length() - 1)
            cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
            text = "".join("\n" + r.text for r in rows)

        cursor.beginEditBlock()
        cursor.removeSelectedText()
        cursor.insertText(text, QTextCharFormat())
        cursor.endEditBlock()

    def go_to_top(self) -> None:
        """Back to the top, nothing selected, as ``set_rows`` leaves new rows: for rows
        shown again as they are (RZG-163)."""
        self.selection.clear()
        self.setTextCursor(QTextCursor(self.document()))
        self.verticalScrollBar().setValue(0)
        self.horizontalScrollBar().setValue(0)

    def place(self) -> Place:
        """Where the view is, by line rather than by row: the selected lines, the
        line at the top, and the hunk at the top. ``go_to`` finds them again in
        other rows."""
        selected = frozenset(_line_key(self._rows[n]) for n in self.selection.rows)
        first = max(self.firstVisibleBlock().blockNumber(), 0)
        top = next((_line_key(r) for r in self._rows[first:]
                    if r.old_no is not None or r.new_no is not None), None)
        return Place(selected, top, self._top_hunk(first))

    def _top_hunk(self, first: int) -> tuple[int, int] | None:
        """The hunk at the top, as (its number, its mark's row less ``first``): the
        first whose mark is on screen, else the one row ``first`` is in."""
        marks = _hunk_marks(self._rows)
        page = self.verticalScrollBar().pageStep()
        on_screen = [k for k, n in marks.items() if first <= n < first + page]
        above = [k for k, n in marks.items() if n <= first]
        k = on_screen[0] if on_screen else above[-1] if above else None
        return None if k is None else (k, marks[k] - first)

    def go_to(self, place: Place, show_selection: bool = True, by_hunk: bool = False) -> None:
        """Select ``place``'s lines again and, with ``show_selection``, scroll the
        first of them into the middle; with ``by_hunk``, put its hunk's mark (``_hunk_marks``)
        back at the same height (the same hunks, read with other context); otherwise
        (or with none) put its top line back at the top, or the nearest line after it."""
        rows = [n for n, r in enumerate(self._rows)
                if _line_key(r) in place.selected and self.selection.selectable(n)]

        if rows:
            self.selection.set_rows(rows)

        bar = self.verticalScrollBar()
        marks = _hunk_marks(self._rows)

        if by_hunk and place.hunk is not None and place.hunk[0] in marks:
            k, offset = place.hunk
            bar.setValue(max(0, marks[k] - offset))
        elif rows and show_selection:
            bar.setValue(max(0, rows[0] - bar.pageStep() // 2))
        elif place.top is not None:
            n = _nearest(self._rows, place.top)

            if n is not None:
                bar.setValue(n)

    def set_find_spans(self, spans: Mapping[int, Spans]) -> None:
        """Fill Find's matches: each row's character ranges, by row number."""
        self._find_spans = spans
        self.viewport().update()

    @property
    def find_spans(self) -> Mapping[int, Spans]:
        return self._find_spans

    def set_occurrence_spans(self, spans: Mapping[int, Spans]) -> None:
        """Fill a double-clicked word's occurrences (RZG-184): each row's character
        ranges, by row number. Find's matches are painted over them."""
        if spans or self._occurrence_spans:
            self._occurrence_spans = spans
            self.viewport().update()

    @property
    def occurrence_spans(self) -> Mapping[int, Spans]:
        return self._occurrence_spans

    def set_find_current(self, match: tuple[int, int, int] | None) -> None:
        """Outline the current Find match, ``(row, start, end)``; None for none."""
        if match != self._find_current:
            self._find_current = match
            self.viewport().update()

    @property
    def find_current(self) -> tuple[int, int, int] | None:
        return self._find_current

    @property
    def hunk_link(self) -> str:
        """The link text on every hunk header ("" for none)."""
        return self._link

    @property
    def hunk_tooltip(self) -> str:
        """The hunk headers' tooltip when they have no link, saying why."""
        return self._hunk_tooltip

    def set_hunk_link(self, text: str, tooltip: str = "") -> None:
        """Show ``text`` as a link on every hunk header ("" for none), or with
        none, ``tooltip`` on the headers to say why."""
        self._link, self._hunk_tooltip = text, tooltip
        self.viewport().update()

    def set_line_buttons(self, label: str) -> None:
        """A button saying ``label`` in the gutter of the changed line under the
        pointer and of selected lines; "" for none (and no room kept)."""
        if label != self.gutter.label:
            self.gutter.set_buttons(label)
            self._update_margins()

    def row_at(self, pos: QPoint) -> DiffRow | None:
        """The row at ``pos``, in the viewport's coordinates."""
        n = self.cursorForPosition(pos).blockNumber()
        return self._rows[n] if 0 <= n < len(self._rows) else None

    def selected_lines(self) -> frozenset[tuple[int, int]]:
        """``(hunk, line)`` of the selected lines, or else of the changed lines the
        text selection touches."""
        if self.selection:
            return self.selection.lines()

        span = self.text_range()

        if span is None:
            return frozenset()

        return frozenset(self.selection.line(n) for n in touched_rows(self._rows, *span)
                         if self.selection.selectable(n))

    # ---- the text cursor and selection (RZG-73) ----------------------------------

    def text_cursor(self) -> TextPos:
        """Where the caret is."""
        return self._text_pos(self.textCursor().position())

    def text_pos_at(self, pos: QPoint) -> TextPos:
        """The place in the text at ``pos`` (viewport coordinates)."""
        return self._text_pos(self.cursorForPosition(pos).position())

    def text_range(self) -> tuple[TextPos, TextPos] | None:
        """The selected text, start before end; None when none is."""
        cursor = self.textCursor()

        if not cursor.hasSelection():
            return None

        return self._text_pos(cursor.selectionStart()), self._text_pos(cursor.selectionEnd())

    def select_text(self, start: TextPos, end: TextPos) -> None:
        """Select from ``start`` to ``end``, with the caret at ``end``, in view."""
        cursor = QTextCursor(self.document())
        cursor.setPosition(self._position(start))
        cursor.setPosition(self._position(end), QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def clear_text_selection(self) -> None:
        cursor = self.textCursor()

        if cursor.hasSelection():
            cursor.clearSelection()
            self.setTextCursor(cursor)

    def copied_text(self) -> str:
        """What Copy copies: the selected text as code only, or else the selected lines."""
        span = self.text_range()
        return copy_text(self._rows, *span) if span is not None else self.selection.text()

    def copy(self) -> None:
        if self.text_range() is not None or self.selection:
            QGuiApplication.clipboard().setText(self.copied_text())

    def _set_primary(self) -> None:
        """Linux's primary selection gets the code too, not the view's raw text."""
        clipboard = QGuiApplication.clipboard()

        if clipboard.supportsSelection() and self.text_range() is not None:
            clipboard.setText(self.copied_text(), QClipboard.Mode.Selection)

    def _text_pos(self, position: int) -> TextPos:
        block = self.document().findBlock(position)
        return TextPos(block.blockNumber(),
                       _from_utf16(block.text(), position - block.position()))

    def _position(self, pos: TextPos) -> int:
        doc = self.document()
        block = doc.findBlockByNumber(min(max(pos.row, 0), doc.blockCount() - 1))
        text = block.text()
        return block.position() + _utf16(text, min(max(pos.col, 0), len(text)))

    def _text_selection_changed(self) -> None:
        if self.textCursor().hasSelection():
            self.selection.clear()  # one selection at a time

        if self._has_folds:
            self.viewport().update()  # a fold row inside it is filled
            self.gutter.update()

    def _word_span(self, pos: QPoint) -> tuple[int, int]:
        cursor = self.cursorForPosition(pos)
        cursor.select(QTextCursor.SelectionType.WordUnderCursor)

        if cursor.hasSelection():
            return cursor.selectionStart(), cursor.selectionEnd()

        at = self.cursorForPosition(pos).position()
        return at, at

    def _select_words(self, pos: QPoint) -> None:
        """A Ctrl-drag is at ``pos``: from its first word to the word there."""
        if self._words is None:
            return

        start, end = self._words
        word_start, word_end = self._word_span(pos)
        cursor = QTextCursor(self.document())

        if word_start < start:
            cursor.setPosition(end)
            cursor.setPosition(word_start, QTextCursor.MoveMode.KeepAnchor)
        else:
            cursor.setPosition(start)
            cursor.setPosition(max(end, word_end), QTextCursor.MoveMode.KeepAnchor)

        self.setTextCursor(cursor)

    # ---- line buttons, keys and rows ------------------------------------------

    def _on_button(self, n: int) -> None:
        """A selected line's button acts on the whole selection; another's on its line."""
        self.lines_clicked.emit(self.selection.lines() if n in self.selection
                                else frozenset({self.selection.line(n)}))

    def _selection_changed(self) -> None:
        if self.selection:
            self.clear_text_selection()  # one selection at a time

        self.viewport().update()
        self.gutter.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy()
            event.accept()
        elif event.key() == Qt.Key.Key_Escape and (self.selection or self.text_range()):
            self.selection.clear()
            self.clear_text_selection()
            event.accept()
        else:
            super().keyPressEvent(event)
            self._set_primary()

    def row_number_at(self, y: int) -> int | None:
        """The number of the row at height ``y`` (viewport or gutter coordinates)."""
        for n, _row, top, height in self.visible_rows(QRect(0, y, 1, 1)):
            if top <= y < top + height:
                return n

        return None

    def background(self, n: int, row: DiffRow) -> QColor | None:
        """Row ``n``'s background, or None for the view's own."""
        if n in self.selection:
            return self._selected_bg.get(row.kind)

        if row.kind is RowKind.FOLD:
            span = self.text_range()

            if span is not None and n in touched_rows(self._rows, *span):
                return self._text_selection_bg  # its hidden lines are selected too

        return self._backgrounds.get(row.kind)

    def visible_rows(self, rect: QRect) -> Iterator[tuple[int, DiffRow, float, float]]:
        """``(number, row, top, height)`` from the first visible row down to
        ``rect``'s bottom, in the viewport's (and the gutter's) coordinates."""
        block = self.firstVisibleBlock()
        offset = self.contentOffset()

        while block.isValid() and block.blockNumber() < len(self._rows):
            geometry = self.blockBoundingGeometry(block).translated(offset)

            if geometry.top() > rect.bottom():
                break

            n = block.blockNumber()
            yield n, self._rows[n], geometry.top(), geometry.height()
            block = block.next()

    # ---- hunk links --------------------------------------------------------

    def link_at(self, pos: QPoint) -> int | None:
        """The hunk whose header link is at ``pos`` (viewport coordinates)."""
        if not self._link:
            return None

        for _n, row, top, height in self.visible_rows(self.viewport().rect()):
            if row.kind is RowKind.HUNK and self._link_rect(top, height).contains(pos):
                return row.hunk

        return None

    def _link_rect(self, top: float, height: float) -> QRect:
        width = self.fontMetrics().horizontalAdvance(self._link) + 2 * _LINK_PADDING
        return QRect(self.viewport().width() - width, int(top), width, int(height))

    def _clicks_through(self, pos: QPoint) -> bool:
        """A left click at ``pos`` is a hunk link's or a fold row's, not the text's."""
        row = self.row_at(pos)
        return self.link_at(pos) is not None or (row is not None and row.kind is RowKind.FOLD)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()

        if event.button() is Qt.MouseButton.RightButton:
            if not self.textCursor().hasSelection():  # keep a selection for its menu
                self.setTextCursor(self.cursorForPosition(pos))

            super().mousePressEvent(event)
            return

        if event.button() is not Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        hunk = self.link_at(pos)
        row = self.row_at(pos)

        if hunk is not None:
            self.hunk_clicked.emit(hunk)
            event.accept()
            return

        if row is not None and row.kind is RowKind.FOLD:
            self.fold_clicked.emit(row.fold)
            event.accept()
            return

        self.selection.clear()  # one selection at a time
        modifiers = event.modifiers()

        if modifiers & Qt.KeyboardModifier.ControlModifier:  # word by word
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._words = self._word_span(pos)
            self._select_words(pos)
            event.accept()
            return

        if not modifiers & Qt.KeyboardModifier.ShiftModifier:
            # Start afresh at the click, so a press inside the old selection
            # selects anew rather than dragging the text away.
            self.setTextCursor(self.cursorForPosition(pos))

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()

        if event.buttons() & Qt.MouseButton.LeftButton:
            if self._words is not None:
                self._select_words(pos)
                self.ensureCursorVisible()
            else:
                super().mouseMoveEvent(event)

        self.gutter.set_hover(self.row_number_at(pos.y()))
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if self._clicks_through(pos)
                                  else Qt.CursorShape.IBeamCursor)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._words = None
        self.selection.release()
        super().mouseReleaseEvent(event)
        self._set_primary()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() is Qt.MouseButton.LeftButton and (
                self._clicks_through(event.position().toPoint())
                or event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.mousePressEvent(event)  # a link, a fold row or Ctrl: as a click
        else:
            self.selection.clear()
            super().mouseDoubleClickEvent(event)  # a word
            self.word_double_clicked.emit()

    def viewportEvent(self, event: QEvent) -> bool:
        if event.type() is QEvent.Type.Leave:
            self.gutter.set_hover(None)

        if event.type() is QEvent.Type.ToolTip and self._hunk_tooltip and not self._link:
            assert isinstance(event, QHelpEvent)
            row = self.row_at(event.pos())

            if row is not None and row.kind is RowKind.HUNK:
                QToolTip.showText(event.globalPos(), plain_tip(self._hunk_tooltip),
                                  self.viewport())
            else:
                QToolTip.hideText()

            return True

        return super().viewportEvent(event)

    # ---- theme and painting --------------------------------------------------

    def set_syntax(self, lexer: Lexer | None) -> None:
        """Colour the code with ``lexer`` (RZG-108); None for plain text."""
        if lexer is self._lexer:
            return

        self._clear_syntax()
        self._lexer = lexer
        self.viewport().update()

    def syntax_spans(self, n: int) -> SyntaxSpans | None:
        """Row ``n``'s syntax colours: () for none, None while it isn't lexed yet."""
        colours = self._syntax_colours()
        return () if colours is None else colours.spans(n)

    def _syntax_colours(self) -> SyntaxColours | None:
        if self._syntax is None and self._lexer is not None:
            self._syntax = SyntaxColours(self._rows, self._lexer, self._old_side)

        return self._syntax

    def _clear_syntax(self) -> None:
        """Take the formats off the blocks that have them: the colours change."""
        doc = self.document()

        for n in self._formatted:
            doc.findBlockByNumber(n).layout().clearFormats()

        self._formatted = set()
        self._syntax = None

    def _apply_syntax(self, rect: QRect) -> None:
        """Give the rows in ``rect`` their syntax colours, lexing what they need for
        up to ``SYNTAX_BUDGET``; the timer paints again for the rest. Over
        ``SYNTAX_DEFER_ROWS``, new rows show plain at first, as fast as without
        colours, and are coloured a frame later."""
        if self._syntax is None and len(self._rows) > SYNTAX_DEFER_ROWS:
            if self._lexer is not None:
                self._lex_timer.start()

            return

        colours = self._syntax_colours()

        if colours is None:
            return

        shown = self._unformatted(rect)

        if not colours.lex(shown, time.perf_counter() + SYNTAX_BUDGET):
            self._lex_timer.start()

        doc, formats = self.document(), self._syntax_formats

        for n in shown:
            spans = colours.spans(n)

            if spans is None:
                continue

            text, ranges = self._rows[n].text, []  # a coloured line is shown whole

            for start, end, kind in spans:
                piece = QTextLayout.FormatRange()
                piece.start = _utf16(text, start)
                piece.length = _utf16(text, end) - piece.start
                piece.format = formats[kind]
                ranges.append(piece)

            doc.findBlockByNumber(n).layout().setFormats(ranges)  # [] takes any old ones off
            self._formatted.add(n)

    def _unformatted(self, rect: QRect) -> list[int]:
        """The rows in ``rect`` whose blocks don't have their syntax colours yet."""
        return [n for n, _row, _top, _height in self.visible_rows(rect) if n not in self._formatted]

    def _on_lex_timer(self) -> None:
        """Lex on, for up to ``SYNTAX_BUDGET``, towards the rows on screen; paint when
        some of them can be coloured, else go on next time round."""
        colours = self._syntax_colours()

        if colours is None:
            return

        shown = self._unformatted(self.viewport().rect())

        if colours.lex(shown, time.perf_counter() + SYNTAX_BUDGET) or \
                any(colours.spans(n) is not None for n in shown):
            self.viewport().update()  # the paint colours them, and lexes on if need be
        elif shown:
            self._lex_timer.start()

    def set_tab_width(self, spaces: int) -> None:
        """How many spaces wide a tab is."""
        if spaces != self._tab_width:
            self._tab_width = spaces
            self._set_tab_stop()

    def _set_tab_stop(self) -> None:
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * self._tab_width)

    def set_theme(self, theme: AppTheme) -> None:
        c = theme.colors
        self._link_color = QColor(c.accent)
        self._backgrounds = {
            RowKind.HUNK: QColor(c.diff_hunk_bg),
            RowKind.FOLD: QColor(c.diff_hunk_bg),
            RowKind.ADDED: QColor(c.diff_added_bg),
            RowKind.REMOVED: QColor(c.diff_removed_bg),
            RowKind.FILLER: QColor(c.diff_filler_bg),
        }
        self._text_colors = {RowKind.HUNK: QColor(c.diff_hunk_text),
                             RowKind.FOLD: QColor(c.diff_hunk_text),
                             RowKind.NOTE: QColor(c.text_muted)}
        self._base = QColor(c.content_bg)
        self._text_selection_bg = QColor(c.text_selection)
        self._find_bg = QColor(c.diff_find_match)
        self._occurrence_bg = QColor(c.diff_occurrence)
        self._find_outline = QColor(c.diff_find_current)
        self._selected_bg = {RowKind.ADDED: QColor(c.diff_added_selected_bg),
                             RowKind.REMOVED: QColor(c.diff_removed_selected_bg)}
        self._word_bg = {RowKind.ADDED: QColor(c.diff_added_word),
                         RowKind.REMOVED: QColor(c.diff_removed_word)}
        self._outline = {RowKind.ADDED: QColor(theme.status.added),
                         RowKind.REMOVED: QColor(theme.status.deleted)}
        self.setFont(theme.mono_font())
        self.gutter.set_theme(theme)
        self.overview.set_theme(theme)
        self._syntax_formats = {kind: _foreground(getattr(c, f"syntax_{kind}")) for kind in Syntax}
        self._formatted = set()  # painted again in the new colours
        self._set_tab_stop()
        self._color_text(0, len(self._rows))
        self._update_margins()
        self.viewport().update()

    def paintEvent(self, event: QPaintEvent) -> None:
        # QPlainTextEdit doesn't fill behind its text, so these show through.
        painter = QPainter(self.viewport())
        width = self.viewport().width()

        for n, row, top, height in self.visible_rows(event.rect()):
            color = self.background(n, row)

            if color is not None:
                painter.fillRect(QRectF(0, top, width, height), color)

            if n in self._partners:
                self._paint_words(painter, n, row, top, height)

            occurrences = self._occurrence_spans.get(n)

            if occurrences:
                for rect in self.span_rects(n, occurrences, top, height):
                    painter.fillRect(rect, self._occurrence_bg)

            found = self._find_spans.get(n)

            if found:
                for rect in self.span_rects(n, found, top, height):
                    painter.fillRect(rect, self._find_bg)

        painter.end()
        self._apply_syntax(event.rect())
        super().paintEvent(event)

        if self.selection:
            painter = QPainter(self.viewport())
            self.selection.paint_outlines(painter, event.rect(), self._outline)
            painter.end()

        if self._find_current is not None:
            self._paint_find_current(event)

        if self._link:
            self._paint_links(event)

    def _paint_find_current(self, event: QPaintEvent) -> None:
        """The current Find match's outline, over the text and its selection."""
        row, start, end = self._find_current  # type: ignore[misc]

        for n, _row, top, height in self.visible_rows(event.rect()):
            if n == row:
                painter = QPainter(self.viewport())
                painter.setPen(QPen(self._find_outline, _FIND_OUTLINE))
                half = _FIND_OUTLINE / 2

                for rect in self.span_rects(n, ((start, end),), top, height):
                    painter.drawRect(rect.adjusted(half, half, -half, -half))

                painter.end()
                return

    def word_spans_of(self, n: int) -> Spans:
        """Row ``n``'s changed character ranges (none if it isn't paired, or its
        pair has too little in common); worked out once per ``set_rows``."""
        spans = self._spans.get(n)

        if spans is None:
            row, partner = self._rows[n], self._partners.get(n)
            spans = ()

            if partner is not None:
                removed = row.kind is RowKind.REMOVED
                both = word_spans(row.text, partner) if removed else word_spans(partner, row.text)

                if both is not None:
                    spans = both[0] if removed else both[1]

            self._spans[n] = spans

        return spans

    def word_rects(self, n: int, top: float, height: float) -> list[QRectF]:
        """Where row ``n``'s changed words are, in viewport coordinates."""
        return self.span_rects(n, self.word_spans_of(n), top, height)

    def span_rects(self, n: int, spans: Spans, top: float, height: float) -> list[QRectF]:
        """Where character ranges ``spans`` of row ``n`` are, in viewport coordinates."""
        if not spans:
            return []

        block = self.document().findBlockByNumber(n)
        line = block.layout().lineAt(0)

        if not line.isValid():
            return []

        left = self.blockBoundingGeometry(block).translated(self.contentOffset()).left()
        text = self._rows[n].text
        rects = []

        for start, end in spans:
            x0 = line.cursorToX(_utf16(text, start))[0]
            x1 = line.cursorToX(_utf16(text, end))[0]
            rects.append(QRectF(left + x0, top, x1 - x0, height))

        return rects

    def _paint_words(self, painter: QPainter, n: int, row: DiffRow,
                     top: float, height: float) -> None:
        color = self._word_bg.get(row.kind)

        if color is None:
            return

        for rect in self.word_rects(n, top, height):
            painter.fillRect(rect, color)

    def _paint_links(self, event: QPaintEvent) -> None:
        """Each hunk header's link, at the right edge, over the header's background."""
        painter = QPainter(self.viewport())
        painter.setFont(self.font())
        painter.setPen(self._link_color)
        background = self._backgrounds.get(RowKind.HUNK, self._base)

        for _n, row, top, height in self.visible_rows(event.rect()):
            if row.kind is RowKind.HUNK:
                rect = self._link_rect(top, height)
                painter.fillRect(rect, background)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._link)

        painter.end()

    def _color_text(self, start: int, end: int) -> None:
        """Colour the text of hunk headers, notes and folds in rows ``start`` to ``end``."""
        doc = self.document()
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        colors = self._text_colors

        for n in [n for n in range(start, end) if self._rows[n].kind in colors]:
            color = colors[self._rows[n].kind]
            block = doc.findBlockByNumber(n)
            cursor.setPosition(block.position())
            cursor.setPosition(block.position() + block.length() - 1,
                               QTextCursor.MoveMode.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setForeground(color)
            cursor.mergeCharFormat(fmt)

        cursor.endEditBlock()

    # ---- the gutter's and the overview bar's places ------------------------------

    def gutter_width(self) -> int:
        return self.gutter.width_needed()

    def set_overview_sources(self, views: Sequence[DiffView]) -> None:
        """The views whose rows the overview bar marks (RZG-105): this one in
        unified, both sides on the right side's; none hides it."""
        self.overview.set_sources(views)
        self._update_margins()

    def _update_margins(self) -> None:
        right = self.overview.width() if self.overview.sources else 0
        self.setViewportMargins(self.gutter_width(), 0, right, 0)
        self._place_gutter()
        self.gutter.update()

    def _place_gutter(self) -> None:
        r = self.contentsRect()
        self.gutter.setGeometry(QRect(r.left(), r.top(), self.gutter_width(), r.height()))
        v = self.viewport().geometry()  # the bar: between the text and the scroll bar
        self.overview.setGeometry(QRect(v.right() + 1, v.top(), self.overview.width(), v.height()))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_gutter()

    def _scroll_gutter(self, rect: QRect, dy: int) -> None:
        if dy:
            self.gutter.scroll(0, dy)

            if self.gutter.hover is not None:  # another row is under the pointer now
                y = self.viewport().mapFromGlobal(QCursor.pos()).y()
                self.gutter.set_hover(self.row_number_at(y))
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())


LineKey = tuple[RowKind, int | None, int | None]


@dataclass(frozen=True)
class Place:
    selected: frozenset[LineKey]
    top: LineKey | None
    hunk: tuple[int, int] | None = None  # the top hunk: its number, its header's row less the top's


def _hunk_marks(rows: Sequence[DiffRow]) -> dict[int, int]:
    """Each hunk's number and the row it starts at, in order: its full header, or
    its first line where its header is slim or off (RZG-98), the same place."""
    marks: dict[int, int] = {}

    for n, row in enumerate(rows):
        if row.hunk is not None and row.hunk not in marks:
            marks[row.hunk] = n

    return marks


def _line_key(row: DiffRow) -> LineKey:
    return row.kind, row.old_no, row.new_no


def _nearest(rows: Sequence[DiffRow], key: LineKey) -> int | None:
    """The row of line ``key``; if it isn't shown, the fold row it's in, or the
    first row after it."""
    _kind, old, new = key
    after = None

    for n, row in enumerate(rows):
        if _line_key(row) == key:
            return n

        if after is None and (
                (new is not None and row.new_no is not None and row.new_no >= new)
                or (new is None and old is not None and row.old_no is not None
                    and row.old_no >= old)):
            after = n

    if after and rows[after - 1].kind is RowKind.FOLD:
        return after - 1

    return after


def _foreground(color: str) -> QTextCharFormat:
    form = QTextCharFormat()
    form.setForeground(QColor(color))
    return form


def _utf16(text: str, i: int) -> int:
    """Qt's position for ``text[i]``: characters outside the BMP count twice."""
    head = text[:i]
    return i if head.isascii() else len(head.encode("utf-16-le")) // 2


def _from_utf16(text: str, u: int) -> int:
    """The index into ``text`` of Qt's position ``u`` (the inverse of ``_utf16``)."""
    if text.isascii():
        return u

    units = 0

    for i, ch in enumerate(text):
        if units >= u:
            return i

        units += 2 if ord(ch) > 0xFFFF else 1

    return len(text)


def _changed_span(old: Sequence[DiffRow], new: Sequence[DiffRow]) -> tuple[int, int, int]:
    """Where ``new`` differs from ``old``, as (start, old end, new end): the rows
    before ``start`` and from the ends on show the same text the same way."""
    limit = min(len(old), len(new))
    start = 0

    while start < limit and _same_block(old[start], new[start]):
        start += 1

    kept = 0  # at the end

    while kept < limit - start and _same_block(old[-1 - kept], new[-1 - kept]):
        kept += 1

    return start, len(old) - kept, len(new) - kept


def _same_block(a: DiffRow, b: DiffRow) -> bool:
    return a is b or (a.kind is b.kind and a.text == b.text)


def _largest_number(rows: Sequence[DiffRow]) -> int:
    """The largest line number ``rows`` show (1 with none). Each side's numbers grow
    down the rows, so it's in the last row with an old number or with a new one."""
    old = new = None

    for row in reversed(rows):
        old = row.old_no if old is None else old
        new = row.new_no if new is None else new

        if old is not None and new is not None:
            break

    return max(old or 1, new or 1)
