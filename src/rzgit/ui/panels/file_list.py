"""One source's changed files, as a folder tree or a flat list (spec §5.4).

The body of the Unstaged Files (``FilesPanel``), Staged Files
(``StagedPanel``) and Commit Files (``CommitFilesPanel``) panels: a panel
never imports another, so they share this widget. With ``FileSource.COMMIT``
it lists ``viewer.commit_files``, and has no staging actions or double-click. Each row is one ``FileSelection``. A list shows only the rows of
``selection.files`` that are its own, so one of the two holds the selection
at a time, and Selection decides what stays selected after a refresh (§4.2).
With Show Files as Tree on, files sit under folder rows (``file_tree.py``);
selecting a folder selects every file under it. Sort By (RZG-43): the owning
panel's ``SortMenu`` orders the rows, inside each folder in the tree. Group By
(RZG-53): Status puts the rows under a heading per status (``GroupedTree``),
each with its own folder tree; a heading is selected like a folder.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from types import MappingProxyType
from typing import Any

from PySide6.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    QRect,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import QAbstractItemView, QMenu, QVBoxLayout, QWidget

from rzgit.core.selection import FileSelection, FileSource, other_source, rows_for
from rzgit.core.sort_options import GroupOption, SortOption, SortOptions
from rzgit.git.git_models import FileStatus
from rzgit.ui.panels.file_tree import FolderNode, build_tree, file_label, sort_tree
from rzgit.ui.panels.panel import PanelContext
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.widgets.column_header import ColumnHeader
from rzgit.ui.widgets.context_menu import show_menu
from rzgit.ui.widgets.exact_text import ExactText
from rzgit.ui.widgets.grouped_model import GroupedItem
from rzgit.ui.widgets.grouped_tree import GroupedTree, heading_key
from rzgit.ui.widgets.plain_text import plain_tip
from rzgit.ui.widgets.sort_menu import SortMenu

STATUS_LABELS = MappingProxyType({
    "M": "Modified",
    "A": "Added",
    "D": "Deleted",
    "R": "Renamed",
    "C": "Copied",
    "U": "Conflict",
    "T": "Type changed",
    "?": "Untracked",
})
# The status column's letter; the label is the tooltip. Untracked is U, as in
# VS Code, so a conflict is "!".
STATUS_LETTERS = MappingProxyType({"M": "M", "A": "A", "D": "D", "R": "R", "C": "C", "U": "!", "T": "T", "?": "U"})

COLUMNS = ("Name", "Status")  # the column labels (spec §5.2)
_STATUS_COLUMN = 1
_FOLDER = Qt.ItemDataRole.UserRole + 1  # the folder path of a folder row

Row = tuple[FileStatus, str]  # a file row: its status and code (see rows_for())


# Group By Status (RZG-53): a heading per status, in this order.
STATUS_GROUPS = MappingProxyType({
    "U": "Conflicted",
    "M": "Modified",
    "T": "Type changed",
    "A": "Added",
    "D": "Deleted",
    "R": "Renamed",
    "C": "Copied",
    "?": "Untracked",
})


def _status_letter(row: Row) -> str:
    return STATUS_LETTERS.get(row[1], row[1])


def _status_group(row: Row) -> str:
    return STATUS_GROUPS.get(row[1], row[1])


# Sort By and Group By (spec §5.4), the same in the three file panels, each
# saving its own. Name is git's path order when flat, by name in each folder in the tree.
SORTS: SortOptions[Row] = SortOptions((
    SortOption("name", "Name", column="Name"),
    SortOption("status", "Status", _status_letter, column="Status"),
), groups=(
    GroupOption("status", "Status", _status_group, order=tuple(STATUS_GROUPS.values())),
))


class _FileRow(GroupedItem):
    """A file row. Its tooltip, status colour and alignment are made when Qt asks,
    which it does only for the rows on screen (RZG-173): made for each of 10k rows,
    they were most of a render."""

    __slots__ = ("_brush", "_code", "_path")

    def __init__(self, texts: list[str], path: str, code: str, brush: QBrush):
        super().__init__(texts)
        self._path, self._code, self._brush = path, code, brush

    def data(self, column: int, role: int) -> Any:
        if (value := super().data(column, role)) is not None:
            return value
        if role == Qt.ItemDataRole.ToolTipRole:
            return plain_tip(f"{self._path} · {STATUS_LABELS.get(self._code, self._code)}")

        if column == _STATUS_COLUMN:
            if role == Qt.ItemDataRole.ForegroundRole:
                return self._brush
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return Qt.AlignmentFlag.AlignCenter

        return None


class _GuidedTree(GroupedTree):
    """A tree that draws a faint vertical guide for each folder level, as in
    VS Code, so a file's folder is easy to follow; under group headings when
    grouped, whose own level has no guide.

    ``choice_changed``: the current row or the selection changed, once per user
    action (spec §4.2, RZG-131). On a click Qt moves the current row before it
    changes the selection; both happen inside one mouse or key event, so they are
    gathered and sent once after it. A change made in code is sent at once."""

    choice_changed = Signal()
    guide_color = QColor()
    guides_from = 0  # the first level with guides: 1 under group headings

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._in_event = 0  # input events being handled (one may nest another)
        self._changed_in_event = False
        self.itemSelectionChanged.connect(self._on_changed)
        self.currentItemChanged.connect(self._on_changed)

    def _on_changed(self, *_args: object) -> None:
        if self._in_event:
            self._changed_in_event = True
        else:
            self.choice_changed.emit()

    @contextmanager
    def _one_choice(self) -> Iterator[None]:
        """Changes made while handling one input event go out once, after it."""
        self._in_event += 1

        try:
            yield
        finally:
            self._in_event -= 1

            if not self._in_event and self._changed_in_event:
                self._changed_in_event = False
                self.choice_changed.emit()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        with self._one_choice():
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        with self._one_choice():
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        with self._one_choice():
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        with self._one_choice():
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        with self._one_choice():
            super().keyPressEvent(event)

    def drawBranches(self, painter: QPainter, rect: QRect, index: QModelIndex) -> None:
        super().drawBranches(painter, rect, index)
        depth, parent = 0, index.parent()

        while parent.isValid():
            depth, parent = depth + 1, parent.parent()

        if depth <= self.guides_from or not self.guide_color.isValid():
            return

        indent = self.indentation()
        painter.save()
        painter.setPen(QPen(self.guide_color, 1))

        for level in range(self.guides_from, depth):  # under each ancestor folder's arrow
            x = rect.left() + level * indent + indent // 2
            painter.drawLine(x, rect.top(), x, rect.bottom())

        painter.restore()


class FileList(QWidget):
    """The changed files of one ``source``, as a folder tree or a flat list;
    the body of the Unstaged Files, Staged Files and Commit Files panels."""

    count_changed = Signal(int)  # files after each render: for the header
    count = 0  # files after the last render

    def __init__(self, ctx: PanelContext, source: FileSource,
                 menu: tuple[list[QAction], list[QAction]], panel_id: str,
                 sort: SortMenu, parent: QWidget | None = None):
        """``panel_id``: the owning panel's, which keys its column choices;
        ``sort``: its Sort By menu (made by the panel, so it is there before the list)."""
        super().__init__(parent)
        self.ctx, self.source, self._menu_actions = ctx, source, menu
        self.sort = sort
        self._showing = False  # putting Selection on screen: not the user's choice
        # Passing the user's choice to Selection: the tree already shows it, and
        # mid-click it is half done (current moved, not selected yet), so putting
        # Selection back would undo the click.
        self._choosing = False
        self._rendered_theme: AppTheme | None = None
        # Folders the user collapsed: (their heading's group name, or None, path).
        self._collapsed: set[tuple[str | None, str]] = set()
        # The rows of the last render (RZG-164), noted as they are made, so a
        # selection touches only its own rows: each file row's file, by id(item); each
        # file's row; its folder rows; and the files in tree order, worked out when a
        # selection first needs it (RZG-173: none of it walks the rows on a render).
        self._file_of: dict[int, FileSelection] = {}
        self._row_of: dict[FileSelection, GroupedItem] = {}
        self._order: dict[FileSelection, int] | None = None
        self._folders: list[GroupedItem] = []

        self._tree = _GuidedTree(ctx.theme.current, selectable_headings=True)
        self.labels = ColumnHeader(panel_id, ctx.columns, ctx.theme.current)
        self._tree.setHeader(self.labels)
        self._tree.setColumnCount(len(COLUMNS))
        self._tree.setHeaderLabels(COLUMNS)
        sort.attach(self.labels)
        sort.order_changed.connect(self._on_sorted)
        self._tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._tree)

        self._tree.choice_changed.connect(self._on_user_selection)  # once per action (§4.2)
        self._tree.itemDoubleClicked.connect(self._on_double_click)
        self._tree.itemCollapsed.connect(lambda item: self._set_collapsed(item, True))
        self._tree.itemExpanded.connect(lambda item: self._set_collapsed(item, False))
        self.ctx.actions.file_tree.toggled.connect(self.render)
        self._tree.customContextMenuRequested.connect(self._show_menu)

        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self._tree)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(lambda: self.move_rows(self._tree.selectedItems()))

        session = self.ctx.session

        if source is FileSource.COMMIT:
            self.ctx.viewer.commit_files_changed.connect(self.render)
        else:
            session.status_changed.connect(self.render)

        session.repo_changed.connect(self._clear_collapsed)
        self.ctx.selection.files_changed.connect(self._show_selection)
        self.ctx.selection.file_changed.connect(self._show_selection)

    # ---- rendering -------------------------------------------------------

    def _changes(self) -> tuple[FileStatus, ...]:
        if self.source is FileSource.COMMIT:
            return self.ctx.viewer.commit_files or ()

        return self.ctx.session.status

    @property
    def tree(self) -> _GuidedTree:
        """The rows: files, under headings and (in a tree layout) folders.
        A read for tests, screenshots and scripting (spec §5.2)."""
        return self._tree

    def render(self, *_args: object) -> None:
        theme = self._rendered_theme = self.ctx.theme.current
        commit = self.ctx.viewer.commit_files_sha if self.source is FileSource.COMMIT else None
        as_tree = self.ctx.actions.file_tree.isChecked()
        brushes: dict[str, QBrush] = {}  # one per status code
        file_of: dict[int, FileSelection] = {}  # each file row's, by id(item)
        row_of: dict[FileSelection, GroupedItem] = {}  # each file's row
        folders: list[GroupedItem] = []  # the folder rows

        def file_item(f: FileStatus, code: str) -> GroupedItem:
            # Renames are staged, or committed.
            orig = f.orig_path if self.source is not FileSource.WORKTREE else None

            if as_tree:
                text = file_label(f.path, orig)
            else:
                text = f"{orig} → {f.path}" if orig else f.path

            if (brush := brushes.get(code)) is None:
                brush = brushes[code] = QBrush(QColor(theme.status_color(code)))

            item = _FileRow([text, STATUS_LETTERS.get(code, code)], f.path, code, brush)
            chosen = FileSelection(f.path, self.source, commit)
            file_of[id(item)], row_of[chosen] = chosen, item
            return item

        changes = rows_for(self._changes(), self.source)
        muted = QColor(theme.colors.text_muted)

        def items_of(changes: list[Row]) -> list[GroupedItem]:
            """The rows of ``changes``, which are in order (``arrange``'s): a list, or
            in a tree layout their folder tree, sorted folder by folder."""
            if not as_tree:
                return [file_item(f, code) for f, code in changes]

            root = build_tree((f.path, (f, code)) for f, code in changes)
            order = self.sort.order
            by_name = order.key == SORTS.default.key
            sort_tree(root, lambda files: self.sort.apply(files, of=lambda node: node.data),
                      folders_reversed=by_name and order.reversed)
            return self._tree_items(root, file_item, muted, folders)

        top, groups = self.sort.arrange(changes)
        self._tree.set_theme(theme)
        nested = as_tree or groups is not None
        blocked = self._tree.blockSignals(True)

        try:
            self._tree.guide_color = QColor(theme.colors.tree_guide)
            self._tree.guides_from = 0 if groups is None else 1
            self._tree.setIndentation(theme.metrics.tree_indent if nested else 0)
            # In a tree layout each group has a folder tree of its own.
            self._tree.fill(top, groups, items_of, decorated=nested, expand_all=nested)
            self._file_of, self._row_of, self._folders, self._order = file_of, row_of, folders, None

            for item in self._folders:  # the folders the user folded, folded again
                if self._folder_key(item) in self._collapsed:
                    item.setExpanded(False)
        finally:
            self._tree.blockSignals(blocked)

        self.labels.fit(_STATUS_COLUMN)  # unless the user sized it; the name fills the rest
        self._show_selection()
        self.count = len(changes)
        self.count_changed.emit(len(changes))

    def _tree_order(self) -> dict[FileSelection, int]:
        """Each file's place in tree order: one walk, the first time a selection of
        this render needs it."""
        if self._order is None:
            self._order = {}

            for item in self._tree.all_items():
                if (f := self._file_of.get(id(item))) is not None:
                    self._order[f] = len(self._order)

        return self._order

    @staticmethod
    def _tree_items(folder: FolderNode[Row], file_item: Callable[[FileStatus, str], GroupedItem],
                    muted: QColor, folders: list[GroupedItem]) -> list[GroupedItem]:
        """The rows of ``folder``'s contents: its folders' rows (muted, so the
        files stand out, and noted in ``folders``), then its files'."""
        items: list[GroupedItem] = []

        for sub in folder.folders:
            item = GroupedItem([sub.name, ""])
            item.setData(0, _FOLDER, ExactText(sub.path))
            item.setForeground(0, muted)
            item.setToolTip(0, plain_tip(sub.path))
            item.addChildren(FileList._tree_items(sub, file_item, muted, folders))
            items.append(item)
            folders.append(item)

        items.extend(file_item(*node.data) for node in folder.files)
        return items

    def _on_sorted(self) -> None:
        """Rows in the new order; the selection stays (it is Selection's), and the
        current row is scrolled into view."""
        self.render()

        if (current := self._tree.currentItem()) is not None:
            self._tree.scrollToItem(current)

    def _show_selection(self, *_args: object) -> None:
        """Select the rows ``selection.files`` has of this panel's (none, if the
        other panel holds the selection)."""
        if self._choosing:
            return

        selection = self.ctx.selection
        model = self._tree.selectionModel()
        flags = QItemSelectionModel.SelectionFlag
        self._showing = True
        blocked = self._tree.blockSignals(True)

        try:
            model.select(self._row_runs(selection.files), flags.ClearAndSelect | flags.Rows)
            current = self._row_of.get(selection.file) if selection.file else None
            index = self._tree.indexFromItem(current) if current is not None else QModelIndex()
            model.setCurrentIndex(index, flags.NoUpdate)
        finally:
            self._tree.blockSignals(blocked)
            self._showing = False

    def _row_runs(self, files: Iterable[FileSelection]) -> QItemSelection:
        """The rows of ``files`` that this list shows, as one range per run of
        neighbouring rows (a 10k-row restore one by one took seconds)."""
        return self._tree.runs([item for f in files if (item := self._row_of.get(f)) is not None])

    def set_theme(self, theme: AppTheme) -> None:
        self.labels.set_theme(theme)

        # Rebuilding is the fast way to recolour (see render); the selection is kept.
        if theme != self._rendered_theme:
            self.render()

    # ---- selection and staging -------------------------------------------

    def _on_user_selection(self, *_args: object) -> None:
        if self._showing:
            return

        selected = self._tree.selectedItems()
        files = sorted({f for i in self._with_files_under(selected) if (f := self.file_at(i))},
                       key=self._tree_order().__getitem__)  # in list order, not click order
        current = self._tree.currentItem()
        is_selected = current is not None and id(current) in {id(i) for i in selected}
        mine = self.file_at(current) if is_selected else None  # None for a folder

        if files or any(f.source is self.source for f in self.ctx.selection.files):
            self._choosing = True

            try:
                self.ctx.selection.select(files, mine)  # in list order, not click order
            finally:
                self._choosing = False

    def move_rows(self, items: list[GroupedItem]) -> None:
        """Stage the rows (unstage, in Staged Files): they move to the other panel,
        as on a double-click or Enter. A folder or heading moves the files under it."""
        if self.source is FileSource.COMMIT:  # a commit's files go nowhere
            return

        paths = tuple(f.path for i in self._with_files_under(items)
                      if (f := self.file_at(i)) is not None)
        self.ctx.actions.move(paths, other_source(self.source))

    def _on_double_click(self, item: GroupedItem, _column: int) -> None:
        if self.file_at(item) is not None:  # a folder or a heading folds, as usual
            self.move_rows([item])

    def _set_collapsed(self, item: GroupedItem, collapsed: bool) -> None:
        """The user folded or unfolded a folder: remembered by its path, under
        its heading (headings remember their own, in GroupedTree)."""
        key = self._folder_key(item)

        if key is None:
            return

        if collapsed:
            self._collapsed.add(key)
        else:
            self._collapsed.discard(key)

    @staticmethod
    def _folder_key(item: GroupedItem) -> tuple[str | None, str] | None:
        """A folder row's (heading's group name, or None, path); None for other rows."""
        path = ExactText.of(item.data(0, _FOLDER))

        if path is None:
            return None

        top = item

        while top.parent() is not None:
            top = top.parent()

        heading = heading_key(top)
        return (heading[1] if heading else None, path)

    def _clear_collapsed(self, _repo: object = None) -> None:
        self._collapsed.clear()
        self._tree.clear_folded()

    def _show_menu(self, pos: QPoint) -> None:
        show_menu(self.selection_menu(), self._tree.viewport(), pos)

    def selection_menu(self) -> QMenu:
        """The context menu: the panel's staging actions (spec §8), then Open with
        VS Code on the selected file rows (RZG-96). Separators at an end don't show."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)  # a disabled entry says why
        first, rest = self._menu_actions
        menu.addActions(first)
        menu.addSeparator()
        menu.addActions(rest)
        menu.addSeparator()
        menu.addAction(self.ctx.vscode.open_action(self._selected_file_paths(), menu))
        return menu

    def _selected_file_paths(self) -> tuple[str, ...]:
        """The paths of the selected file rows, in tree order: not the files under
        a selected folder or heading (Open with VS Code opens files only)."""
        files = {f for i in self._tree.selectedItems() if (f := self.file_at(i))}
        return tuple(f.path for f in sorted(files, key=self._tree_order().__getitem__))

    # ---- items -----------------------------------------------------------

    def _folder_items(self) -> list[GroupedItem]:
        return self._folders

    @staticmethod
    def _with_files_under(items: Iterable[GroupedItem]) -> list[GroupedItem]:
        """``items``, and every row under the folders among them."""
        found, stack = [], list(items)

        while stack:
            item = stack.pop()
            found.append(item)
            stack.extend(item.child(i) for i in range(item.childCount()))

        return found

    def file_at(self, item: GroupedItem | None) -> FileSelection | None:
        """The file a row shows; None for a folder or heading row. A read for
        tests, screenshots and scripting, as ``tree`` (spec §5.2)."""
        return self._file_of.get(id(item)) if item is not None else None
