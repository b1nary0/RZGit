"""Uncommitted changes and the commit table; the selected row is
``selection.commit``, None for Uncommitted changes (spec §5.4). No row is
selected while a stash is (the Stash panel's). Commits are striped, and
Uncommitted changes stays pinned at the top while the table scrolls, and well
down, a "Back to top" control floats below it (RZG-64). The first column is the
branch graph (RZG-58), with each commit's ref label over its dot (RZG-77, RZG-86),
as wide as the widest row in view. Double-click, Enter or the right-click menu
opens a commit in a window of its own, through ``actions`` (RZG-84); the menu also has
the actions of each ref the row's labels stand for (``RefMenus``, RZG-83). Ctrl+F filters
it down to the commits that match a query, searched in every commit by the session
(RZG-88).

**Why a table styled as a tree** (``history_view.HistoryView``): a ``QTreeView`` keeps a layout entry per row and
redoes them all on each insert or reset (a page cost 63 ms with 20k rows loaded,
232 ms with 100k); a table with fixed row heights costs 13–24 ms at any depth.

**Updates:** an appended page inserts rows; any other change resets the model, and
the panel re-selects the same commit and keeps the same commit at the top (or
stays at the top, so new commits show). History writes ``selection`` on a refresh
only when the selected commit is gone. While scrolled down, commits arriving
above the newest one shown are counted on the Back to top pill ("↑ N new
commits") until the view is back at the top.

**The filter:** each word is a pattern (all must match, any order), or with regex
the whole text is one; one word of 4–40 hex digits is a SHA prefix too. A commit
selected when the search starts stays selected if it matches, else the first
match is selected once the search is done. While filtered, Uncommitted changes,
the graph's lines, Back to top and paging are off; closing brings back the whole
History on ``selection.commit``, paging until it is loaded.

**Column widths** are fitted from font metrics over the first page (asking the
model for every cell costs 45 ms for 500 commits). The graph column fits every
loaded commit (``CommitGraph.widest`` and the labelled rows), so it doesn't move
while scrolling; while a reset's rows are still built it only grows.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

from PySide6.QtCore import (QModelIndex, QPoint, Qt, QTimer)
from PySide6.QtGui import (QColor, QFontMetrics, QKeySequence, QShortcut)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QMenu,
    QVBoxLayout,
)

from rzgit.core.history_search import HistoryFilter, HistoryMatches
from rzgit.core.ref_labels import labels_by_commit
from rzgit.core.refresh import Refresh
from rzgit.core.session_job import HISTORY_PAGE
from rzgit.git.git_models import Commit, Stash
from rzgit.ui.app_actions import OPEN_WINDOW_TEXT
from rzgit.ui.display_text import DATE_FORMAT, count_phrase
from rzgit.ui.panels.graph_painter import GraphPainter
from rzgit.ui.panels.history_model import (GRAPH_COLUMN, Change, MUTED_COLUMNS, SUBJECT_COLUMN,
                                           HistoryModel)
from rzgit.ui.panels.history_view import HistoryView
from rzgit.ui.panels.panel import Panel
from rzgit.ui.panels.ref_label_painter import RefLabelPainter
from rzgit.ui.panels.ref_menus import RefMenus
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.widgets.column_header import ColumnHeader
from rzgit.ui.widgets.context_menu import show_menu
from rzgit.ui.widgets.find_bar import INVALID, NO_RESULTS, FindBar


# Column widths fit the first page of rows, as they did before paging.
_MEASURED_ROWS = HISTORY_PAGE
# Graph rows built ahead per slice (RZG-153): ~4 µs each, so ~10 ms on the UI thread,
# and more than a page, so a page is built at once.
_GRAPH_SLICE = 2000
# What the ref labels show: refs, stashes, and HEAD's name and sha.
_LABEL_PARTS = Refresh.REFS | Refresh.STASHES | Refresh.HEAD
SEARCHING = "Searching…"
def highlight_pattern(terms: Sequence[re.Pattern[str]]) -> re.Pattern[str] | None:
    """Any of ``terms``, for the highlight: the longest first, so a word that holds
    another is filled whole."""
    if len(terms) < 2:
        return terms[0] if terms else None

    ordered = sorted(terms, key=lambda p: len(p.pattern), reverse=True)
    return re.compile("|".join(f"(?:{p.pattern})" for p in ordered), terms[0].flags)


def matches_message(matches: HistoryMatches) -> str:
    """The find bar's count for a finished search."""
    n = len(matches.commits)

    if not n:
        return NO_RESULTS
    if matches.capped:
        return f"{n:,}+ commits"

    return count_phrase(n, "commit", "commits")


