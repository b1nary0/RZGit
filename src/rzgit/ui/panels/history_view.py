"""History's commit table: a ``QTableView`` that looks like the app's tree views,
its pinned Uncommitted changes row, and the delegate that draws hover and
selection on every cell (spec §5.4). The panel owns the model and the painters;
this module only draws and reports.
"""

from __future__ import annotations

import re

from PySide6.QtCore import (QAbstractItemModel, QEvent, QModelIndex, QObject, QPersistentModelIndex,
                            QPoint, QRect, QSize, Qt, Signal)
from PySide6.QtGui import (QBrush, QColor, QEnterEvent, QFontMetrics, QHoverEvent, QKeyEvent,
                           QHelpEvent, QMouseEvent, QPainter, QPaintEvent, QPalette, QRegion)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QToolTip,
    QWidget,
)

from rzgit.core.ref_labels import RefLabel
from rzgit.ui.panels.back_to_top_button import BackToTopButton
from rzgit.ui.panels.graph_painter import GraphPainter
from rzgit.ui.panels.history_model import AUTHOR_COLUMN, GRAPH_COLUMN, SUBJECT_COLUMN, HistoryModel
from rzgit.ui.panels.ref_label_painter import RefLabelPainter


class HistoryView(QTableView):
    """A table that looks like the app's tree views (spec §5.4).

    A QTreeView keeps a layout entry per row and redoes all of them on every
    insert or reset (230 ms with 100k rows); a table with fixed row heights
    doesn't. These settings give it the tree's look: no grid or row numbers,
    whole-row selection and hover. Its column labels are the panel's ColumnHeader.

    While it's scrolled, row 0 (Uncommitted changes) is pinned: ``_PinnedRow``
    draws it over the top of the rows, which pass under it (spec §5.4). Scrolled
    well down, ``back_to_top`` floats below it; its owner tells it the new commits.
    Below the pinned row, ``_LineLabels`` names each line whose tip is above the
    view (RZG-82); a click on one is ``tip_clicked``.
    """

    tip_clicked = Signal(int)  # a line label at the top: its tip's row (RZG-82)

    def __init__(self, graph: GraphPainter, refs: RefLabelPainter) -> None:
        super().__init__()
        self.hover_row = -1
        self.graph = graph  # draws the graph column; the panel keeps it themed
        self.refs = refs  # draws the ref labels over the graph (RZG-86); themed by the panel too
        self.find_match = QColor()  # the filter's highlight fill and its text (RZG-88)
        self.find_text = QColor()
        self.pinned = _PinnedRow(self)
        self.line_labels = _LineLabels(self)
        self.back_to_top = BackToTopButton(self.viewport())
        self.back_to_top.clicked.connect(self.scrollToTop)  # a jump; the selection stays
        self.back_to_top.installEventFilter(self)
        self.line_labels.installEventFilter(self)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setTabKeyNavigation(False)
        self.setCornerButtonEnabled(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        rows = self.verticalHeader()
        rows.hide()
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setMinimumSectionSize(1)
        self.setItemDelegate(_RowHoverDelegate(self))
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(self._place_pinned)
        bar.rangeChanged.connect(self._place_pinned)

    def setModel(self, model: QAbstractItemModel | None) -> None:
        super().setModel(model)

        if model is None:
            return

        self.selectionModel().selectionChanged.connect(self.pinned.update)

        for signal in (model.modelReset, model.rowsInserted, model.rowsRemoved, model.dataChanged):
            signal.connect(self._place_pinned)

        header = self.horizontalHeader()
        header.sectionResized.connect(self.pinned.update)
        header.sectionMoved.connect(self.pinned.update)

    # ---- the pinned row --------------------------------------------------

    def pinned_active(self) -> bool:
        """Uncommitted changes is drawn pinned: it exists, and the table is scrolled."""
        model = self.model()
        return (isinstance(model, HistoryModel) and model.has_uncommitted
                and self.verticalScrollBar().value() > 0)

    def top_row(self) -> int:
        """The first row in view, below the pinned row while it shows."""
        return self.rowAt(self.pinned.height() if self.pinned_active() else 0)

    def set_pinned_line(self, color: QColor) -> None:
        self.pinned.line = color
        self.pinned.update()

    def _place_pinned(self, *_args: object) -> None:
        active = self.pinned_active()

        if active:
            self.pinned.setGeometry(0, 0, self.viewport().width(), self.rowHeight(0))
            self.pinned.raise_()
            self.pinned.update()

        self.pinned.setVisible(active)
        self.line_labels.place()
        self.place_back_to_top()

    # ---- back to top -----------------------------------------------------

    BACK_TO_TOP_GAP = 6  # px between the pinned row and the button

    def back_to_top_wanted(self) -> bool:
        """The first commit is more than a screen above the view, or new commits
        arrived above it; never at the top."""
        model = self.model()

        if isinstance(model, HistoryModel) and model.filtered:
            return False  # off while History is filtered (RZG-88)

        bar = self.verticalScrollBar()
        return bar.value() > bar.pageStep() or (bar.value() > 0 and self.back_to_top.new_commits > 0)

    def place_back_to_top(self) -> None:
        button = self.back_to_top
        wanted = self.back_to_top_wanted()

        if wanted:
            size = button.sizeHint()
            top = (self.pinned.height() if self.pinned_active() else 0) + self.BACK_TO_TOP_GAP
            button.setGeometry((self.viewport().width() - size.width()) // 2, top,
                               size.width(), size.height())
            button.raise_()

        button.set_wanted(wanted)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched in (self.back_to_top, self.line_labels) and event.type() == QEvent.Type.Enter:
            self._set_hover_row(-1)  # over the button or a line's label, no row is hovered

        return super().eventFilter(watched, event)

    # ---- the view's own behaviour ------------------------------------------

    def updateGeometries(self) -> None:
        super().updateGeometries()
        self._place_pinned()

    def scrollTo(self, index: QModelIndex | QPersistentModelIndex,
                 hint: QAbstractItemView.ScrollHint = QAbstractItemView.ScrollHint.EnsureVisible,
                 ) -> None:
        model = self.model()
        pinned = isinstance(model, HistoryModel) and model.has_uncommitted

        if pinned and index.isValid() and index.row() == 0:
            return  # always in view: at the top, or pinned there

        super().scrollTo(index, hint)
        bar = self.verticalScrollBar()

        if pinned and index.isValid() and bar.value() > 0 and index.row() <= bar.value():
            bar.setValue(index.row() - 1)  # it would be under the pinned row

    def keyPressEvent(self, event: QKeyEvent) -> None:
        super().keyPressEvent(event)

        if event.key() == Qt.Key.Key_Home and self.currentIndex().row() == 0:
            self.scrollToTop()  # Ctrl+Home goes to the top, not only to the pinned row

    def fit_row_height(self) -> None:
        """Every row is as tall as the first wants (a tree's uniformRowHeights)."""
        model = self.model()

        if model is not None and model.rowCount():
            hint = self._hint(model.index(0, SUBJECT_COLUMN))  # text: the graph has none
            self.verticalHeader().setDefaultSectionSize(hint.height())

        self._place_pinned()

    def width_hint(self, index: QModelIndex) -> int:
        """The width the view wants for one cell (as sizeHintForColumn, for one row)."""
        return self._hint(index).width()

    def _hint(self, index: QModelIndex) -> QSize:
        self.ensurePolished()
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        return self.itemDelegateForIndex(index).sizeHint(option, index)

    def viewportEvent(self, event: QEvent) -> bool:
        kind = event.type()

        if kind in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove):
            assert isinstance(event, QHoverEvent)
            x, y = int(event.position().x()), int(event.position().y())
            under_pin = self.pinned.isVisible() and y < self.pinned.height()
            button, labels = self.back_to_top, self.line_labels

            if ((button.isVisible() and button.geometry().contains(x, y))
                    or (labels.isVisible() and labels.mask().contains(QPoint(x, y) - labels.pos()))):
                self._set_hover_row(-1)
            else:
                self._set_hover_row(0 if under_pin else self.rowAt(y))
        elif kind == QEvent.Type.HoverLeave:
            self._set_hover_row(-1)

        return super().viewportEvent(event)

    def _set_hover_row(self, row: int) -> None:
        if row == self.hover_row:
            return

        old, self.hover_row = self.hover_row, row
        width = self.viewport().width()

        for r in (old, row):
            if r >= 0:
                self.viewport().update(QRect(0, self.rowViewportPosition(r), width, self.rowHeight(r)))

        if 0 in (old, row):
            self.pinned.update()


