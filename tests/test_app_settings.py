import stat
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from PySide6.QtCore import QByteArray, QCoreApplication, QSettings

from rzgit.core.app_settings import AppSettings
from tests.support import not_on_windows, qt_app


class AppSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "settings.ini"
        self.settings = AppSettings(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def reopen(self):
        self.settings.sync()
        return AppSettings(self.path)

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def test_the_same_value_isnt_written_again(self):
        """RZG-166: each window activation sets the last repository."""
        store = self.settings._settings
        self.settings.last_repo = "/repos/one"

        with mock.patch.object(store, "setValue") as set_value:
            self.settings.last_repo = "/repos/one"

        set_value.assert_not_called()
        self.settings.last_repo = "/repos/two"
        self.assertEqual(self.reopen().last_repo, str(Path("/repos/two").resolve()))
        self.settings.last_repo = None
        self.assertIsNone(self.reopen().last_repo)

        with mock.patch.object(store, "remove") as remove:
            self.settings.last_repo = None  # gone already: nothing to remove

        remove.assert_not_called()

    @not_on_windows("it has no such modes")
    def test_only_the_user_reads_a_new_settings_file(self):
        path = Path(self._tmp.name) / "new" / "settings.ini"
        settings = AppSettings(path)
        self.assertEqual((self.mode(path.parent), self.mode(path)), (0o700, 0o600))
        settings.last_repo = "/repos/one"
        settings.sync()  # QSettings replaces the file: the mode stays
        self.assertEqual(self.mode(path), 0o600)
        self.assertEqual(AppSettings(path).last_repo, str(Path("/repos/one").resolve()))

    @not_on_windows("it has no such modes")
    def test_an_existing_settings_file_is_made_private(self):
        folder = Path(self._tmp.name) / "old"
        folder.mkdir(mode=0o755)
        path = folder / "settings.ini"
        path.write_text("[recent]\nkept=1\n")
        path.chmod(0o644)
        settings = AppSettings(path)
        self.assertEqual((self.mode(folder), self.mode(path)), (0o700, 0o600))
        self.assertEqual(settings._settings.value("recent/kept"), "1")

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_on_windows_the_users_settings_are_a_file_not_the_registry(self):
        fmt, scope = QSettings.Format.IniFormat, QSettings.Scope.UserScope
        real = Path(QSettings(fmt, scope, "RZGit", "RZGit").fileName()).parents[1]
        QSettings.setPath(fmt, scope, self._tmp.name)
        self.addCleanup(QSettings.setPath, fmt, scope, str(real))
        app = QCoreApplication.instance()

        for get, set_ in ((app.organizationName, app.setOrganizationName),
                          (app.applicationName, app.setApplicationName)):
            self.addCleanup(set_, get())
            set_("RZGit")

        settings = AppSettings()
        settings.last_repo = "/repos/one"
        settings.sync()
        self.assertTrue((Path(self._tmp.name) / "RZGit" / "RZGit.ini").is_file())

    def test_settings_that_cant_be_made_private_still_open(self):
        folder = Path(self._tmp.name) / "a-file"
        folder.write_text("")  # its "folder" can't be made

        with self.assertLogs("rzgit.core.app_settings", "WARNING"):
            settings = AppSettings(folder / "settings.ini")

        self.assertIsNone(settings.last_repo)

    def test_empty_by_default(self):
        self.assertIsNone(self.settings.last_repo)
        self.assertIsNone(self.settings.layout)
        self.assertIsNone(self.settings.window_geometry)

    def test_values_survive_a_reopen(self):
        layout = {"version": 3, "arrangement": "sidebar_left", "areas": {}, "hidden": {}}
        self.settings.last_repo = "/repos/one"
        self.settings.layout = layout
        self.settings.window_geometry = QByteArray(b"\x01\x02geometry")
        again = self.reopen()
        self.assertEqual(again.last_repo, str(Path("/repos/one").resolve()))
        self.assertEqual(again.layout, layout)
        self.assertEqual(bytes(again.window_geometry), b"\x01\x02geometry")
        self.assertTrue(self.path.exists())  # really the given file

    def test_last_repo_is_saved_as_its_canonical_path(self):
        real = Path(self._tmp.name).resolve() / "repo"
        real.mkdir()
        (real.parent / "link").symlink_to(real)
        self.settings.last_repo = real.parent / "link"
        self.assertEqual(self.reopen().last_repo, str(real))
        self.settings.last_repo = None
        self.assertIsNone(self.reopen().last_repo)

    def test_side_by_side_diff_defaults_to_off_and_survives_a_reopen(self):
        self.assertFalse(self.settings.side_by_side_diff)
        self.settings.side_by_side_diff = True
        self.assertTrue(self.reopen().side_by_side_diff)

    def test_whole_file_diff_defaults_to_off_and_survives_a_reopen(self):
        self.assertFalse(self.settings.whole_file_diff)
        self.settings.whole_file_diff = True
        self.assertTrue(self.reopen().whole_file_diff)

    def test_hunk_headers_default_to_slim_and_survive_a_reopen(self):
        self.assertEqual(self.settings.hunk_headers, "slim")
        self.settings.hunk_headers = "off"
        self.assertEqual(self.reopen().hunk_headers, "off")
        self.settings.hunk_headers = "bogus"
        self.assertEqual(self.reopen().hunk_headers, "slim")

    def test_topo_order_defaults_to_off_and_survives_a_reopen(self):
        self.assertFalse(self.settings.topo_order)
        self.settings.topo_order = True
        self.assertTrue(self.reopen().topo_order)

    def test_file_tree_defaults_to_on_and_survives_a_reopen(self):
        self.assertTrue(self.settings.file_tree)
        self.settings.file_tree = False
        self.assertFalse(self.reopen().file_tree)

    def test_none_removes_a_value(self):
        self.settings.last_repo = "/repos/one"
        self.settings.layout = {"version": 3}
        self.settings.last_repo = None
        self.settings.layout = None
        again = self.reopen()
        self.assertIsNone(again.last_repo)
        self.assertIsNone(again.layout)

    def test_an_empty_json_value_removes_its_key(self):
        """Nothing saved, rather than "[]" or "{}": the file holds only what was chosen."""
        s = self.settings
        s.saved_layouts, s.column_prefs, s.sort_prefs = [("A", {"version": 3})], {"x": {}}, {"x": {}}
        s.recent_repos, s.save_folders, s.trusted_repos = [{"root": "/r"}], {"k": "/f"}, ["/r"]
        s.saved_layouts, s.column_prefs, s.sort_prefs = [], {}, {}
        s.recent_repos, s.save_folders, s.trusted_repos = [], {}, []
        self.assertEqual(s._settings.allKeys(), [])

    def test_corrupt_layout_is_ignored_with_a_warning(self):
        self.path.write_text('[General]\nlayout="{not json"\n')

        with self.assertLogs("rzgit.core.app_settings", "WARNING"):
            self.assertIsNone(AppSettings(self.path).layout)

    def test_layout_that_is_not_an_object_is_ignored(self):
        self.settings._settings.setValue("layout", "[1, 2]")
        self.assertIsNone(self.settings.layout)

    def test_drafts_are_not_settings(self):
        """Drafts are files of their own, kept by CommitDrafts (spec §6.3)."""
        self.assertFalse(hasattr(AppSettings, "commit_drafts"))

    def test_column_prefs_survive_a_reopen(self):
        self.assertEqual(self.settings.column_prefs, {})
        self.settings.column_prefs = {"stash": {"hidden": ["Age"]}}
        self.assertEqual(self.reopen().column_prefs, {"stash": {"hidden": ["Age"]}})
        self.settings.column_prefs = {}
        self.assertEqual(self.reopen().column_prefs, {})

    def test_column_prefs_that_are_not_valid_are_ignored(self):
        self.settings._settings.setValue("columns/prefs", "{not json")

        with self.assertLogs("rzgit.core.app_settings", "WARNING"):
            self.assertEqual(self.settings.column_prefs, {})

        self.settings._settings.setValue("columns/prefs", "[1, 2]")
        self.assertEqual(self.settings.column_prefs, {})

    def test_sort_prefs_survive_a_reopen(self):
        """RZG-43: each panel's sort order, as SortPrefs writes it."""
        self.assertEqual(self.settings.sort_prefs, {})
        self.settings.sort_prefs = {"stash": {"by": "branch", "reversed": True}}
        self.assertEqual(self.reopen().sort_prefs, {"stash": {"by": "branch", "reversed": True}})
        self.settings.sort_prefs = {}
        self.assertEqual(self.reopen().sort_prefs, {})

    def test_sort_prefs_that_are_not_valid_are_ignored(self):
        self.settings._settings.setValue("sort/prefs", "{not json")

        with self.assertLogs("rzgit.core.app_settings", "WARNING"):
            self.assertEqual(self.settings.sort_prefs, {})

        self.settings._settings.setValue("sort/prefs", "[1, 2]")
        self.assertEqual(self.settings.sort_prefs, {})

    def test_recent_repos_survive_a_reopen(self):
        """RZG-87: the recently opened worktrees, as RecentRepos writes them."""
        self.assertEqual(self.settings.recent_repos, [])
        entries = [{"root": "/a", "main": "/a", "opened": 1.5}]
        self.settings.recent_repos = entries
        self.assertEqual(self.reopen().recent_repos, entries)
        self.settings.recent_repos = []
        self.assertEqual(self.reopen().recent_repos, [])

    def test_recent_repos_that_are_not_valid_are_ignored(self):
        self.settings._settings.setValue("recent/repos", "{not json")

        with self.assertLogs("rzgit.core.app_settings", "WARNING"):
            self.assertEqual(self.settings.recent_repos, [])

        self.settings._settings.setValue("recent/repos", '{"a": 1}')
        self.assertEqual(self.settings.recent_repos, [])

    def test_layout_preset_survives_a_reopen(self):
        self.assertIsNone(self.settings.layout_preset)
        self.settings.layout_preset = "Standard"
        self.assertEqual(self.reopen().layout_preset, "Standard")
        self.settings.layout_preset = None
        self.assertIsNone(self.reopen().layout_preset)

    def test_saved_layouts_survive_a_reopen_in_order(self):
        self.assertEqual(self.settings.saved_layouts, [])
        layouts = [("Wide Diff", {"version": 3, "areas": {}}), ("Review", {"version": 3})]
        self.settings.saved_layouts = layouts
        self.assertEqual(self.reopen().saved_layouts, layouts)
        self.settings.saved_layouts = []
        self.assertEqual(self.reopen().saved_layouts, [])

    def test_saved_layouts_that_are_not_valid_are_dropped_with_a_warning(self):
        self.settings._settings.setValue("layouts/saved", "[not json")

        with self.assertLogs("rzgit.core.app_settings", "WARNING"):
            self.assertEqual(self.settings.saved_layouts, [])

        self.settings._settings.setValue("layouts/saved", '{"name": "x"}')

        with self.assertLogs("rzgit.core.app_settings", "WARNING"):
            self.assertEqual(self.settings.saved_layouts, [])

        self.settings._settings.setValue(
            "layouts/saved",
            '[{"name": "ok", "layout": {}}, {"name": "", "layout": {}}, '
            '{"name": "x", "layout": [1]}, 3, {"layout": {}}]')

        with self.assertLogs("rzgit.core.app_settings", "WARNING") as logs:
            self.assertEqual(self.settings.saved_layouts, [("ok", {})])

        self.assertEqual(len(logs.records), 4)
