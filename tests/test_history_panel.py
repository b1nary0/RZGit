import dataclasses
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import (QColor, QEnterEvent, QFontMetrics, QHelpEvent, QHoverEvent, QKeySequence,
                           QShortcut)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem, QToolTip

from rzgit.core.commit_graph import CommitGraph
from rzgit.ui.panels.history_model import (AUTHOR_COLUMN, COLUMNS, DATE_COLUMN, GRAPH_COLUMN,
                                                 HASH_COLUMN, MUTED_COLUMNS, SUBJECT_COLUMN)
from rzgit.git.repo import Repo
from rzgit.ui.app_actions import OPEN_WINDOW_TEXT
from rzgit.ui.panels.history_panel import HistoryPanel
from rzgit.ui.theme.app_theme import LIGHT_THEME
from rzgit.ui.widgets.column_header import ColumnHeader
from tests.support import (SignalRecorder, commit_file, dated, drag_column_edge, git, make_branched_repo,
                           make_panel_context, make_repo, qt_app, wait_idle)

ROLE = Qt.ItemDataRole
UNCOMMITTED = "Uncommitted changes (0)"  # row 0 while a repo is open; commits start at 1


class HistoryPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp / "repo")
        commit_file(self.repo, "a.txt", "1", "first")
        commit_file(self.repo, "a.txt", "2", "second")
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.rec = SignalRecorder(self.ctx.selection, "commit_changed")

    def open(self, path=None):
        self.ctx.session.open(path or self.repo)
        wait_idle(self.ctx.session)

    def refresh(self):
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)

    def subjects(self):
        return [self.cell(row, SUBJECT_COLUMN) for row in range(self.model.rowCount())]

    def cell(self, row, col, role=ROLE.DisplayRole):
        return self.model.data(self.model.index(row, col), role)

    def select(self, row):
        self.view.setCurrentIndex(self.model.index(row, 0))

    def current_subject(self):
        return self.cell(self.view.currentIndex().row(), SUBJECT_COLUMN)

    def test_empty_state(self):
        self.assertEqual(self.subjects(), [])
        self.assertIsNone(self.ctx.selection.commit)

    def test_rows_hash_and_muted_columns(self):
        self.open()
        self.assertEqual(self.subjects(), [UNCOMMITTED, "second", "first"])
        commit = self.ctx.session.history[0]
        self.assertEqual(self.model.headerData(SUBJECT_COLUMN, Qt.Orientation.Horizontal), "Subject")
        self.assertEqual(self.cell(1, GRAPH_COLUMN), "")  # drawn, not written
        self.assertEqual(self.cell(1, AUTHOR_COLUMN), "Test User")
        self.assertEqual(self.cell(1, HASH_COLUMN), commit.short_sha)
        self.assertEqual(self.cell(1, HASH_COLUMN, ROLE.ToolTipRole), commit.sha)
        self.assertEqual(self.cell(1, HASH_COLUMN, ROLE.FontRole).family(),
                         LIGHT_THEME.mono_font().family())
        self.assertIsNone(self.cell(1, SUBJECT_COLUMN, ROLE.ForegroundRole))  # normal text

        for col in MUTED_COLUMNS:
            self.assertEqual(self.cell(1, col, ROLE.ForegroundRole).name(), LIGHT_THEME.colors.text_muted)

    def test_columns_are_labelled_by_a_column_header(self):
        """RZG-41: History's labels get the shared look."""
        header = self.panel.item_view.horizontalHeader()
        self.assertIsInstance(header, ColumnHeader)
        self.assertEqual([header.label(c) for c in range(header.count())],
                         ["Graph", "Subject", "Author", "Date", "Commit"])  # no Refs (RZG-86)
        self.assertEqual(header.main_column, SUBJECT_COLUMN)  # the graph comes before it

    def test_a_hidden_column_stays_hidden_through_a_reload(self):
        self.open()
        self.panel.item_view.horizontalHeader().set_column_shown("Author", False)
        commit_file(self.repo, "b.txt", "2", "third")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        self.assertEqual(self.subjects()[1], "third")
        self.assertTrue(self.panel.item_view.isColumnHidden(AUTHOR_COLUMN))

    def show(self):
        self.panel.resize(900, 300)
        self.panel.show()
        QTest.qWaitForWindowExposed(self.panel)

    def test_a_dragged_column_keeps_its_width_through_reloads_and_repositories(self):
        """RZG-40: fitted until the user sizes it; then the user's width stays."""
        self.open()
        self.show()
        header = self.view.horizontalHeader()
        width, date = header.sectionSize(AUTHOR_COLUMN) + 40, header.sectionSize(DATE_COLUMN) - 40
        drag_column_edge(header, AUTHOR_COLUMN, 40)  # Author | Date: only those two move
        self.assertEqual(self.ctx.columns.widths("history"), {"Author": width, "Date": date})
        commit_file(self.repo, "b.txt", "3", "third")
        self.refresh()
        self.assertEqual(self.subjects()[1], "third")
        self.assertEqual(header.sectionSize(AUTHOR_COLUMN), width)
        other = make_repo(self.tmp / "other")
        commit_file(other, "x.txt", "1", "elsewhere")
        self.open(other)
        self.assertEqual(self.subjects()[1], "elsewhere")
        self.assertEqual((header.sectionSize(AUTHOR_COLUMN), header.sectionSize(DATE_COLUMN)),
                         (width, date))
        self.assertEqual(sum(header.sectionSize(c) for c in range(len(COLUMNS))), header.width())

    def test_a_new_panel_gives_the_saved_widths_back(self):
        self.ctx.columns.set_width("history", "Date", 222)
        panel = HistoryPanel(self.ctx)
        self.addCleanup(panel.deleteLater)
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.assertEqual(panel.item_view.horizontalHeader().sectionSize(DATE_COLUMN), 222)

    def test_uncommitted_changes_is_row_0_selected_by_default(self):
        self.open()
        self.assertEqual(self.view.currentIndex().row(), 0)
        self.assertIsNone(self.ctx.selection.commit)
        self.assertTrue(self.cell(0, SUBJECT_COLUMN, ROLE.FontRole).italic())
        self.assertEqual([self.cell(0, c) for c in (GRAPH_COLUMN, *MUTED_COLUMNS)], [""] * 4)
        self.assertIsNone(self.cell(0, HASH_COLUMN, ROLE.ToolTipRole))
        self.assertIsNone(self.model.commit_at(0))
        self.assertEqual(self.model.row_of(self.ctx.session.history[0].sha), 1)

    def test_columns_fit_the_commits_though_uncommitted_changes_came_first(self):
        self.open()  # the row arrives with the repo, before the first page
        header = self.view.horizontalHeader()

        for col in MUTED_COLUMNS:
            self.assertGreaterEqual(header.sectionSize(col),
                                    self.view.width_hint(self.model.index(1, col)))

    def test_uncommitted_changes_counts_the_changed_files(self):
        self.open()
        (self.repo / "a.txt").write_text("changed")
        (self.repo / "new.txt").write_text("new")
        self.refresh()
        self.assertEqual(self.cell(0, SUBJECT_COLUMN), "Uncommitted changes (2)")

    def test_selecting_uncommitted_changes_clears_the_commit(self):
        self.open()
        self.select(2)
        self.assertEqual(self.ctx.selection.commit.subject, "first")
        self.select(0)
        self.assertIsNone(self.ctx.selection.commit)

    def test_selecting_a_row_sets_selection(self):
        self.open()
        self.select(2)
        self.assertEqual(self.ctx.selection.commit.subject, "first")

    def test_follows_a_commit_selected_elsewhere(self):
        self.open()
        first = self.ctx.session.history[-1]
        self.ctx.selection.commit = first  # as a parent link in Commit Details does
        self.assertEqual(self.current_subject(), "first")
        self.ctx.selection.commit = None
        self.assertEqual(self.view.currentIndex().row(), 0)  # Uncommitted changes
        self.assertEqual(self.rec.values("commit_changed"), [first, None])  # each change once

    def test_a_commit_that_isnt_loaded_leaves_it_as_it_is(self):
        self.open()
        self.select(1)
        gone = dataclasses.replace(self.ctx.session.history[0], sha="0" * 40)
        self.ctx.selection.commit = gone
        self.assertEqual(self.current_subject(), "second")

    def test_selection_survives_refresh_silently(self):
        self.open()
        self.select(2)
        self.rec.clear()
        commit_file(self.repo, "a.txt", "3", "third")
        self.refresh()
        self.assertEqual(self.subjects(), [UNCOMMITTED, "third", "second", "first"])
        self.assertEqual(self.current_subject(), "first")
        self.assertEqual(self.rec.events, [])  # no flicker through None

    def test_another_repo_starts_on_uncommitted_changes(self):
        self.open()
        self.select(1)
        other = make_repo(self.tmp / "other")
        commit_file(other, "b.txt", "1", "other")
        self.open(other)
        self.assertEqual(self.view.currentIndex().row(), 0)
        self.assertIsNone(self.ctx.selection.commit)

    def test_an_amended_commit_goes_back_to_uncommitted_changes(self):
        self.open()
        self.select(1)  # "second"
        git(self.repo, "commit", "-q", "--amend", "-m", "second, amended")
        self.refresh()
        self.assertEqual(self.subjects(), [UNCOMMITTED, "second, amended", "first"])
        self.assertEqual(self.view.currentIndex().row(), 0)
        self.assertIsNone(self.ctx.selection.commit)

    def test_hover_marks_the_whole_row(self):
        self.open()
        self.panel.resize(600, 300)
        self.panel.show()
        self.addCleanup(self.panel.hide)
        self.app.processEvents()
        y = self.view.rowViewportPosition(1) + 2
        event = QHoverEvent(QEvent.Type.HoverMove, QPointF(5, y), QPointF(5, y), QPointF(-1, -1))
        self.view.viewportEvent(event)
        delegate = self.view.itemDelegate()

        def hovered(row, col):
            option = QStyleOptionViewItem()
            delegate.initStyleOption(option, self.model.index(row, col))
            return bool(option.state & QStyle.StateFlag.State_MouseOver)

        self.assertEqual([hovered(1, c) for c in range(5)], [True] * 5)  # not just the cell
        self.assertEqual([hovered(0, c) for c in range(5)], [False] * 5)
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverLeave, QPointF(-1, -1), QPointF(-1, -1), QPointF(5, y)))
        self.assertFalse(hovered(1, 0))

    def test_double_click_enter_and_the_menu_open_a_commit_in_a_window(self):
        """RZG-84, spec §5.4: through actions.request_open_commit; Uncommitted
        changes opens nothing."""
        self.open()
        opened = []
        self.ctx.actions.open_commit_requested.connect(opened.append)
        second, first = self.ctx.session.history
        self.panel.resize(600, 300)
        self.panel.show()
        self.addCleanup(self.panel.close)
        self.app.processEvents()
        row = self.view.visualRect(self.model.index(2, SUBJECT_COLUMN)).center()
        # A real double-click: a click, then the double-click (QTest sends only the latter).
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=row)
        QTest.mouseDClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=row)
        self.assertEqual(opened, [first])
        self.view.doubleClicked.emit(self.model.index(0, SUBJECT_COLUMN))  # Uncommitted changes
        self.assertEqual(opened, [first])
        enter = [s for s in self.view.findChildren(QShortcut)
                 if s.key() in (QKeySequence(Qt.Key.Key_Return), QKeySequence(Qt.Key.Key_Enter))]
        self.assertEqual(len(enter), 2)
        self.select(1)
        enter[1].activated.emit()
        self.assertEqual(opened, [first, second])
        self.select(0)
        enter[0].activated.emit()
        self.assertEqual(opened, [first, second])
        menu = self.panel.menu_for(first)
        self.assertEqual([a.text() for a in menu.actions()], [OPEN_WINDOW_TEXT])
        menu.actions()[0].trigger()
        self.assertEqual(opened, [first, second, first])

    def test_apply_theme_recolours_rows(self):
        self.open()
        changed = SignalRecorder(self.model, "dataChanged")
        colors = dataclasses.replace(LIGHT_THEME.colors, text_muted="#123456")
        self.ctx.theme.set_theme(dataclasses.replace(LIGHT_THEME, colors=colors))
        self.assertEqual(self.cell(1, AUTHOR_COLUMN, ROLE.ForegroundRole).name(), "#123456")
        self.assertEqual(len(changed.args()), 1)  # one signal repaints every row


