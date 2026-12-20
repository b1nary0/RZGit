"""The status bar's version badge (RZG-182): what it shows for each answer, its colours
and shapes, and the status bar following the app's check."""

import unittest
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget

from rzgit.core.update_check import Status, UpdateCheck, UpdateState
from rzgit.ui.theme.app_theme import DARK_CB_THEME, LIGHT_THEME
from rzgit.ui.widgets.update_badge import UpdateBadge, badge_tooltip
from rzgit.ui.window_status_bar import WindowStatusBar
from tests.support import make_panel_context, qt_app

AT = datetime(2026, 12, 19, 14, 5)
NEWEST = UpdateState(Status.NEWEST, "0.4.0", "0.4.0", AT)
AHEAD = UpdateState(Status.NEWEST, "0.5.0", "0.4.0", AT)
BEHIND = UpdateState(Status.BEHIND, "0.4.0", "0.6.0", AT)
UNKNOWN = UpdateState(Status.UNKNOWN, "0.4.0", None, AT)


class TooltipTests(unittest.TestCase):
    def test_each_answer_says_what_it_means_and_when(self):
        self.assertEqual(badge_tooltip(NEWEST),
                         "RZGit 0.4.0 is the newest version. Checked at 14:05.")
        self.assertEqual(badge_tooltip(AHEAD), "RZGit 0.5.0 is newer than origin/main's "
                                               "0.4.0: not pushed yet. Checked at 14:05.")
        self.assertEqual(badge_tooltip(BEHIND),
                         "RZGit 0.6.0 is available (you have 0.4.0): pull RZGit's checkout "
                         "and restart. Checked at 14:05.")
        self.assertEqual(badge_tooltip(UNKNOWN), "")
        self.assertEqual(badge_tooltip(UpdateState(running="0.4.0")), "")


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

    def test_hidden_until_there_is_an_answer(self):
        self.assertFalse(self.badge.isVisibleTo(None))  # hidden, not just unshown
        self.badge.set_state(NEWEST)
        self.assertFalse(self.badge.isHidden())
        self.badge.set_state(UNKNOWN)
        self.assertTrue(self.badge.isHidden())
        self.assertEqual(self.badge.toolTip(), "")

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
        self.assertTrue(bar.update_badge.isHidden())  # no answer yet
        updates.changed.emit(BEHIND)
        self.assertFalse(bar.update_badge.isHidden())
        self.assertIs(bar.update_badge.status, Status.BEHIND)
        self.assertIn("0.6.0 is available", bar.update_badge.toolTip())
        self.ctx.theme.set_theme(DARK_CB_THEME)
        self.assertEqual(bar.update_badge.colours()[0], DARK_CB_THEME.colors.update_available)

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
