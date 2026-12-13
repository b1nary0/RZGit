import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent

from rzgit.core.app_settings import AppSettings
from rzgit.ui.layout.layout_host import LayoutHost
from rzgit.ui.layout.layout_menu import LayoutMenu
from rzgit.ui.layout.layout_format import to_dict
from rzgit.ui.layout.layout_model import (
    Area,
    LayoutState,
    Orientation,
    PanelNode,
    SplitNode,
)
from rzgit.ui.layout.layout_presets import DEFAULT_LAYOUT, PRESETS, matching_preset
from rzgit.ui.layout.saved_layouts import SavedLayouts
from tests.support import fake_prompts, make_panel_context, qt_app


V = Orientation.VERTICAL


class LayoutMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = AppSettings(Path(tmp.name) / "settings.ini")
        self.host = LayoutHost(make_panel_context(self))
        self.host.apply(DEFAULT_LAYOUT)
        self.layouts = SavedLayouts(self.settings)
        self.prompts = fake_prompts()
        self.menu = LayoutMenu(self.host, self.layouts, self.prompts)

    def seed(self, layouts):
        for name, data in layouts:
            self.layouts.save(name, data)

    def texts(self):
        return [a.text() for a in self.menu.actions()]

    def action(self, text):
        return next(a for a in self.menu.actions() if a.text() == text)

    def tearDown(self):
        self.host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_an_entry_per_preset_then_save_and_manage(self):
        self.assertEqual(self.texts(), [p.title for p in PRESETS]
                         + ["", "&Save Layout As…", "&Manage Layouts…"])
        self.assertFalse(self.action("&Manage Layouts…").isEnabled())  # nothing saved yet

    def test_saved_layouts_are_listed_below_the_presets(self):
        self.seed([("Review", {}), ("Wide Diff", {})])
        self.assertEqual(self.texts(), [p.title for p in PRESETS]
                         + ["", "Review", "Wide Diff", "", "&Save Layout As…", "&Manage Layouts…"])
        self.assertTrue(self.action("&Manage Layouts…").isEnabled())

    def test_save_as_saves_the_current_layout_with_hidden_panels_and_lists_it(self):
        self.host.hide_panel("branches")

        self.prompts.answers = [("  Review ", False)]
        self.action("&Save Layout As…").trigger()
        [box] = self.prompts.asked
        self.assertEqual((box.kind, box.title, box.text, box.options["ok"]),
                         ("ask_line", "Save Layout", "Name of the layout:", "Save"))

        self.assertEqual(self.settings.saved_layouts, [("Review", to_dict(self.host.state()))])
        self.assertIn("branches", self.settings.saved_layouts[0][1]["hidden"])
        self.assertIn("Review", self.texts())

    def test_cancelling_the_name_prompt_saves_nothing(self):
        self.menu.save_as()

        self.assertEqual(self.settings.saved_layouts, [])

    def test_opening_a_saved_layout_restores_it_and_its_hidden_panels(self):
        self.host.hide_panel("branches")
        self.menu.save("Review")
        self.menu.apply(PRESETS[2])
        self.assertEqual(self.host.hidden, {})
        self.action("Review").trigger()
        self.assertEqual(set(self.host.hidden), {"branches"})
        self.assertEqual(matching_preset(self.host.state()), "Standard")
        self.assertIsNone(self.host.area_of("branches"))

    def test_a_saved_layout_with_an_unknown_panel_still_opens(self):
        main = SplitNode(V, (DEFAULT_LAYOUT.tree(Area.MAIN), PanelNode("gone")))
        data = to_dict(DEFAULT_LAYOUT.with_tree(Area.MAIN, main))
        self.seed([("Old", data)])
        self.action("Old").trigger()
        self.assertEqual(matching_preset(self.host.state()), "Standard")

    def test_saving_over_a_saved_name_asks_and_keeps_its_place(self):
        self.seed([("Review", {"old": 1}), ("Other", {})])

        self.assertFalse(self.menu.save("review"))
        [box] = self.prompts.asked
        self.assertEqual((box.kind, box.text, box.options["yes"]),
                         ("confirm", "A saved layout is already called “Review”. Replace it?",
                          "Replace"))
        self.assertEqual(self.settings.saved_layouts[0], ("Review", {"old": 1}))
        self.prompts.answers = [True]
        self.assertTrue(self.menu.save("review"))

        self.assertEqual([n for n, _ in self.settings.saved_layouts], ["review", "Other"])
        self.assertEqual(self.settings.saved_layouts[0][1], to_dict(self.host.state()))

    def test_builtin_and_empty_names_are_refused(self):
        for name in ("Standard", "sidebar tabs", "   "):
            with self.subTest(name):
                self.prompts.asked.clear()
                self.assertFalse(self.menu.save(name))
                [box] = self.prompts.asked
                self.assertEqual((box.kind, box.title, box.options["warn"]),
                                 ("tell", "Save Layout", True))

        self.assertEqual(self.settings.saved_layouts, [])

    def test_the_menu_follows_changes_made_anywhere(self):
        """RZG-130: Manage Layouts, or another window, changing the list."""
        self.seed([("Review", {})])

        with mock.patch("rzgit.ui.layout.layout_menu.ManageLayoutsDialog") as dialog:
            dialog.return_value.exec.side_effect = lambda: self.layouts.rename("Review",
                                                                               "Renamed")
            self.action("&Manage Layouts…").trigger()

        dialog.assert_called_once_with(self.layouts, self.prompts, self.host.window())
        dialog.return_value.deleteLater.assert_called_once_with()
        self.assertIn("Renamed", self.texts())
        self.assertNotIn("Review", self.texts())
        self.layouts.delete("Renamed")
        self.assertEqual(self.texts(), [p.title for p in PRESETS]
                         + ["", "&Save Layout As…", "&Manage Layouts…"])

    def test_a_save_in_one_menu_is_listed_in_another_on_the_same_layouts(self):
        other = LayoutMenu(self.host, self.layouts, self.prompts)
        self.addCleanup(other.deleteLater)
        self.menu.save("Review")
        self.assertIn("Review", [a.text() for a in other.actions()])
        next(a for a in other.actions() if a.text() == "Review").trigger()
        self.assertEqual(matching_preset(self.host.state()), "Standard")

    def test_a_layout_gone_since_the_menu_was_built_opens_nothing(self):
        self.seed([("Review", {})])
        action = self.action("Review")
        self.layouts.blockSignals(True)  # as if the menu missed the change
        self.layouts.delete("Review")
        self.layouts.blockSignals(False)
        self.host.apply(PRESETS[2].state)
        action.trigger()
        self.assertEqual(matching_preset(self.host.state()), PRESETS[2].title)

    def test_choosing_a_preset_shows_it_with_every_panel(self):
        self.host.apply(LayoutState({Area.MAIN: PanelNode("history")}))
        self.host.show_panel("files")
        self.host.hide_panel("files")
        self.assertEqual(set(self.host.hidden), {"files"})

        for action, preset in zip(self.menu.actions(), PRESETS):
            with self.subTest(preset.title):
                action.trigger()
                self.assertEqual(matching_preset(self.host.state()), preset.title)
                self.assertEqual(self.host.hidden, {})
