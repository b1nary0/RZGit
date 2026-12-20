import dataclasses
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QToolButton

from rzgit.core.diff_patch import all_lines, copy_patch, hunk_lines
from rzgit.core.selection import FileSelection, FileSource
from rzgit.ui.app_actions import OPEN_WINDOW_TEXT, HunkHeaders
from rzgit.ui.panels import diff_panel
from rzgit.ui.panels.diff_panel import DiffPanel
from rzgit.ui.panels.diff_view import DiffView, Place
from rzgit.ui.panels.diff_rows import (
    MAX_LINE_CHARS,
    RowKind,
    TextPos,
    new_line_at,
    unified_rows,
)
from rzgit.ui.theme.app_theme import LIGHT_THEME
from rzgit.ui.vscode import GO_TO_DEFINITION_TEXT, NO_SYMBOL
from rzgit.ui.vscode import OPEN_IN_VSCODE_TEXT as VSCODE
from rzgit.ui.vscode_launcher import NO_COMMAND
from tests.support import (SignalRecorder, commit_file, git, make_panel_context, make_repo, qt_app,
                           record_vscode, wait_idle)

DEFINITION = GO_TO_DEFINITION_TEXT + "\tF12"  # the Diff panel's entry (RZG-75)
A = FileSelection("a.txt", FileSource.WORKTREE)
B = FileSelection("b.txt", FileSource.WORKTREE)
PATCH_ENTRIES = ["Copy as Patch", "Save as Patch"]  # submenus (RZG-76)
COPY_ENTRIES = ["Hunk", "Selected Lines\tCtrl+Shift+C", "File"]
SAVE_ENTRIES = ["Hunk…", "Selected Lines…", "File…"]


def patch_action(menu, submenu, entry):
    """The action ``entry`` (its text up to a tab) of ``menu``'s submenu ``submenu``."""
    sub = next(a.menu() for a in menu.actions() if a.text() == submenu)
    return next(a for a in sub.actions() if a.text().split("\t")[0] == entry)


class DiffPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.repo, "a.txt", "".join(f"line {n}\n" for n in range(300)), "first")
        commit_file(self.repo, "b.txt", "b\n", "second")
        (self.repo / "a.txt").write_text("".join(f"LINE {n}\n" for n in range(300)))  # 600 rows
        (self.repo / "b.txt").write_text("B\n")
        self.ctx = make_panel_context(self)
        self.session, self.viewer = self.ctx.session, self.ctx.viewer
        self.session.open(self.repo)
        wait_idle(self.session)
        self.panel = self.make_panel()
        self.panel.resize(600, 300)

    def test_the_bar_has_the_theme_margins(self):
        m = self.panel.layout().itemAt(0).layout().contentsMargins()
        self.assertEqual((m.left(), m.top(), m.right(), m.bottom()),
                         self.ctx.theme.current.metrics.bar_margins)

    def make_panel(self):
        panel = DiffPanel(self.ctx)
        # Live widgets make every later stylesheet change slower: delete them.
        self.addCleanup(panel.deleteLater)
        return panel

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    @classmethod
    def tearDownClass(cls):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def select(self, file):
        self.ctx.selection.file = file
        wait_idle(self.session)

    def page(self, panel=None):
        panel = panel or self.panel
        return ("message", "unified", "split")[len(panel.shown_views)]

    def test_views_are_built_when_first_needed(self):
        self.assertIsNone(self.panel.unified_view)  # just the message
        self.select(A)
        self.assertIsNotNone(self.panel.unified_view)
        self.assertIsNone(self.panel.side_views)

    def test_empty_state(self):
        self.assertEqual(self.panel.shown_views, ())  # the message
        self.assertEqual(self.panel.message, diff_panel.NOTHING_SELECTED)

    def test_selecting_a_file_shows_its_diff(self):
        self.select(A)
        self.assertEqual(self.page(), "unified")
        self.assertEqual(self.panel.message, "")  # no message while a diff shows
        rows = self.panel.unified_view.rows
        self.assertEqual(rows[0].kind, RowKind.HUNK)
        self.assertIn(RowKind.REMOVED, {r.kind for r in rows})
        self.assertIn("a.txt", self.panel.path_label.text())
        self.assertEqual(self.panel.unified_view.toPlainText().count("\n") + 1, len(rows))
        self.select(None)
        self.assertEqual(self.panel.message, diff_panel.NOTHING_SELECTED)

    def test_side_by_side_follows_the_action(self):
        self.select(A)
        self.ctx.actions.side_by_side_diff.setChecked(True)
        self.assertEqual(self.page(), "split")
        self.assertEqual(len(self.panel.side_views[0].rows), len(self.panel.side_views[1].rows))
        self.panel.side_views[1].verticalScrollBar().setValue(5)
        self.assertEqual(self.panel.side_views[0].verticalScrollBar().value(), 5)  # they scroll together
        self.ctx.actions.side_by_side_diff.setChecked(False)
        self.assertEqual(self.page(), "unified")

    def hint(self):
        return self.panel.hint

    def test_a_whole_added_or_deleted_file_shows_unified_with_a_hint(self):
        """RZG-61 (spec §5.4): side by side, one half would be empty."""
        (self.repo / "new.txt").write_text("one\ntwo\n")
        (self.repo / "b.txt").unlink()
        commit_file(self.repo, "c.txt", "c\n", "third")
        sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.session.refresh()  # so new.txt is known as untracked
        wait_idle(self.session)
        side_by_side = self.ctx.actions.side_by_side_diff
        side_by_side.setChecked(True)

        for file, why in ((FileSelection("new.txt", FileSource.WORKTREE), "added"),
                          (B, "deleted"),
                          (FileSelection("c.txt", FileSource.COMMIT, sha), "added")):
            with self.subTest(file=file):
                self.select(file)
                self.assertEqual(self.page(), "unified")
                self.assertEqual(self.hint(), f"Unified: whole file {why}")
                self.assertTrue(side_by_side.isChecked())

        self.select(A)  # changes on both sides: side by side again
        self.assertEqual(self.page(), "split")
        self.assertEqual(self.hint(), "")
        self.select(B)
        side_by_side.setChecked(False)  # chosen unified: no hint needed
        self.assertEqual(self.page(), "unified")
        self.assertEqual(self.hint(), "")
        side_by_side.setChecked(True)
        self.assertEqual(self.hint(), "Unified: whole file deleted")
        self.select(None)
        self.assertEqual(self.hint(), "")

    def test_a_staged_new_file_shows_unified(self):
        (self.repo / "new.txt").write_text("one\n")
        git(self.repo, "add", "new.txt")
        self.ctx.actions.side_by_side_diff.setChecked(True)
        self.select(FileSelection("new.txt", FileSource.INDEX))
        self.assertEqual(self.page(), "unified")
        self.assertEqual(self.hint(), "Unified: whole file added")

    def test_both_views_highlight_changed_words(self):
        self.select(A)
        view = self.panel.unified_view
        first_removed = next(n for n, r in enumerate(view.rows) if r.kind is RowKind.REMOVED)
        first_added = next(n for n, r in enumerate(view.rows) if r.kind is RowKind.ADDED)
        self.assertEqual(view.word_spans_of(first_removed), ((0, 4),))  # "line" → "LINE"
        self.assertEqual(view.word_spans_of(first_added), ((0, 4),))
        self.ctx.actions.side_by_side_diff.setChecked(True)
        n = next(n for n, r in enumerate(self.panel.side_views[0].rows) if r.kind is RowKind.REMOVED)
        self.assertEqual(self.panel.side_views[0].word_spans_of(n), ((0, 4),))
        self.assertEqual(self.panel.side_views[1].word_spans_of(n), ((0, 4),))

    def test_a_panel_built_late_starts_in_the_saved_view_and_shows_the_diff(self):
        self.select(A)
        self.ctx.actions.side_by_side_diff.setChecked(True)
        late = self.make_panel()
        self.assertEqual(self.page(late), "split")  # from the session's latest diff

    def test_an_update_keeps_the_scroll_position(self):
        self.select(A)
        self.panel.show()
        bar = self.panel.unified_view.verticalScrollBar()
        bar.setValue(40)
        (self.repo / "a.txt").write_text("".join(f"Line {n}\n" for n in range(300)))
        self.session.refresh()
        wait_idle(self.session)
        self.assertEqual(bar.value(), 40)
        self.select(B)  # another file starts at the top
        self.assertEqual(bar.value(), 0)

    def test_another_path_asks_to_be_activated_a_new_source_does_not(self):
        asked = []
        self.panel.activate_requested.connect(lambda: asked.append(1))
        self.select(A)
        self.select(FileSelection("a.txt", FileSource.INDEX))
        self.assertEqual(len(asked), 1)
        self.select(B)
        self.assertEqual(len(asked), 2)

    def test_binary_and_no_changes(self):
        commit_file(self.repo, "c.bin", "x", "binary")
        (self.repo / "c.bin").write_bytes(b"\x00\x01")
        self.session.refresh()
        wait_idle(self.session)
        self.select(FileSelection("c.bin", FileSource.WORKTREE))
        self.assertEqual(self.panel.message, diff_panel.BINARY)
        self.select(FileSelection("b.txt", FileSource.INDEX))  # nothing staged
        self.assertEqual(self.panel.message, diff_panel.NO_CHANGES)

    def test_a_diff_over_the_size_limit_says_so(self):
        # Reading stopped at DIFF_MAX_BYTES, so the lines weren't counted (RZG-125).
        (self.repo / "big.txt").write_text("line\n" * 300_000)  # 1.5 MB
        self.session.refresh()
        wait_idle(self.session)
        self.select(FileSelection("big.txt", FileSource.WORKTREE))  # untracked
        self.assertEqual(self.panel.message, "Large diff (over 1 MB).")
        self.assertFalse(self.panel.show_anyway_button.isHidden())
        self.panel.show_anyway_button.click()
        wait_idle(self.session)
        self.assertEqual(self.page(), "unified")

    def test_large_diff_can_be_shown_anyway(self):
        self.ctx.prefs.set(diff_panel.LARGE_DIFF, 50)  # the setting (spec §8.2)
        self.select(A)
        self.assertEqual(self.panel.shown_views, ())  # the message
        self.assertIn("Large diff", self.panel.message)
        self.assertFalse(self.panel.show_anyway_button.isHidden())
        self.panel.show_anyway_button.click()
        wait_idle(self.session)
        self.assertEqual(self.page(), "unified")

    def test_loading_shows_after_a_delay(self):
        with mock.patch.object(diff_panel, "LOADING_DELAY_MS", 0):
            panel = self.make_panel()

        with mock.patch.object(self.viewer, "request_diff"):  # a slow worker: no answer yet
            self.ctx.selection.file = B
            QTest.qWait(20)  # the delay passes

        self.assertEqual(panel.message, diff_panel.LOADING)
        self.ctx.selection.file = None
        self.select(B)  # asked again, and answered
        self.assertEqual(self.page(panel), "unified")  # the result replaces it

    def test_theme_colours_rows(self):
        self.select(A)
        view = self.panel.unified_view
        added = next(n for n, row in enumerate(view.rows) if row.kind is RowKind.ADDED)
        self.assertEqual(view.background(added, view.rows[added]).name(),
                         LIGHT_THEME.colors.diff_added_bg)
        self.assertEqual(view.font().family(), LIGHT_THEME.mono_font().family())
        self.assertGreater(view.gutter_width(), 0)
        self.panel.show()
        self.panel.grab()  # paints rows and gutter without errors