class DateFormatTests(unittest.TestCase):
    """The Date column's format, a setting (spec §8.2)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def test_the_column_follows_the_setting(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = make_repo(Path(tmp.name) / "repo")
        commit_file(repo, "a.txt", "1", "first")
        ctx = make_panel_context(self)
        self.addCleanup(ctx.session.shutdown)
        from rzgit.ui.display_text import DATE_FORMAT, ISO_SECONDS
        from rzgit.ui.panels.history_model import DATE_COLUMN
        ctx.prefs.set(DATE_FORMAT, ISO_SECONDS)
        panel = HistoryPanel(ctx)
        self.addCleanup(panel.deleteLater)
        ctx.session.open(repo)
        wait_idle(ctx.session)
        model = panel.model
        text = lambda: model.data(model.index(1, DATE_COLUMN))
        self.assertRegex(text(), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        changed = SignalRecorder(model, "dataChanged")
        ctx.prefs.set(DATE_FORMAT, "iso")
        self.assertRegex(text(), r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertEqual(len(changed.events), 1)
        tip = model.data(model.index(1, DATE_COLUMN), Qt.ItemDataRole.ToolTipRole)
        self.assertRegex(tip, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d\d:\d\d$")  # its own offset


class HistoryPanelPagingTests(unittest.TestCase):
    """History in pages of three commits, shown in a view a few rows tall."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name) / "repo")

        for n in range(1, 11):
            commit_file(self.repo, "a.txt", str(n), f"c{n}")

        page = mock.patch("rzgit.core.session_job.HISTORY_PAGE", 3)
        page.start()
        self.addCleanup(page.stop)
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.panel.resize(400, 66)  # two rows: a page of three overflows it
        self.panel.show()
        self.ctx.session.open(self.repo)
        self.settle()

    def settle(self):
        """Wait for git, and for the view to lay out (and maybe fetch) what arrived."""
        for _ in range(3):
            wait_idle(self.ctx.session)
            self.app.processEvents()

    def scroll_to_end(self):
        bar = self.view.verticalScrollBar()
        self.assertGreater(bar.maximum(), bar.value())  # laid out, and not at the end yet
        bar.setValue(bar.maximum())
        self.settle()

    def test_first_page_then_more_on_scroll(self):
        self.assertEqual(self.model.rowCount(), 4)  # Uncommitted changes, a page
        inserted = []
        self.model.rowsInserted.connect(lambda _p, first, last: inserted.append((first, last)))
        resets = []
        self.model.modelReset.connect(lambda: resets.append(1))
        self.scroll_to_end()
        self.assertEqual(self.model.rowCount(), 7)
        self.assertEqual(inserted, [(4, 6)])  # the page is appended…
        self.assertEqual(resets, [])  # …and nothing is rebuilt

    def test_new_commits_on_top_are_inserted_there_and_the_selection_stays(self):
        # RZG-138: a HEAD move that only added commits keeps every row below them.
        self.scroll_to_end()
        selected = self.ctx.session.history[2]
        self.ctx.selection.commit = selected
        self.app.processEvents()
        graph_row = self.model.graph_row(3)
        inserted, resets = [], []
        self.model.rowsInserted.connect(lambda _p, first, last: inserted.append((first, last)))
        self.model.modelReset.connect(lambda: resets.append(1))
        commit_file(self.repo, "b.txt", "1", "n1")
        commit_file(self.repo, "b.txt", "2", "n2")
        self.ctx.session.refresh()
        self.settle()
        self.assertEqual((inserted[0], resets), ((1, 2), []))  # below Uncommitted changes
        self.assertIs(self.ctx.session.history[4], selected)
        self.assertIs(self.ctx.selection.commit, selected)
        self.assertEqual(self.view.currentIndex().row(), 5)
        self.assertEqual(self.model.graph_row(5), graph_row)
        self.assertEqual(self.model.commit_at(5), selected)

    def test_scrolling_stops_at_the_first_commit(self):
        while self.model.rowCount() < 11:
            self.scroll_to_end()

        self.assertTrue(self.ctx.session.history_complete)
        bar = self.view.verticalScrollBar()
        bar.setValue(0)
        bar.setValue(bar.maximum())  # at the end again: nothing more to ask for
        self.assertFalse(self.ctx.session.busy)
        self.assertEqual(self.model.rowCount(), 11)

    def test_a_commit_selected_elsewhere_is_scrolled_to(self):
        while self.model.rowCount() < 11:
            self.scroll_to_end()

        self.view.verticalScrollBar().setValue(0)
        self.app.processEvents()
        self.ctx.selection.commit = self.ctx.session.history[-1]  # c1, far below
        self.app.processEvents()
        row = self.view.currentIndex().row()
        self.assertEqual(self.model.commit_at(row).subject, "c1")
        self.assertTrue(self.view.viewport().rect().intersects(
            self.view.visualRect(self.model.index(row, 0))))

    def test_refresh_keeps_the_top_commit_in_place(self):
        self.scroll_to_end()
        self.scroll_to_end()
        self.view.setCurrentIndex(self.model.index(6, 0))
        selected = self.ctx.selection.commit
        self.view.scrollTo(self.model.index(5, 0), self.view.ScrollHint.PositionAtTop)
        top = self.model.commit_at(self.view.top_row())  # the first below the pinned row
        self.assertEqual(top.subject, "c6")

        commit_file(self.repo, "a.txt", "11", "c11")
        self.ctx.session.refresh()
        self.settle()
        self.assertEqual(self.model.commits[0].subject, "c11")
        self.assertEqual(self.model.commit_at(self.view.top_row()), top)
        self.assertEqual(self.ctx.selection.commit, selected)

    def test_refresh_at_the_top_shows_new_commits(self):
        commit_file(self.repo, "a.txt", "11", "c11")
        self.ctx.session.refresh()
        self.settle()
        self.assertEqual(self.view.verticalScrollBar().value(), 0)
        self.assertEqual(self.view.indexAt(QPoint(0, 0)).row(), 0)

    def test_a_commit_selected_elsewhere_below_the_pages_is_loaded_then_selected(self):
        # RZG-178: the Push button's menu may select a commit History hasn't loaded yet.
        oldest = Repo(self.repo).log(limit=20)[-1]
        self.assertEqual(self.model.row_of(oldest.sha), -1)  # not loaded yet
        self.ctx.selection.commit = oldest
        self.assertFalse(self.view.currentIndex().isValid())  # no old row meanwhile
        self.settle()
        self.assertEqual(self.model.commit_at(self.view.currentIndex().row()).subject, "c1")
        self.assertEqual(self.ctx.selection.commit, oldest)


