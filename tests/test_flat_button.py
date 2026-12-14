import dataclasses
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt
from PySide6.QtWidgets import QToolButton

from rzgit.ui.theme.app_theme import LIGHT_THEME
from rzgit.ui.widgets.flat_button import set_flat
from tests.support import qt_app


def setUpModule():
    qt_app()


class SetFlatTests(unittest.TestCase):
    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_flat_out_of_the_tab_order_with_the_theme_icon_size(self):
        button = QToolButton()
        self.addCleanup(button.deleteLater)
        set_flat(button, dataclasses.replace(LIGHT_THEME.metrics, icon_size=20))
        self.assertTrue(button.autoRaise())
        self.assertEqual(button.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertEqual(button.iconSize(), QSize(20, 20))