class _PinnedRow(QWidget):
    """Row 0, Uncommitted changes, drawn at the top of a scrolled ``HistoryView``
    with the view's own delegate, selection and hover, so it looks just like the
    row; a line under it shows the commits passing beneath. Clicking it selects it."""

    def __init__(self, view: HistoryView):
        super().__init__(view.viewport())
        self._view = view
        self.line = QColor()  # the theme's border_light, set by the panel
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self.hide()

    def paintEvent(self, _event: QPaintEvent) -> None:
        view, model = self._view, self._view.model()

        if model is None or not model.rowCount():
            return

        painter = QPainter(self)
        painter.fillRect(self.rect(), view.palette().color(QPalette.ColorRole.Base))
        header = view.horizontalHeader()
        selection = view.selectionModel()

        for column in range(model.columnCount()):
            if header.isSectionHidden(column):
                continue

            index = model.index(0, column)
            option = QStyleOptionViewItem()
            view.initViewItemOption(option)
            option.rect = QRect(view.columnViewportPosition(column), 0,
                                view.columnWidth(column), self.height())

            if selection is not None and selection.isSelected(index):
                option.state |= QStyle.StateFlag.State_Selected

            view.itemDelegateForIndex(index).paint(painter, option, index)

        if self.line.isValid():
            painter.setPen(self.line)
            painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)

        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        view, model = self._view, self._view.model()

        if model is not None and event.button() == Qt.MouseButton.LeftButton:
            column = max(view.columnAt(int(event.position().x())), 0)
            view.setFocus(Qt.FocusReason.MouseFocusReason)
            view.setCurrentIndex(model.index(0, column))

        event.accept()

    def enterEvent(self, event: QEnterEvent) -> None:
        self._view._set_hover_row(0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        if self._view.hover_row == 0:
            self._view._set_hover_row(-1)

        super().leaveEvent(event)


class _LineLabels(QWidget):
    """The label of each line in the graph whose tip has scrolled above the view,
    at the top of its lane below the pinned row (RZG-82): only tips with a ref, in
    the ref labels' style (``RefLabelPainter``), left to right in lane order, each
    after the last and clear of the top row's own label (none in its dot's lane);
    one with no room to be drawn whole is left out.
    Only the lanes passing the top row are looked at, each tip found by
    ``HistoryModel.line_tip``. The widget is masked to its pills, so the rows under
    the rest take the mouse; a click on a pill reports its tip's row, and its
    tooltip names all the tip's refs."""

    def __init__(self, view: HistoryView):
        super().__init__(view.viewport())
        self._view = view
        # Each label: its rect (the room it was laid out in), its centre in that
        # room, its pills' box, its tip's row, its labels and lane colour.
        self._shown: list[tuple[QRect, float, QRect, int, tuple[RefLabel, ...], int]] = []
        self._striped = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def _lines(self) -> tuple[list[tuple[int, int, int, tuple[RefLabel, ...]]], int, int]:
        """Each lane at the top row with a line whose tip is above, and has refs:
        (lane, colour, the tip's row, its labels); and where the top row's own
        label is, from its left edge to its right (both 0 for none)."""
        view, model = self._view, self._view.model()

        if not isinstance(model, HistoryModel) or model.filtered:
            return [], 0, 0

        row = view.top_row()
        graph_row = model.graph_row(row) if row >= 0 else None

        if graph_row is None:  # at the top: Uncommitted changes
            return [], 0, 0

        own = view.refs.layout(model.ref_labels(row), view.columnWidth(GRAPH_COLUMN),
                               view.graph.node_x(graph_row.lane))
        lines = []

        for lane, _bottom, color in graph_row.upper:  # straight down; drawn lanes only
            if own and lane == graph_row.lane:
                continue

            tip = model.line_tip(lane, row)

            if 0 <= tip < row and (labels := model.ref_labels(tip)):
                lines.append((lane, color, tip, labels))

        self._striped = model.striped(row)
        return lines, own[0].x if own else 0, own[-1].x + own[-1].width if own else 0

    def place(self) -> None:
        """Lay the labels out for where the view is now, and show them over it."""
        view = self._view
        view.refs.set_font(view.font())
        lines, own_left, own_right = self._lines()
        self._shown = []
        refs, graph = view.refs, view.graph
        width, height = view.columnWidth(GRAPH_COLUMN), view.rowHeight(0)
        left = 0  # where the next label may start

        for lane, color, tip, labels in lines:
            if graph.node_x(lane) >= own_left:  # right of the top row's own label
                left = max(left, own_right)
                end = width
            else:
                end = own_left  # up to it

            room = QRect(left, 0, end - left, height)
            centre = graph.node_x(lane) - left
            pills = refs.layout(labels, room.width(), centre)

            if pills[0].width < refs.pill_width(labels[0]):
                continue  # no room for it whole: a shortened name would be lost

            right = left + pills[-1].x + pills[-1].width
            box = QRect(left + pills[0].x, 0, right - left - pills[0].x, height)
            self._shown.append((room, centre, box, tip, labels, color))
            left = right

        if not self._shown:  # an empty mask would be none: the whole cell
            self.hide()
            return

        top = view.pinned.height() if view.pinned_active() else 0
        self.setGeometry(view.columnViewportPosition(GRAPH_COLUMN), top, width, height)
        mask = QRegion()

        for _room, _centre, box, *_rest in self._shown:
            mask = mask.united(QRegion(box))

        self.setMask(mask)
        self.raise_()
        self.show()
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        refs = self._view.refs

        for room, centre, _box, _tip, labels, color in self._shown:
            refs.paint(painter, room, labels, color, centre, self._striped)

        painter.end()

    def event(self, event: QEvent) -> bool:
        if isinstance(event, QHelpEvent) and event.type() == QEvent.Type.ToolTip:
            point = event.pos()

            for _room, _centre, box, _tip, labels, _color in self._shown:
                if box.contains(point):
                    QToolTip.showText(event.globalPos(), "\n".join(lb.text for lb in labels), self)
                    return True

        return super().event(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()

            for _room, _centre, box, tip, *_rest in self._shown:
                if box.contains(point):
                    self._view.tip_clicked.emit(tip)
                    break

        event.accept()


_CELL_STATES = QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus


class _RowHoverDelegate(QStyledItemDelegate):
    """Marks every cell of the hovered row as hovered, as a tree view does, and
    paints a row's stripe (its BackgroundRole) under it: the stylesheet's item
    rule keeps Qt from painting that brush itself. Draws the graph column over the
    cell (``GraphPainter``), and a commit's ref label over its dot (``RefLabelPainter``)."""

    def __init__(self, view: HistoryView):
        super().__init__(view)
        self._view = view

    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)

        if index.row() == self._view.hover_row:
            option.state |= QStyle.StateFlag.State_MouseOver
        else:
            option.state &= ~QStyle.StateFlag.State_MouseOver

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        stripe = index.data(Qt.ItemDataRole.BackgroundRole)

        if isinstance(stripe, QBrush):
            painter.fillRect(option.rect, stripe)  # hover and selection are drawn over it

        model = index.model()
        column = index.column()

        if column != GRAPH_COLUMN or not isinstance(model, HistoryModel):
            super().paint(painter, option, index)
            pattern = model.highlight if isinstance(model, HistoryModel) else None

            if pattern is not None and column in (SUBJECT_COLUMN, AUTHOR_COLUMN):
                self._paint_matches(painter, option, index, pattern)

            return

        # A graph cell has no text: the style draws only its hover, selection
        # or focus. Asking it for a plain cell costs more than the graph.
        if (option.state & _CELL_STATES) or index.row() == self._view.hover_row:
            super().paint(painter, option, index)

        row = index.row()
        graph = self._view.graph

        if model.has_uncommitted and row == 0:
            graph.paint_uncommitted(painter, option.rect, model.graph_row(1))
        elif model.filtered:  # no graph (RZG-88): the label at the first lane
            self._paint_refs(painter, option, model, row, 0, graph.node_x(0))
        elif (graph_row := model.graph_row(row)) is not None:
            graph.paint(painter, option.rect, graph_row,
                        joined_above=model.has_uncommitted and row == 1)
            # over the dot (RZG-86)
            self._paint_refs(painter, option, model, row, graph_row.color,
                             graph.node_x(graph_row.lane))

    def _paint_refs(self, painter: QPainter, option: QStyleOptionViewItem, model: HistoryModel,
                    row: int, lane_color: int, centre: float) -> None:
        """Row ``row``'s ref labels, if it has any, centred on ``centre``."""
        labels = model.ref_labels(row)

        if labels:  # the font is set only for a row that has some
            refs = self._view.refs
            refs.set_font(option.font)
            refs.paint(painter, option.rect, labels, lane_color, centre, model.striped(row))

    def _paint_matches(self, painter: QPainter, option: QStyleOptionViewItem,
                       index: QModelIndex | QPersistentModelIndex,
                       pattern: re.Pattern[str]) -> None:
        """Fill the filter's matches in the cell's text (RZG-88): over what the style
        drew, then the text again over the fill, clipped to it."""
        text = index.data(Qt.ItemDataRole.DisplayRole)

        if not text:
            return

        spans = [(m.start(), m.end()) for m in pattern.finditer(text) if m.end() > m.start()]

        if not spans:
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        view = self._view
        style = view.style()
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, view)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, view) + 1
        rect = rect.adjusted(margin, 0, -margin, 0)
        metrics = QFontMetrics(opt.font)
        shown = metrics.elidedText(text, opt.textElideMode, rect.width())
        visible = len(text) if shown == text else max(len(shown) - 1, 0)  # before the "…"
        top = rect.top() + (rect.height() - metrics.height()) // 2
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(view.find_text)

        for start, end in spans:
            end = min(end, visible)

            if start >= end:
                continue

            x0 = rect.left() + metrics.horizontalAdvance(text[:start])
            x1 = rect.left() + metrics.horizontalAdvance(text[:end])
            fill = QRect(x0, top, x1 - x0, metrics.height()).intersected(rect)
            painter.setClipRect(fill)
            painter.fillRect(fill, view.find_match)
            painter.drawText(rect, int(opt.displayAlignment), shown)

        painter.restore()