class DiffPanelHiddenTests(unittest.TestCase):
    """A hidden (deleted) Diff panel leaves no diff to read; a new one asks again (RZG-160)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        repo = make_repo(Path(self._tmp.name) / "repo")
        commit_file(repo, "a.txt", "a\n", "first")
        (repo / "a.txt").write_text("A\n")
        self.ctx = make_panel_context(self)
        self.session, self.viewer = self.ctx.session, self.ctx.viewer
        self.addCleanup(self.session.shutdown)
        self.session.open(repo)
        self.ctx.selection.file = A
        wait_idle(self.session)

    def test_deleting_the_panel_clears_the_target_and_a_new_one_asks_again(self):
        panel = DiffPanel(self.ctx)
        wait_idle(self.session)
        self.assertEqual(self.viewer.diff_file, A)
        panel.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertIsNone(self.viewer.diff_file)
        again = DiffPanel(self.ctx)
        self.addCleanup(again.deleteLater)
        wait_idle(self.session)
        self.assertEqual(self.viewer.diff_file, A)


class DiffPanelHunkTests(unittest.TestCase):
    """Stage, unstage and discard hunks and lines (RZG-23, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        base = "".join(f"line {n}\n" for n in range(200))
        commit_file(self.repo, "a.txt", base, "first")
        # Two hunks: lines 5 to 40 changed (a long one), and line 190.
        changed = base.replace("line 5\n", "FIVE\n").replace("line 190\n", "NINETY\n")

        for n in range(6, 41):
            changed = changed.replace(f"line {n}\n", f"LINE {n}\n")

        (self.repo / "a.txt").write_text(changed)
        (self.repo / "new.txt").write_text("one\ntwo\n")
        self.ctx = make_panel_context(self)
        self.session, self.viewer = self.ctx.session, self.ctx.viewer
        self.session.open(self.repo)
        wait_idle(self.session)
        self.panel = DiffPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.panel.resize(700, 300)
        self.panel.show()

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def select(self, path, source=FileSource.WORKTREE):
        self.ctx.selection.file = FileSelection(path, source)
        wait_idle(self.session)
        QCoreApplication.processEvents()

    def index(self, path):
        return git(self.repo, "show", f":{path}")

    def menu(self, view, row_index):
        """The menu for a right-click on ``view.rows[row_index]``, scrolled into view."""
        cursor = view.textCursor()
        cursor.setPosition(view.document().findBlockByNumber(row_index).position())
        view.setTextCursor(cursor)
        view.ensureCursorVisible()
        QCoreApplication.processEvents()
        block = view.document().findBlockByNumber(row_index)
        geometry = view.blockBoundingGeometry(block).translated(view.contentOffset())
        menu = self.panel.menu_for(view, QPoint(30, int(geometry.center().y())))
        self.addCleanup(menu.deleteLater)
        return menu

    def entries(self, menu):
        return [(a.text(), a.isEnabled()) for a in menu.actions() if not a.isSeparator()]

    def trigger(self, menu, text):
        next(a for a in menu.actions() if a.text() == text).trigger()
        wait_idle(self.session)
        QCoreApplication.processEvents()

    def trigger_patch(self, menu, submenu, entry):
        patch_action(menu, submenu, entry).trigger()
        QCoreApplication.processEvents()

    def test_the_hunk_link_stages_one_hunk_and_keeps_the_scroll(self):
        self.select("a.txt")
        view = self.panel.unified_view
        self.assertEqual(view.hunk_link, "Stage Hunk")
        bar = view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 20)
        bar.setValue(20)  # scrolled into the first hunk, which doesn't change
        QCoreApplication.processEvents()
        view.hunk_clicked.emit(1)  # the second hunk: line 190
        wait_idle(self.session)
        QCoreApplication.processEvents()
        self.assertIn("NINETY", self.index("a.txt"))
        self.assertNotIn("FIVE", self.index("a.txt"))
        self.assertEqual(len(self.viewer.diff.hunks), 1)  # the other one is left
        self.assertEqual(view.rows, unified_rows(self.viewer.diff))  # shown
        self.assertEqual(bar.value(), 20)

    def test_the_menu_of_a_tracked_files_unstaged_diff(self):
        record_vscode(self, self.ctx.vscode, problem=NO_COMMAND, definition_problem=NO_COMMAND)
        self.select("a.txt")
        menu = self.menu(self.panel.unified_view, 4)  # a changed line of the first hunk
        self.assertEqual(self.entries(menu), [
            ("Stage Hunk", True), ("Stage Selected Lines", True),
            ("Discard Hunk…", True), ("Discard Selected Lines…", True), ("Copy", False),
            *((text, True) for text in PATCH_ENTRIES),
            (VSCODE, False), (DEFINITION, False), (OPEN_WINDOW_TEXT, True)])

    def test_stage_the_clicked_line_only(self):
        self.select("a.txt")
        view = self.panel.unified_view
        added = next(n for n, r in enumerate(view.rows) if r.kind is RowKind.ADDED)
        self.trigger(self.menu(view, added), "Stage Selected Lines")
        # Only "+ FIVE": the unselected "- line 5" stays, and FIVE follows it.
        self.assertIn("line 4\nline 5\nFIVE\nline 6\n", self.index("a.txt"))

    def test_a_line_cut_for_display_is_staged_whole(self):
        # The view shows its start; staging reads the FileDiff, all of it (RZG-125).
        long = "x" * (MAX_LINE_CHARS * 3)
        commit_file(self.repo, "long.txt", "short\n", "second")
        (self.repo / "long.txt").write_text(long + "\n")
        self.session.refresh()
        wait_idle(self.session)
        self.select("long.txt")
        view = self.panel.unified_view
        added = next(n for n, r in enumerate(view.rows) if r.kind is RowKind.ADDED)
        self.assertTrue(view.rows[added].text.endswith("… (20,000 more characters)"))
        self.trigger(self.menu(view, added), "Stage Hunk")
        self.assertEqual(self.index("long.txt"), long + "\n")

    def test_unstage_from_a_staged_diff(self):
        git(self.repo, "add", "a.txt")
        self.session.refresh()
        self.select("a.txt", FileSource.INDEX)
        view = self.panel.unified_view
        self.assertEqual(view.hunk_link, "Unstage Hunk")
        menu = self.menu(view, 4)
        self.assertEqual([t for t, _ in self.entries(menu)],
                         ["Unstage Hunk", "Unstage Selected Lines", "Copy", *PATCH_ENTRIES, VSCODE,
                          DEFINITION, OPEN_WINDOW_TEXT])
        self.trigger(menu, "Unstage Hunk")
        self.assertNotIn("FIVE", self.index("a.txt"))
        self.assertIn("NINETY", self.index("a.txt"))

    def test_an_untracked_file_can_be_staged_in_part_but_not_discarded(self):
        self.select("new.txt")
        view = self.panel.unified_view
        menu = self.menu(view, 1)
        self.assertEqual([t for t, _ in self.entries(menu)],
                         ["Stage Hunk", "Stage Selected Lines", "Copy", *PATCH_ENTRIES, VSCODE,
                          DEFINITION, OPEN_WINDOW_TEXT])
        self.trigger(menu, "Stage Selected Lines")
        self.assertEqual(self.index("new.txt"), "one\n")

    def test_discard_goes_through_the_window(self):
        self.select("a.txt")
        asked = SignalRecorder(self.ctx.actions, "discard_lines_requested")
        self.trigger(self.menu(self.panel.unified_view, 4), "Discard Hunk…")
        self.assertEqual(len(asked.args()), 1)
        diff, lines = asked.args()[0]
        self.assertEqual(diff.path, "a.txt")
        self.assertEqual(lines, hunk_lines(diff, 0))
        self.assertIn("FIVE", (self.repo / "a.txt").read_text())  # not discarded yet

    def test_a_staged_rename_has_no_links_and_says_why(self):
        git(self.repo, "checkout", "--", "a.txt")
        git(self.repo, "mv", "a.txt", "moved.txt")
        (self.repo / "moved.txt").write_text((self.repo / "moved.txt").read_text() + "end\n")
        git(self.repo, "add", "moved.txt")
        self.session.refresh()
        self.select("moved.txt", FileSource.INDEX)
        view = self.panel.unified_view
        self.assertEqual(view.hunk_link, "")
        self.assertIn("renamed", view.hunk_tooltip)
        entries = self.entries(self.menu(view, 1))
        self.assertEqual([e for e in entries if e[0].startswith("Unstage")],
                         [("Unstage Hunk", False), ("Unstage Selected Lines", False)])
        self.assertTrue(any("renamed" in text for text, _ in entries))

    def test_a_commits_diff_has_no_hunk_commands(self):
        record_vscode(self, self.ctx.vscode, problem=NO_COMMAND, definition_problem=NO_COMMAND)
        sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.ctx.selection.file = FileSelection("a.txt", FileSource.COMMIT, sha)
        wait_idle(self.session)
        view = self.panel.unified_view
        self.assertEqual(view.hunk_link, "")
        self.assertEqual(self.entries(self.menu(view, 1)),
                         [("Copy", False), *((text, True) for text in PATCH_ENTRIES),
                          (VSCODE, False), (DEFINITION, False), (OPEN_WINDOW_TEXT, True)])

    def test_open_with_vs_code_opens_the_shown_file_at_the_line_under_the_pointer(self):
        self.select("a.txt")
        asked, _ = record_vscode(self, self.ctx.vscode)
        view = self.panel.unified_view
        n = next(n for n, r in enumerate(view.rows) if r.kind is RowKind.ADDED)
        menu = self.menu(view, n)
        # Then Go to Definition, and Open in New Window after a separator (RZG-183).
        self.assertEqual(self.entries(menu)[-3], (VSCODE, True))
        self.assertTrue(menu.actions()[-5].isSeparator())
        self.trigger(menu, VSCODE)
        self.assertEqual(asked, [(("a.txt",), view.rows[n].new_no)])

    def cursor_at(self, view, row_index, col):
        """Put ``view``'s text cursor at ``col`` of ``view.rows[row_index]``."""
        view.select_text(TextPos(row_index, col), TextPos(row_index, col))

    def test_go_to_definition_asks_for_the_symbol_under_the_pointer(self):
        # RZG-75: below Open with VS Code, for the word under the pointer (x=30: "line").
        self.select("a.txt")
        _, asked = record_vscode(self, self.ctx.vscode)
        view = self.panel.unified_view
        n = next(n for n, r in enumerate(view.rows) if r.kind is RowKind.REMOVED)
        menu = self.menu(view, n)
        self.assertEqual(self.entries(menu)[-2], (DEFINITION, True))
        self.trigger(menu, DEFINITION)
        # A removed line: the next new line (new_line_at), as Open with VS Code does.
        self.assertEqual(asked, [("line", "a.txt", new_line_at(view.rows, n))])

    def test_go_to_definition_is_disabled_off_a_symbol(self):
        self.select("a.txt")
        record_vscode(self, self.ctx.vscode)
        view = self.panel.unified_view
        self.assertEqual(view.rows[0].kind, RowKind.HUNK)
        menu = self.menu(view, 0)  # a hunk header isn't code
        action = next(a for a in menu.actions() if a.text() == DEFINITION)
        self.assertFalse(action.isEnabled())
        self.assertEqual(action.toolTip(), NO_SYMBOL)

    def test_f12_asks_for_the_symbol_at_the_text_cursor(self):
        self.select("a.txt")
        _, asked = record_vscode(self, self.ctx.vscode)
        view = self.panel.unified_view
        n = next(n for n, r in enumerate(view.rows) if r.text == "LINE 7")
        self.cursor_at(view, n, 6)  # on "7": digits alone aren't a symbol
        view.setFocus()
        QTest.keyClick(view, Qt.Key.Key_F12)
        self.assertEqual(asked, [])
        self.cursor_at(view, n, 2)  # in "LINE"
        QTest.keyClick(view, Qt.Key.Key_F12)
        self.assertEqual(asked, [("LINE", "a.txt", view.rows[n].new_no)])

    def test_f12_does_nothing_when_vs_code_isnt_found(self):
        self.select("a.txt")
        _, asked = record_vscode(self, self.ctx.vscode, definition_problem=NO_COMMAND)
        view = self.panel.unified_view
        self.cursor_at(view, 1, 1)
        self.assertFalse(self.panel.go_to_definition())
        self.assertEqual(asked, [])

    def click_button(self, view, row_index):
        """Click the gutter button of ``view.rows[row_index]``, scrolled into view."""
        cursor = view.textCursor()
        cursor.setPosition(view.document().findBlockByNumber(row_index).position())
        view.setTextCursor(cursor)
        view.ensureCursorVisible()
        QCoreApplication.processEvents()
        _n, _row, top, height = next(r for r in view.visible_rows(view.gutter.rect())
                                    if r[0] == row_index)
        QTest.mouseClick(view.gutter, Qt.MouseButton.LeftButton,
                         pos=view.gutter.button_rect(top, height).center())
        wait_idle(self.session)
        QCoreApplication.processEvents()

    def test_a_line_button_stages_that_line(self):
        self.select("a.txt")
        view = self.panel.unified_view
        self.assertEqual(view.gutter.label, "Stage")
        removed = next(n for n, r in enumerate(view.rows) if r.text == "line 190")
        self.click_button(view, removed)
        # Only "- line 190": the added NINETY isn't staged.
        self.assertNotIn("line 190\n", self.index("a.txt"))
        self.assertNotIn("NINETY", self.index("a.txt"))

    def test_a_line_button_in_a_staged_diff_unstages_it(self):
        git(self.repo, "add", "a.txt")
        self.session.refresh()
        self.select("a.txt", FileSource.INDEX)
        view = self.panel.unified_view
        self.assertEqual(view.gutter.label, "Unstage")
        added = next(n for n, r in enumerate(view.rows) if r.text == "NINETY")
        self.click_button(view, added)
        self.assertNotIn("NINETY", self.index("a.txt"))
        self.assertIn("FIVE", self.index("a.txt"))

    def test_staging_then_unstaging_a_new_files_line_leaves_it_untracked(self):
        self.select("new.txt")
        view = self.panel.unified_view
        self.click_button(view, next(n for n, r in enumerate(view.rows) if r.text == "one"))
        codes = {f.path: f.index + f.worktree for f in self.session.status}
        self.assertEqual(codes["new.txt"], "AM")
        self.select("new.txt", FileSource.INDEX)
        view = self.panel.unified_view
        self.click_button(view, next(n for n, r in enumerate(view.rows) if r.text == "one"))
        codes = {f.path: f.index + f.worktree for f in self.session.status}
        self.assertEqual(codes["new.txt"], "??")  # not left staged as an empty file

    def test_a_selected_lines_button_stages_the_whole_selection(self):
        self.select("a.txt")
        view = self.panel.unified_view
        chosen = [n for n, r in enumerate(view.rows) if r.text in ("FIVE", "NINETY")]
        view.selection.set_rows(chosen)
        self.click_button(view, chosen[1])
        index = self.index("a.txt")
        self.assertIn("FIVE", index)
        self.assertIn("NINETY", index)
        self.assertIn("line 5\n", index)  # its unselected "-" line stays
        self.assertEqual(view.selection.rows, frozenset())  # a new diff: cleared

    def test_the_menu_uses_the_line_selection_and_copies_it(self):
        self.select("a.txt")
        view = self.panel.unified_view
        chosen = [n for n, r in enumerate(view.rows) if r.text in ("line 5", "FIVE")]
        view.selection.set_rows(chosen)
        menu = self.menu(view, chosen[0])
        self.assertIn(("Copy", True), self.entries(menu))
        next(a for a in menu.actions() if a.text() == "Copy").trigger()
        self.assertEqual(QApplication.clipboard().text(), "line 5\nFIVE")
        self.trigger(menu, "Stage Selected Lines")
        self.assertIn("line 4\nFIVE\nline 6\n", self.index("a.txt"))

    def test_the_menu_uses_a_text_selection_when_no_line_is_selected(self):
        self.select("a.txt")
        view = self.panel.unified_view
        removed = next(n for n, r in enumerate(view.rows) if r.text == "line 5")
        # From inside "line 4" (context) to inside "- line 5".
        view.select_text(TextPos(removed - 1, 2), TextPos(removed, 2))
        menu = self.panel.menu_for(view, QPoint(30, 5))  # a right-click elsewhere
        self.addCleanup(menu.deleteLater)
        self.assertIn(("Copy", True), self.entries(menu))
        next(a for a in menu.actions() if a.text() == "Copy").trigger()
        self.assertEqual(QApplication.clipboard().text(), "ne 4\nli")
        self.trigger(menu, "Stage Selected Lines")
        self.assertIn("line 4\nline 6\n", self.index("a.txt"))

    # ---- Copy as Patch (RZG-76) ------------------------------------------------

    def test_copy_hunk_selected_lines_and_file_as_patch(self):
        self.select("a.txt")
        view, diff = self.panel.unified_view, self.viewer.diff
        chosen = [n for n, r in enumerate(view.rows) if r.text in ("line 5", "FIVE")]
        view.selection.set_rows(chosen)
        menu = self.menu(view, len(view.rows) - 2)  # the selection, in the second hunk
        sub = next(a.menu() for a in menu.actions() if a.text() == "Copy as Patch")
        self.assertEqual([a.text() for a in sub.actions()], COPY_ENTRIES)

        for entry, lines in (("Hunk", hunk_lines(diff, 1)),
                             ("Selected Lines", view.selected_lines()),
                             ("File", all_lines(diff))):
            QApplication.clipboard().clear()
            self.trigger_patch(menu, "Copy as Patch", entry)
            self.assertEqual(QApplication.clipboard().text(), copy_patch(diff, lines), entry)

        self.assertIn("-line 5\n+FIVE\n line 6\n", copy_patch(diff, view.selected_lines()))

    def test_a_commits_diff_copies_as_a_patch(self):
        sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.ctx.selection.file = FileSelection("a.txt", FileSource.COMMIT, sha)
        wait_idle(self.session)
        QCoreApplication.processEvents()
        self.trigger_patch(self.menu(self.panel.unified_view, 1), "Copy as Patch", "File")
        patch = QApplication.clipboard().text()
        self.assertTrue(patch.startswith("diff --git a/a.txt b/a.txt\nnew file mode 100644\n"))

    def test_ctrl_shift_c_copies_the_focused_views_selected_lines(self):
        self.select("a.txt")
        view = self.panel.unified_view
        view.setFocus()
        QApplication.clipboard().setText("before")
        QTest.keyClick(view, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier
                       | Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(QApplication.clipboard().text(), "before")  # nothing selected
        chosen = [n for n, r in enumerate(view.rows) if r.text == "NINETY"]
        view.selection.set_rows(chosen)
        QTest.keyClick(view, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier
                       | Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(QApplication.clipboard().text(),
                         copy_patch(self.viewer.diff, view.selected_lines()))

    def test_a_rename_cannot_be_copied_as_a_patch_and_says_why(self):
        git(self.repo, "checkout", "--", "a.txt")
        git(self.repo, "mv", "a.txt", "moved.txt")
        (self.repo / "moved.txt").write_text((self.repo / "moved.txt").read_text() + "end\n")
        git(self.repo, "add", "moved.txt")
        self.session.refresh()
        self.select("moved.txt", FileSource.INDEX)
        menu = self.menu(self.panel.unified_view, 1)
        actions = [a for a in menu.actions() if a.text() in PATCH_ENTRIES]
        self.assertEqual(len(actions), 2)

        for action in actions:
            self.assertFalse(action.isEnabled())
            self.assertIn("renamed", action.toolTip())
            self.assertFalse(any(a.isEnabled() for a in action.menu().actions()))

    # ---- Save as Patch (RZG-76, spec §8.3) -------------------------------------

    def save_from_menu(self, entry, answer):
        """Choose Save as Patch ▸ ``entry``, answering the file dialog with ``answer``
        ("" cancels); what the dialog was asked, as (title, suggested path, filters)."""
        asked = []
        def ask_path(parent, title, suggested, filters):
            asked.append((title, suggested, filters))
            return str(answer)
        self.ctx.saver.ask_path = ask_path
        view = self.panel.unified_view
        self.trigger_patch(self.menu(view, len(view.rows) - 2), "Save as Patch", entry)
        return asked

    def test_save_hunk_as_patch_writes_what_copy_copies(self):
        self.select("a.txt")
        diff = self.viewer.diff
        saved = SignalRecorder(self.ctx.saver, "saved")
        target = Path(self._tmp.name) / "out" / "hunk.patch"
        target.parent.mkdir()
        asked = self.save_from_menu("Hunk…", target)
        title, suggested, filters = asked[0]
        self.assertEqual(title, "Save Patch")
        self.assertEqual(suggested, Path.home() / "a.txt.patch")  # never the repository (RZG-123)
        self.assertIn("*.patch", filters)
        self.assertEqual(target.read_text(), copy_patch(diff, hunk_lines(diff, 1)))
        self.assertEqual(saved.args(), [(target.resolve(), self.panel)])
        self.save_from_menu("File…", target)  # the next save starts where this one went
        self.assertEqual(self.save_from_menu("File…", "")[0][1], target.parent.resolve() / "a.txt.patch")
        self.assertEqual(target.read_text(), copy_patch(diff, all_lines(diff)))

    def test_a_link_the_repository_ships_asks_before_writing_outside_it(self):
        """SEC-5: a clone tracks a dangling ``a.txt.patch -> ../outside.txt``; the file
        dialog wouldn't ask, so Save Patch does, and Cancel writes nothing."""
        self.select("a.txt")
        outside = Path(self._tmp.name) / "outside.txt"
        link = self.repo / "a.txt.patch"
        link.symlink_to(os.path.relpath(outside, self.repo))
        self.save_from_menu("File…", link)  # the fake prompts answer Cancel
        [box] = self.ctx.prompts.asked
        self.assertEqual(box.kind, "confirm")
        self.assertIn(f"a.txt.patch is a link to {outside.resolve()}", box.text)
        self.assertFalse(outside.exists())
        self.assertTrue(link.is_symlink())

    def test_cancelling_the_dialog_saves_nothing(self):
        self.select("a.txt")
        saved = SignalRecorder(self.ctx.saver, "saved")
        self.save_from_menu("File…", "")
        self.assertEqual(saved.args(), [])
        self.assertIsNone(self.ctx.saver.saver.folder("patch"))

    def test_a_failed_save_says_why(self):
        self.select("a.txt")

        self.save_from_menu("File…", Path(self._tmp.name) / "no such folder" / "x.patch")
        [box] = self.ctx.prompts.asked
        self.assertEqual((box.kind, box.title), ("tell", "Couldn't save"))
        self.assertIn("Couldn't save", box.text)
        self.assertIsNone(self.ctx.saver.saver.folder("patch"))

    def test_no_line_buttons_where_there_is_no_link(self):
        sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.ctx.selection.file = FileSelection("a.txt", FileSource.COMMIT, sha)
        wait_idle(self.session)
        self.assertFalse(self.panel.unified_view.gutter.buttons)

    def test_side_by_side_links_both_sides(self):
        self.ctx.actions.side_by_side_diff.setChecked(True)
        self.select("a.txt")
        left, right = self.panel.side_views[0], self.panel.side_views[1]
        self.assertEqual((left.hunk_link, right.hunk_link), ("Stage Hunk", "Stage Hunk"))
        self.assertTrue(left.gutter.buttons and right.gutter.buttons)
        right.hunk_clicked.emit(0)
        wait_idle(self.session)
        self.assertIn("FIVE", self.index("a.txt"))


class DiffPanelWholeFileTests(unittest.TestCase):
    """Show Whole File: hunk headers, folding, keeping the place (RZG-60, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        base = "".join(f"line {n}\n" for n in range(1, 101))
        commit_file(self.repo, "a.txt", base, "first")
        # Two changes, far apart: lines 30 and 70.
        changed = base.replace("line 30\n", "THIRTY\n").replace("line 70\n", "SEVENTY\n")
        (self.repo / "a.txt").write_text(changed)
        self.ctx = make_panel_context(self)
        self.actions = self.ctx.actions
        self.session, self.viewer = self.ctx.session, self.ctx.viewer
        self.session.open(self.repo)
        wait_idle(self.session)
        self.panel = DiffPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.panel.resize(700, 300)
        self.panel.show()
        self.select(A)

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def settle(self):
        wait_idle(self.session)
        QCoreApplication.processEvents()

    def select(self, file):
        self.ctx.selection.file = file
        self.settle()

    def whole(self, on=True):
        self.actions.whole_file_diff.setChecked(on)
        self.settle()

    def view(self):
        return self.panel.unified_view

    def kinds(self, view=None):
        return [r.kind for r in (view or self.view()).rows]

    def test_it_shows_every_line_and_off_shows_the_hunks_again(self):
        hunks_rows = self.view().rows
        self.whole()
        self.assertTrue(self.viewer.diff_whole)
        rows = self.view().rows
        self.assertEqual([r.new_no for r in rows if r.new_no], list(range(1, 101)))
        # Slim headers by default: one empty header row above each change.
        headers = [n for n, r in enumerate(rows) if r.kind is RowKind.HUNK]
        self.assertEqual([rows[n].text for n in headers], ["", ""])
        self.assertEqual([rows[n + 1].text for n in headers], ["line 30", "line 70"])
        self.assertEqual(self.view().hunk_link, "Stage Hunk")
        self.whole(False)
        self.assertEqual(self.view().rows, hunks_rows)

    def test_hunk_headers_full_slim_and_off(self):
        self.whole()
        header_texts = {}

        for mode in HunkHeaders:
            self.actions.hunk_headers[mode].setChecked(True)
            header_texts[mode] = [r.text for r in self.view().rows if r.kind is RowKind.HUNK]

        self.assertEqual(header_texts[HunkHeaders.FULL],
                         [h.header for h in self.viewer.diff.hunks])
        self.assertEqual(header_texts[HunkHeaders.SLIM], ["", ""])
        self.assertEqual(header_texts[HunkHeaders.OFF], [])
        self.assertEqual([a.text() for a in self.panel.headers_button.menu().actions()],
                         ["&Full", "&Slim", "&Off"])

    def test_stage_hunk_stages_one_change_of_the_whole_file(self):
        self.whole()
        self.view().hunk_clicked.emit(1)
        self.settle()
        index = git(self.repo, "show", ":a.txt")
        self.assertIn("SEVENTY", index)
        self.assertNotIn("THIRTY", index)
        self.assertTrue(self.viewer.diff_whole)  # still whole after the reload
        self.assertEqual([r.new_no for r in self.view().rows if r.new_no], list(range(1, 101)))

    def test_copy_hunk_as_patch_trims_the_whole_files_context(self):
        hunks_diff = self.viewer.diff
        self.whole()
        menu = self.panel.menu_for(self.view(), QPoint(30, 5))  # the first hunk, at the top
        self.addCleanup(menu.deleteLater)
        patch_action(menu, "Copy as Patch", "Hunk").trigger()
        self.assertEqual(QApplication.clipboard().text(),
                         copy_patch(hunks_diff, hunk_lines(hunks_diff, 0)))

    def visible(self, view, n):
        first = view.firstVisibleBlock().blockNumber()
        return first <= n < first + view.verticalScrollBar().pageStep()

    def test_toggling_keeps_the_selected_line_selected_and_in_view(self):
        view = self.view()
        added = next(n for n, r in enumerate(view.rows) if r.text == "SEVENTY")
        view.selection.set_rows([added])
        self.whole()
        rows = view.rows
        (n,) = view.selection.rows
        self.assertEqual((rows[n].kind, rows[n].text, rows[n].new_no),
                         (RowKind.ADDED, "SEVENTY", 70))
        self.assertGreater(n, view.verticalScrollBar().pageStep())  # it had to scroll
        self.assertTrue(self.visible(view, n))
        self.whole(False)
        (n,) = view.selection.rows
        self.assertEqual(view.rows[n].text, "SEVENTY")
        self.assertTrue(self.visible(view, n))

    def top(self, view):
        return view.rows[view.firstVisibleBlock().blockNumber()]

    def test_with_nothing_selected_the_top_line_stays(self):
        view = self.view()
        self.whole()
        view.verticalScrollBar().setValue(next(n for n, r in enumerate(view.rows)
                                               if r.new_no == 50))
        self.actions.hunk_headers[HunkHeaders.FULL].setChecked(True)
        self.assertEqual(self.top(view).new_no, 50)
        view.fold_clicked.emit((1, 1))  # above it
        self.assertEqual(self.top(view).new_no, 50)
        view.fold_clicked.emit((34, 34))  # around it: the fold row is at the top
        self.assertEqual(self.top(view).fold, (34, 34))
        view.fold_clicked.emit((34, 34))
        view.verticalScrollBar().setValue(next(n for n, r in enumerate(view.rows)
                                               if r.new_no == 68))
        self.whole(False)  # the hunks view is short: line 68 can't be at the top
        self.assertTrue(self.visible(view, next(n for n, r in enumerate(view.rows)
                                                if r.new_no == 68)))

    def fold_rows(self, view=None):
        return [r for r in (view or self.view()).rows if r.kind is RowKind.FOLD]

    def test_folding_a_stretch_and_unfolding_it(self):
        self.whole()
        view = self.view()
        self.assertEqual(sorted(view.fold_marks.values()), [(1, 1), (34, 34), (74, 74)])
        view.fold_clicked.emit((34, 34))
        self.assertEqual([r.text for r in self.fold_rows()], ["⋯ 33 unchanged lines"])
        self.assertNotIn((34, 34), view.fold_marks.values())
        view.fold_clicked.emit((34, 34))
        self.assertEqual(self.fold_rows(), [])

    def test_fold_all_and_unfold_all_from_the_menu(self):
        self.whole()
        view = self.view()
        menu = self.panel.menu_for(view, QPoint(30, 5))
        self.addCleanup(menu.deleteLater)
        entries = {a.text(): a for a in menu.actions()}
        self.assertTrue(entries["Fold All Unchanged"].isEnabled())
        self.assertFalse(entries["Unfold All"].isEnabled())
        entries["Fold All Unchanged"].trigger()
        self.assertEqual(len(self.fold_rows()), 3)
        self.assertEqual(len(view.rows), 100 + 2 + 2 - 26 - 33 - 27 + 3)
        menu = self.panel.menu_for(view, QPoint(30, 5))
        self.addCleanup(menu.deleteLater)
        entries = {a.text(): a for a in menu.actions()}
        self.assertFalse(entries["Fold All Unchanged"].isEnabled())
        entries["Unfold All"].trigger()
        self.assertEqual(self.fold_rows(), [])

    def test_the_hunks_view_has_no_fold_entries_or_marks(self):
        menu = self.panel.menu_for(self.view(), QPoint(30, 5))
        self.addCleanup(menu.deleteLater)
        self.assertNotIn("Fold All Unchanged", [a.text() for a in menu.actions()])
        self.assertEqual(self.view().fold_marks, {})

    def test_folds_survive_header_and_view_changes_and_a_new_diff_resets_them(self):
        self.whole()
        self.panel.fold_all()
        self.actions.hunk_headers[HunkHeaders.FULL].setChecked(True)
        self.assertEqual(len(self.fold_rows()), 3)
        self.actions.side_by_side_diff.setChecked(True)
        left, right = self.panel.side_views[0], self.panel.side_views[1]
        self.assertEqual(len(self.fold_rows(left)), 3)
        self.assertEqual([n for n, r in enumerate(left.rows) if r.kind is RowKind.FOLD],
                         [n for n, r in enumerate(right.rows) if r.kind is RowKind.FOLD])
        self.actions.side_by_side_diff.setChecked(False)
        (self.repo / "a.txt").write_text((self.repo / "a.txt").read_text() + "more\n")
        self.session.refresh()
        self.settle()
        self.assertEqual(self.fold_rows(), [])

    # ---- rendering only what changed (RZG-163) ----------------------------------

    def test_a_fold_click_doesn_t_build_the_rows_again(self):
        self.whole()

        with mock.patch.object(diff_panel, "build_rows", wraps=diff_panel.build_rows) as build:
            self.view().fold_clicked.emit((34, 34))
            self.panel.unfold_all()

        build.assert_not_called()
        self.assertEqual(self.fold_rows(), [])

    def test_a_fold_click_replaces_only_the_stretch_s_text(self):
        self.whole()
        view = self.view()

        with mock.patch.object(DiffView, "setPlainText", autospec=True) as set_text:
            view.fold_clicked.emit((34, 34))

        set_text.assert_not_called()
        self.assertEqual(view.toPlainText(), "\n".join(r.text for r in view.rows))
        self.assertEqual(len(self.fold_rows()), 1)

    def test_toggling_back_keeps_the_document_and_starts_at_the_top(self):
        self.whole()
        view = self.view()
        self.actions.side_by_side_diff.setChecked(True)
        view.verticalScrollBar().setValue(10)
        view.selection.set_rows([5])

        with mock.patch.object(DiffView, "set_rows", autospec=True) as set_rows:
            self.actions.side_by_side_diff.setChecked(False)

        set_rows.assert_not_called()  # the same rows: the same document
        self.assertIs(self.panel.shown_views[0], view)
        self.assertEqual((view.verticalScrollBar().value(), view.selection.rows), (0, frozenset()))

    def test_a_new_diff_empties_the_view_left_behind(self):
        self.whole()
        self.actions.side_by_side_diff.setChecked(True)
        self.assertTrue(self.view().rows)  # kept for the diff on screen
        (self.repo / "a.txt").write_text((self.repo / "a.txt").read_text() + "more\n")
        self.session.refresh()
        self.settle()
        self.assertEqual(self.view().rows, ())
        self.assertTrue(self.panel.side_views[0].rows)

    def test_a_diff_is_new_by_identity_not_by_value(self):
        """The session sends a diff only when it differs, so the panel never compares
        a 20k-line diff again: an equal diff that's another object is a new one."""
        self.whole()
        self.panel.fold_all()
        diff = self.viewer.diff
        self.viewer.diff_changed.emit(A, diff)  # the same object: the folds stay
        self.assertEqual(len(self.fold_rows()), 3)
        self.viewer.diff_changed.emit(A, dataclasses.replace(diff))
        self.assertEqual(self.fold_rows(), [])

    def test_the_gutter_fits_the_largest_number_shown(self):
        self.whole()
        three = self.view().gutter_width()  # up to line 100
        self.panel.fold_all()  # the last stretch hides lines 74 to 100
        two = self.view().gutter_width()
        self.assertLess(two, three)
        self.actions.side_by_side_diff.setChecked(True)
        left, right = self.panel.side_views  # one number each: the old, the new
        folded = left.gutter_width()
        self.assertEqual(right.gutter_width(), folded)
        self.panel.unfold_all()
        self.assertGreater(left.gutter_width(), folded)  # line 100 shows again
        self.assertEqual(right.gutter_width(), left.gutter_width())

    def test_a_click_on_a_fold_mark_or_a_fold_row_folds_and_unfolds(self):
        self.whole()
        view = self.view()
        gutter = view.gutter
        view.verticalScrollBar().setValue(0)
        QCoreApplication.processEvents()
        (_n, _row, top, height), *_ = view.visible_rows(view.viewport().rect())
        mark = gutter.mark_rect(top, height).center()
        QTest.mouseClick(gutter, Qt.MouseButton.LeftButton, pos=mark)
        self.assertIs(view.rows[0].kind, RowKind.FOLD)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(40, 2))
        self.assertEqual(self.fold_rows(), [])
        self.assertEqual(view.rows[0].new_no, 1)

    def test_the_fold_settings_apply_at_once(self):
        """Settings (spec §8.2): the folds start again when they change."""
        self.whole()
        view = self.view()
        self.panel.fold_all()
        self.ctx.prefs.set(diff_panel.FOLD_MIN, 40)  # no stretch is longer
        self.assertEqual((self.fold_rows(), view.fold_marks), ([], {}))
        self.ctx.prefs.set(diff_panel.FOLD_MIN, 20)
        self.ctx.prefs.set(diff_panel.FOLD_KEPT, 5)
        self.assertEqual(sorted(view.fold_marks.values()), [(1, 1), (36, 36), (76, 76)])
        self.ctx.prefs.set(diff_panel.FOLD_ON_OPEN, True)
        self.assertEqual(len(self.fold_rows()), 3)

    def test_a_whole_file_opens_folded_with_the_setting(self):
        self.ctx.prefs.set(diff_panel.FOLD_ON_OPEN, True)
        self.whole()
        self.assertEqual(len(self.fold_rows()), 3)
        self.panel.unfold_all()
        self.actions.side_by_side_diff.setChecked(True)  # not a new diff: stays unfolded
        self.assertEqual(self.fold_rows(self.panel.side_views[0]), [])
        self.actions.side_by_side_diff.setChecked(False)
        self.whole(False)
        self.whole()  # a new diff
        self.assertEqual(len(self.fold_rows()), 3)

    def test_the_tab_width_setting(self):
        view = self.view()
        space = view.fontMetrics().horizontalAdvance(" ")
        self.assertEqual(view.tabStopDistance(), space * 4)
        self.ctx.prefs.set(diff_panel.TAB_SPACES, 8)
        self.assertEqual(view.tabStopDistance(), space * 8)
        self.actions.side_by_side_diff.setChecked(True)  # a view made later has it too
        self.assertEqual(self.panel.side_views[0].tabStopDistance(), space * 8)

    def test_a_new_large_diff_limit_reads_the_diff_again(self):
        self.whole()  # 100 lines
        self.assertEqual(self.panel.shown_views, (self.view(),))
        self.ctx.prefs.set(diff_panel.LARGE_DIFF, 50)
        self.settle()
        self.assertEqual(self.panel.shown_views, ())  # the message
        self.assertIn("Large diff", self.panel.message)
        self.ctx.prefs.set(diff_panel.LARGE_DIFF, 1000)
        self.settle()
        self.assertEqual(self.panel.shown_views, (self.view(),))

    def test_the_context_lines_setting_reads_the_hunks_again_in_place(self):
        """RZG-97 (spec §8.2): more context at once, the selected line kept."""
        view = self.view()
        shown = lambda: [r.new_no for r in view.rows if r.new_no]
        self.assertEqual(shown(), [*range(27, 34), *range(67, 74)])
        thirty = next(n for n, r in enumerate(view.rows) if r.text == "THIRTY")
        view.selection.set_rows([thirty])
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)
        self.settle()
        self.assertEqual(self.viewer.diff_context, 10)
        self.assertEqual(shown(), [*range(20, 41), *range(60, 81)])
        self.assertEqual([view.rows[n].text for n in view.selection.rows], ["THIRTY"])
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 30)  # lines 31 to 69 split, 20 and 19
        self.settle()
        self.assertEqual(shown(), list(range(1, 101)))
        self.assertEqual(sum(r.kind is RowKind.HUNK for r in view.rows), 2)

    def test_the_context_box_is_the_setting_both_ways(self):
        """RZG-104: the bar's box shows the setting, and setting it sets the setting:
        Settings and every Diff panel show the same value, and the diff is read again."""
        box = self.panel.context_box
        self.assertEqual((box.value(), box.minimum(), box.maximum()), (3, 3, 1000))
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)  # from Settings
        self.assertEqual(box.value(), 10)
        box.setValue(20)  # here: an arrow, Enter or leaving the box
        self.assertEqual(self.ctx.prefs.value(diff_panel.CONTEXT_LINES), 20)
        self.settle()
        self.assertEqual(self.viewer.diff_context, 20)
        other = DiffPanel(self.ctx)
        self.addCleanup(other.deleteLater)
        self.assertEqual(other.context_box.value(), 20)
        other.context_box.setValue(5)
        self.assertEqual(box.value(), 5)

    def test_typing_in_the_context_box_applies_once_it_settles(self):
        box = self.panel.context_box
        box.lineEdit().selectAll()
        QTest.keyClicks(box.lineEdit(), "100")
        self.assertEqual(self.ctx.prefs.value(diff_panel.CONTEXT_LINES), 3)  # not at 1 or 10
        QTest.keyClick(box, Qt.Key.Key_Return)
        self.assertEqual(self.ctx.prefs.value(diff_panel.CONTEXT_LINES), 100)

    def test_the_context_box_is_off_for_the_whole_file(self):
        box = self.panel.context_box
        self.assertEqual((box.isEnabled(), box.toolTip()), (True, diff_panel.CONTEXT_TIP))
        self.whole()
        self.assertEqual((box.isEnabled(), box.toolTip()), (False, diff_panel.CONTEXT_OFF_TIP))
        label = box.parentWidget().findChild(QLabel)
        self.assertEqual((label.text(), label.isEnabled(), label.toolTip(), label.buddy()),
                         ("Context", False, diff_panel.CONTEXT_OFF_TIP, box))
        later = DiffPanel(self.ctx)  # built while it's on
        self.addCleanup(later.deleteLater)
        self.assertFalse(later.context_box.isEnabled())
        self.whole(False)
        self.assertEqual((box.isEnabled(), box.toolTip()), (True, diff_panel.CONTEXT_TIP))

    def steps(self):
        """Previous and Next Difference: whether each is enabled."""
        QCoreApplication.processEvents()  # set once the views settle
        return (self.actions.previous_difference.isEnabled(),
                self.actions.next_difference.isEnabled())

    def changes(self, view):
        """The rows of the two blocks of changes (lines 30 and 70)."""
        return [n for n, r in enumerate(view.rows) if r.kind is RowKind.REMOVED]

    def caret(self):
        """The focused view's caret row, and whether it's the start of a line."""
        view = self.panel.focusWidget()
        self.assertIn(view, self.panel.shown_views)
        at = view.text_cursor()
        return at.row if at.col == 0 else None

    def test_f7_steps_through_the_differences_and_stops_at_the_ends(self):
        """RZG-106: from the top, each block of changed lines in turn and back again,
        a third of the way down with the caret on it, in each view."""
        for whole, side_by_side in ((False, False), (False, True), (True, False), (True, True)):
            with self.subTest(whole=whole, side_by_side=side_by_side):
                self.whole(whole)
                self.actions.side_by_side_diff.setChecked(side_by_side)
                self.settle()
                views = self.panel.shown_views
                first, second = self.changes(views[0])
                self.assertEqual(self.steps(), (False, True))  # at the top, its caret in view
                bar = views[-1].verticalScrollBar()

                for step, row, steps in ((self.actions.next_difference, first, (False, True)),
                                         (self.actions.next_difference, second, (True, False)),
                                         (self.actions.previous_difference, first, (False, True))):
                    step.trigger()
                    self.assertEqual(self.caret(), row)
                    self.assertEqual(bar.value(),
                                     min(bar.maximum(), max(0, row - bar.pageStep() // 3)))
                    self.assertEqual(self.steps(), steps)

                self.actions.previous_difference.trigger()  # disabled: nothing happens
                self.assertEqual(self.caret(), first)

                for view in views:
                    view.go_to_top()

    def test_from_the_middle_it_goes_from_the_top_row_once_the_caret_is_off_screen(self):
        self.whole()
        view = self.view()
        first, second = self.changes(view)
        bar = view.verticalScrollBar()
        bar.setValue(first + 5)  # the caret (row 0) is above the screen
        self.assertEqual(self.steps(), (True, True))
        self.actions.next_difference.trigger()
        self.assertEqual(self.caret(), second)
        bar.setValue(second)  # the block at the top, the caret on it: the current one
        self.assertEqual(self.steps(), (True, False))
        view.select_text(TextPos(second + 3, 0), TextPos(second + 3, 0))
        bar.setValue(second + 1)  # the caret on screen: Previous goes to the block it's past
        self.actions.previous_difference.trigger()
        self.assertEqual(self.caret(), second)
        bar.setValue(second)
        view.select_text(TextPos(0, 0), TextPos(0, 0))  # scrolls to the top
        bar.setValue(second)  # the top row the block's first: Next goes to it
        self.assertEqual(self.steps(), (True, True))
        self.actions.next_difference.trigger()
        self.assertEqual(self.caret(), second)

    def test_the_caret_moving_or_the_view_shrinking_updates_the_buttons(self):
        view = self.view()
        first, _second = self.changes(view)
        view.select_text(TextPos(first + 2, 0), TextPos(first + 2, 0))
        self.assertEqual(self.steps(), (True, True))  # between the blocks
        self.assertEqual(view.verticalScrollBar().value(), 0)
        self.panel.resize(700, 80)  # the caret is below the screen now: from the top
        QCoreApplication.processEvents()
        self.assertEqual(self.steps(), (False, True))

    def test_side_by_side_the_caret_stays_on_its_side_where_that_side_has_the_change(self):
        (self.repo / "a.txt").write_text("".join(
            f"line {n}\n" + ("ADDED\n" if n == 50 else "") for n in range(1, 101)))
        self.session.refresh()
        self.actions.side_by_side_diff.setChecked(True)
        self.settle()
        left, right = self.panel.side_views
        added = next(n for n, r in enumerate(right.rows) if r.kind is RowKind.ADDED)
        self.assertIs(left.rows[added].kind, RowKind.FILLER)
        left.select_text(TextPos(1, 0), TextPos(1, 0))  # the caret on the left
        self.actions.next_difference.trigger()
        self.assertEqual((self.panel.focusWidget(), self.caret()), (right, added))
        (self.repo / "a.txt").write_text("".join(f"line {n}\n" for n in range(1, 101)
                                                if n != 50))
        self.session.refresh()
        self.settle()
        removed = next(n for n, r in enumerate(left.rows) if r.kind is RowKind.REMOVED)

        for side in (left, right):
            with self.subTest(side=side is right):
                side.select_text(TextPos(1, 0), TextPos(1, 0))
                self.actions.next_difference.trigger()
                self.assertEqual((self.panel.focusWidget(), self.caret()), (left, removed))

    def test_both_sides_changed_the_caret_stays_where_you_put_it(self):
        self.actions.side_by_side_diff.setChecked(True)
        self.settle()

        for side in self.panel.side_views:
            with self.subTest(side=side is self.panel.side_views[1]):
                side.select_text(TextPos(1, 0), TextPos(1, 0))
                self.actions.next_difference.trigger()
                self.assertIs(self.panel.focusWidget(), side)

    def test_a_step_brings_the_tab_forward_and_no_diff_has_no_steps(self):
        asked = []
        self.panel.activate_requested.connect(lambda: asked.append(1))
        self.actions.next_difference.trigger()
        self.assertEqual(len(asked), 1)
        self.panel.step_difference(-1)  # nothing before it: not brought forward
        self.assertEqual(len(asked), 1)
        self.ctx.selection.file = None
        self.settle()
        self.assertEqual(self.steps(), (False, False))
        self.panel.step_difference(1)  # a message: nowhere to go
        self.select(A)
        self.assertEqual(self.steps(), (False, True))
        self.ctx.prefs.set(diff_panel.LARGE_DIFF, 50)
        self.whole()  # a message over the views' rows
        self.assertEqual(self.panel.shown_views, ())
        self.assertEqual(self.steps(), (False, False))
        self.whole(False)
        self.panel.hide()
        other = DiffPanel(self.ctx)
        other.resize(700, 300)
        other.show()
        self.settle()
        self.assertEqual(self.steps(), (False, True))
        other.deleteLater()  # a closed panel takes its steps with it
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(self.steps(), (False, False))

    def test_the_bar_s_buttons_are_the_actions(self):
        buttons = [b for b in self.panel.findChildren(QToolButton)
                   if b.defaultAction() in (self.actions.previous_difference,
                                            self.actions.next_difference)]
        self.assertEqual([b.defaultAction() for b in buttons],
                         [self.actions.previous_difference, self.actions.next_difference])
        self.assertEqual([b.text() for b in buttons], ["↑", "↓"])
        self.assertEqual([b.toolTip() for b in buttons],
                         ["Previous difference (Shift+F7)", "Next difference (F7)"])

    def test_context_two_hunks_share_follows_the_hunk_headers_mode(self):
        """RZG-98: at 20 lines the run between the changes is cut in two; nothing is
        skipped there, so its header follows Hunk Headers, as in the whole file.
        Lines 1 to 9 are skipped above the first: its full header stays."""
        self.assertFalse(self.panel.headers_button.isHidden())  # here too, not only whole
        self.assertEqual(self.panel.headers_button.toolTip(), diff_panel.HEADERS_TIP)
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 20)
        self.settle()

        def headers(view):
            return [(r.text[:11], view.rows[n + 1].text) for n, r in enumerate(view.rows)
                    if r.kind is RowKind.HUNK]

        first = ("@@ -10,41 +", "line 10")

        for mode, expected in ((HunkHeaders.SLIM, [first, ("", "line 70")]),
                               (HunkHeaders.OFF, [first]),
                               (HunkHeaders.FULL, [first, ("@@ -51,40 +", "line 51")])):
            self.actions.hunk_headers[mode].setChecked(True)

            for side_by_side in (False, True):
                with self.subTest(mode=mode, side_by_side=side_by_side):
                    self.actions.side_by_side_diff.setChecked(side_by_side)
                    self.settle()
                    self.assertEqual(headers(self.panel.shown_views[0]), expected)

    def test_with_headers_off_a_new_count_keeps_the_hunk_where_it_starts(self):
        self.actions.hunk_headers[HunkHeaders.OFF].setChecked(True)
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)  # apart: two full headers
        self.settle()
        view = self.view()
        second = self.hunk_starts(view)[1]
        self.assertIs(view.rows[second].kind, RowKind.HUNK)
        view.verticalScrollBar().setValue(second - 3)
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 20)  # joined: no header, starts at line 51
        self.settle()
        start = self.hunk_starts(view)[1]
        self.assertEqual(view.rows[start].text, "line 51")
        self.assertEqual(self.first_row(view), start - 3)
        view.go_to(Place(frozenset(), None, (2, 0)), by_hunk=True)  # a hunk gone meanwhile
        self.assertEqual(self.first_row(view), start - 3)

    def hunk_starts(self, view):
        """Where each hunk starts: its full header, or its first line (RZG-98)."""
        starts = {}

        for n, r in enumerate(view.rows):
            if r.hunk is not None:
                starts.setdefault(r.hunk, n)

        return list(starts.values())

    def first_row(self, view):
        return view.verticalScrollBar().value()

    def test_more_context_grows_above_the_change_too(self):
        """RZG-103: at the top, the first hunk's header stays at the top, so its new
        lines above the change show; the top line isn't what's kept."""
        view = self.view()
        self.assertEqual((self.first_row(view), view.rows[1].new_no), (0, 27))
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)
        self.settle()
        self.assertEqual(self.first_row(view), 0)
        self.assertIs(view.rows[0].kind, RowKind.HUNK)
        self.assertEqual(view.rows[1].new_no, 20)  # the 7 new lines above it are on screen

    def test_the_hunk_on_screen_keeps_its_height_and_the_selection_stays(self):
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)
        self.settle()

        for side_by_side in (False, True):
            with self.subTest(side_by_side=side_by_side):
                self.actions.side_by_side_diff.setChecked(side_by_side)
                self.settle()
                views = [self.panel.side_views[0], self.panel.side_views[1]] if side_by_side else [self.view()]
                view = views[-1]
                seventy = next(n for n, r in enumerate(view.rows) if r.text == "SEVENTY")
                view.selection.set_rows([seventy])
                second = self.hunk_starts(view)[1]

                for v in views:
                    v.verticalScrollBar().setValue(second - 3)  # its header 3 rows down

                self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 20)
                self.settle()

                for v in views:
                    self.assertEqual(self.first_row(v), self.hunk_starts(v)[1] - 3)

                self.assertEqual([view.rows[n].text for n in view.selection.rows], ["SEVENTY"])
                self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)
                self.settle()

    def test_the_whole_file_ignores_the_context_lines(self):
        self.whole()

        with mock.patch.object(self.viewer, "request_diff") as request:
            self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)

        request.assert_not_called()
        self.assertIsNone(self.viewer.diff_context)
        self.whole(False)  # read at the new count
        self.assertEqual(self.viewer.diff_context, 10)

    def test_a_diff_read_at_another_count_isn_t_shown_as_current(self):
        self.assertTrue(self.panel.has_diff_for(A))
        self.ctx.prefs.set(diff_panel.CONTEXT_LINES, 10)  # asked for, not yet in
        self.assertFalse(self.panel.has_diff_for(A))
        self.settle()
        self.assertTrue(self.panel.has_diff_for(A))

        with mock.patch.object(self.viewer, "request_diff"):  # the whole file: not read yet
            self.actions.whole_file_diff.setChecked(True)
            self.assertFalse(self.panel.has_diff_for(A))
            self.actions.whole_file_diff.setChecked(False)

        self.assertTrue(self.panel.has_diff_for(A))

    def test_a_whole_file_too_large_offers_the_changes_only(self):
        self.ctx.prefs.set(diff_panel.LARGE_DIFF, 50)  # the setting (spec §8.2)
        self.whole()
        self.assertEqual(self.panel.shown_views, ())  # the message
        self.assertFalse(self.panel.changes_only_button.isHidden())
        self.assertFalse(self.panel.show_anyway_button.isHidden())
        self.panel.changes_only_button.click()
        self.settle()
        self.assertFalse(self.actions.whole_file_diff.isChecked())
        self.assertEqual(self.panel.shown_views, (self.view(),))

    def test_a_whole_added_file_still_shows_unified_side_by_side(self):
        """RZG-61's rule holds in the whole-file view."""
        (self.repo / "new.txt").write_text("".join(f"n {i}\n" for i in range(40)))
        self.session.refresh()
        self.settle()
        self.actions.side_by_side_diff.setChecked(True)
        self.whole()
        self.select(FileSelection("new.txt", FileSource.WORKTREE))
        self.assertEqual(self.panel.shown_views, (self.view(),))
        self.assertEqual(self.panel.hint, "Unified: whole file added")
        self.assertEqual(len([r for r in self.view().rows if r.kind is RowKind.ADDED]), 40)


