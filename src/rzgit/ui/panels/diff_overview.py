"""The Diff view's overview bar (spec §5.4, RZG-105): a strip at the right of the
view, beside its scroll bar, that maps every row shown (after folds, hunk headers
included) onto its height; a diff that fits on screen keeps its rows' own height,
level with the text. A removed row is marked on its left half and an added row on
its right half, in unified and side by side alike, so a row's kind never
shows by colour alone. A double-clicked word's occurrences (RZG-184) are thin ticks
across the whole width, over those, at the middle of their rows: a row's own mark
still shows around its tick. The rows on screen are outlined, while there are
more; a click scrolls there, and a drag scrolls with it.

Its rows are its sources' rows: the view's own in unified, both sides' in side by
side (on the right view, whose scroll bar serves both; the left one's bar has no
sources and is hidden). They're read as runs of one kind when a source's rows
change, and a paint merges the runs that meet on screen, so a 20,000-row diff
draws a rectangle or so per pixel row.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import groupby
from typing import TYPE_CHECKING

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from rzgit.ui.panels.diff_rows import DiffRow, RowKind
from rzgit.ui.theme.app_theme import AppTheme

if TYPE_CHECKING:
    from rzgit.ui.panels.diff_view import DiffView

MIN_MARK = 2  # px: a single row's mark is still seen

Run = tuple[int, int, bool]  # rows first to past the last, of one kind; added (right half)?


def change_runs(sides: Sequence[Sequence[DiffRow]]) -> tuple[list[Run], int]:
    """The runs of removed and added rows of ``sides`` (each side's rows line up),
    and how many rows there are."""
    runs: list[Run] = []

    for rows in sides:
        n = 0

        for kind, group in groupby([row.kind for row in rows]):  # half the time of a key
            length = len(list(group))

            if kind is RowKind.REMOVED or kind is RowKind.ADDED:
                runs.append((n, n + length, kind is RowKind.ADDED))

            n += length

    return runs, max(map(len, sides), default=0)


class DiffOverview(QWidget):
    def __init__(self, view: DiffView):
        super().__init__(view)
        self._view = view
        self._sources: tuple[DiffView, ...] = ()
        self._runs: list[Run] | None = None  # None: read again at the next paint
        self._count = 0
        self._bg = self._outline = QColor()  # the view's set_theme sets them
        self._marks = (QColor(), QColor())
        self._occurrence_rows: tuple[int, ...] = ()  # in order
        self._occurrence_mark = QColor()
        bar = view.verticalScrollBar()
        bar.valueChanged.connect(self._on_scrolled)
        bar.rangeChanged.connect(self._on_scrolled)
        self.hide()

    def set_theme(self, theme: AppTheme) -> None:
        c = theme.colors
        self._bg = QColor(c.diff_overview_bg)
        self._marks = (QColor(c.diff_overview_removed), QColor(c.diff_overview_added))
        self._outline = QColor(c.diff_overview_view)
        self._occurrence_mark = QColor(c.diff_overview_occurrence)
        self.setFixedWidth(theme.metrics.diff_overview_width)
        self.update()

    def set_sources(self, views: Sequence[DiffView]) -> None:
        """Mark ``views``' rows (none: the bar is hidden)."""
        for view in self._sources:
            view.rows_changed.disconnect(self._on_rows_changed)

        self._sources = tuple(views)

        for view in self._sources:
            view.rows_changed.connect(self._on_rows_changed)

        self.setVisible(bool(self._sources))
        self._on_rows_changed()

    def set_occurrence_rows(self, rows: Sequence[int]) -> None:
        """Mark the rows holding a double-clicked word's occurrences, as the sources'
        rows number them (a fold row for those folded under it); none: no marks."""
        rows = tuple(sorted(set(rows)))

        if rows != self._occurrence_rows:
            self._occurrence_rows = rows
            self.update()

    @property
    def occurrence_rows(self) -> tuple[int, ...]:
        return self._occurrence_rows

    @property
    def sources(self) -> tuple[DiffView, ...]:
        return self._sources

    def runs(self) -> tuple[list[Run], int]:
        """The marked runs, and how many rows the bar maps."""
        if self._runs is None:
            self._runs, self._count = change_runs([view.rows for view in self._sources])

        return self._runs, self._count

    def _on_rows_changed(self) -> None:
        self._runs = None
        self.update()

    def _on_scrolled(self, *_args: object) -> None:
        self.update()

    # ---- rows and pixels ---------------------------------------------------------

    def _mapping(self) -> tuple[float, float]:
        """Where row 0 is on the bar, and how many px a row takes. A diff that fits on
        screen keeps its rows' own height, so each mark is level with its line; a
        longer one is shrunk to the bar's height. (0, 0) with no rows."""
        count = self.runs()[1]

        if not count:
            return 0.0, 0.0

        view = self._view
        row = view.blockBoundingRect(view.document().firstBlock()).height()
        margin = view.document().documentMargin()

        if margin + count * row <= self.height():
            return margin, row

        return 0.0, self.height() / count

    def y_of(self, row: float) -> int:
        """The bar's y for the top of ``row``."""
        offset, scale = self._mapping()
        return int(offset + row * scale)

    def row_at(self, y: int) -> int:
        """The row at the bar's ``y``: past the ends for a drag beyond them (the scroll
        bar keeps to its range)."""
        offset, scale = self._mapping()
        return int((y - offset) / scale) if scale else 0

    def mark_rects(self) -> list[tuple[QRect, bool]]:
        """The marks to draw, the runs that meet on screen merged: each rect and
        whether it's added."""
        runs = self.runs()[0]
        half = self.width() // 2
        offset, scale = self._mapping()
        rects: list[tuple[QRect, bool]] = []

        for added in (False, True):
            x, width = (half, self.width() - half) if added else (0, half)
            top = bottom = -1

            for start, end, kind in runs:  # in order within each side
                if kind is not added:
                    continue

                y0 = int(offset + start * scale)  # as y_of, worked out once
                y1 = max(int(offset + end * scale), y0 + MIN_MARK)

                if y0 > bottom:  # a gap: the last mark is done
                    if bottom > top:
                        rects.append((QRect(x, top, width, bottom - top), added))

                    top = y0

                bottom = y1  # never above the last: the runs are in order

            if bottom > top:
                rects.append((QRect(x, top, width, bottom - top), added))

        return rects

    def occurrence_rects(self) -> list[QRect]:
        """The occurrences' ticks, ``MIN_MARK`` high across the whole width at the
        middle of their rows; those that meet merged."""
        offset, scale = self._mapping()
        rects: list[QRect] = []
        top = bottom = -1

        for row in self._occurrence_rows:  # in order
            y0 = int(offset + (row + 0.5) * scale) - MIN_MARK // 2
            y1 = y0 + MIN_MARK

            if y0 > bottom:
                if bottom > top:
                    rects.append(QRect(0, top, self.width(), bottom - top))

                top = y0

            bottom = y1

        if bottom > top:
            rects.append(QRect(0, top, self.width(), bottom - top))

        return rects

    def view_rect(self) -> QRect:
        """The outline of the rows on screen."""
        bar = self._view.verticalScrollBar()
        top = max(min(self.y_of(bar.value()), self.height() - MIN_MARK), 0)  # on the bar
        bottom = max(self.y_of(bar.value() + bar.pageStep()), top + MIN_MARK)
        return QRect(0, top, self.width(), min(bottom, self.height()) - top)

    # ---- painting and the mouse ----------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(event.rect(), self._bg)

        for rect, added in self.mark_rects():
            painter.fillRect(rect, self._marks[added])

        for rect in self.occurrence_rects():
            painter.fillRect(rect, self._occurrence_mark)

        if self._view.verticalScrollBar().maximum() > 0:  # all on screen: nothing to outline
            painter.setPen(QPen(self._outline, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.view_rect().adjusted(0, 0, -1, -1))

        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._scroll_to(event.position().y())

        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._scroll_to(event.position().y())

        event.accept()

    def _scroll_to(self, y: float) -> None:
        """Put the row at ``y`` in the middle of the view."""
        bar = self._view.verticalScrollBar()
        bar.setValue(self.row_at(int(y)) - bar.pageStep() // 2)
