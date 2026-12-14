import unittest

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QWidget

from rzgit.ui.bring_to_front import bring_to_front
from tests.support import qt_app


def setUpModule():
    qt_app()


class BringToFrontTests(unittest.TestCase):
    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_a_hidden_window_is_shown(self):
        window = QWidget()
        self.addCleanup(window.deleteLater)
        bring_to_front(window)
        self.assertTrue(window.isVisible())

    def test_a_minimized_window_is_restored(self):
        window = QWidget()
        self.addCleanup(window.deleteLater)
        window.showMinimized()
        self.assertTrue(window.isMinimized())
        bring_to_front(window)
        self.assertFalse(window.isMinimized())
        self.assertTrue(window.isVisible())
