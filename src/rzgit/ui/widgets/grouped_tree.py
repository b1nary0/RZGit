"""A tree whose top-level rows can be group headings (spec §5.1, RZG-53).

A ``QTreeView`` over a ``GroupedModel`` (RZG-173): Qt reads only the rows on
screen, so a render or a selection of 10k rows doesn't cost 10k Qt items. It keeps
the ``QTreeWidget`` calls its panels use (``topLevelItem``, ``currentItem``,
``selectedItems``, ``itemDoubleClicked``…), on ``GroupedItem`` rows.

The file panels, Branches and Stashes show their rows with ``fill``, one render
for all three (RZG-148): ``SortOptions.arrange``'s pinned rows, then a heading per
group with its rows, or the rows alone when not grouped. A heading spans the columns, shows the
group's name and count in bold, and is coloured from the theme's
``group_header_*`` tokens: its background is painted under the row in
``drawRow``, since the app's stylesheet ignores an item's own background. It folds by its arrow or a double-click, and a
folded one stays folded by its group while the app runs (``fold_headings``
puts that back after each render). With ``selectable_headings`` off
(Branches, Stashes) a heading can't be selected: a click on one leaves the
selection as it is, and the arrow keys skip it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRect,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QAbstractItemView, QStyleOptionViewItem, QTreeView, QWidget

from rzgit.core.sort_options import Group
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.widgets.grouped_model import GroupedItem, GroupedModel
from rzgit.ui.widgets.plain_text import plain_tip

HEADING = Qt.ItemDataRole.UserRole + 16  # a heading's (grouping key, group name)

_Cursor = QAbstractItemView.CursorAction
_UPWARD = (_Cursor.MoveUp, _Cursor.MovePrevious, _Cursor.MovePageUp, _Cursor.MoveEnd)


def heading_key(item: GroupedItem | None) -> tuple[str, str] | None:
    """The (grouping key, group name) of a heading row; None for any other row."""
    return item.data(0, HEADING) if item is not None else None


class GroupedTree(QTreeView):
    # QTreeWidget's signals, on GroupedItem rows. Sent by the tree, so blocking its
    # signals blocks them, as a QTreeWidget's.
    itemSelectionChanged = Signal()
    currentItemChanged = Signal(object, object)  # current, previous (GroupedItem or None)
    itemDoubleClicked = Signal(object, int)  # GroupedItem, column
    itemExpanded = Signal(object)  # GroupedItem
    itemCollapsed = Signal(object)  # GroupedItem

    def __init__(self, theme: AppTheme, selectable_headings: bool = False,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.selectable_headings = selectable_headings  # before the model: Qt asks for it
        self._folded: set[tuple[str, str]] = set()  # headings the user folded
        self._filling = False  # in fill: its own expands aren't the user's
        self._headings: list[GroupedItem] = []  # the last fill's
        self._model = GroupedModel(self)
        self.setModel(self._model)
        # Every row is one line of the same font (a heading's bold too): with this Qt
        # takes the first row's height for all, rather than asking each of 10k rows
        # for its size on every layout and selection (RZG-173).
        self.setUniformRowHeights(True)
        self._colors(theme)
        self.setIndentation(theme.metrics.tree_indent)
        selection = self.selectionModel()
        selection.selectionChanged.connect(lambda *_: self.itemSelectionChanged.emit())
        selection.currentChanged.connect(
            lambda now, before: self.currentItemChanged.emit(self.itemFromIndex(now),
                                                             self.itemFromIndex(before)))
        self.doubleClicked.connect(
            lambda index: self.itemDoubleClicked.emit(self.itemFromIndex(index), index.column()))
        self.expanded.connect(lambda index: self.itemExpanded.emit(self.itemFromIndex(index)))
        self.collapsed.connect(lambda index: self.itemCollapsed.emit(self.itemFromIndex(index)))
        self.itemCollapsed.connect(lambda item: self._set_folded(item, True))
        self.itemExpanded.connect(lambda item: self._set_folded(item, False))

    # ---- QTreeWidget's calls ---------------------------------------------------

    def setColumnCount(self, count: int) -> None:
        self._model.set_columns(count)

    def columnCount(self) -> int:
        return self._model.columnCount()

    def setHeaderLabels(self, labels: Sequence[str]) -> None:
        self._model.set_labels(labels)

    def topLevelItemCount(self) -> int:
        return len(self._model.top)

    def topLevelItem(self, row: int) -> GroupedItem | None:
        top = self._model.top
        return top[row] if 0 <= row < len(top) else None

    def itemFromIndex(self, index: QModelIndex | QPersistentModelIndex) -> GroupedItem | None:
        return self._model.item(index)

    def indexFromItem(self, item: GroupedItem | None, column: int = 0) -> QModelIndex:
        return self._model.index_of(item, column) if item is not None else QModelIndex()

    def itemAt(self, pos: QPoint) -> GroupedItem | None:
        return self.itemFromIndex(self.indexAt(pos))

    def visualItemRect(self, item: GroupedItem | None) -> QRect:
        """The whole row, as QTreeWidget's: its first shown column's rect to its last's."""
        index, header = self.indexFromItem(item), self.header()
        shown = [header.logicalIndex(v) for v in range(header.count())
                 if not header.isSectionHidden(header.logicalIndex(v))]

        if not index.isValid() or not shown:
            return QRect()

        return (self.visualRect(index.siblingAtColumn(shown[0]))
                | self.visualRect(index.siblingAtColumn(shown[-1])))

    def scrollToItem(self, item: GroupedItem) -> None:
        self.scrollTo(self.indexFromItem(item))

    def currentItem(self) -> GroupedItem | None:
        return self.itemFromIndex(self.currentIndex())

    def setCurrentItem(self, item: GroupedItem | None) -> None:
        self.setCurrentIndex(self.indexFromItem(item) if item is not None else QModelIndex())

    def selectedItems(self) -> list[GroupedItem]:
        """The selected rows, read from the selection's ranges: a range of 10k rows
        is one slice, not 10k indexes."""
        found: list[GroupedItem] = []

        for part in self.selectionModel().selection():
            rows = self._model.rows_under(part.parent())
            found.extend(rows[part.top():part.bottom() + 1])

        return list({id(item): item for item in found}.values())  # once each, columns aside

    def select_items(self, items: list[GroupedItem]) -> None:
        """Select ``items`` in place of the selection, one range per run of rows."""
        self.selectionModel().select(self.runs(items),
                                     QItemSelectionModel.SelectionFlag.ClearAndSelect
                                     | QItemSelectionModel.SelectionFlag.Rows)

    def runs(self, items: list[GroupedItem]) -> QItemSelection:
        """``items`` as one range per run of neighbouring rows under each parent: N
        rows one by one would leave N ranges, which Qt checks one by one."""
        by_parent: dict[int, tuple[GroupedItem | None, list[int]]] = {}

        for item in items:
            by_parent.setdefault(id(item.parent()), (item.parent(), []))[1].append(item._row)

        model, runs = self._model, QItemSelection()

        for parent, numbers in by_parent.values():
            under = model.index_of(parent) if parent is not None else QModelIndex()
            numbers.sort()
            start = end = numbers[0]

            for n in numbers[1:]:
                if n != end + 1:  # a gap: the run ends
                    runs.select(model.index(start, 0, under), model.index(end, 0, under))
                    start = n

                end = n

            runs.select(model.index(start, 0, under), model.index(end, 0, under))

        return runs

    def selectAll(self) -> None:
        """As Qt's (every row shown; nothing in single selection), as one range per
        parent read from the rows: Qt's own asks the model for each row's parent, a
        Python call per row (RZG-173)."""
        mode = self.selectionMode()

        if mode in (QAbstractItemView.SelectionMode.SingleSelection,
                    QAbstractItemView.SelectionMode.NoSelection):
            return

        model, every = self._model, QItemSelection()
        last = model.columnCount() - 1
        stack: list[tuple[QModelIndex, list[GroupedItem]]] = [(QModelIndex(), model.top)]

        while stack:
            under, rows = stack.pop()

            if rows:
                every.select(model.index(0, 0, under), model.index(len(rows) - 1, last, under))

            for item in rows:
                if item._children and self.isExpanded(index := model.index_of(item)):
                    stack.append((index, item._children))

        self.selectionModel().select(every, QItemSelectionModel.SelectionFlag.ClearAndSelect
                                     | QItemSelectionModel.SelectionFlag.Rows)

    def clear(self) -> None:
        self._model.reset([])
        self._headings = []

    def all_items(self) -> list[GroupedItem]:
        """Every row, headings included, in tree order."""
        found: list[GroupedItem] = []
        stack = list(reversed(self._model.top))

        while stack:
            item = stack.pop()
            found.append(item)
            stack.extend(reversed(item._children))

        return found

    def _colors(self, theme: AppTheme) -> None:
        self._bg = QColor(theme.colors.group_header_bg)
        self._text = QColor(theme.colors.group_header_text)

    def set_theme(self, theme: AppTheme) -> None:
        """Colour the headings from ``theme``, those shown and those made later."""
        self._colors(theme)

        for item in self.headings():
            item.setForeground(0, self._text)

        self.viewport().update()

    def drawRow(self, painter: QPainter, option: QStyleOptionViewItem,
                index: QModelIndex | QPersistentModelIndex) -> None:
        """A heading's background under the whole row, its arrow too; hover and
        selection are drawn over it."""
        if index.data(HEADING) is not None:
            painter.fillRect(option.rect, self._bg)

        super().drawRow(painter, option, index)

    # ---- the render -----------------------------------------------------------

    def fill(self, top: list[Any], groups: list[Group] | None,
             rows_of: Callable[[list[Any]], list[GroupedItem]], *,
             first: Sequence[GroupedItem] = (), last: Sequence[GroupedItem] = (),
             decorated: bool | None = None, expand_all: bool = False) -> None:
        """Show ``SortOptions.arrange``'s ``top`` and ``groups`` in place of the rows:
        ``first``, ``top``'s rows, each group's under its heading, then ``last``.
        ``rows_of`` makes the rows of items already in order (a list, so a file
        list's folder tree fits). The root is decorated when ``decorated`` (default:
        when grouped); ``expand_all`` opens every row before the headings the user
        folded are folded again; its own expands never count as the user's. Its caller
        blocks the signals around it with what it does besides (restoring the
        selection), as each knows its own rows."""
        items = [*first, *(rows_of(top) if top else ())]  # grouped, often no pins

        headings = []

        for group in groups or ():
            heading = self.heading(group)
            heading.addChildren(rows_of(group.items))
            headings.append(heading)

        items.extend(headings)

        items.extend(last)
        self._filling = True

        try:
            self.setRootIsDecorated(groups is not None if decorated is None else decorated)
            self._model.reset(items)
            self._headings = headings

            if expand_all:
                self.expandAll()

            self.fold_headings()
        finally:
            self._filling = False

    # ---- headings ------------------------------------------------------------

    def heading(self, group: Group) -> GroupedItem:
        """A heading row for ``group``, showing how many items it has. Its rows are
        added as its children. ``fill`` makes them."""
        item = GroupedItem([f"{group.name} ({len(group.items):,})"])
        item.setData(0, HEADING, (group.key, group.name))
        item.setToolTip(0, plain_tip(group.name))
        font = item.font(0)
        font.setBold(True)
        item.setFont(0, font)
        item.setForeground(0, self._text)

        if not self.selectable_headings:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)

        return item

    def fold_headings(self) -> None:
        """After the rows are added: headings span the columns, and those the user
        folded are folded again; the others are open."""
        for item in self.headings():
            index = self.indexFromItem(item)
            self.setFirstColumnSpanned(index.row(), QModelIndex(), True)
            self.setExpanded(index, heading_key(item) not in self._folded)

    def clear_folded(self) -> None:
        """Another repository: every heading starts open."""
        self._folded.clear()

    def _set_folded(self, item: GroupedItem | None, folded: bool) -> None:
        key = heading_key(item)

        if key is None or self._filling:
            return

        if folded:
            self._folded.add(key)
        else:
            self._folded.discard(key)

    def headings(self) -> list[GroupedItem]:
        """The group headings of the last ``fill``, in order (no walk over the rows)."""
        return list(self._headings)

    def rows(self) -> list[GroupedItem]:
        """Every row that isn't a heading, in tree order."""
        return [item for item in self.all_items() if heading_key(item) is None]

    # ---- headings that can't be selected ---------------------------------------

    def _fixed(self, index: QModelIndex | QPersistentModelIndex) -> bool:
        return (not self.selectable_headings and index.isValid()
                and index.data(HEADING) is not None)

    def selectionCommand(self, index: QModelIndex | QPersistentModelIndex,
                         event: QEvent | None = None) -> QItemSelectionModel.SelectionFlag:
        if self._fixed(index):  # a click on a heading keeps the selection
            return QItemSelectionModel.SelectionFlag.NoUpdate

        return super().selectionCommand(index, event)

    def moveCursor(self, action: QAbstractItemView.CursorAction,
                   modifiers: Qt.KeyboardModifier) -> QModelIndex:
        """The arrow keys (and Home, End, Page Up and Down) skip headings that
        can't be selected: on past them, or back if there is nothing further."""
        index = super().moveCursor(action, modifiers)

        if not self._fixed(index):
            return index

        down = action not in _UPWARD

        for forward in (down, not down):
            found = index

            while self._fixed(found):
                found = self.indexBelow(found) if forward else self.indexAbove(found)

            if found.isValid():
                return found

        return self.currentIndex()
