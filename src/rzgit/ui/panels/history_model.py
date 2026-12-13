"""The commit table's Qt model (spec §5.4).

Nothing is created per row: ``data()`` reads the commit and the current theme
when the view asks, so 100k commits cost no more to show than 500. While a
repo is open, row 0 is "Uncommitted changes" and commits start at row 1. Every second
commit, counted from the first, is striped (its BackgroundRole). Pages are
asked for by the panel, not through Qt's fetchMore, which Qt also calls while
laying out rows, so it would load pages nobody scrolled to.

The first column is the branch graph (RZG-58): the model keeps a
``CommitGraph`` of its commits, carried on by an appended page and built again on
a reset, and the delegate draws its rows (``graph_row``); the panel builds them
ahead, a slice at a time (``graph``). A commit's row is found by sha through a
``CommitIndex``: the session's, which the panel hands over, or the model's own.
Over it, each commit's ref label (RZG-77, RZG-86): the panel gives the model each commit's labels by sha
(``set_labels``), and the delegate draws the first (``ref_labels``).

While History is filtered (RZG-88, ``set_filter``), the model shows the matching
commits instead: no Uncommitted changes row and no graph. The history and the
status still arrive meanwhile, and show when the filter goes.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
import re
from types import MappingProxyType

from PySide6.QtCore import (QAbstractTableModel, QDate, QDateTime, QLocale, QModelIndex,
                            QPersistentModelIndex, Qt, QTime)
from PySide6.QtGui import QBrush, QColor, QFont

from rzgit.core.commit_graph import CommitGraph, GraphRow
from rzgit.core.commit_index import CommitIndex, is_append, is_prepend
from rzgit.core.preferences import Setting, declare
from rzgit.core.ref_labels import RefLabel, row_tooltip
from rzgit.git.git_models import Commit
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.widgets.plain_text import plain_tip

COLUMNS = ("Graph", "Subject", "Author", "Date", "Commit")
GRAPH_COLUMN, SUBJECT_COLUMN, AUTHOR_COLUMN, DATE_COLUMN, HASH_COLUMN = range(len(COLUMNS))
MUTED_COLUMNS = (AUTHOR_COLUMN, DATE_COLUMN, HASH_COLUMN)

_Index = QModelIndex | QPersistentModelIndex


class Change(Enum):
    """How ``set_commits`` changed the rows."""

    APPENDED = "appended"  # a page, or nothing new: rows inserted at the end
    PREPENDED = "prepended"  # a HEAD move that only added commits: rows inserted at the top (RZG-138)
    RESET = "reset"  # anything else
_ROOT = QModelIndex()  # an invalid index: the table's root, Qt's default parent

# The Date column's format, a setting (spec §8.2): the commit's own time, as before.
ISO, ISO_SECONDS, LOCALE = "iso", "iso_seconds", "locale"
DATE_FORMAT = declare(Setting(
    "history/date_format", ISO, "Date format", page="History",
    choices=((ISO, "2026-11-17 14:05"), (ISO_SECONDS, "2026-11-17 14:05:09"),
             (LOCALE, "The locale's short format")),
    help="How the History panel's Date column shows a commit's date."))
_STRFTIME = MappingProxyType({ISO: "%Y-%m-%d %H:%M", ISO_SECONDS: "%Y-%m-%d %H:%M:%S"})


def format_date(date: datetime, date_format: str) -> str:
    """``date`` in ``date_format`` (one of ``DATE_FORMAT``'s choices)."""
    if date_format == LOCALE:
        when = QDateTime(QDate(date.year, date.month, date.day),
                         QTime(date.hour, date.minute, date.second))
        return QLocale().toString(when, QLocale.FormatType.ShortFormat)

    return date.strftime(_STRFTIME.get(date_format, _STRFTIME[ISO]))
_STYLE_ROLES = (Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.FontRole,
                Qt.ItemDataRole.BackgroundRole)


class HistoryModel(QAbstractTableModel):
    def __init__(self, theme: AppTheme):
        super().__init__()
        self._commits: tuple[Commit, ...] = ()  # the rows: the history, or the filter's
        self._history: tuple[Commit, ...] = ()
        self._filter: tuple[Commit, ...] | None = None  # the matches, while filtered
        self._highlight: re.Pattern[str] | None = None  # filled in Subject and Author
        self._lane_colors = len(theme.graph.lanes)
        self._graph = CommitGraph(colors=self._lane_colors)
        self._shared: CommitIndex | None = None  # the session's, for the history
        self._own = CommitIndex()  # for whatever ``_shared`` doesn't index
        self._uncommitted: int | None = None  # changed files; None: no Uncommitted changes row
        self._labels: dict[str, tuple[RefLabel, ...]] = {}  # by sha (RZG-77)
        self._italic = QFont()
        self._italic.setItalic(True)  # only italic: the rest comes from the view's font
        self._muted = QColor()
        self._stripe = QBrush()
        self._mono = QFont()
        self._date_format = ISO
        self.set_theme(theme)

    # ---- contents -------------------------------------------------------

    @property
    def commits(self) -> tuple[Commit, ...]:
        """The commits shown: the history, or while filtered the matches."""
        return self._commits

    @property
    def history(self) -> tuple[Commit, ...]:
        """The history, filtered or not."""
        return self._history

    @property
    def filtered(self) -> bool:
        return self._filter is not None

    @property
    def has_uncommitted(self) -> bool:
        """The Uncommitted changes row is shown: a repo is open, and it isn't filtered."""
        return self._uncommitted is not None and self._filter is None

    def set_uncommitted(self, count: int | None) -> None:
        """Show the Uncommitted changes row with ``count`` changed files, or no
        such row (``None``, no repo). While filtered it's kept for later."""
        if count == self._uncommitted:
            return

        if self._filter is not None:
            self._uncommitted = count
            return

        if (count is None) != (self._uncommitted is None):
            if count is None:
                self.beginRemoveRows(QModelIndex(), 0, 0)
                self._uncommitted = None
                self.endRemoveRows()
            else:
                self.beginInsertRows(QModelIndex(), 0, 0)
                self._uncommitted = count
                self.endInsertRows()

            return

        self._uncommitted = count
        self.dataChanged.emit(self.index(0, 0), self.index(0, 0), [Qt.ItemDataRole.DisplayRole])

    def set_commits(self, commits: tuple[Commit, ...],
                    index: CommitIndex | None = None) -> Change:
        """Show ``commits``. ``index``: the session's ``history_index``, used while it
        indexes ``commits``.

        When ``commits`` only adds to the end of what's shown (a page, whose first
        part is the same objects), the new rows are inserted there; when it only adds
        before it (whose last part is the same objects, RZG-138), at the top.
        Otherwise the model is reset.
        """
        old, n = self._history, len(self._history)
        change = (Change.APPENDED if is_append(old, commits)
                  else Change.PREPENDED if is_prepend(old, commits) else Change.RESET)
        self._shared = index
        added = len(commits) - n

        if self._filter is not None:  # kept for later: the rows are the filter's
            self._graph = self._next_graph(change, commits, added)
            self._history = commits
            return change

        if change is Change.RESET:
            self.beginResetModel()
            self._commits = self._history = commits
            self._graph = CommitGraph(commits, self._lane_colors)
            self.endResetModel()
        elif added:
            first = (n if change is Change.APPENDED else 0) + self._offset
            self.beginInsertRows(QModelIndex(), first, first + added - 1)
            self._commits = self._history = commits
            self._graph = self._next_graph(change, commits, added)
            self.endInsertRows()

        return change

    def _next_graph(self, change: Change, commits: tuple[Commit, ...], added: int) -> CommitGraph:
        """The graph of ``commits``, from the current one where ``change`` allows."""
        if change is Change.APPENDED:
            self._graph.extend(commits[len(commits) - added:])  # the lanes carry on
            return self._graph

        if change is Change.PREPENDED:
            return self._graph.prepend(commits[:added])

        return CommitGraph(commits, self._lane_colors)

    def set_filter(self, commits: tuple[Commit, ...] | None) -> None:
        """Show only ``commits`` (History's filter, RZG-88), or the history again
        (``None``). Matches that only add to the end of the last are inserted."""
        if commits is None:
            if self._filter is None:
                return

            self.beginResetModel()
            self._filter = None
            self._commits = self._history
            self.endResetModel()
            return

        old = self._filter

        if old is not None and is_append(old, commits):
            if len(commits) > len(old):
                self.beginInsertRows(QModelIndex(), len(old), len(commits) - 1)
                self._filter = self._commits = commits
                self.endInsertRows()

            return

        self.beginResetModel()
        self._filter = self._commits = commits
        self.endResetModel()

    @property
    def highlight(self) -> re.Pattern[str] | None:
        """What is filled in the Subject and Author cells (History's filter)."""
        return self._highlight

    def set_highlight(self, pattern: re.Pattern[str] | None) -> None:
        if pattern == self._highlight:
            return

        self._highlight = pattern

        if self.rowCount():
            self.dataChanged.emit(self.index(0, SUBJECT_COLUMN),
                                  self.index(self.rowCount() - 1, AUTHOR_COLUMN))

    def graph_row(self, row: int) -> GraphRow | None:
        """The branch graph's row for ``row``; None for Uncommitted changes, past the
        end and while filtered."""
        if self._filter is not None:
            return None

        row -= self._offset
        return self._graph.row(row) if 0 <= row < len(self._commits) else None

    def set_labels(self, labels: dict[str, tuple[RefLabel, ...]]) -> bool:
        """Each commit's ref labels, by sha; repaints only the Graph column.
        Returns whether they changed."""
        if labels == self._labels:
            return False

        self._labels = labels

        if self.rowCount():
            self.dataChanged.emit(self.index(0, GRAPH_COLUMN),
                                  self.index(self.rowCount() - 1, GRAPH_COLUMN))

        return True

    @property
    def graph(self) -> CommitGraph:
        """The history's branch graph, filtered or not."""
        return self._graph

    @property
    def labels(self) -> dict[str, tuple[RefLabel, ...]]:
        return self._labels

    def ref_labels(self, row: int) -> tuple[RefLabel, ...]:
        """The labels of the commit at ``row``; none for Uncommitted changes."""
        commit = self.commit_at(row)
        return self._labels.get(commit.sha, ()) if commit is not None else ()

    @property
    def _offset(self) -> int:
        """The row of the first commit."""
        return 1 if self.has_uncommitted else 0

    def commit_at(self, row: int) -> Commit | None:
        """The commit at ``row``; None for the Uncommitted changes row and past the end."""
        row -= self._offset
        return self._commits[row] if 0 <= row < len(self._commits) else None

    def text(self, row: int, col: int) -> str:
        if row < self._offset:
            return f"Uncommitted changes ({self._uncommitted:,})" if col == SUBJECT_COLUMN else ""

        commit = self._commits[row - self._offset]

        if col == SUBJECT_COLUMN:
            return commit.subject
        if col == AUTHOR_COLUMN:
            return commit.author
        if col == DATE_COLUMN:
            return format_date(commit.date, self._date_format)
        if col == HASH_COLUMN:
            return commit.short_sha

        return ""  # the labels and the graph are drawn, not written

    def striped(self, row: int) -> bool:
        """Whether ``row`` has the stripe: every second commit, never Uncommitted changes."""
        return row >= self._offset and (row - self._offset) % 2 == 1

    def font(self, col: int) -> QFont | None:
        """The column's font, or None for the view's."""
        return self._mono if col == HASH_COLUMN else None

    def row_of(self, sha: str) -> int:
        """The row of the commit ``sha``, or -1."""
        i = self._index().position(sha)
        return i + self._offset if i >= 0 else -1

    def _index(self) -> CommitIndex:
        """The shown commits by sha: the session's index while it has them."""
        commits, shared = self._commits, self._shared

        if shared is not None and shared.commits is commits:
            return shared

        self._own.update(commits)
        return self._own

    def set_date_format(self, date_format: str) -> None:
        """Show dates in ``date_format`` (one of ``DATE_FORMAT``'s choices)."""
        if date_format == self._date_format:
            return

        self._date_format = date_format

        if self.rowCount():
            column = self.index(0, DATE_COLUMN), self.index(self.rowCount() - 1, DATE_COLUMN)
            self.dataChanged.emit(*column, [Qt.ItemDataRole.DisplayRole])

    def set_theme(self, theme: AppTheme) -> None:
        self._muted = QColor(theme.colors.text_muted)
        self._stripe = QBrush(QColor(theme.colors.row_alt_bg))
        self._mono = theme.mono_font()

        if len(theme.graph.lanes) != self._lane_colors:  # colours are picked from their count
            self._lane_colors = len(theme.graph.lanes)
            self._graph = CommitGraph(self._history, self._lane_colors)

        if self.rowCount():
            last = self.index(self.rowCount() - 1, len(COLUMNS) - 1)
            self.dataChanged.emit(self.index(0, 0), last, _STYLE_ROLES)

    # ---- QAbstractTableModel --------------------------------------------

    def hasChildren(self, parent: _Index = _ROOT) -> bool:
        # A flat table. The tree view asks this for every row it lays out;
        # answering here saves a rowCount and a columnCount call per row.
        return not parent.isValid() and bool(self._commits or self._offset)

    def rowCount(self, parent: _Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._commits) + self._offset

    def columnCount(self, parent: _Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        row, col = index.row(), index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            return self.text(row, col)
        if row < self._offset:  # Uncommitted changes
            return self._italic if role == Qt.ItemDataRole.FontRole and col == SUBJECT_COLUMN else None
        if role == Qt.ItemDataRole.BackgroundRole:
            return self._stripe if self.striped(row) else None
        if role == Qt.ItemDataRole.ForegroundRole and col in MUTED_COLUMNS:
            return self._muted
        if role == Qt.ItemDataRole.FontRole and col == HASH_COLUMN:
            return self._mono
        if role == Qt.ItemDataRole.ToolTipRole and col == HASH_COLUMN:
            return self._commits[row - self._offset].sha

        if role == Qt.ItemDataRole.ToolTipRole and col == GRAPH_COLUMN:
            labels = self.ref_labels(row)
            return plain_tip(row_tooltip(labels)) if labels else None

        return None

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]

        return None
