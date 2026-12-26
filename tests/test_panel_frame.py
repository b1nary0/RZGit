import unittest

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import QLabel, QListWidget, QVBoxLayout, QWidget

from rzgit.ui.layout.panel_frame import PanelFrame
from rzgit.ui.panels.panel import Panel
from rzgit.ui.theme.style_roles import ROLE_PROPERTY, Role, Surface
from tests.support import make_panel_context, qt_app


class FilesLikePanel(Panel):
    panel_id = "test-files"
    title = "Files"

    def _setup(self):
        QLabel("content", self)


class ListLikePanel(Panel):
    panel_id = "test-list"
    title = "Branches"

    def _setup(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.rows = QListWidget()
        self.rows.addItem("topic-01")
        layout.addWidget(self.rows)


def _first_ink(image, top, bottom):
    """The x of the leftmost dark (text) pixel between rows ``top`` and ``bottom``."""
    return min((x for y in range(top, bottom) for x in range(image.width())
                if QColor(image.pixel(x, y)).lightness() < 128), default=None)


class PanelFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self.panel = FilesLikePanel(make_panel_context(self))

    def test_its_parts_never_show_as_windows(self):
        """A part shown before it has a parent flashes on the screen (seen on Windows)."""
        shown = []

        class Shows(QObject):
            def eventFilter(self, watched, event):
                if event.type() == QEvent.Type.Show and isinstance(watched, QWidget) and watched.isWindow():
                    shown.append(type(watched).__name__)

                return False

        spy = Shows()
        qt_app().installEventFilter(spy)
        self.addCleanup(qt_app().removeEventFilter, spy)
        frame = PanelFrame(FilesLikePanel(make_panel_context(self)), Surface.SIDEBAR)
        self.addCleanup(frame.deleteLater)
        self.assertEqual(shown, [])

    def test_the_menu_button_makes_no_header_higher(self):
        """The button is higher than the header's text with some fonts, Windows' too."""
        ctx = make_panel_context(self)
        heights = []

        for actions in ((), (QAction("Refresh"),)):
            panel = ListLikePanel(ctx)
            panel.set_header_actions(actions)
            frame = PanelFrame(panel, Surface.SIDEBAR)
            frame.resize(300, 200)
            frame.show()
            self.addCleanup(frame.close)
            qt_app().processEvents()
            heights.append(frame.header.height())

        self.assertEqual(heights[0], heights[1])

    def test_header_shows_title_and_panel_sits_below_it(self):
        frame = PanelFrame(self.panel, Surface.SIDEBAR)
        self.assertEqual(frame.header.text(), "FILES")
        self.assertIs(self.panel.parentWidget(), frame)
        layout = frame.layout()
        self.assertEqual(
            [layout.itemAt(i).widget() for i in range(layout.count())],
            [frame.header, self.panel],
        )

    def test_header_follows_header_changed(self):
        frame = PanelFrame(self.panel, Surface.SIDEBAR)
        self.panel.set_header("Files (19)")
        self.assertEqual(frame.header.text(), "FILES (19)")

    def test_new_frame_shows_the_latest_header(self):
        # A reused panel re-wrapped by the layout keeps its dynamic header.
        self.panel.set_header("Files (19)")
        frame = PanelFrame(self.panel, Surface.SIDEBAR)
        self.assertEqual(frame.header.text(), "FILES (19)")

    def test_frame_takes_the_surface_it_is_given(self):
        frame = PanelFrame(self.panel, Surface.SIDEBAR)
        self.assertEqual(frame.property("surface"), "sidebar")

    def test_renders_header_on_its_own_background_above_the_surface(self):
        from rzgit.ui.theme.app_theme import LIGHT_THEME

        frame = PanelFrame(self.panel, Surface.SIDEBAR)
        frame.resize(200, 100)
        frame.show()
        self.app.processEvents()
        image = frame.grab().toImage()
        self.assertEqual(image.pixelColor(1, 1).name(), LIGHT_THEME.colors.header_bg)
        below = image.pixelColor(1, frame.height() - 2).name()
        self.assertEqual(below, LIGHT_THEME.colors.sidebar_bg)
        frame.close()

    def test_the_header_s_text_lines_up_with_the_rows_below_it(self):  # RZG-78
        panel = ListLikePanel(make_panel_context(self))
        frame = PanelFrame(panel, Surface.SIDEBAR)
        frame.resize(240, 120)
        frame.show()
        self.app.processEvents()
        image = frame.grab().toImage()
        header = frame.header.geometry()
        row = panel.rows.visualItemRect(panel.rows.item(0))
        row.translate(panel.rows.viewport().mapTo(frame, row.topLeft()) - row.topLeft())
        title = _first_ink(image, header.top(), header.bottom())
        text = _first_ink(image, row.top(), row.bottom())
        self.assertIsNotNone(title)
        self.assertLessEqual(abs(title - text), 1, (title, text))
        frame.close()


class HeaderMenuTests(unittest.TestCase):
    """The ⋯ button of the shared header menu (RZG-48, spec §6.2)."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        self.panel = FilesLikePanel(make_panel_context(self))
        self.frame = PanelFrame(self.panel, Surface.SIDEBAR)
        self.frame.resize(300, 200)
        self.frame.show()
        self.addCleanup(self.frame.deleteLater)
        self.app.processEvents()

    def test_no_button_without_actions(self):
        self.assertIsNone(self.frame.menu_button)  # not even made

    def test_the_button_shows_the_panel_s_actions_and_follows_them(self):
        one, two = QAction("One", self.panel), QAction("Two", self.panel)
        self.panel.set_header_actions([one, two])
        self.app.processEvents()
        button = self.frame.menu_button
        self.assertTrue(button.isVisible())
        self.assertEqual(button.menu().actions(), [one, two])
        self.assertEqual(button.property(ROLE_PROPERTY), Role.HEADER_MENU)
        self.panel.set_header_actions([two])
        self.assertEqual(button.menu().actions(), [two])
        self.panel.set_header_actions([])
        self.assertFalse(button.isVisible())

    def test_the_button_is_inside_the_header_at_its_right(self):
        self.panel.set_header_actions([QAction("One", self.panel)])
        self.app.processEvents()
        button, header = self.frame.menu_button, self.frame.header
        self.assertIs(button.parentWidget(), header)
        self.assertLessEqual(button.geometry().right(), header.width())
        self.assertGreater(button.geometry().left(), header.width() // 2)
        self.assertEqual(header.text(), "FILES")  # the title is untouched
