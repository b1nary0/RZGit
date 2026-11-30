import tempfile
import unittest
from pathlib import Path

from rzgit.core.app_settings import AppSettings
from rzgit.ui.layout.saved_layouts import SavedLayouts
from tests.support import qt_app


class SavedLayoutsTests(unittest.TestCase):
    """The app's one list of named layouts (spec §6.3, RZG-130)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = AppSettings(Path(tmp.name) / "settings.ini")
        self.layouts = SavedLayouts(self.settings)
        self.changes = []
        self.layouts.changed.connect(lambda: self.changes.append(self.layouts.names()))

    def test_starts_from_the_settings_and_writes_each_change(self):
        self.settings.saved_layouts = [("Review", {"a": 1})]
        layouts = SavedLayouts(self.settings)
        self.assertEqual(layouts.names(), ("Review",))
        layouts.save("Wide", {"b": 2})
        self.assertEqual(self.settings.saved_layouts, [("Review", {"a": 1}), ("Wide", {"b": 2})])

    def test_in_memory_without_settings(self):
        layouts = SavedLayouts()
        layouts.save("Review", {})
        self.assertEqual(layouts.names(), ("Review",))

    def test_save_trims_and_a_new_name_goes_last(self):
        self.layouts.save(" Review ", {"a": 1})
        self.layouts.save("Wide", {"b": 2})
        self.assertEqual(self.layouts.names(), ("Review", "Wide"))
        self.assertEqual(self.changes, [("Review",), ("Review", "Wide")])

    def test_saving_a_saved_name_replaces_it_in_its_place(self):
        self.layouts.save("Review", {"a": 1})
        self.layouts.save("Wide", {})
        self.assertEqual(self.layouts.existing("REVIEW"), "Review")
        self.layouts.save("review", {"a": 2})
        self.assertEqual(self.layouts.names(), ("review", "Wide"))
        self.assertEqual(self.layouts.get("Review"), {"a": 2})

    def test_get_finds_a_name_ignoring_case_and_gives_a_copy(self):
        self.layouts.save("Review", {"a": [1]})
        got = self.layouts.get(" review")
        got["a"].append(2)
        self.assertEqual(self.layouts.get("Review"), {"a": [1]})
        self.assertIsNone(self.layouts.get("Other"))
        self.assertIsNone(self.layouts.existing("Other"))

    def test_a_saved_layout_is_a_copy_of_what_was_given(self):
        data = {"a": [1]}
        self.layouts.save("Review", data)
        data["a"].append(2)
        self.assertEqual(self.layouts.get("Review"), {"a": [1]})

    def test_save_refuses_empty_and_builtin_names(self):
        for name in ("", "  ", "Standard", "sidebar tabs"):
            with self.subTest(name):
                self.assertIsNotNone(self.layouts.save_problem(name))

                with self.assertRaises(ValueError):
                    self.layouts.save(name, {})

        self.assertEqual(self.layouts.names(), ())
        self.assertEqual(self.changes, [])

    def test_rename_keeps_the_layout_and_its_place(self):
        self.layouts.save("Review", {"a": 1})
        self.layouts.save("Wide", {"b": 2})
        self.layouts.rename("review", " Narrow ")
        self.assertEqual(self.layouts.names(), ("Narrow", "Wide"))
        self.assertEqual(self.layouts.get("Narrow"), {"a": 1})
        self.assertEqual(self.settings.saved_layouts[0], ("Narrow", {"a": 1}))

    def test_rename_may_change_only_the_case(self):
        self.layouts.save("Review", {})
        self.assertIsNone(self.layouts.rename_problem("Review", "REVIEW"))
        self.layouts.rename("Review", "REVIEW")
        self.assertEqual(self.layouts.names(), ("REVIEW",))

    def test_renaming_to_the_same_name_changes_nothing(self):
        self.layouts.save("Review", {})
        self.changes.clear()
        self.layouts.rename("Review", "Review ")
        self.assertEqual(self.changes, [])

    def test_rename_refuses_builtin_empty_taken_and_missing_names(self):
        self.layouts.save("Review", {})
        self.layouts.save("Wide", {})
        self.changes.clear()

        for old, new in (("Review", "Stacked"), ("Review", " "), ("Review", "wide"),
                         ("Gone", "Other")):
            with self.subTest(old=old, new=new):
                self.assertIsNotNone(self.layouts.rename_problem(old, new))

                with self.assertRaises(ValueError):
                    self.layouts.rename(old, new)

        self.assertEqual(self.layouts.names(), ("Review", "Wide"))
        self.assertEqual(self.changes, [])

    def test_delete_finds_the_name_ignoring_case(self):
        self.layouts.save("Review", {})
        self.layouts.save("Wide", {})
        self.layouts.delete("WIDE")
        self.assertEqual(self.layouts.names(), ("Review",))
        self.layouts.delete("Review")
        self.assertEqual(self.settings.saved_layouts, [])

    def test_deleting_a_missing_name_changes_nothing(self):
        self.layouts.save("Review", {})
        self.changes.clear()
        self.layouts.delete("Other")
        self.assertEqual(self.changes, [])
        self.assertEqual(self.layouts.names(), ("Review",))


if __name__ == "__main__":
    unittest.main()