class HistoryPanel(Panel):
    panel_id = "history"
    title = "History"

    _view: HistoryView
    _labels: ColumnHeader
    _model: HistoryModel
    find_bar: FindBar

    def _setup(self) -> None:
        self._quiet = False  # True while a reset re-selects; selection isn't written
        self._new_commits = 0  # arrived above the view while scrolled down (Back to top)
        # The filter (RZG-88): the running search's id, the commit to keep selected if it
        # matches, whether the panel still picks the selection, and the commit to select
        # once it's loaded, after the filter closed.
        self._search_id: int | None = None
        self._kept: Commit | None = None
        self._auto_select = False
        self._restore_sha: str | None = None
        self._restore_index = -1  # where the search found it in HEAD's listing (RZG-165)
        self._restore_asked = False  # load_history_to has been asked for it
        self._matches: HistoryMatches | None = None  # the current search's latest
        self._model = HistoryModel(self.ctx.theme.current)
        self._model.set_date_format(self.ctx.prefs.value(DATE_FORMAT))
        self.ctx.prefs.changed.connect(self._on_pref_changed)
        self._graph = GraphPainter(self.ctx.theme.current)
        self._refs = RefLabelPainter(self.ctx.theme.current)
        self._menus = RefMenus(self.ctx)
        self._graph_width = -1  # the width the graph column was last fitted to
        # Builds graph rows ahead a slice at a time, while some aren't built (RZG-153).
        self._graph_builder = QTimer(self)
        self._graph_builder.setSingleShot(True)
        self._graph_builder.setInterval(0)
        self._graph_builder.timeout.connect(self._build_graph)
        self._view = HistoryView(self._graph, self._refs)
        self._labels = ColumnHeader(self.panel_id, self.ctx.columns, self.ctx.theme.current,
                                    main_column=SUBJECT_COLUMN)
        self._view.setHorizontalHeader(self._labels)
        self._view.setModel(self._model)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._view)
        self.find_bar = FindBar(self.ctx.find, self.ctx.theme.current, keep=False)
        self.find_bar.hide()
        self.find_bar.changed.connect(self._search)
        self.find_bar.next_requested.connect(lambda: self.find_step(1))
        self.find_bar.previous_requested.connect(lambda: self.find_step(-1))
        self.find_bar.closed.connect(self._on_find_closed)
        layout.addWidget(self.find_bar)
        context = Qt.ShortcutContext.WidgetWithChildrenShortcut

        for keys, slot in ((QKeySequence.StandardKey.Find, self.open_find),
                           (QKeySequence("F3"), lambda: self.find_step(1)),
                           (QKeySequence("Shift+F3"), lambda: self.find_step(-1))):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(context)
            shortcut.activated.connect(slot)

        self._view.selectionModel().currentChanged.connect(self._sync_selection)
        self._view.tip_clicked.connect(self._go_to)  # a line's label at the top (RZG-82)
        # Open in New Window (RZG-84): double-click, Enter, or the right-click menu.
        self._view.doubleClicked.connect(lambda index: self._open(self._model.commit_at(index.row())))

        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self._view)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(lambda: self._open(self._current_commit()))

        self._view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._view.customContextMenuRequested.connect(self._show_menu)
        bar = self._view.verticalScrollBar()
        bar.valueChanged.connect(self._load_more_near_the_end)
        bar.rangeChanged.connect(self._load_more_near_the_end)
        bar.valueChanged.connect(self._clear_new_commits_at_the_top)
        self.set_header_actions([self.ctx.actions.topo_order])
        self.ctx.selection.commit_changed.connect(self._follow_selection)
        session = self.ctx.session
        session.history_changed.connect(self._render)
        session.status_changed.connect(self._show_uncommitted)
        session.repo_changed.connect(self._show_uncommitted)
        session.repo_changed.connect(lambda _repo: self.find_bar.close_bar())
        session.history_matches_changed.connect(self._on_matches)

        session.job_applied.connect(self._on_job_applied)

        self._show_uncommitted()
        self._update_labels()
        self._render(session.history)

    def _show_uncommitted(self, *_args: object) -> None:
        """The Uncommitted changes row while a repo is open, with its file count."""
        session = self.ctx.session
        self._quiet = True

        try:
            self._model.set_uncommitted(len(session.status) if session.repo else None)
            self._select_uncommitted_if_none()
        finally:
            self._quiet = False

        self._sync_selection()

    def _select_uncommitted_if_none(self) -> None:
        if isinstance(self.ctx.selection.commit, Stash) or self._restore_sha is not None:
            return  # none, on purpose; or the filter's commit is on its way

        if not self._view.currentIndex().isValid() and self._model.has_uncommitted:
            self._select_row(0)

    def _select_row(self, row: int) -> None:
        """Select ``row`` without scrolling to it: the commit at the top decides the scroll."""
        auto = self._view.hasAutoScroll()
        self._view.setAutoScroll(False)
        self._view.setCurrentIndex(self._model.index(row, SUBJECT_COLUMN))
        self._view.setAutoScroll(auto)

    def _render(self, commits: tuple[Commit, ...]) -> None:
        index = self.ctx.session.history_index

        if self._model.filtered:  # kept for when the filter goes; a reset searches again
            if self._model.set_commits(commits, index) is not Change.APPENDED:
                self._search()

            return

        keep, top = self._current_commit(), self._top_commit()
        newest = self._model.commits[0] if self._model.commits else None
        was_empty = not self._model.commits  # Uncommitted changes may be shown already
        self._quiet = True

        try:
            change = self._model.set_commits(commits, index)
            appended = change is Change.APPENDED

            if not appended:  # reset or prepend: same selection, same commit at the top
                self._restore(keep, top)

                if newest is not None:  # at the top, the reset below forgets them
                    self._count_new_commits(newest)

            self._select_uncommitted_if_none()
        finally:
            self._quiet = False

        self._clear_new_commits_at_the_top()

        if was_empty or not appended:
            self._view.fit_row_height()
            self._fit_columns()

        self._build_graph()
        self._sync_selection()

        if self._restore_sha is not None:
            self._select_restored()

    def _count_new_commits(self, newest: Commit) -> None:
        """After a reset while scrolled down: add the commits above the one that was
        newest. If it's gone (a checkout), they can't be told apart: add nothing."""
        row = self._model.row_of(newest.sha)

        if row >= 0:
            self._new_commits += row - self._model.row_of(self._model.commits[0].sha)
            self._view.back_to_top.set_new_commits(self._new_commits)

    def _clear_new_commits_at_the_top(self, *_args: object) -> None:
        if not self._quiet and self._view.verticalScrollBar().value() == 0:
            self._new_commits = 0
            self._view.back_to_top.set_new_commits(0)

        self._view.place_back_to_top()

    def _load_more_near_the_end(self, *_args: object) -> None:
        """Ask for the next page when the view is within a screen of the end.

        A page (500 rows) is far taller than the view, so the rows always
        overflow it; maximum() is 0 only before the view has laid them out.
        """
        bar = self._view.verticalScrollBar()

        if self._model.filtered:
            return  # the matches are all there

        if bar.maximum() > 0 and bar.value() >= bar.maximum() - bar.pageStep():
            self.ctx.session.load_more_history()

    def _fit_columns(self) -> None:
        """Size the muted columns to their widest text, like resizeColumnToContents.

        Qt's version asks the model for every cell of 1000 rows (45 ms for
        500 commits); the widest text is found here with font metrics, and
        only that row is measured by the view.
        """
        rows = range(min(self._model.rowCount(), _MEASURED_ROWS))

        for col in MUTED_COLUMNS:
            width = 0  # no rows: the header's text decides

            if rows:
                metrics = QFontMetrics(self._model.font(col) or self._view.font())
                widest = max(rows, key=lambda r: metrics.horizontalAdvance(self._model.text(r, col)))
                width = self._view.width_hint(self._model.index(widest, col))

            # Unless the user sized it (spec §5.2); the subject fills the rest.
            self._labels.set_fitted(col, max(width, self._labels.sectionSizeHint(col)))

    def _on_job_applied(self, parts: Refresh) -> None:
        if parts & _LABEL_PARTS:  # once per job, however many of them changed (RZG-149)
            self._update_labels()

    def _update_labels(self, *_args: object) -> None:
        """Each commit's ref labels, from the session's refs, HEAD and stashes (RZG-77)."""
        session = self.ctx.session

        if self._model.set_labels(labels_by_commit(session.refs, session.head, session.head_sha,
                                                   session.stashes)):
            self._fit_graph()

    def _build_graph(self) -> None:
        """Build a slice of the graph rows not built yet, fit the column to them, and
        come back for the next slice until every loaded row is built (RZG-153): a
        page is one slice, a reset of 100k commits many, with the UI free between."""
        if not self._model.graph.build(_GRAPH_SLICE):
            self._graph_builder.start()

        self._fit_graph()

    def _fit_graph(self) -> None:
        """Size the graph column to every loaded commit (RZG-92; ``set_fitted``:
        unless the user sized it): the most lanes, up to the cap, or the widest ref
        label and its ``+N`` where that reaches further (RZG-86). A label is centred
        on its dot: where its left half wouldn't fit, the lanes move right (the
        graph's inset). Not the rows in view, so scrolling never changes it.

        Nothing here walks the commits (RZG-153): the graph keeps its widest row, and
        only the labelled commits are looked up. While rows are still being built
        (``_build_graph``, after a reset) the column only grows, so it keeps its
        width until the build catches up, and then fits exactly."""
        view, model, graph, refs = self._view, self._model, self._graph, self._refs

        if model.filtered:
            return  # the column keeps the history's width while it's empty

        rows = model.graph
        lanes, inset, shown = max(1, rows.widest), 0.0, []

        if model.rowCount():
            view.ensurePolished()  # the stylesheet's list font
            refs.set_font(view.font())
            first = model.rowCount() - len(model.commits)  # after Uncommitted changes

            for sha, labels in model.labels.items():
                row = model.row_of(sha) if labels else -1

                if row < first or row - first >= rows.rows_built:
                    continue  # not loaded, or its row isn't built yet

                x = graph.lane_x(rows.row(row - first).lane)
                inset = max(inset, refs.left_reach(labels) - x)
                shown.append((labels, x))

        inset = math.ceil(inset)
        width = max([inset + graph.width(lanes)] +
                    [refs.needed_width(labels, inset + x) for labels, x in shown])

        if not rows.complete:  # not yet every row: grow only
            inset, width = max(inset, graph.inset), max(width, self._graph_width)

        if inset != graph.inset:
            graph.inset = inset
            view.viewport().update()  # every row's lanes move

        if width != self._graph_width:
            self._graph_width = width
            self._labels.set_fitted(GRAPH_COLUMN, width)

    def _restore(self, keep: Commit | None, top: Commit | None) -> None:
        row = self._model.row_of(keep.sha) if keep is not None else -1

        if row >= 0:
            self._select_row(row)

        row = self._model.row_of(top.sha) if top is not None else -1

        if row >= 0:
            self._view.scrollTo(
                self._model.index(row, SUBJECT_COLUMN),
                QAbstractItemView.ScrollHint.PositionAtTop
            )
        else:  # was at the top: stay there, so new commits show
            self._view.scrollToTop()

    def _on_pref_changed(self, key: str, value: object) -> None:
        if key == DATE_FORMAT.key:
            self._model.set_date_format(value)

    def apply_theme(self, theme: AppTheme) -> None:
        self._labels.set_theme(theme)
        self._model.set_theme(theme)
        self._graph.set_theme(theme)
        self._refs.set_theme(theme)
        self._graph_width = -1  # the lane and label widths may have changed: fit again
        self._build_graph()  # a new lane colour count builds the graph again
        self._view.set_pinned_line(QColor(theme.colors.border_light))
        self._view.back_to_top.set_colors(theme.colors)
        self._view.find_match = QColor(theme.colors.diff_find_match)
        self._view.find_text = QColor(theme.colors.text)
        self._view.fit_row_height()

    def _sync_selection(self, *_args: object) -> None:
        # Selection emits only on change, so a reset that keeps the same
        # commit selected is silent. With no row (a stash is selected) History says nothing.
        if not self._quiet and self._view.currentIndex().isValid():
            self._auto_select = False  # chosen: the filter leaves the selection be
            self.ctx.selection.commit = self._current_commit()

    def _follow_selection(self, commit: Commit | None) -> None:
        """``selection.commit`` changed elsewhere (a parent link in Commit Details, the
        Push button's menu): select its row, and scroll to it if it's off screen. A
        commit that isn't loaded yet unselects the row and is selected once History has
        loaded down to it (``load_history_to``, RZG-178); one that isn't there to load,
        or any while filtered, leaves the view as it is."""
        if isinstance(commit, Stash):
            self._quiet = True

            try:
                self._view.setCurrentIndex(QModelIndex())
                self._view.clearSelection()
            finally:
                self._quiet = False

            return

        if commit == self._current_commit() and self._view.currentIndex().isValid():
            return

        if commit is None:
            row = 0 if self._model.has_uncommitted else -1
        else:
            row = self._model.row_of(commit.sha)

        if row < 0:
            if (commit is not None and not self._model.filtered
                    and not self.ctx.session.history_complete):
                self._load_down_to(commit)

            return

        index = self._model.index(row, SUBJECT_COLUMN)
        self._quiet = True

        try:
            self._view.setCurrentIndex(index)
        finally:
            self._quiet = False

        self._view.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)

    def _load_down_to(self, commit: Commit) -> None:
        """Select ``commit``, not loaded yet, once it is: no row meanwhile, so a page's
        render doesn't put the old row back in ``selection`` (RZG-178)."""
        self._quiet = True

        try:
            self._view.setCurrentIndex(QModelIndex())
            self._view.clearSelection()
        finally:
            self._quiet = False

        self._restore_sha, self._restore_index, self._restore_asked = commit.sha, -1, False
        self._select_restored()

    def _current_commit(self) -> Commit | None:
        return self._model.commit_at(self._view.currentIndex().row())

    # ---- Open in New Window (spec §5.4, RZG-84) -------------------------------

    def _open(self, commit: Commit | None) -> None:
        """Ask for ``commit`` in a window of its own; Uncommitted changes opens nothing."""
        if commit is not None:
            self.ctx.actions.request_open_commit(commit)

    def _show_menu(self, pos: QPoint) -> None:
        if self._view.pinned_active() and pos.y() < self._view.pinned.height():
            return  # Uncommitted changes, drawn over the row below it

        commit = self._model.commit_at(self._view.indexAt(pos).row())

        if commit is not None:
            show_menu(self.menu_for(commit), self._view.viewport(), pos)

    # ---- reads (spec §5.2: for tests, screenshots and scripting) ----------

    @property
    def item_view(self) -> HistoryView:
        """The commit table."""
        return self._view

    @property
    def model(self) -> HistoryModel:
        """The rows: Uncommitted changes (row 0, when there are any), then the commits."""
        return self._model

    @property
    def graph_painter(self) -> GraphPainter:
        """What draws the Graph column's lanes and dots."""
        return self._graph

    @property
    def ref_painter(self) -> RefLabelPainter:
        """What draws the ref labels in the Graph column."""
        return self._refs

    @property
    def graph_width(self) -> int:
        """The width the Graph column was last fitted to; -1 before the first fit."""
        return self._graph_width

    def menu_for(self, commit: Commit) -> QMenu:
        """The right-click menu of ``commit``'s row: Open in New Window, then a submenu
        for each ref its labels stand for (``RefMenus``, RZG-83)."""
        menu = QMenu(self)
        menu.addAction(OPEN_WINDOW_TEXT).triggered.connect(lambda _=False: self._open(commit))
        self._menus.add_labels(menu, self._model.labels.get(commit.sha, ()))
        return menu

    # ---- the filter (spec §5.4, RZG-88) ----------------------------------

    def open_find(self) -> None:
        """Ctrl+F: open the find bar and focus its field; the query it still holds
        filters again."""
        was_open = self.find_bar.isVisible()
        self.find_bar.open()

        if not was_open:
            self._search()

    def _search(self) -> None:
        """Filter by the bar's query: search every commit, or with an empty field
        show the whole History again."""
        bar = self.find_bar

        if not bar.isVisible():
            return

        try:
            wanted = HistoryFilter.of(bar.query())
        except ValueError:
            self._search_id = self.ctx.session.search_history(None)
            self._enter_filter(None)
            self._set_filter(())
            bar.set_message(INVALID, warning=True, steps=False)
            return

        if wanted.empty:
            self._search_id = self.ctx.session.search_history(None)
            self._exit_filter()
            bar.set_message("", steps=False)
            return

        self._enter_filter(highlight_pattern(wanted.terms))
        bar.set_message(SEARCHING, steps=bool(self._model.rowCount()))
        self._search_id = self.ctx.session.search_history(wanted)

    def _enter_filter(self, pattern: re.Pattern[str] | None) -> None:
        """A new query: the commit selected now stays selected if it matches."""
        selected = self.ctx.selection.commit
        self._kept = None if isinstance(selected, Stash) else selected
        self._auto_select = True
        self._restore_sha = None
        self._model.set_highlight(pattern)
        self._view.back_to_top.set_new_commits(0)

    def _on_matches(self, matches: HistoryMatches) -> None:
        if matches.search_id != self._search_id or not self.find_bar.isVisible():
            return  # an older search's

        self._matches = matches
        self._set_filter(matches.commits)

        if self._auto_select:
            row = self._model.row_of(self._kept.sha) if self._kept is not None else -1

            if row < 0 and matches.done and matches.commits:
                row = 0

            if row >= 0:
                self._auto_select = False
                self._go_to(row)

        if matches.done:
            self._auto_select = False
            self.find_bar.set_message(matches_message(matches), steps=bool(matches.commits))
        else:
            self.find_bar.set_message(SEARCHING, steps=bool(matches.commits))

    def _set_filter(self, commits: tuple[Commit, ...]) -> None:
        current = self._current_commit() if self._model.filtered else None
        self._quiet = True

        try:
            self._model.set_filter(commits)

            if current is not None and not self._view.currentIndex().isValid():
                row = self._model.row_of(current.sha)  # a reset: the same commit, if still there

                if row >= 0:
                    self._select_row(row)
        finally:
            self._quiet = False

        self._view.place_back_to_top()

    def find_step(self, delta: int) -> None:
        """Enter, F3 or ↓ (``delta`` 1), Shift+Enter, Shift+F3 or ↑ (-1): the next or
        previous commit in the filtered list, wrapping."""
        rows = self._model.rowCount()

        if not self.find_bar.isVisible() or not self._model.filtered or not rows:
            return
        if self.find_bar.flush():
            return  # a waiting keystroke: it searches first

        current = self._view.currentIndex()

        if current.isValid():
            row = (current.row() + delta) % rows
        else:
            row = 0 if delta > 0 else rows - 1

        self._go_to(row)

    def _go_to(self, row: int) -> None:
        """Select ``row`` (written to the selection) and scroll it into view."""
        self._auto_select = False
        index = self._model.index(row, SUBJECT_COLUMN)
        self._view.setCurrentIndex(index)
        self._view.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)

    def _on_find_closed(self) -> None:
        self._search_id = self.ctx.session.search_history(None)
        # Focus first: a view focused with no current row makes its first row current,
        # which after the reset would be Uncommitted changes.
        self._quiet = True

        try:
            self._view.setFocus(Qt.FocusReason.OtherFocusReason)
        finally:
            self._quiet = False

        self._exit_filter()

    def _exit_filter(self) -> None:
        """The whole History again, with ``selection.commit`` selected and in view."""
        self._auto_select = False
        self._model.set_highlight(None)

        if not self._model.filtered:
            return

        self._quiet = True

        try:
            self._model.set_filter(None)
        finally:
            self._quiet = False

        self._view.fit_row_height()
        self._build_graph()  # rows of a reset while filtered weren't built
        commit = self.ctx.selection.commit

        if isinstance(commit, Stash):
            return  # no row, on purpose

        if commit is None:
            self._quiet = True

            try:
                self._select_uncommitted_if_none()
            finally:
                self._quiet = False

            self._view.scrollToTop()
            return

        self._restore_sha = commit.sha
        self._restore_index = self._matches.position(commit.sha) if self._matches else -1
        self._restore_asked = False
        self._select_restored()

    def _select_restored(self) -> None:
        """Select the commit the filter had selected, once it's loaded: ask the
        session to load down to it, in one read (RZG-165)."""
        sha = self._restore_sha

        if sha is None:
            return

        row = self._model.row_of(sha)

        if row >= 0:
            self._restore_sha = None
            index = self._model.index(row, SUBJECT_COLUMN)
            self._quiet = True

            try:
                self._view.setCurrentIndex(index)
            finally:
                self._quiet = False

            self._view.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        elif self.ctx.session.history_complete or self._restore_asked:
            if sha != self.ctx.session.history_loading_to:  # loaded down to: it's gone
                self._restore_sha = None
        else:
            self._restore_asked = True
            self.ctx.session.load_history_to(sha, self._restore_index)

    def _top_commit(self) -> Commit | None:
        """The commit at the top of the view (below the pinned row), or None when
        scrolled to the top."""
        if self._view.verticalScrollBar().value() == 0:
            return None

        return self._model.commit_at(self._view.top_row())
