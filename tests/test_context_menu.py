import unittest

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QTimer
from PySide6.QtWidgets import QMenu, QMessageBox, QPushButton, QWidget

from rzgit.ui.widgets.context_menu import show_menu
from rzgit.ui.widgets.message_box import ButtonRole, MessageBox, Prompts
from tests.support import qt_app

_Button = QMessageBox.StandardButton


def free_deleted() -> None:
    """Run the deletions deleteLater asked for, as the event loop would."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class ShowMenuTests(unittest.TestCase):
    """A context menu is freed once it closes (spec §5.2, RZG-134)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.widget = QWidget()
        self.addCleanup(self.widget.deleteLater)

    def test_the_menu_is_freed_after_its_action_ran(self):
        menu = QMenu(self.widget)
        ran = []
        action = menu.addAction("Go")
        action.triggered.connect(lambda: ran.append(shiboken6.isValid(menu)))

        def choose():
            action.trigger()
            menu.close()

        QTimer.singleShot(0, choose)
        show_menu(menu, self.widget, QPoint(5, 5))
        self.assertEqual(ran, [True])  # it ran while the menu was there
        free_deleted()
        self.assertFalse(shiboken6.isValid(menu))
        self.assertEqual(self.widget.findChildren(QMenu), [])

    def test_a_menu_closed_with_no_choice_is_freed_too(self):
        menu = QMenu(self.widget)
        menu.addAction("Go")
        QTimer.singleShot(0, menu.close)
        show_menu(menu, self.widget, QPoint(5, 5))
        free_deleted()
        self.assertFalse(shiboken6.isValid(menu))


class MessageBoxFreedTests(unittest.TestCase):
    """A MessageBox is freed after exec, and still reads right after it (RZG-134)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.stuck = []  # boxes nobody answered

    def answer(self, button: _Button) -> None:
        """Click ``button`` of the box the window shows next. One that isn't freed
        stays a hidden child, so only the shown one is clicked; should none be shown
        in 3 s, any box is closed and the test fails rather than waiting for good."""
        def shown():
            return [b for b in self.window.findChildren(MessageBox) if b.isVisible()]

        def click():
            if boxes := shown():
                boxes[0].button(button).click()

        def give_up():
            for box in shown():
                self.stuck.append(box.text())
                box.reject()

        QTimer.singleShot(0, click)
        timer = QTimer(self.window)  # goes with the window: never fires in a later test
        timer.setSingleShot(True)
        timer.timeout.connect(give_up)
        timer.start(3000)

    def tearDown(self):
        self.assertEqual(self.stuck, [], "a box was left open")

    def test_exec_frees_the_box_after_clicked_button_is_read(self):
        box = MessageBox(QMessageBox.Icon.Question, "Title", "Text", _Button.Yes | _Button.No,
                         self.window)
        self.answer(_Button.No)
        box.exec()
        self.assertIs(box.clickedButton(), box.button(_Button.No))
        self.assertIsInstance(box.clickedButton(), QPushButton)
        free_deleted()
        self.assertFalse(shiboken6.isValid(box))

    def test_prompts_free_their_boxes(self):
        prompts = Prompts()
        self.answer(_Button.Cancel)
        self.assertIsNone(prompts.ask(self.window, "Title", "Text",
                                      buttons=[("Go", ButtonRole.AcceptRole)]))
        self.answer(_Button.Cancel)
        self.assertFalse(prompts.confirm(self.window, "Title", "Text", yes="Drop"))
        self.answer(_Button.Ok)
        prompts.tell(self.window, "Title", "Text")
        self.answer(_Button.Ok)
        prompts.error(self.window, "Title", "a git error")
        free_deleted()
        self.assertEqual(self.window.findChildren(MessageBox), [])