class HistoryStripesAndPinnedRowTests(unittest.TestCase):
    """Striped commits, and Uncommitted changes pinned at the top (RZG-63, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name) / "repo")

        for i in range(1, 13):
            commit_file(self.repo, "a.txt", str(i), f"c{i}")

        (self.repo / "a.txt").write_text("changed")
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.pinned = self.view.pinned
        self.panel.resize(500, 140)  # a few rows: the twelve commits overflow it
        self.panel.show()
        self.ctx.session.open(self.repo)

        for _ in range(3):
            wait_idle(self.ctx.session)
            self.app.processEvents()

        self.bar = self.view.verticalScrollBar()
        self.colors = self.ctx.theme.current.colors

    def scroll(self, value):
        self.bar.setValue(value)
        self.app.processEvents()

    def pixel(self, widget, y):
        """The colour at the right of the subject column, where no text is."""
        x = self.view.columnViewportPosition(SUBJECT_COLUMN) + self.view.columnWidth(SUBJECT_COLUMN) - 3
        return widget.grab().toImage().pixelColor(x, y).name()

    def test_every_second_commit_is_striped_from_the_first_one(self):
        background = Qt.ItemDataRole.BackgroundRole
        brushes = [self.model.data(self.model.index(r, 1), background) for r in range(5)]
        self.assertIsNone(brushes[0])  # Uncommitted changes: never
        self.assertIsNone(brushes[1])  # the first commit
        self.assertEqual(brushes[2].color().name(), self.colors.row_alt_bg)
        self.assertIsNone(brushes[3])
        self.assertEqual(brushes[4].color().name(), self.colors.row_alt_bg)
        self.assertEqual([self.model.striped(r) for r in range(5)],
                         [False, False, True, False, True])
        self.view.clearSelection()
        self.view.setCurrentIndex(self.model.index(1, 0))  # nothing selected on row 2 or 3
        self.app.processEvents()
        row = self.view.rowHeight(0)
        self.assertEqual(self.pixel(self.view.viewport(), int(row * 2.5)), self.colors.row_alt_bg)
        self.assertEqual(self.pixel(self.view.viewport(), int(row * 3.5)), self.colors.content_bg)

    def test_at_the_top_uncommitted_changes_is_just_the_first_row(self):
        self.assertEqual(self.bar.value(), 0)
        self.assertFalse(self.pinned.isVisible())
        self.assertEqual(self.view.visualRect(self.model.index(0, 0)).top(), 0)

    def test_scrolled_it_stays_pinned_over_the_rows(self):
        self.scroll(5)
        self.assertTrue(self.pinned.isVisible())
        self.assertEqual(self.pinned.geometry().top(), 0)
        self.assertEqual(self.pinned.height(), self.view.rowHeight(0))
        self.assertEqual(self.view.top_row(), 6)  # row 5 passes under it
        # It's drawn like the row: selected (the default), with a line under it.
        self.assertEqual(self.pixel(self.pinned, self.pinned.height() // 2),
                         self.colors.content_selection)
        self.assertEqual(self.pixel(self.pinned, self.pinned.height() - 1),
                         self.colors.border_light)
        self.scroll(0)
        self.assertFalse(self.pinned.isVisible())

    def test_clicking_it_selects_uncommitted_changes_without_scrolling(self):
        self.scroll(5)
        self.view.setCurrentIndex(self.model.index(7, 0))
        self.assertIsNotNone(self.ctx.selection.commit)
        QTest.mouseClick(self.pinned, Qt.MouseButton.LeftButton, pos=QPoint(10, 5))
        self.assertIsNone(self.ctx.selection.commit)
        self.assertEqual(self.view.currentIndex().row(), 0)
        self.assertEqual(self.bar.value(), 5)

    def test_hovering_it_hovers_row_zero(self):
        self.scroll(5)
        at = QPointF(10, 5)
        QCoreApplication.sendEvent(self.pinned, QEnterEvent(at, at, self.pinned.mapToGlobal(at)))
        self.assertEqual(self.view.hover_row, 0)
        QCoreApplication.sendEvent(self.pinned, QEvent(QEvent.Type.Leave))
        self.assertEqual(self.view.hover_row, -1)
        # The viewport sees the pointer there too: it's the pinned row, not the row beneath.
        y = self.pinned.height() // 2
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverMove, QPointF(5, y), QPointF(5, y),
                                            QPointF(-1, -1)))
        self.assertEqual(self.view.hover_row, 0)
        y = self.pinned.height() + self.view.rowHeight(1) // 2
        x = self.view.columnViewportPosition(SUBJECT_COLUMN) + 5  # off main's line label (RZG-82)
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverMove, QPointF(x, y), QPointF(x, y),
                                            QPointF(-1, -1)))
        self.assertEqual(self.view.hover_row, 6)

    def test_the_keyboard_goes_through_it(self):
        self.scroll(5)
        self.view.setFocus()
        self.view.setCurrentIndex(self.model.index(6, 0))  # the first row below it
        QTest.keyClick(self.view, Qt.Key.Key_Up)  # row 5, which was under the pinned row
        self.assertEqual(self.view.currentIndex().row(), 5)
        self.assertEqual(self.view.top_row(), 5)  # scrolled out from under it
        self.view.setCurrentIndex(self.model.index(1, 0))
        QTest.keyClick(self.view, Qt.Key.Key_Up)  # the first commit: up to Uncommitted changes
        self.assertEqual(self.view.currentIndex().row(), 0)
        self.scroll(5)
        QTest.keyClick(self.view, Qt.Key.Key_Down)  # from the pinned row to the first commit
        self.assertEqual(self.view.currentIndex().row(), 1)
        self.assertEqual(self.bar.value(), 0)
        self.scroll(5)
        self.view.setCurrentIndex(self.model.index(8, 0))
        QTest.keyClick(self.view, Qt.Key.Key_Home, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.view.currentIndex().row(), 0)
        self.assertEqual(self.bar.value(), 0)  # Ctrl+Home goes to the top

    def test_selecting_uncommitted_changes_elsewhere_doesnt_scroll(self):
        self.scroll(5)
        self.view.setCurrentIndex(self.model.index(7, 0))
        self.ctx.selection.commit = None
        self.app.processEvents()
        self.assertEqual(self.view.currentIndex().row(), 0)
        self.assertEqual(self.bar.value(), 5)
        self.assertTrue(self.pinned.isVisible())


class HistoryGraphTests(unittest.TestCase):
    """The branch graph column (RZG-58, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_branched_repo(Path(self._tmp.name) / "repo")
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.header = self.view.horizontalHeader()
        self.panel.resize(600, 300)
        self.panel.show()
        QTest.qWaitForWindowExposed(self.panel)
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.app.processEvents()
        self.theme = self.ctx.theme.current

    def dot(self, row):
        """The pixel at the middle of ``row``'s dot."""
        rect = self.view.visualRect(self.model.index(row, GRAPH_COLUMN))
        lane = self.model.graph_row(row).lane if self.model.graph_row(row) else 0
        x = int(rect.left() + self.panel.graph_painter.node_x(lane))
        return self.view.viewport().grab().toImage().pixelColor(x, rect.center().y())

    def test_the_graph_is_the_first_column_and_its_rows_follow_the_commits(self):
        self.assertEqual(self.header.label(GRAPH_COLUMN), "Graph")
        self.assertIsNone(self.model.graph_row(0))  # Uncommitted changes: drawn from HEAD's
        merge = self.model.graph_row(1)
        self.assertEqual(merge.lane, 0)
        self.assertEqual(len(merge.lower), 2)  # to both parents
        self.assertEqual([self.model.graph_row(r).lane for r in range(1, 6)], [0, 1, 0, 1, 0])

    def test_the_column_fits_the_widest_loaded_commit(self):
        graph, refs = self.panel.graph_painter, self.panel.ref_painter
        rows = [(self.model.ref_labels(r), graph.lane_x(self.model.graph_row(r).lane))
                for r in (1, 2)]  # main and side: the only labels
        inset = math.ceil(max(refs.left_reach(labels) - x for labels, x in rows))
        self.assertGreater(inset, 0)  # main's left half needs room left of lane 0
        self.assertEqual(graph.inset, inset)
        labels = max(refs.needed_width(labels, inset + x) for labels, x in rows)
        self.assertGreater(labels, inset + graph.width(2))  # they reach past the lanes
        self.assertEqual(self.header.sectionSize(GRAPH_COLUMN),
                         max(labels, self.header.minimumSectionSize()))

    def test_a_user_sized_graph_column_keeps_its_width(self):
        self.ctx.columns.set_width("history", "Graph", 90)
        self.header.apply_prefs()
        self.panel._fit_graph()
        self.assertEqual(self.header.sectionSize(GRAPH_COLUMN), 90)

    def test_each_commit_has_a_dot_in_its_lanes_colour(self):
        for row in (3, 4, 5):  # no label over them: rows 1 and 2 have main and side
            graph = self.model.graph_row(row)
            lanes = self.theme.graph.lanes
            self.assertEqual(self.dot(row).name(), lanes[graph.color % len(lanes)], row)

    def test_uncommitted_changes_has_a_hollow_dot(self):
        head = self.model.graph_row(1)
        lanes = self.theme.graph.lanes
        self.assertNotEqual(self.dot(0).name(), lanes[head.color % len(lanes)])

    def test_hover_and_selection_reach_the_graph_cell(self):
        colors = self.theme.colors
        rect = self.view.visualRect(self.model.index(3, GRAPH_COLUMN))

        def background():  # the cell's right edge: no lane there
            image = self.view.viewport().grab().toImage()
            return image.pixelColor(rect.right() - 1, rect.top() + 2).name()

        self.assertEqual(background(), colors.content_bg)
        y = QPointF(5, rect.center().y())
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverMove, y, y, QPointF(-1, -1)))
        self.assertEqual(background(), colors.content_hover)
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverLeave, QPointF(-1, -1), QPointF(-1, -1), y))
        self.view.setCurrentIndex(self.model.index(3, SUBJECT_COLUMN))
        self.assertEqual(background(), colors.content_selection)

    def test_a_reset_builds_the_graph_again(self):
        commit_file(self.repo, "n.txt", "1", "on top")  # HEAD moves: the model resets
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        history = self.ctx.session.history
        self.assertEqual(history[0].subject, "on top")
        whole = CommitGraph(history)
        self.assertEqual([self.model.graph_row(r + 1) for r in range(len(history))],
                         [whole.row(r) for r in range(len(history))])

    def test_the_header_menu_has_topological_order(self):
        self.assertIn(self.ctx.actions.topo_order, self.panel.header_actions)

    def test_topological_order_reloads_the_graph(self):
        self.ctx.actions.topo_order.setChecked(True)
        wait_idle(self.ctx.session)
        self.app.processEvents()
        subjects = [self.model.text(r, SUBJECT_COLUMN) for r in range(1, 6)]
        self.assertEqual(abs(subjects.index("s1") - subjects.index("s2")), 1)
        self.assertEqual(self.model.graph_row(1).lane, 0)


