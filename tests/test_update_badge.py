"""The status bar's version badge (RZG-182): what it shows for each answer, its colours
and shapes, and the status bar following the app's check; the "?" and the click
(RZG-185)."""

import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from rzgit.core.update_check import Status, UpdateCheck, UpdateState
from rzgit.ui.theme.app_theme import DARK_CB_THEME, LIGHT_THEME
from rzgit.ui.widgets.update_badge import UpdateBadge, badge_tooltip
from rzgit.ui.window_status_bar import WindowStatusBar
from tests.support import make_panel_context, qt_app

AT, NEXT = datetime(2026, 12, 19, 14, 5), datetime(2026, 12, 19, 15, 5)
NEWEST = UpdateState(status=Status.NEWEST, running="0.4.0", latest="0.4.0", checked=AT,
                     next_check=NEXT)
AHEAD = UpdateState(status=Status.NEWEST, running="0.5.0", latest="0.4.0", checked=AT,
                    next_check=NEXT)
BEHIND = UpdateState(status=Status.BEHIND, running="0.4.0", latest="0.6.0", checked=AT,
                     next_check=NEXT)
UNKNOWN = UpdateState(status=Status.UNKNOWN, running="0.4.0", checked=AT, next_check=NEXT,
                      reason="fetching origin/main failed: Permission denied (publickey).")
CHECKING = UpdateState(running="0.4.0")  # no answer yet
INSTALLED = UpdateState(status=Status.INSTALLED, running="0.4.0", checked=AT,
                        reason="RZGit isn't run from a git checkout")
WHEN = "\nChecked at 14:05; next check at 15:05. Click to check now."


class TooltipTests(unittest.TestCase):
    def test_each_answer_says_what_it_means_and_when(self):
        self.assertEqual(badge_tooltip(NEWEST), "RZGit 0.4.0 is the newest version." + WHEN)
        self.assertEqual(badge_tooltip(AHEAD), "RZGit 0.5.0 is newer than origin/main's "
                                               "0.4.0: not pushed yet." + WHEN)
        self.assertEqual(badge_tooltip(BEHIND),
                         "RZGit 0.6.0 is available (you have 0.4.0): pull RZGit's checkout "
                         "and restart." + WHEN)

    def test_no_answer_says_why_and_when_it_checks_again(self):  # RZG-185
        self.assertEqual(badge_tooltip(UNKNOWN),
                         "RZGit couldn't tell whether 0.4.0 is the newest version:\n"
                         "fetching origin/main failed: Permission denied (publickey).\n"
                         "If the fetch needs an SSH key that isn't in the agent yet, a fetch, "
                         "pull or push in RZGit checks again once it is." + WHEN)
        self.assertEqual(badge_tooltip(CHECKING),
                         "Checking whether RZGit 0.4.0 is the newest version…")
        self.assertEqual(badge_tooltip(INSTALLED), "")


class UpdateBadgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.badge = UpdateBadge(LIGHT_THEME)
        self.addCleanup(self.badge.deleteLater)

    def pixel(self, x, y):
        self.badge.resize(40, 40)
        return QColor(self.badge.grab().toImage().pixel(x, y)).name()

    def test_hidden_without_a_state_or_for_an_installed_copy(self):
        self.assertFalse(self.badge.isVisibleTo(None))  # hidden, not just unshown
        self.badge.set_state(NEWEST)
        self.assertFalse(self.badge.isHidden())
        self.badge.set_state(INSTALLED)
        self.assertTrue(self.badge.isHidden())
        self.assertEqual(self.badge.toolTip(), "")

    def test_no_answer_shows_the_question_mark(self):  # RZG-185: it was hidden
        for state in (CHECKING, UNKNOWN):
            self.badge.set_state(state)
            self.assertFalse(self.badge.isHidden())
            self.assertIs(self.badge.status, Status.UNKNOWN)
            self.assertEqual(self.badge.toolTip(), badge_tooltip(state))
            self.assertEqual(self.badge.colours(), (LIGHT_THEME.colors.update_unknown,
                                                    LIGHT_THEME.colors.update_glyph))

    def test_a_left_click_sends_clicked(self):  # RZG-185
        clicks = mock.Mock()
        self.badge.clicked.connect(clicks)
        self.badge.resize(20, 20)
        QTest.mouseClick(self.badge, Qt.MouseButton.RightButton)
        self.assertEqual(clicks.call_count, 0)
        QTest.mouseClick(self.badge, Qt.MouseButton.LeftButton)
        self.assertEqual(clicks.call_count, 1)

    def test_green_for_the_newest_orange_for_behind_from_the_theme(self):
        c = LIGHT_THEME.colors
        self.badge.set_state(NEWEST)
        self.assertEqual(self.badge.colours(), (c.update_current, c.update_glyph))
        self.badge.set_state(BEHIND)
        self.assertEqual(self.badge.colours(), (c.update_available, c.update_glyph))
        self.badge.set_theme(DARK_CB_THEME)
        self.assertEqual(self.badge.colours()[0], DARK_CB_THEME.colors.update_available)

    def test_painted_a_circle_with_a_white_glyph(self):
        c = LIGHT_THEME.colors
        self.badge.set_state(NEWEST)
        self.assertEqual(self.pixel(20, 8), c.update_current)  # the circle, above the check
        self.assertNotIn(self.pixel(1, 1), (c.update_current, c.update_glyph))  # outside it
        self.assertEqual(self.pixel(17, 26), c.update_glyph)  # on the check's bend
        self.badge.set_state(BEHIND)
        self.assertEqual(self.pixel(20, 20), c.update_glyph)  # on the arrow's shaft
        self.assertEqual(self.pixel(12, 28), c.update_available)
        self.badge.set_state(UNKNOWN)
        self.assertEqual(self.pixel(20, 29), c.update_glyph)  # the question mark's dot
        self.assertEqual(self.pixel(28, 28), c.update_unknown)
        self.assertEqual(self.pixel(20, 14), c.update_unknown)  # inside the hook: empty


class StatusBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.ctx = make_panel_context(self)
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)

    def bar(self, updates=None):
        return WindowStatusBar(self.ctx.session, self.ctx.saver, self.window, self.ctx.theme,
                               updates)

    def test_without_a_check_there_is_no_badge(self):
        self.assertTrue(self.bar().update_badge.isHidden())

    def test_it_follows_the_apps_check_and_the_theme(self):
        updates = UpdateCheck("0.4.0", Path("/nowhere/rzgit/__init__.py"))  # never started
        self.addCleanup(updates.shutdown)
        bar = self.bar(updates)
        self.assertFalse(bar.update_badge.isHidden())  # no answer yet: the "?"
        self.assertIn("Checking", bar.update_badge.toolTip())
        updates.changed.emit(BEHIND)
        self.assertFalse(bar.update_badge.isHidden())
        self.assertIs(bar.update_badge.status, Status.BEHIND)
        self.assertIn("0.6.0 is available", bar.update_badge.toolTip())
        self.ctx.theme.set_theme(DARK_CB_THEME)
        self.assertEqual(bar.update_badge.colours()[0], DARK_CB_THEME.colors.update_available)

    def test_clicking_the_badge_checks_at_once(self):  # RZG-185
        updates = UpdateCheck("0.4.0", Path("/nowhere/rzgit/__init__.py"))  # never started
        self.addCleanup(updates.shutdown)
        updates.check = mock.Mock()  # before the bar connects to it
        bar = self.bar(updates)
        updates.changed.emit(NEWEST)  # whatever it shows
        bar.update_badge.resize(20, 20)
        QTest.mouseClick(bar.update_badge, Qt.MouseButton.LeftButton)
        self.assertEqual(updates.check.call_count, 1)

    def test_the_badge_is_right_of_the_version(self):
        bar = self.bar()
        self.window.resize(600, 40)
        bar.update_badge.set_state(NEWEST)
        bar.resize(600, 30)
        bar.show()
        self.addCleanup(bar.hide)
        self.assertGreater(bar.update_badge.x(), bar.version_label.x())


if __name__ == "__main__":
    unittest.main()
