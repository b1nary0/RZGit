import tempfile
import unittest
from pathlib import Path

from rzgit.core.app_settings import AppSettings
from rzgit.ui.layout.manage_layouts_dialog import ManageLayoutsDialog
from rzgit.ui.layout.saved_layouts import SavedLayouts
from tests.support import fake_prompts, qt_app


class ManageLayoutsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = AppSettings(Path(tmp.name) / "settings.ini")
        self.settings.saved_layouts = [("Review", {"a": 1}), ("Wide Diff", {"b": 2})]
        self.layouts = SavedLayouts(self.settings)
        self.prompts = fake_prompts()
        self.dialog = ManageLayoutsDialog(self.layouts, self.prompts)
        self.addCleanup(self.dialog.deleteLater)

    def test_lists_the_saved_layouts_with_the_first_selected(self):
        self.assertEqual(self.dialog.names(), ["Review", "Wide Diff"])
        self.assertEqual(self.dialog.list.currentRow(), 0)
        self.assertTrue(self.dialog.rename_button.isEnabled())

    def test_rename_keeps_the_layout_and_its_place(self):
        self.dialog.list.setCurrentRow(1)

        self.prompts.answers = [(" Wide ", False)]
        self.dialog.rename_button.click()
        [box] = self.prompts.asked
        self.assertEqual((box.kind, box.title, box.options["text"], box.options["ok"]),
                         ("ask_line", "Rename Layout", "Wide Diff", "Rename"))

        self.assertEqual(self.settings.saved_layouts, [("Review", {"a": 1}), ("Wide", {"b": 2})])
        self.assertEqual(self.dialog.names(), ["Review", "Wide"])
        self.assertEqual(self.dialog.list.currentRow(), 1)

    def test_changing_only_the_case_of_a_name_is_allowed(self):
        self.assertTrue(self.dialog.rename("Review", "review"))
        self.assertEqual(self.settings.saved_layouts[0][0], "review")

    def test_rename_refuses_builtin_empty_and_taken_names(self):
        for name in ("Stacked", "", "wide diff"):
            with self.subTest(name):
                self.prompts.asked.clear()
                self.assertFalse(self.dialog.rename("Review", name))
                self.assertEqual([(a.kind, a.title) for a in self.prompts.asked],
                                 [("tell", "Rename Layout")])

        self.assertEqual(self.dialog.names(), ["Review", "Wide Diff"])

    def test_delete_asks_first(self):
        self.dialog.delete_button.click()
        [box] = self.prompts.asked
        self.assertEqual((box.kind, box.text, box.options["yes"]),
                         ("confirm", "Delete the saved layout “Review”?", "Delete"))
        self.assertEqual(len(self.settings.saved_layouts), 2)
        self.prompts.answers = [True]
        self.dialog.delete_button.click()

        self.assertEqual(self.settings.saved_layouts, [("Wide Diff", {"b": 2})])
        self.assertEqual(self.dialog.list.currentRow(), 0)

    def test_deleting_the_last_one_disables_the_buttons(self):
        self.dialog.delete("Wide Diff")
        self.dialog.delete("Review")
        self.assertEqual(self.dialog.names(), [])
        self.assertFalse(self.dialog.rename_button.isEnabled())
        self.assertFalse(self.dialog.delete_button.isEnabled())

    # ---- following changes from elsewhere (RZG-130) ---------------------------

    def test_a_layout_saved_elsewhere_shows_and_the_selection_stays(self):
        self.dialog.list.setCurrentRow(1)
        self.layouts.save("Narrow", {"c": 3})
        self.assertEqual(self.dialog.names(), ["Review", "Wide Diff", "Narrow"])
        self.assertEqual(self.dialog.list.currentRow(), 1)

    def test_the_selection_follows_its_layout_when_rows_move(self):
        self.layouts.save("Narrow", {})
        self.dialog.list.setCurrentRow(1)
        self.layouts.delete("Review")
        self.assertEqual(self.dialog.names(), ["Wide Diff", "Narrow"])
        self.assertEqual(self.dialog.list.currentRow(), 0)  # still Wide Diff, not row 1

    def test_the_selected_layout_deleted_elsewhere_selects_its_row(self):
        self.layouts.save("Narrow", {})
        self.dialog.list.setCurrentRow(1)
        self.layouts.delete("Wide Diff")
        self.assertEqual(self.dialog.names(), ["Review", "Narrow"])
        self.assertEqual(self.dialog.list.currentRow(), 1)

    def test_a_save_into_an_empty_list_is_selected(self):
        self.dialog.delete("Review")
        self.dialog.delete("Wide Diff")
        self.layouts.save("Narrow", {})
        self.assertEqual(self.dialog.list.currentRow(), 0)
        self.assertTrue(self.dialog.rename_button.isEnabled())

    def test_renaming_a_layout_deleted_elsewhere_is_refused(self):
        self.layouts.blockSignals(True)  # as if the list hadn't refilled yet
        self.layouts.delete("Review")
        self.layouts.blockSignals(False)

        self.assertFalse(self.dialog.rename("Review", "Other"))
        self.assertIn("No saved layout", self.prompts.asked[0].text)
        self.assertEqual(self.layouts.names(), ("Wide Diff",))
