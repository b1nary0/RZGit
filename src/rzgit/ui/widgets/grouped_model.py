"""The rows of a GroupedTree, as a Qt model (spec §5.1, RZG-173).

``GroupedItem`` is a row: plain Python, with the reads and setters of
``QTreeWidgetItem`` the panels use (``text``, ``data``, ``setForeground``,
``child``…), so a panel builds its rows as it did on a ``QTreeWidget``.
``GroupedModel`` shows them: Qt asks it only for the rows on screen, so a render
of 10k files costs the Python rows, not 10k Qt items, and a selection is a range
per parent, not a flag per item. Items are built before they join the model, all at
once (``reset``); a setter on an item already shown tells the view (``dataChanged``).
An item's expanded and selected state is the view's, as with ``QTreeWidgetItem``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    QAbstractItemModel,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
)
from PySide6.QtGui import QBrush, QColor, QFont

if TYPE_CHECKING:
    from rzgit.ui.widgets.grouped_tree import GroupedTree

_Role = Qt.ItemDataRole
_Index = QModelIndex | QPersistentModelIndex
_DEFAULT_FLAGS = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
_Select = QItemSelectionModel.SelectionFlag
_ROOT = QModelIndex()  # the invisible root, as a default argument


class GroupedItem:
    """A row of a GroupedTree: its values per column and role, its flags and its
    rows. As ``QTreeWidgetItem``: the display role is its text, and a value not set
    reads as None (a brush, font or text as an empty one). Unlike it, a text keeps a
    lone surrogate (a byte that isn't UTF-8): Qt drops it only when it shows it."""

    __slots__ = ("_children", "_flags", "_model", "_parent", "_row", "_values")

    def __init__(self, texts: Sequence[str] = ()):
        self._values: list[dict[int, Any]] = [{_Role.DisplayRole: text} for text in texts]
        self._flags = _DEFAULT_FLAGS
        self._children: list[GroupedItem] = []
        self._parent: GroupedItem | None = None
        self._row = 0  # its row under its parent (or at the top)
        self._model: GroupedModel | None = None  # set on top-level rows when shown

    # ---- values -----------------------------------------------------------

    def data(self, column: int, role: int) -> Any:
        if role == _Role.EditRole:
            role = _Role.DisplayRole

        values = self._values[column] if column < len(self._values) else None
        return values.get(role) if values is not None else None

    def setData(self, column: int, role: int, value: Any) -> None:
        if role == _Role.EditRole:
            role = _Role.DisplayRole

        while len(self._values) <= column:
            self._values.append({})

        self._values[column][role] = value

        if (model := self.model()) is not None:
            model.item_changed(self, column)

    def text(self, column: int) -> str:
        return self.data(column, _Role.DisplayRole) or ""

    def setText(self, column: int, text: str) -> None:
        self.setData(column, _Role.DisplayRole, text)

    def toolTip(self, column: int) -> str:
        return self.data(column, _Role.ToolTipRole) or ""

    def setToolTip(self, column: int, tip: str) -> None:
        self.setData(column, _Role.ToolTipRole, tip)

    def foreground(self, column: int) -> QBrush:
        return QBrush(self.data(column, _Role.ForegroundRole) or QBrush())

    def setForeground(self, column: int, brush: QBrush | QColor) -> None:
        self.setData(column, _Role.ForegroundRole, brush)

    def background(self, column: int) -> QBrush:
        return QBrush(self.data(column, _Role.BackgroundRole) or QBrush())

    def setBackground(self, column: int, brush: QBrush | QColor) -> None:
        self.setData(column, _Role.BackgroundRole, brush)

    def font(self, column: int) -> QFont:
        return QFont(self.data(column, _Role.FontRole) or QFont())

    def setFont(self, column: int, font: QFont) -> None:
        self.setData(column, _Role.FontRole, font)

    def setTextAlignment(self, column: int, alignment: Qt.AlignmentFlag) -> None:
        self.setData(column, _Role.TextAlignmentRole, alignment)

    def flags(self) -> Qt.ItemFlag:
        return self._flags

    def setFlags(self, flags: Qt.ItemFlag) -> None:
        self._flags = flags

    # ---- rows -------------------------------------------------------------

    def parent(self) -> GroupedItem | None:
        return self._parent

    def child(self, row: int) -> GroupedItem | None:
        return self._children[row] if 0 <= row < len(self._children) else None

    def childCount(self) -> int:
        return len(self._children)

    def addChild(self, item: GroupedItem) -> None:
        self.addChildren((item,))

    def addChildren(self, items: Iterable[GroupedItem]) -> None:
        """Before the item is shown: the model counts rows only when it's reset."""
        children = self._children

        for item in items:
            item._parent, item._row = self, len(children)
            children.append(item)

    def model(self) -> GroupedModel | None:
        item = self

        while item._parent is not None:
            item = item._parent

        return item._model

    # ---- the view's state, as QTreeWidgetItem has it ----------------------

    def _view(self) -> tuple[GroupedTree, QModelIndex] | None:
        model = self.model()
        return (model.view, model.index_of(self)) if model is not None else None

    def isExpanded(self) -> bool:
        return (shown := self._view()) is not None and shown[0].isExpanded(shown[1])

    def setExpanded(self, expanded: bool) -> None:
        if (shown := self._view()) is not None:
            shown[0].setExpanded(shown[1], expanded)

    def isSelected(self) -> bool:
        return ((shown := self._view()) is not None
                and shown[0].selectionModel().isSelected(shown[1]))

    def setSelected(self, selected: bool) -> None:
        if (shown := self._view()) is not None:
            flags = _Select.Rows | (_Select.Select if selected else _Select.Deselect)
            shown[0].selectionModel().select(shown[1], flags)

    def isFirstColumnSpanned(self) -> bool:
        if (shown := self._view()) is None:
            return False

        view, index = shown
        return view.isFirstColumnSpanned(index.row(), index.parent())


class GroupedModel(QAbstractItemModel):
    """The rows of one GroupedTree, ``view``: its top-level items, and the column
    labels. ``reset`` shows a new set of rows."""

    def __init__(self, view: GroupedTree):
        super().__init__(view)
        self.view = view
        self._top: list[GroupedItem] = []
        self._labels: list[str] = []
        self._columns = 1

    # ---- what is shown ----------------------------------------------------

    def reset(self, items: list[GroupedItem]) -> None:
        """Show ``items`` (built, with their rows) in place of the rows shown."""
        self.beginResetModel()

        for item in self._top:
            item._model = None

        for row, item in enumerate(items):
            item._parent, item._row, item._model = None, row, self

        self._top = items
        self.endResetModel()

    @property
    def top(self) -> list[GroupedItem]:
        return self._top

    def set_columns(self, count: int) -> None:
        self.beginResetModel()
        self._columns = count
        self.endResetModel()

    def set_labels(self, labels: Sequence[str]) -> None:
        self._labels = list(labels)

        if len(labels) > self._columns:
            self.set_columns(len(labels))

        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, self._columns - 1)

    def item_changed(self, item: GroupedItem, column: int) -> None:
        index = self.index_of(item, column)
        self.dataChanged.emit(index, index)

    # ---- items and indexes --------------------------------------------------

    def item(self, index: _Index) -> GroupedItem | None:
        return index.internalPointer() if index.isValid() else None

    def index_of(self, item: GroupedItem, column: int = 0) -> QModelIndex:
        return self.createIndex(item._row, column, item)

    def rows_under(self, parent: _Index) -> list[GroupedItem]:
        item = self.item(parent)
        return item._children if item is not None else self._top

    # ---- QAbstractItemModel -------------------------------------------------

    # Qt calls these for every row it lays out (all the rows of an open tree), so
    # each reads the item straight from the index, with no helper call.

    def index(self, row: int, column: int, parent: _Index = _ROOT) -> QModelIndex:
        rows = parent.internalPointer()._children if parent.isValid() else self._top

        if 0 <= row < len(rows) and 0 <= column < self._columns:
            return self.createIndex(row, column, rows[row])

        return QModelIndex()

    def parent(self, index: _Index | None = None) -> Any:  # QObject.parent() too
        if index is None:
            return QObject.parent(self)
        if not index.isValid() or (up := index.internalPointer()._parent) is None:
            return QModelIndex()

        return self.createIndex(up._row, 0, up)

    def rowCount(self, parent: _Index = _ROOT) -> int:
        if not parent.isValid():
            return len(self._top)

        return 0 if parent.column() > 0 else len(parent.internalPointer()._children)

    def columnCount(self, parent: _Index = _ROOT) -> int:  # noqa: ARG002 (Qt's signature)
        return self._columns

    def hasChildren(self, parent: _Index = _ROOT) -> bool:
        if not parent.isValid():
            return bool(self._top)

        return parent.column() == 0 and bool(parent.internalPointer()._children)

    def data(self, index: _Index, role: int = _Role.DisplayRole) -> Any:
        return index.internalPointer().data(index.column(), role) if index.isValid() else None

    def flags(self, index: _Index) -> Qt.ItemFlag:
        return index.internalPointer()._flags if index.isValid() else Qt.ItemFlag.NoItemFlags

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = _Role.DisplayRole) -> Any:
        if (orientation is Qt.Orientation.Horizontal and role == _Role.DisplayRole
                and section < len(self._labels)):
            return self._labels[section]

        return None