class DiffPanelSyntaxTests(unittest.TestCase):
    """Code coloured by its language (RZG-108)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        code = "".join(f"def f{n}(x):\n    return x + {n}\n" for n in range(60))
        commit_file(self.repo, "a.py", code, "first")
        commit_file(self.repo, "notes.zzz", code, "second")
        changed = code.replace("return x + 3\n", "return x - 3\n").replace("def f50", "def g50")
        (self.repo / "a.py").write_text(changed)
        (self.repo / "notes.zzz").write_text(changed)
        self.ctx = make_panel_context(self)
        self.session = self.ctx.session
        self.addCleanup(self.session.shutdown)
        self.session.open(self.repo)
        wait_idle(self.session)
        self.panel = DiffPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.panel.resize(700, 400)
        self.panel.show()

    def select(self, path):
        self.ctx.selection.file = FileSelection(path, FileSource.WORKTREE)
        self.settle()

    def settle(self):
        wait_idle(self.session)

        for view in self.panel.shown_views:
            view.viewport().repaint()

        QApplication.processEvents()

    def coloured(self, view):
        """The rows on screen with syntax colours."""
        doc = view.document()
        return [n for n, *_rest in view.visible_rows(view.viewport().rect())
                if doc.findBlockByNumber(n).layout().formats()]

    def test_code_is_coloured_by_the_file_s_language(self):
        self.select("a.py")
        view = self.panel.unified_view
        self.assertTrue(self.coloured(view))
        keyword = LIGHT_THEME.colors.syntax_keyword
        n = next(n for n, r in enumerate(view.rows) if r.text.startswith("def"))
        self.assertEqual(view.syntax_spans(n)[0][:2], (0, 3))
        self.assertEqual(self.ctx.theme.current.colors.syntax_keyword, keyword)

    def test_a_file_with_no_known_language_stays_plain(self):
        self.select("a.py")  # its lexer first: another file's isn't taken for this one's
        self.select("notes.zzz")
        self.assertEqual(self.coloured(self.panel.unified_view), [])

    def test_turned_off_no_lexer_is_looked_for(self):
        self.ctx.prefs.set(diff_panel.SYNTAX, False)

        with mock.patch.object(diff_panel, "lexer_for", side_effect=AssertionError):
            self.select("a.py")
            self.ctx.actions.side_by_side_diff.setChecked(True)
            self.settle()

        self.assertEqual(self.coloured(self.panel.side_views[1]), [])

    def test_the_setting_turns_it_off_and_on(self):
        self.select("a.py")
        view = self.panel.unified_view
        self.ctx.prefs.set(diff_panel.SYNTAX, False)
        self.settle()
        self.assertEqual(self.coloured(view), [])
        self.ctx.prefs.set(diff_panel.SYNTAX, True)
        self.settle()
        self.assertTrue(self.coloured(view))

    def test_side_by_side_colours_each_side(self):
        self.ctx.actions.side_by_side_diff.setChecked(True)
        self.select("a.py")
        left, right = self.panel.side_views
        self.assertTrue(self.coloured(left))
        self.assertTrue(self.coloured(right))
        n = next(n for n, r in enumerate(left.rows) if r.kind is RowKind.REMOVED)
        self.assertTrue(left.syntax_spans(n))  # the removed line, from the old side

    def test_a_fold_colours_the_rows_it_shows(self):
        self.ctx.actions.whole_file_diff.setChecked(True)
        self.select("a.py")
        view = self.panel.unified_view
        self.panel.fold_all()
        self.settle()
        shown = [n for n, *_rest in view.visible_rows(view.viewport().rect())
                 if view.rows[n].kind in (RowKind.CONTEXT, RowKind.ADDED, RowKind.REMOVED)]
        self.assertEqual(self.coloured(view), [n for n in shown if view.syntax_spans(n)])
        self.assertTrue(self.coloured(view))
