import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtGui import QKeySequence

from rzgit.core.network_worker import NetworkCommand, NetworkKind
from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import FileSelection, FileSource, Selection
from rzgit.git.git_models import HistoryOrder
from rzgit.core.app_settings import AppSettings
from rzgit.ui.app_actions import AppActions, BranchOp, HunkHeaders, ViewToggles, WorktreeOp
from rzgit.ui.theme.theme_manager import ThemeMode
from tests.support import SignalRecorder, amend_yes, commit_file, git, make_repo, qt_app, wait_idle

W, I = FileSource.WORKTREE, FileSource.INDEX


class AppActionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(Path(self._tmp.name) / "repo")
        self.session = RepoSession()
        self.selection = Selection(self.session)
        self.actions = AppActions(self.session, self.selection, confirm_amend=amend_yes)

    def tearDown(self):
        self.session.shutdown()
        self._tmp.cleanup()

    def test_no_differences_until_a_diff_panel_says_so(self):
        """RZG-106: a window with no Diff panel showing a diff has none to step to."""
        steps = (self.actions.previous_difference, self.actions.next_difference)
        self.assertEqual([a.isEnabled() for a in steps], [False, False])
        self.actions.set_differences(False, True)
        self.assertEqual([a.isEnabled() for a in steps], [False, True])
        self.actions.clear_differences()
        self.assertEqual([a.isEnabled() for a in steps], [False, False])

    def enabled(self):
        a = self.actions
        return {name for name in ("stage", "unstage", "discard", "stage_all", "unstage_all")
                if getattr(a, name).isEnabled()}

    def test_a_commit_updates_the_states_once(self):
        # RZG-149: HEAD, the branches, history and status change in one job_applied; the
        # count's job after it changes nothing the states follow.
        commit_file(self.repo, "a.txt", "1", "first")
        self.session.open(self.repo)
        wait_idle(self.session)

        with mock.patch.object(self.actions, "_update_enabled",
                               wraps=self.actions._update_enabled) as update:
            commit_file(self.repo, "a.txt", "2", "second")
            self.session.refresh()
            wait_idle(self.session)

        self.assertEqual(update.call_count, 1)

    def test_topological_order_sets_the_sessions_order(self):
        action = self.actions.topo_order
        self.assertTrue(action.isCheckable())
        self.assertFalse(action.isChecked())
        action.setChecked(True)
        self.assertIs(self.session.history_order, HistoryOrder.TOPO)
        action.setChecked(False)
        self.assertIs(self.session.history_order, HistoryOrder.DATE)

    def test_fetch_needs_a_remote_and_cancels_while_running(self):
        fetch = self.actions.fetch
        self.assertFalse(fetch.isEnabled())  # no repository
        commit_file(self.repo, "a.txt", "1", "first")
        self.session.open(self.repo)
        wait_idle(self.session)
        self.assertFalse(fetch.isEnabled())  # no remote
        git(self.repo, "remote", "add", "origin", str(self.repo))
        self.session.refresh()
        wait_idle(self.session)
        self.assertTrue(fetch.isEnabled())
        self.assertEqual((fetch.text(), fetch.toolTip()), ("&Fetch", "Fetch every remote"))
        command = NetworkCommand(NetworkKind.FETCH)

        with mock.patch.object(self.session, "fetch") as start, \
                mock.patch.object(self.session, "cancel_network") as cancel:
            fetch.trigger()
            start.assert_called_once_with()

            with mock.patch.object(type(self.session), "network", command):
                self.session.network_changed.emit(command)
                self.assertEqual((fetch.text(), fetch.toolTip()),
                                 ("Fetching…", "Fetching… Click to cancel"))
                self.assertTrue(fetch.isEnabled())
                fetch.trigger()
                cancel.assert_called_once_with()
                start.assert_called_once_with()  # not again

            self.session.network_changed.emit(None)

        self.assertEqual(fetch.text(), "&Fetch")

    def test_theme_modes_are_one_of_three(self):
        modes = self.actions.theme_modes
        self.assertEqual([a.text() for a in modes.values()], ["&System", "&Light", "&Dark"])
        self.assertTrue(all(a.isCheckable() for a in modes.values()))
        modes[ThemeMode.DARK].trigger()
        modes[ThemeMode.SYSTEM].trigger()
        self.assertEqual([m for m, a in modes.items() if a.isChecked()], [ThemeMode.SYSTEM])

    def test_colour_blind_is_checkable_and_off(self):
        action = self.actions.colour_blind
        self.assertEqual(action.text(), "Colour-blind &Friendly Colours")
        self.assertTrue(action.isCheckable())
        self.assertFalse(action.isChecked())

    def test_refresh_enabled_only_with_a_repo(self):
        self.assertFalse(self.actions.refresh.isEnabled())
        self.session.open(self.repo)
        wait_idle(self.session)
        self.assertTrue(self.actions.refresh.isEnabled())

    def test_new_worktree_needs_a_repo_and_asks_with_no_branch(self):
        seen = SignalRecorder(self.actions, "worktree_requested")
        self.assertFalse(self.actions.new_worktree.isEnabled())
        self.assertEqual(self.actions.new_worktree.text(), "New Wor&ktree…")
        self.assertTrue(self.actions.new_worktree.shortcut().isEmpty())  # no shortcuts
        commit_file(self.repo, "a.txt", "1", "first")
        self.session.open(self.repo)
        wait_idle(self.session)
        self.assertTrue(self.actions.new_worktree.isEnabled())
        self.actions.new_worktree.trigger()
        self.actions.request_worktree(WorktreeOp.REMOVE, "/x/wt")
        self.assertEqual(seen.args(),
                         [(WorktreeOp.NEW, ""), (WorktreeOp.REMOVE, "/x/wt")])

    def test_worktrees_needs_a_repo_and_opening_a_worktree_is_asked_for(self):
        self.assertFalse(self.actions.worktrees.isEnabled())
        self.session.open(self.repo)
        wait_idle(self.session)
        self.assertTrue(self.actions.worktrees.isEnabled())
        asked = []
        self.actions.open_worktree_requested.connect(asked.append)
        self.actions.request_open_worktree("/x/feature")
        self.assertEqual(asked, ["/x/feature"])
        here = []
        self.actions.open_worktree_here_requested.connect(here.append)
        self.actions.request_open_worktree_here("/x/other")
        self.assertEqual((asked, here), (["/x/feature"], ["/x/other"]))

    def test_enabled_state_matches_a_session_opened_earlier(self):
        self.session.open(self.repo)
        wait_idle(self.session)
        actions = AppActions(self.session, self.selection, confirm_amend=amend_yes)
        self.assertTrue(actions.refresh.isEnabled())

    def test_refresh_refreshes_everything(self):
        self.session.open(self.repo)
        wait_idle(self.session)

        with mock.patch.object(self.session, "refresh") as refresh:
            self.actions.refresh.trigger()

        refresh.assert_called_once_with()

    def test_open_and_quit_are_always_enabled(self):
        self.assertTrue(self.actions.open_repo.isEnabled())
        self.assertTrue(self.actions.open_repo_new_window.isEnabled())

    def test_open_in_new_window_is_ctrl_shift_o(self):
        self.assertEqual(self.actions.open_repo_new_window.shortcut(),
                         QKeySequence("Ctrl+Shift+O"))
        self.assertTrue(self.actions.quit.isEnabled())

    def test_shortcuts_are_the_platform_standard_keys(self):
        # The platform decides the keys (offscreen Qt has no Quit key; KDE uses Ctrl+Q).
        expected = {
            self.actions.open_repo: QKeySequence.StandardKey.Open,
            self.actions.refresh: QKeySequence.StandardKey.Refresh,
            self.actions.quit: QKeySequence.StandardKey.Quit,
        }

        for action, key in expected.items():
            with self.subTest(action.text()):
                self.assertEqual(action.shortcuts(), QKeySequence.keyBindings(key))

    # ---- staging ---------------------------------------------------------

    def test_staging_actions_follow_the_selection_and_the_status(self):
        self.assertEqual(self.enabled(), set())
        commit_file(self.repo, "a.txt", "1", "first")
        (self.repo / "a.txt").write_text("2")
        (self.repo / "b.txt").write_text("new")
        git(self.repo, "add", "b.txt")
        self.session.open(self.repo)
        wait_idle(self.session)
        self.assertEqual(self.enabled(), {"stage_all", "unstage_all"})
        self.selection.files = (FileSelection("a.txt", W),)
        self.assertEqual(self.enabled(), {"stage", "discard", "stage_all", "unstage_all"})
        self.selection.files = (FileSelection("b.txt", I),)
        self.assertEqual(self.enabled(), {"unstage", "stage_all", "unstage_all"})

    def test_stage_and_unstage_act_on_the_selected_rows_of_their_kind(self):
        self.selection.files = (FileSelection("a", W), FileSelection("b", I), FileSelection("c", W))

        with mock.patch.object(self.session, "stage") as stage, \
                mock.patch.object(self.session, "unstage") as unstage:
            self.actions.stage.trigger()
            self.actions.unstage.trigger()

        stage.assert_called_once_with(("a", "c"))
        unstage.assert_called_once_with(("b",))

    def test_discard_is_left_to_the_window(self):
        self.selection.files = (FileSelection("a", W),)

        with mock.patch.object(self.session, "discard") as discard:
            self.actions.discard.trigger()

        discard.assert_not_called()

    def test_staging_shortcuts(self):
        keys = {"stage": "Ctrl+S", "unstage": "Ctrl+U", "discard": "Ctrl+Backspace",
                "stage_all": "Ctrl+Shift+S", "unstage_all": "Ctrl+Shift+U"}

        for name, key in keys.items():
            with self.subTest(name):
                self.assertEqual(getattr(self.actions, name).shortcut(), QKeySequence(key))


    def test_commit_needs_a_repo_something_staged_and_a_ready_message(self):
        commit = self.actions.commit
        self.actions.set_commit_ready(True)
        self.assertFalse(commit.isEnabled())  # no repo
        commit_file(self.repo, "a.txt", "1", "first")
        self.session.open(self.repo)
        wait_idle(self.session)
        self.assertFalse(commit.isEnabled())  # nothing staged
        (self.repo / "a.txt").write_text("2")
        git(self.repo, "add", "a.txt")
        self.session.refresh()
        wait_idle(self.session)
        self.assertTrue(commit.isEnabled())
        self.actions.set_commit_ready(False)
        self.assertFalse(commit.isEnabled())

    def test_commit_shortcut_is_ctrl_enter(self):
        self.assertEqual(self.actions.commit.shortcuts(),
                         [QKeySequence("Ctrl+Return"), QKeySequence("Ctrl+Enter")])

    def test_request_branch_sends_branch_requested(self):
        seen = SignalRecorder(self.actions, "branch_requested")
        self.actions.request_branch(BranchOp.MERGE, "feature")
        self.assertEqual(seen.args(), [(BranchOp.MERGE, "feature")])


    # ---- Amend Last Commit (spec §8) --------------------------------------

    def open_with_commit(self):
        commit_file(self.repo, "a.txt", "1", "first")
        self.session.open(self.repo)
        wait_idle(self.session)

    def test_amend_is_enabled_only_with_commits(self):
        self.assertFalse(self.actions.amend.isEnabled())
        self.session.open(self.repo)
        wait_idle(self.session)
        self.assertFalse(self.actions.amend.isEnabled())  # no commits yet
        commit_file(self.repo, "a.txt", "1", "first")
        self.session.refresh()
        wait_idle(self.session)
        self.assertTrue(self.actions.amend.isEnabled())

    def test_amend_lets_commit_run_with_nothing_staged(self):
        self.open_with_commit()
        self.actions.set_commit_ready(True)
        self.assertFalse(self.actions.commit.isEnabled())
        self.actions.amend.setChecked(True)
        self.assertTrue(self.actions.commit.isEnabled())
        self.actions.amend.setChecked(False)
        self.assertFalse(self.actions.commit.isEnabled())

    def test_amend_turns_off_when_head_moves_but_not_on_a_refresh(self):
        self.open_with_commit()
        self.actions.amend.setChecked(True)
        self.session.refresh()
        wait_idle(self.session)
        self.assertTrue(self.actions.amend.isChecked())
        commit_file(self.repo, "b.txt", "1", "second")
        self.session.refresh()
        wait_idle(self.session)
        self.assertFalse(self.actions.amend.isChecked())

    def test_amend_turns_off_when_the_repository_changes(self):
        self.open_with_commit()
        self.actions.amend.setChecked(True)
        self.session.open(self.repo)
        self.assertFalse(self.actions.amend.isChecked())

    def test_confirm_amend_asks_the_confirmer_it_was_given(self):
        from PySide6.QtWidgets import QWidget
        from rzgit.git.git_models import LastCommit
        last, parent, seen = LastCommit("abc", "m", True), QWidget(), []
        self.addCleanup(parent.deleteLater)
        actions = AppActions(self.session, self.selection,
                             confirm_amend=lambda l, p: seen.append((l, p)) or False)
        self.addCleanup(actions.deleteLater)
        self.assertFalse(actions.confirm_amend(last, parent))
        self.assertEqual(seen, [(last, parent)])

    def test_the_amend_confirmer_is_required(self):
        """No silent default that amends a pushed commit without asking (ARCH-12)."""
        with self.assertRaises(TypeError):
            AppActions(self.session, self.selection)  # type: ignore[call-arg]


class ViewTogglesTests(unittest.TestCase):
    """The diff and file view toggles as one value (spec §8.1, RZG-128)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def test_read_from_and_applied_to_actions(self):
        session = RepoSession()
        self.addCleanup(session.shutdown)
        actions = AppActions(session, Selection(session), confirm_amend=amend_yes)
        self.assertEqual(ViewToggles.of(actions), ViewToggles())  # the defaults
        toggles = ViewToggles(True, True, HunkHeaders.FULL, False)
        toggles.apply(actions)
        self.assertEqual(ViewToggles.of(actions), toggles)
        self.assertIs(actions.hunk_headers_mode(), HunkHeaders.FULL)

    def test_loaded_and_saved_with_the_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = AppSettings(Path(tmp) / "settings.ini")
            self.assertEqual(ViewToggles.load(settings), ViewToggles())
            toggles = ViewToggles(True, False, HunkHeaders.OFF, False)
            toggles.save(settings)
            self.assertEqual(ViewToggles.load(AppSettings(Path(tmp) / "settings.ini")), toggles)
