import dataclasses
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt
from PySide6.QtTest import QSignalSpy, QTest

from rzgit.ui.widgets import find_bar
from rzgit.ui.widgets.find_bar import FindBar
from rzgit.core.find_query import FindOptions, FindQuery
from rzgit.ui.theme.app_theme import LIGHT_THEME
from tests.support import qt_app


class FindBarTests(unittest.TestCase):
    """The Diff panel's find bar (RZG-74, spec §5.4)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.options = FindOptions()
        self.bar = FindBar(self.options, LIGHT_THEME)
        self.addCleanup(self.bar.deleteLater)

    @classmethod
    def tearDownClass(cls):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def focus_bar(self) -> None:
        """Open the bar in the active window, as for a user. Otherwise a list that another
        test left open and focused takes Enter, with its shortcut."""
        self.bar.open()
        self.bar.activateWindow()
        self.assertTrue(QTest.qWaitForWindowActive(self.bar))

    def test_the_theme_metrics_set_its_margins_and_buttons(self):
        metrics = dataclasses.replace(LIGHT_THEME.metrics, bar_margins=(1, 2, 3, 4), icon_size=20)
        bar = FindBar(self.options, dataclasses.replace(LIGHT_THEME, metrics=metrics))
        self.addCleanup(bar.deleteLater)
        m = bar.layout().contentsMargins()
        self.assertEqual((m.left(), m.top(), m.right(), m.bottom()), (1, 2, 3, 4))
        self.assertTrue(bar.case.autoRaise())
        self.assertEqual(bar.case.iconSize(), QSize(20, 20))

    def test_the_query_follows_the_field_and_the_toggles(self):
        self.bar.field.setText("x")
        self.bar.case.setChecked(True)
        self.bar.regex.setChecked(True)
        self.assertEqual(self.bar.query(), FindQuery("x", case=True, regex=True))

    def test_typing_searches_after_a_pause_and_a_toggle_at_once(self):
        changed = QSignalSpy(self.bar.changed)
        self.bar.field.setText("a")
        self.bar.field.setText("ab")
        self.assertEqual(changed.count(), 0)
        QTest.qWait(find_bar.SEARCH_DELAY_MS + 100)
        self.assertEqual(changed.count(), 1)
        self.bar.word.setChecked(True)
        self.assertEqual(changed.count(), 2)

    def test_flush_searches_a_waiting_keystroke_now(self):
        changed = QSignalSpy(self.bar.changed)
        self.assertFalse(self.bar.flush())
        self.bar.field.setText("a")
        self.assertTrue(self.bar.flush())
        self.assertEqual(changed.count(), 1)
        QTest.qWait(find_bar.SEARCH_DELAY_MS + 50)
        self.assertEqual(changed.count(), 1)  # not twice

    def test_enter_and_shift_enter_step(self):
        self.focus_bar()
        self.bar.field.setText("a")
        self.bar.flush()
        nexts, previous = QSignalSpy(self.bar.next_requested), QSignalSpy(self.bar.previous_requested)
        QTest.keyClick(self.bar.field, Qt.Key.Key_Return)
        QTest.keyClick(self.bar.field, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual((nexts.count(), previous.count()), (1, 1))

    def test_enter_with_a_search_waiting_only_searches(self):
        self.focus_bar()
        changed, nexts = QSignalSpy(self.bar.changed), QSignalSpy(self.bar.next_requested)
        self.bar.field.setText("a")
        QTest.keyClick(self.bar.field, Qt.Key.Key_Return)
        self.assertEqual((changed.count(), nexts.count()), (1, 0))

    def test_esc_closes(self):
        self.bar.open()
        closed = QSignalSpy(self.bar.closed)
        QTest.keyClick(self.bar.field, Qt.Key.Key_Escape)
        self.assertTrue(self.bar.isHidden())
        self.assertEqual(closed.count(), 1)

    def test_open_fills_the_field_without_searching(self):
        changed = QSignalSpy(self.bar.changed)
        self.bar.open("word")
        self.assertEqual(self.bar.field.text(), "word")
        self.assertEqual(self.bar.field.selectedText(), "word")
        QTest.qWait(find_bar.SEARCH_DELAY_MS + 50)
        self.assertEqual(changed.count(), 0)  # the owner searches

    def test_the_count(self):
        self.bar.field.setText("x")

        for args, text in (((2, 12), "3 of 12"), ((None, 12), "12 matches"),
                           ((None, 1), "1 match"), ((None, 0), find_bar.NO_RESULTS),
                           ((None, 0, True), find_bar.INVALID)):
            self.bar.set_count(*args)
            self.assertEqual(self.bar.count.text(), text)

        self.assertFalse(self.bar.next.isEnabled())
        self.bar.set_count(2, 10_000, more=True)
        self.assertEqual(self.bar.count.text(), "3 of 10,000+")
        self.bar.set_count(None, 1, more=True)
        self.assertEqual(self.bar.count.text(), "1+ matches")
        self.bar.set_count(0, 1)
        self.assertTrue(self.bar.next.isEnabled())
        self.bar.field.setText("")
        self.bar.set_count(None, 0)
        self.assertEqual(self.bar.count.text(), "")

    def test_the_toggles_are_kept_for_the_next_bar(self):
        self.bar.case.setChecked(True)
        self.bar.keep.setChecked(True)
        other = FindBar(self.options, LIGHT_THEME)
        self.addCleanup(other.deleteLater)
        self.assertTrue(other.case.isChecked())
        self.assertTrue(other.keep.isChecked())
        self.assertFalse(other.word.isChecked())

    def test_without_keep_and_with_a_message(self):
        """History's bar (RZG-88): no Keep toggle, and a count of its own."""
        bar = FindBar(self.options, LIGHT_THEME, keep=False)
        self.addCleanup(bar.deleteLater)
        bar.show()
        self.assertFalse(bar.keep.isVisible())
        self.assertTrue(bar.case.isVisible())
        self.bar.show()
        self.assertTrue(self.bar.keep.isVisible())
        bar.set_message("12 commits")
        self.assertEqual(bar.count.text(), "12 commits")
        self.assertTrue(bar.next.isEnabled())
        bar.set_message("Invalid pattern", warning=True, steps=False)
        self.assertFalse(bar.previous.isEnabled())