class HistoryGraphPagingTests(unittest.TestCase):
    """The graph carries on across pages (RZG-58)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_branched_repo(Path(self._tmp.name) / "repo")
        page = mock.patch("rzgit.core.session_job.HISTORY_PAGE", 2)
        page.start()
        self.addCleanup(page.stop)
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.model = self.panel.model

    def test_a_page_continues_the_lanes_and_keeps_the_rows_drawn(self):
        session = self.ctx.session
        session.open(self.repo)
        wait_idle(session)
        first = [self.model.graph_row(r) for r in (1, 2)]
        session.load_more_history()
        wait_idle(session)
        self.assertTrue(all(a is b for a, b in zip(first, (self.model.graph_row(r) for r in (1, 2)))))
        session.load_more_history()
        wait_idle(session)
        self.assertEqual(len(session.history), 5)
        whole = CommitGraph(session.history)
        self.assertEqual([self.model.graph_row(r + 1) for r in range(5)],
                         [whole.row(r) for r in range(5)])


class HistoryBackToTopTests(unittest.TestCase):
    """The floating Back to top control (RZG-64, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name) / "repo")

        for i in range(1, 31):
            commit_file(self.repo, "a.txt", str(i), f"c{i}")

        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.button = self.view.back_to_top
        self.panel.resize(500, 160)
        self.panel.show()
        self.ctx.session.open(self.repo)
        self.settle()
        self.bar = self.view.verticalScrollBar()
        self.page = self.bar.pageStep()
        self.assertGreater(self.bar.maximum(), 2 * self.page + 2)  # room to scroll well down

    def settle(self):
        for _ in range(3):
            wait_idle(self.ctx.session)
            self.app.processEvents()

    def scroll(self, value):
        self.bar.setValue(value)
        self.app.processEvents()

    def new_commit(self, n=1):
        for i in range(n):
            commit_file(self.repo, "b.txt", f"{i}-{self.model.rowCount()}", f"new{i}")

        self.ctx.session.refresh()
        self.settle()

    def test_it_shows_only_more_than_a_screen_down(self):
        self.assertFalse(self.button.isVisible())
        self.scroll(self.page)  # the first commit just a screen above: not yet
        self.assertFalse(self.button.isVisible())
        self.scroll(self.page + 1)
        self.assertTrue(self.button.isVisible())
        self.assertEqual(self.button.text(), "↑ Back to top")
        self.assertEqual(self.button.toolTip(), "Back to top (Ctrl+Home)")
        self.scroll(0)
        self.assertFalse(self.button.isVisible())

    def test_it_floats_below_the_pinned_row_inside_the_viewport(self):
        self.scroll(self.page + 3)
        geometry, viewport = self.button.geometry(), self.view.viewport()
        self.assertIs(self.button.parent(), viewport)  # never over the labels or scroll bar
        self.assertTrue(viewport.rect().contains(geometry))
        self.assertEqual(geometry.top(), self.view.pinned.height() + self.view.BACK_TO_TOP_GAP)
        self.assertLessEqual(abs(geometry.center().x() - viewport.rect().center().x()), 1)
        self.assertLess(geometry.width(), viewport.width() // 2)  # a pill, not a row
        self.assertEqual(self.bar.maximum(), self.model.rowCount() - self.page)  # no row of its own

    def test_it_paints_from_the_theme_tokens(self):
        self.scroll(self.page + 3)
        image = self.button.grab().toImage()
        c = self.ctx.theme.current.colors
        pill = self.button.pill_rect()
        self.assertEqual(image.pixelColor(int(pill.left()) + 4, int(pill.center().y())).name(),
                         c.floating_button_bg)
        from rzgit.ui.theme.app_theme import DARK_THEME
        self.panel.apply_theme(DARK_THEME)
        image = self.button.grab().toImage()
        self.assertEqual(image.pixelColor(int(pill.left()) + 4, int(pill.center().y())).name(),
                         DARK_THEME.colors.floating_button_bg)

    def test_clicking_it_goes_to_the_top_and_keeps_the_selection(self):
        self.scroll(self.page + 3)
        self.view.setCurrentIndex(self.model.index(self.page + 5, 0))
        selected = self.ctx.selection.commit
        QTest.mouseClick(self.button, Qt.MouseButton.LeftButton, pos=self.button.rect().center())
        self.app.processEvents()
        self.assertEqual(self.bar.value(), 0)
        self.assertEqual(self.view.currentIndex().row(), self.page + 5)
        self.assertEqual(self.ctx.selection.commit, selected)
        self.assertFalse(self.button.isVisible())

    def test_over_it_no_row_is_hovered(self):
        self.scroll(self.page + 3)
        center = QPointF(self.button.geometry().center())
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverMove, center, center, QPointF(-1, -1)))
        self.assertEqual(self.view.hover_row, -1)
        below = QPointF(center.x(), self.button.geometry().bottom() + self.view.rowHeight(1) * 1.5)
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverMove, below, below, QPointF(-1, -1)))
        self.assertEqual(self.view.hover_row, self.view.rowAt(int(below.y())))
        local = QPointF(5, 5)
        QCoreApplication.sendEvent(self.button, QEnterEvent(local, local, self.button.mapToGlobal(local)))
        self.assertEqual(self.view.hover_row, -1)

    def test_it_counts_new_commits_until_back_at_the_top(self):
        self.scroll(2)  # scrolled, but less than a screen
        self.assertFalse(self.button.isVisible())
        self.new_commit()
        self.assertTrue(self.button.isVisible())  # new commits above: shown anyway
        self.assertEqual(self.button.text(), "↑ 1 new commit")
        self.new_commit(2)
        self.assertEqual(self.button.text(), "↑ 3 new commits")  # added up
        self.new_commit(0)  # a refresh with nothing new
        self.assertEqual(self.button.text(), "↑ 3 new commits")
        self.scroll(0)
        self.assertEqual(self.button.new_commits, 0)
        self.assertFalse(self.button.isVisible())
        self.scroll(self.page + 2)
        self.assertEqual(self.button.text(), "↑ Back to top")
        self.new_commit()
        self.assertEqual(self.button.text(), "↑ 1 new commit")  # counted afresh

    def test_at_the_top_new_commits_arent_counted(self):
        self.new_commit()
        self.assertEqual(self.bar.value(), 0)
        self.assertEqual(self.button.new_commits, 0)
        self.assertFalse(self.button.isVisible())

    def test_it_fades_unless_effects_are_off(self):
        with mock.patch("rzgit.ui.panels.back_to_top_button.animations_enabled",
                        return_value=True):
            self.scroll(self.page + 3)
            self.assertTrue(self.button.wanted)
            self.assertTrue(self.button.isVisible())
            self.assertLess(self.button.opacity, 1.0)  # fading in
            QTest.qWait(250)
            self.assertEqual(self.button.opacity, 1.0)
            self.scroll(0)
            self.assertFalse(self.button.wanted)
            self.assertTrue(self.button.isVisible())  # fading out
            QTest.qWait(250)
            self.assertFalse(self.button.isVisible())

        self.scroll(self.page + 3)  # effects off (offscreen): at once
        self.assertEqual(self.button.opacity, 1.0)


