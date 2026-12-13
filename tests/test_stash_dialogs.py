import unittest
from datetime import datetime, timezone
from unittest import mock

from PySide6.QtWidgets import QWidget

from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import Selection
from rzgit.git.git_models import Stash
from rzgit.ui.app_actions import AppActions, StashOp
from rzgit.ui.stash_dialogs import DROP, UNTRACKED, StashDialogs
from tests.support import amend_yes, fake_prompts, qt_app

STASH = Stash("a" * 40, "Test User", datetime(2026, 11, 16, tzinfo=timezone.utc), "wip",
              1, "main", "wip", True)


class StashDialogsTests(unittest.TestCase):
    """What each stash operation asks, and what it then runs (RZG-36, spec §8)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.real_session = RepoSession()
        self.addCleanup(self.real_session.shutdown)
        self.actions = AppActions(self.real_session, Selection(self.real_session), confirm_amend=amend_yes)
        self.session = mock.Mock(spec=RepoSession)
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.prompts = fake_prompts()
        self.dialogs = StashDialogs(self.window, self.session, self.actions, self.prompts)

    def test_apply_and_pop_run_at_once_by_sha(self):
        self.actions.request_stash(StashOp.APPLY, STASH)
        self.session.apply_stash.assert_called_once_with(STASH.sha, pop=False)
        self.session.reset_mock()
        self.actions.request_stash(StashOp.POP, STASH)
        self.session.apply_stash.assert_called_once_with(STASH.sha, pop=True)
        self.assertEqual(self.prompts.asked, [])

    def test_drop_asks_first_and_says_it_can_t_be_undone(self):
        self.actions.request_stash(StashOp.DROP, STASH)
        self.session.drop_stash.assert_not_called()
        [box] = self.prompts.asked
        # A confirm: Cancel is the default, Drop destructive.
        self.assertEqual((box.kind, box.title, box.options["yes"], box.options["destructive"]),
                         ("confirm", "Drop Stash", DROP, True))
        self.assertIn("“wip”", box.text)
        self.assertIn("stash@{1}, made on main", box.info)
        self.assertIn("can't be undone", box.info)
        self.prompts.answers = [True]
        self.actions.request_stash(StashOp.DROP, STASH)
        self.session.drop_stash.assert_called_once_with(STASH.sha)

    def test_stash_changes_asks_for_the_message(self):
        self.actions.stash_changes.setEnabled(True)
        self.actions.stash_changes.trigger()
        self.session.stash_changes.assert_not_called()
        [box] = self.prompts.asked
        # The message is optional; untracked files are included by default.
        self.assertEqual((box.kind, box.title, box.options["check"], box.options["ok"],
                          box.options["required"]),
                         ("ask_line", "Stash Changes", (UNTRACKED, True), "Stash", False))
        self.prompts.answers = [("half done", False)]
        self.actions.stash_changes.trigger()
        self.session.stash_changes.assert_called_once_with("half done", False)
