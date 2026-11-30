import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.core.app_settings import AppSettings
from rzgit.ui.layout.manage_layouts_dialog import ManageLayoutsDialog
from rzgit.ui.layout.saved_layouts import SavedLayouts
from tests.support import qt_app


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
        self.dialog = ManageLayoutsDialog(self.layouts)
        self.addCleanup(self.dialog.deleteLater)

    def test_lists_the_saved_layouts_with_the_first_selected(self):
        self.assertEqual(self.dialog.names(), ["Review", "Wide Diff"])
        self.assertEqual(self.dialog.list.currentRow(), 0)
        self.assertTrue(self.dialog.rename_button.isEnabled())

    def test_rename_keeps_the_layout_and_its_place(self):
        self.dialog.list.setCurrentRow(1)

        with mock.patch.object(self.dialog, "ask_name", return_value=" Wide ") as ask:
            self.dialog.rename_button.click()
            ask.assert_called_once_with("Wide Diff")

        self.assertEqual(self.settings.saved_layouts, [("Review", {"a": 1}), ("Wide", {"b": 2})])
        self.assertEqual(self.dialog.names(), ["Review", "Wide"])
        self.assertEqual(self.dialog.list.currentRow(), 1)

    def test_changing_only_the_case_of_a_name_is_allowed(self):
        self.assertTrue(self.dialog.rename("Review", "review"))
        self.assertEqual(self.settings.saved_layouts[0][0], "review")

    def test_rename_refuses_builtin_empty_and_taken_names(self):
        for name in ("Stacked", "", "wide diff"):
            with self.subTest(name), mock.patch.object(self.dialog, "show_problem") as problem:
                self.assertFalse(self.dialog.rename("Review", name))
                problem.assert_called_once()

        self.assertEqual(self.dialog.names(), ["Review", "Wide Diff"])

    def test_delete_asks_first(self):
        with mock.patch.object(self.dialog, "confirm_delete", return_value=False) as confirm:
            self.dialog.delete_button.click()
            confirm.assert_called_once_with("Review")

        self.assertEqual(len(self.settings.saved_layouts), 2)

        with mock.patch.object(self.dialog, "confirm_delete", return_value=True):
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

        with mock.patch.object(self.dialog, "show_problem") as problem:
            self.assertFalse(self.dialog.rename("Review", "Other"))

        self.assertIn("No saved layout", problem.call_args.args[0])
        self.assertEqual(self.layouts.names(), ("Wide Diff",))


if __name__ == "__main__":
    unittest.main()