class HistoryRefLabelTests(unittest.TestCase):
    """Ref labels over the graph (RZG-77, RZG-86, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_branched_repo(Path(self._tmp.name) / "repo")
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.header = self.view.horizontalHeader()
        self.panel.resize(700, 300)
        self.panel.show()
        QTest.qWaitForWindowExposed(self.panel)
        self.refresh(open_repo=True)
        self.theme = self.ctx.theme.current

    def refresh(self, open_repo=False):
        if open_repo:
            self.ctx.session.open(self.repo)
        else:
            self.ctx.session.refresh()

        wait_idle(self.ctx.session)
        self.app.processEvents()

    def texts(self, row):
        return [label.text for label in self.model.ref_labels(row)]

    def image(self):
        return self.view.viewport().grab().toImage()

    def node_x(self, row):
        rect = self.view.visualRect(self.model.index(row, GRAPH_COLUMN))
        return rect, self.panel.graph_painter.node_x(self.model.graph_row(row).lane)

    def test_a_commit_updates_the_labels_once(self):
        # RZG-149: refs, HEAD's name and its sha all change, in one job_applied.
        with mock.patch.object(self.panel, "_update_labels",
                               wraps=self.panel._update_labels) as update:
            commit_file(self.repo, "a.txt", "new", "on top")
            self.refresh()

        self.assertEqual(update.call_count, 1)
        self.assertEqual(self.texts(1), ["main"])  # moved up to the new commit (row 0: Uncommitted)

    def test_each_commits_labels_and_no_refs_column(self):
        self.assertNotIn("Refs", [self.header.label(c) for c in range(self.header.count())])
        self.assertEqual(self.model.text(1, GRAPH_COLUMN), "")  # drawn, not written
        self.assertEqual(self.texts(0), [])  # Uncommitted changes
        self.assertEqual(self.texts(1), ["main"])  # the merge
        self.assertTrue(self.model.ref_labels(1)[0].current)
        self.assertEqual(self.texts(2), ["side"])  # s2
        self.assertEqual([self.texts(r) for r in (3, 4, 5)], [[], [], []])

    def test_the_graph_cells_tooltip_lists_the_refs(self):
        self.assertEqual(self.model.data(self.model.index(1, GRAPH_COLUMN), ROLE.ToolTipRole),
                         "Branch main (checked out)")
        self.assertIsNone(self.model.data(self.model.index(3, GRAPH_COLUMN), ROLE.ToolTipRole))
        self.assertIsNone(self.model.data(self.model.index(1, SUBJECT_COLUMN), ROLE.ToolTipRole))

    def test_a_new_tag_shows_though_head_has_not_moved(self):
        git(self.repo, "tag", "v1.0", "HEAD~1")
        changed = SignalRecorder(self.model, "dataChanged", "modelReset")
        self.refresh()
        self.assertEqual(changed.names(), ["dataChanged"])  # only the labels: no reset
        self.assertEqual([i.column() for i in changed.values("dataChanged")], [GRAPH_COLUMN])
        row = self.model.row_of(self.ctx.session.history[0].parents[0])
        self.assertIn("v1.0", self.texts(row))

    def test_a_stash_is_on_the_commit_it_was_made_on(self):
        (self.repo / "a.txt").write_text("changed")
        git(self.repo, "stash", "-q", "-m", "half done")
        self.refresh()
        self.assertEqual(self.texts(1), ["main", "stash@{0}"])
        tip = self.model.data(self.model.index(1, GRAPH_COLUMN), ROLE.ToolTipRole)
        self.assertIn("Stash stash@{0}: half done", tip)

    def test_a_detached_head_has_a_head_label(self):
        git(self.repo, "switch", "-q", "--detach", "side")
        self.refresh()
        self.assertEqual(self.texts(1)[:2], ["HEAD", "side"])
        self.assertFalse(self.model.ref_labels(1)[1].current)

    def test_main_wins_the_one_spot(self):
        git(self.repo, "branch", "aaa")
        git(self.repo, "switch", "-q", "side")
        git(self.repo, "branch", "-f", "main", "side")
        self.refresh()
        row = self.model.row_of(self.ctx.session.head_sha)
        self.assertEqual(self.texts(row)[0], "main")  # before the current branch, side

    def test_the_column_widens_for_a_label_and_a_user_sized_one_keeps_its_width(self):
        before = self.header.sectionSize(GRAPH_COLUMN)
        git(self.repo, "branch", "a-rather-longer-branch-name")
        self.refresh()
        self.assertEqual(self.texts(1), ["main", "a-rather-longer-branch-name"])
        self.assertGreater(self.header.sectionSize(GRAPH_COLUMN), before)  # for the "+1"
        self.ctx.columns.set_width("history", "Graph", 40)
        self.header.apply_prefs()
        git(self.repo, "branch", "another")
        self.refresh()
        self.assertEqual(self.header.sectionSize(GRAPH_COLUMN), 40)

    def test_hiding_the_graph_column_turns_the_labels_off(self):
        self.header.set_column_shown("Graph", False)
        self.assertTrue(self.header.isSectionHidden(GRAPH_COLUMN))
        self.refresh()
        self.assertTrue(self.header.isSectionHidden(GRAPH_COLUMN))

    def test_every_label_is_centred_on_its_dot_and_the_lanes_make_room(self):
        refs, graph = self.panel.ref_painter, self.panel.graph_painter
        self.assertGreater(graph.inset, 0)

        for row in (1, 2):  # main in lane 0, side in lane 1
            rect, centre = self.node_x(row)
            pills = refs.layout(self.model.ref_labels(row), rect.width(), centre)
            self.assertLessEqual(abs(pills[0].x + pills[0].width / 2 - centre), 1, row)
            self.assertGreaterEqual(pills[0].x, self.theme.metrics.ref_label_gap)  # not cut off

        rect = self.view.visualRect(self.model.index(3, GRAPH_COLUMN))
        dot = self.image().pixelColor(int(rect.left() + graph.node_x(0)), rect.center().y())
        self.assertEqual(dot.name(), self.dot_colour(3))  # unlabelled rows move with them

    def test_the_room_follows_the_labels_in_view(self):
        graph = self.panel.graph_painter
        before = graph.inset  # for main, in lane 0
        git(self.repo, "branch", "-m", "main", "a-much-longer-branch-name")
        self.refresh()
        self.assertEqual(self.texts(1), ["a-much-longer-branch-name"])
        self.assertGreater(graph.inset, before)
        git(self.repo, "branch", "-m", "a-much-longer-branch-name", "main")
        self.refresh()
        self.assertEqual(graph.inset, before)

    def test_a_label_is_drawn_over_its_dot_in_its_lanes_colour(self):
        rect, centre = self.node_x(2)  # side, in lane 1
        lanes = self.theme.graph.lanes
        colour = lanes[self.model.graph_row(2).color % len(lanes)]
        pills = self.panel.ref_painter.layout(self.model.ref_labels(2), rect.width(), centre)
        self.assertEqual(len(pills), 1)
        self.assertLessEqual(abs(pills[0].x + pills[0].width / 2 - centre), 1)  # centred
        image = self.image()
        x = rect.left() + pills[0].x  # the pill's left border
        found = {image.pixelColor(x, y).name() for y in range(rect.top(), rect.bottom())}
        self.assertIn(colour, found)

    def test_a_label_hides_the_graph_under_it(self):
        git(self.repo, "branch", "covering", "HEAD~1")
        self.refresh()
        self.assertEqual(self.texts(3), ["covering"])  # m1, in lane 0; side's line passes by
        rect, centre = self.node_x(3)
        refs = self.panel.ref_painter
        pill = refs.layout(self.model.ref_labels(3), rect.width(), centre)[0]
        lane1 = int(rect.left() + self.panel.graph_painter.node_x(1))
        self.assertLess(rect.left() + pill.x + 2, lane1)
        self.assertGreater(rect.left() + pill.x + pill.width - 2, lane1)  # the pill covers it
        line = QColor(self.theme.graph.lanes[self.model.graph_row(4).color
                                             % len(self.theme.graph.lanes)])
        image = self.image()
        self.assertEqual(image.pixelColor(lane1, rect.top()).name(), line.name())  # above it
        height = min(rect.height() - 2, QFontMetrics(self.view.font()).height() + 2)
        inside = image.pixelColor(lane1, rect.top() + (rect.height() - height) // 2 + 2)
        distance = sum(abs(a - b) for a, b in zip(inside.getRgb()[:3], line.getRgb()[:3]))
        self.assertGreater(distance, 100, inside.name())  # the line doesn't show through

    def dot_colour(self, row):
        lanes = self.theme.graph.lanes
        return lanes[self.model.graph_row(row).color % len(lanes)]

    def test_rows_without_labels_look_as_before(self):
        rect = self.view.visualRect(self.model.index(3, GRAPH_COLUMN))
        image = self.image()
        x = int(rect.left() + self.panel.graph_painter.node_x(self.model.graph_row(3).lane))
        self.assertEqual(image.pixelColor(x, rect.center().y()).name(), self.dot_colour(3))


class HistoryLineLabelTests(unittest.TestCase):
    """A line's label at the top of the graph while its tip is scrolled above
    (RZG-82). The repo: ``a``; ``s1``..``s20`` on side; ``m1``..``m20`` on main;
    then side merged into main. Rows: 1 the merge (main), 2-21 m20..m1, 22-41
    s20..s1 (side, in lane 1, its tip at row 22), 42 ``a``."""

    MAIN, SIDE = 1, 22

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = repo = make_repo(Path(self._tmp.name) / "repo")
        minute = iter(range(1, 60))

        def commit(name):
            (repo / f"{name}.txt").write_text(name)
            git(repo, "add", f"{name}.txt")
            git(repo, "commit", "-q", "-m", name,
                env=dated(f"2026-01-01T00:{next(minute):02}:00Z"))

        commit("a")
        git(repo, "switch", "-q", "-c", "side")

        for i in range(1, 21):
            commit(f"s{i}")

        git(repo, "switch", "-q", "main")

        for i in range(1, 21):
            commit(f"m{i}")

        git(repo, "merge", "-q", "--no-ff", "-m", "merge", "side",
            env=dated(f"2026-01-01T00:{next(minute):02}:00Z"))
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)
        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.labels = self.view.line_labels
        self.panel.resize(700, 300)
        self.panel.show()
        QTest.qWaitForWindowExposed(self.panel)
        self.ctx.session.open(self.repo)
        wait_idle(self.ctx.session)
        self.app.processEvents()
        self.assertEqual(self.model.commit_at(self.SIDE).subject, "s20")
        self.assertEqual(self.model.graph_row(self.SIDE).lane, 1)

    def scroll_to(self, top):
        """Scroll so ``top`` is the first row below the pinned one."""
        self.view.verticalScrollBar().setValue(top - 1)
        self.app.processEvents()
        self.assertEqual(self.view.top_row(), top)

    def shown(self):
        """Each label at the top: (its tip's row, its first ref's name)."""
        if not self.labels.isVisible():
            return []

        return [(tip, labels[0].text) for _room, _centre, _box, tip, labels, _c in self.labels._shown]

    def box(self, tip):
        return next(box for _room, _centre, box, t, *_rest in self.labels._shown if t == tip)

    def test_none_at_the_top(self):
        self.assertEqual(self.shown(), [])

    def widen(self):
        self.view.horizontalHeader().resizeSection(GRAPH_COLUMN, 200)
        self.app.processEvents()

    def test_each_line_whose_tip_is_above_is_labelled(self):
        self.widen()
        self.scroll_to(30)
        self.assertEqual(self.shown(), [(self.MAIN, "main"), (self.SIDE, "side")])
        geometry = self.labels.geometry()
        self.assertIs(self.labels.parent(), self.view.viewport())
        self.assertEqual(geometry.top(), self.view.pinned.height())  # below the pinned row
        self.assertEqual(geometry.left(), self.view.columnViewportPosition(GRAPH_COLUMN))
        graph, main, side = self.panel.graph_painter, self.box(self.MAIN), self.box(self.SIDE)
        self.assertLessEqual(abs(main.center().x() - graph.node_x(0)), 1)  # over its lane
        self.assertGreater(side.left(), main.right())  # after it

    def test_a_label_with_no_room_to_be_whole_is_left_out(self):
        self.scroll_to(30)  # the column fits each commit's own label, not both side by side
        self.assertEqual(self.shown(), [(self.MAIN, "main")])
        refs = self.panel.ref_painter
        self.assertEqual(self.box(self.MAIN).width(), refs.pill_width(self.model.ref_labels(1)[0]))

    def test_hidden_when_none_fits(self):
        self.view.horizontalHeader().resizeSection(GRAPH_COLUMN, 30)
        self.app.processEvents()
        self.scroll_to(30)
        self.assertFalse(self.labels.isVisible())  # not shown with no mask: over the whole cell

    def test_over_a_label_no_row_is_hovered(self):
        self.widen()
        self.scroll_to(30)
        at = QPointF(self.labels.geometry().topLeft() + self.box(self.SIDE).center())
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverMove, at, at, QPointF(-1, -1)))
        self.assertEqual(self.view.hover_row, -1)
        beside = at + QPointF(self.box(self.SIDE).width(), 0)
        self.view.viewportEvent(QHoverEvent(QEvent.Type.HoverMove, beside, beside, QPointF(-1, -1)))
        self.assertEqual(self.view.hover_row, 30)  # the top row, under the gap
        local = QPointF(self.box(self.SIDE).center())
        QCoreApplication.sendEvent(self.labels, QEnterEvent(local, local, self.labels.mapToGlobal(local)))
        self.assertEqual(self.view.hover_row, -1)

    def test_a_line_whose_tip_is_below_has_none(self):
        self.widen()
        self.scroll_to(10)  # the merge's line to side passes, its tip far below
        self.assertEqual(self.shown(), [(self.MAIN, "main")])
        self.assertEqual(self.model.line_tip(1, 10), self.SIDE)
        self.assertEqual(self.model.line_tip(5, 10), -1)  # no such lane

    def test_none_while_filtered(self):
        self.widen()
        self.scroll_to(30)
        self.model.set_filter(tuple(self.ctx.session.history[:40]))
        self.assertEqual(self.model.line_tip(0, 30), -1)
        self.app.processEvents()
        self.assertEqual(self.shown(), [])

    def test_a_label_left_of_the_top_row_s_own_one_stops_at_it(self):
        git(self.repo, "branch", "-m", "side", "x")  # a short label: lane 0 is left of it
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        self.app.processEvents()
        self.widen()
        self.scroll_to(self.SIDE)
        rect = self.view.visualRect(self.model.index(self.SIDE, GRAPH_COLUMN))
        own = self.panel.ref_painter.layout(self.model.ref_labels(self.SIDE), rect.width(),
                                            self.panel.graph_painter.node_x(1))
        self.assertLess(self.panel.graph_painter.node_x(0), own[0].x)
        self.assertEqual(self.shown(), [])  # main's label has no room before it

    def test_the_pills_have_the_top_row_s_stripe(self):
        self.widen()

        for top in (30, 31):
            self.scroll_to(top)

            with mock.patch.object(self.view.refs, "paint") as paint:
                self.labels.repaint()

            self.assertEqual({call.args[5] for call in paint.call_args_list},
                             {self.model.striped(top)})

    def test_the_top_row_s_own_label_is_kept_clear(self):
        self.widen()
        self.scroll_to(self.SIDE)  # s20 has side's label itself
        self.assertEqual(self.shown(), [(self.MAIN, "main")])
        rect = self.view.visualRect(self.model.index(self.SIDE, GRAPH_COLUMN))
        own = self.panel.ref_painter.layout(self.model.ref_labels(self.SIDE), rect.width(),
                                            self.panel.graph_painter.node_x(1))
        own_box = QRect(own[0].x, 0, own[-1].x + own[-1].width - own[0].x, rect.height())
        self.assertFalse(self.box(self.MAIN).intersects(own_box))

    def test_rows_take_the_mouse_beside_the_labels(self):
        self.widen()
        self.scroll_to(30)
        viewport, left = self.view.viewport(), self.labels.geometry().topLeft()
        inside = left + self.box(self.SIDE).center()
        self.assertIs(viewport.childAt(inside), self.labels)
        beside = left + QPoint(self.box(self.SIDE).right() + 3, self.box(self.SIDE).center().y())
        self.assertIsNot(viewport.childAt(beside), self.labels)

    def test_a_click_selects_the_tip_and_scrolls_to_it(self):
        self.widen()
        self.scroll_to(30)
        QTest.mouseClick(self.labels, Qt.MouseButton.LeftButton, pos=self.box(self.SIDE).center())
        self.app.processEvents()
        self.assertEqual(self.ctx.selection.commit.subject, "s20")
        self.assertEqual(self.view.currentIndex().row(), self.SIDE)
        self.assertEqual(self.view.top_row(), self.SIDE)  # scrolled up to it
        self.assertEqual(self.shown(), [(self.MAIN, "main")])  # its own label shows now

    def test_its_tooltip_names_the_tip_s_refs(self):
        git(self.repo, "tag", "v1", "side")
        self.ctx.session.refresh()
        wait_idle(self.ctx.session)
        self.app.processEvents()
        self.widen()
        self.scroll_to(30)
        point = self.box(self.SIDE).center()
        event = QHelpEvent(QEvent.Type.ToolTip, point, self.labels.mapToGlobal(point))
        QCoreApplication.sendEvent(self.labels, event)
        self.assertEqual(QToolTip.text(), "side\nv1")

    def test_none_without_the_graph(self):
        self.view.horizontalHeader().set_column_shown("Graph", False)
        self.scroll_to(30)
        self.assertEqual(self.shown(), [])
        self.view.horizontalHeader().set_column_shown("Graph", True)
        self.scroll_to(31)
        self.assertEqual(len(self.shown()), 1)


class HistoryGraphFitTests(unittest.TestCase):
    """The Graph column fits every loaded commit, unless the user sized it (RZG-92,
    spec §5.4). The panel is short, so the root commit's label is out of view."""

    LONG = "a-rather-long-branch-on-the-root-commit"

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_branched_repo(Path(self._tmp.name) / "repo")
        self.root = git(self.repo, "rev-list", "--max-parents=0", "HEAD").strip()
        self.ctx = make_panel_context(self)
        self.addCleanup(self.ctx.session.shutdown)

    def open_panel(self, page=None):
        if page is not None:
            patch = mock.patch("rzgit.core.session_job.HISTORY_PAGE", page)
            patch.start()
            self.addCleanup(patch.stop)

        self.panel = HistoryPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.view, self.model = self.panel.item_view, self.panel.model
        self.header = self.view.horizontalHeader()
        self.panel.resize(600, 90)
        self.panel.show()
        QTest.qWaitForWindowExposed(self.panel)
        self.ctx.session.open(self.repo)
        self.settle()

    def settle(self):
        wait_idle(self.ctx.session)
        self.app.processEvents()

    def branch(self, *args):
        git(self.repo, "branch", *args)
        self.ctx.session.refresh()
        self.settle()

    def width(self):
        return self.header.sectionSize(GRAPH_COLUMN)

    def needed(self):
        """The width the root commit's label and its +N need, worked out here."""
        row = self.model.row_of(self.root)
        refs, graph = self.panel.ref_painter, self.panel.graph_painter
        return refs.needed_width(self.model.ref_labels(row),
                                 graph.inset + graph.lane_x(self.model.graph_row(row).lane))

    def in_view(self, row):
        return self.view.visualRect(self.model.index(row, SUBJECT_COLUMN)).intersects(
            self.view.viewport().rect())

    def test_a_label_out_of_view_with_its_plus_n_sets_the_width(self):
        self.open_panel()
        before = self.width()
        self.branch(self.LONG, self.root)
        self.branch("zz-second", self.root)  # behind the long one: a "+1"
        row = self.model.row_of(self.root)
        self.assertEqual([label.text for label in self.model.ref_labels(row)],
                         [self.LONG, "zz-second"])
        self.assertFalse(self.in_view(row))
        self.assertGreater(self.width(), before)
        self.assertEqual(self.width(), self.needed())

    def test_scrolling_never_changes_the_width_or_the_lanes(self):
        self.branch(self.LONG, self.root)
        self.open_panel()
        width, inset = self.width(), self.panel.graph_painter.inset
        bar = self.view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)

        for value in (bar.maximum(), 0, bar.maximum() // 2):
            bar.setValue(value)
            self.app.processEvents()
            self.assertEqual((self.width(), self.panel.graph_painter.inset), (width, inset), value)

    def test_a_longer_label_refits_and_deleting_it_shrinks_the_column(self):
        self.open_panel()
        before = self.width()
        self.branch(self.LONG, self.root)
        self.assertGreater(self.width(), before)
        self.branch("-D", self.LONG)
        self.assertEqual(self.width(), before)

    def test_a_page_that_brings_a_label_refits(self):
        self.branch(self.LONG, self.root)
        self.open_panel(page=2)
        before = self.width()
        self.assertEqual(self.model.row_of(self.root), -1)  # not loaded yet

        for _ in range(2):
            self.ctx.session.load_more_history()
            self.settle()

        self.assertGreater(self.model.row_of(self.root), 0)
        self.assertGreater(self.width(), before)
        self.assertEqual(self.width(), self.needed())

    def test_a_dragged_width_survives_refreshes_pages_and_a_restart(self):
        self.open_panel(page=2)
        drag_column_edge(self.header, GRAPH_COLUMN, -15)
        dragged = self.width()
        self.assertTrue(self.header.is_user_sized(GRAPH_COLUMN))
        self.branch(self.LONG, self.root)

        for _ in range(2):
            self.ctx.session.load_more_history()
            self.settle()

        self.assertGreater(self.model.row_of(self.root), 0)
        self.assertEqual(self.width(), dragged)
        self.panel.close()
        self.open_panel()  # the same saved columns, a new panel
        self.assertEqual(self.width(), dragged)

    def test_reset_column_widths_fits_it_again(self):
        self.branch(self.LONG, self.root)
        self.open_panel()
        fitted = self.width()
        drag_column_edge(self.header, GRAPH_COLUMN, -20)
        self.assertLess(self.width(), fitted)
        self.header.reset_widths()
        self.assertEqual(self.width(), fitted)

    def test_a_theme_with_wider_labels_refits(self):
        self.branch(self.LONG, self.root)
        self.open_panel()
        before = self.width()
        metrics = dataclasses.replace(LIGHT_THEME.metrics, ref_label_max_width=240)
        self.panel.apply_theme(dataclasses.replace(LIGHT_THEME, metrics=metrics))
        self.assertGreater(self.width(), before)
        self.assertEqual(self.width(), self.needed())

    def test_a_larger_list_font_refits(self):
        self.branch("feature-1", self.root)  # short: under the label limit at both sizes
        self.open_panel()
        before = self.width()
        theme = self.ctx.theme.current
        self.addCleanup(self.ctx.theme.set_theme, theme)
        fonts = dataclasses.replace(theme.fonts, list_point_size=16)
        self.ctx.theme.set_theme(dataclasses.replace(theme, fonts=fonts))
        self.app.processEvents()
        self.assertGreater(self.width(), before)
        self.assertEqual(self.width(), self.needed())

    def test_a_fit_looks_up_only_the_labelled_rows(self):
        # RZG-153: the graph keeps its widest row; no walk over the loaded commits.
        self.branch(self.LONG, self.root)
        self.open_panel()
        graph = self.model.graph
        labelled = sum(1 for labels in self.model.labels.values() if labels)
        self.assertLess(labelled, len(self.model.commits))

        with mock.patch.object(graph, "row", wraps=graph.row) as row:
            self.panel._fit_graph()

        self.assertEqual(row.call_count, labelled)

    def test_unchanged_labels_fit_nothing_and_a_page_fits_once(self):
        self.open_panel(page=2)

        with mock.patch.object(self.panel, "_fit_graph") as fit:
            self.panel._update_labels()  # the same refs: nothing to fit
            fit.assert_not_called()
            self.ctx.session.load_more_history()
            self.settle()

        self.assertEqual(fit.call_count, 1)

    def test_a_reset_builds_its_rows_in_slices_keeping_the_width_until_done(self):
        self.open_panel()
        self.assertTrue(self.model.graph.complete)
        wide = self.panel.graph_width
        by_subject = {c.subject: c for c in self.model.commits}
        narrow = (by_subject["m1"], by_subject["a"])  # new rows: one lane, no labels
        patch = mock.patch("rzgit.ui.panels.history_panel._GRAPH_SLICE", 1)
        patch.start()
        self.addCleanup(patch.stop)
        self.panel._render(narrow)
        self.assertEqual(self.model.graph.rows_built, 1)
        self.assertEqual(self.panel.graph_width, wide)  # kept while rows are missing

        for _ in range(10):
            if self.model.graph.complete:
                break

            self.app.processEvents()

        self.assertTrue(self.model.graph.complete)
        self.assertLess(self.panel.graph_width, wide)  # then fitted exactly

    def test_lanes_out_of_view_set_the_width_where_they_reach_further(self):
        repo = make_repo(Path(self._tmp.name) / "wide")
        commit_file(repo, "a.txt", "a", "root")

        for n in range(5):  # five side branches, open side by side, merged one by one
            git(repo, "switch", "-q", "-c", f"s{n}", "main")
            commit_file(repo, f"s{n}.txt", "s", f"side {n}")

        git(repo, "switch", "-q", "main")

        for n in range(5):
            git(repo, "merge", "-q", "--no-ff", "-m", f"merge {n}", f"s{n}")
            git(repo, "branch", "-q", "-D", f"s{n}")

        for n in range(8):  # a straight run on top, so the wide rows are out of view
            commit_file(repo, "a.txt", str(n), f"top {n}")

        self.repo = repo
        self.open_panel()
        lanes = max(self.model.graph_row(r).width for r in range(1, self.model.rowCount()))
        self.assertGreater(lanes, 3)
        wide = next(r for r in range(1, self.model.rowCount())
                    if self.model.graph_row(r).width == lanes)
        self.assertFalse(self.in_view(wide))
        graph = self.panel.graph_painter
        self.assertEqual(self.width(), graph.inset + graph.width(lanes))
