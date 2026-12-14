import unittest
from unittest import mock

from PySide6.QtWidgets import QWidget

from rzgit.core.remote_branch import RemoteBranch
from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import Selection
from rzgit.git.git_models import Branch, FileStatus
from rzgit.ui.app_actions import AppActions, BranchOp
from rzgit.ui.branch_dialogs import BRING, STASH, BranchDialogs
from tests.support import amend_yes, fake_prompts, qt_app


class BranchDialogsTests(unittest.TestCase):
    """What each branch operation asks, and what it then runs (spec §8)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.real_session = RepoSession()
        self.addCleanup(self.real_session.shutdown)
        self.actions = AppActions(self.real_session, Selection(self.real_session), confirm_amend=amend_yes)
        self.session = mock.Mock(spec=RepoSession)
        self.session.head = "main"
        self.session.status = ()
        self.session.branches = (Branch("main", True, True), Branch("done", False, True),
                                 Branch("wip", False, False))
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.prompts = fake_prompts()
        self.dialogs = BranchDialogs(self.window, self.session, self.actions, self.prompts)

    @property
    def asked(self):
        return self.prompts.asked

    def request(self, op, name, *answers):
        """``answers``: a label (or None) for each ``ask``, a bool for each ``confirm``,
        (name, checked) or None for each ``ask_line``."""
        self.prompts.answers = list(answers)
        self.actions.request_branch(op, name)

    def test_switch_asks_then_switches(self):
        self.request(BranchOp.SWITCH, "done", None)
        self.session.switch_branch.assert_not_called()
        self.request(BranchOp.SWITCH, "done", "Switch")
        self.session.switch_branch.assert_called_once_with("done", stash=False)
        self.assertEqual(self.asked[0].text, "Switch to done?")
        self.assertEqual([b for b, _role in self.asked[0].options["buttons"]], ["Switch"])
        self.assertEqual(self.asked[0].options["default"], "Switch")

    def test_checking_out_a_remote_branch_asks_like_switch(self):
        branch = RemoteBranch("origin", "feature")
        self.prompts.answers = [None, "Switch"]
        self.actions.request_check_out_remote(branch)
        self.session.check_out_remote.assert_not_called()  # cancelled
        self.actions.request_check_out_remote(branch)
        self.session.check_out_remote.assert_called_once_with(branch, stash=False)
        box = self.asked[-1]
        self.assertEqual((box.text, box.info), ("Switch to a new branch feature?",
                                                "It tracks origin/feature."))
        self.session.reset_mock()
        self.session.status = (FileStatus(" ", "M", "a.txt"),)
        self.prompts.answers = [STASH]
        self.actions.request_check_out_remote(branch)
        self.session.check_out_remote.assert_called_once_with(branch, stash=True)
        self.assertTrue(self.asked[-1].info.startswith("It tracks origin/feature.\n\n"
                                                       "You have uncommitted changes"))
        self.assertIn("RZGit: before switching to feature", self.asked[-1].info)

    def test_switching_to_the_current_branch_does_nothing(self):
        self.request(BranchOp.SWITCH, "main", "Switch")
        self.assertEqual(self.asked, [])
        self.session.switch_branch.assert_not_called()

    def test_switch_with_changes_offers_to_stash_them(self):
        self.session.status = (FileStatus("?", "?", "new.txt"), FileStatus(" ", "M", "a.txt"))
        self.request(BranchOp.SWITCH, "done", STASH)
        self.session.switch_branch.assert_called_once_with("done", stash=True)
        info, options = self.asked[0].info, self.asked[0].options
        self.assertEqual(([b for b, _role in options["buttons"]], options["default"]),
                         ([STASH, BRING], STASH))
        self.assertIn("2 changed files", info)
        self.assertIn("RZGit: before switching to done", info)
        self.assertIn("Stashes panel", info)

        self.session.reset_mock()
        self.request(BranchOp.SWITCH, "done", BRING)
        self.session.switch_branch.assert_called_once_with("done", stash=False)
        self.session.reset_mock()
        self.request(BranchOp.SWITCH, "done", None)
        self.session.switch_branch.assert_not_called()

    def test_new_branch(self):
        self.request(BranchOp.NEW, "done", ("topic", True))
        [line] = self.asked
        self.assertEqual((line.kind, line.text), ("ask_line", "New branch from done:"))
        self.assertEqual(line.options["check"], ("Switch to it", True))
        self.assertTrue(line.options["required"])
        self.session.create_branch.assert_called_once_with("topic", "done", switch=True)
        self.request(BranchOp.NEW, "done", None)
        self.session.create_branch.assert_called_once()

    def test_rename(self):
        self.request(BranchOp.RENAME, "main", ("main", False))
        self.assertEqual(self.asked[0].options["text"], "main")  # filled with the old name
        self.assertIsNone(self.asked[0].options["check"])
        self.session.rename_branch.assert_not_called()  # unchanged
        self.request(BranchOp.RENAME, "main", ("trunk", False))
        self.session.rename_branch.assert_called_once_with("main", "trunk")

    def test_deleting_a_merged_branch_asks_once(self):
        self.request(BranchOp.DELETE, "done", True)
        self.session.delete_branch.assert_called_once_with("done")
        [box] = self.asked
        # A confirm: Cancel is the default, Delete destructive.
        self.assertEqual((box.kind, box.options["yes"], box.options["destructive"]),
                         ("confirm", "Delete", True))

    def test_deleting_an_unmerged_branch_asks_again(self):
        self.request(BranchOp.DELETE, "wip", True, False)
        self.session.delete_branch.assert_not_called()
        self.assertEqual(self.asked[1].text, "wip isn't merged into main.")
        self.assertIn("lost", self.asked[1].info)
        self.assertEqual(self.asked[1].options["yes"], "Delete Anyway")
        self.request(BranchOp.DELETE, "wip", True, True)
        self.session.delete_branch.assert_called_once_with("wip", force=True)

    def test_cancelling_delete_deletes_nothing(self):
        self.request(BranchOp.DELETE, "done", False)
        self.assertEqual(len(self.asked), 1)
        self.session.delete_branch.assert_not_called()

    def test_deleting_a_tag_asks_first(self):
        self.prompts.answers = [False, True]
        self.actions.request_delete_tag("v1")
        self.session.delete_tag.assert_not_called()  # cancelled
        self.actions.request_delete_tag("v1")
        self.session.delete_tag.assert_called_once_with("v1")
        box = self.asked[-1]
        self.assertEqual((box.kind, box.title, box.text, box.options["yes"],
                          box.options["destructive"]),
                         ("confirm", "Delete Tag", "Delete tag v1?", "Delete", True))
        self.assertIn("commit it points at stays", box.info)

    def test_merge_and_rebase_ask_and_say_a_conflict_aborts(self):
        self.request(BranchOp.MERGE, "wip", "Merge")
        self.session.merge.assert_called_once_with("wip")
        self.request(BranchOp.REBASE, "wip", True)
        self.session.rebase.assert_called_once_with("wip")
        merge, rebase = self.asked
        self.assertEqual((merge.kind, merge.text), ("ask", "Merge wip into main?"))
        self.assertEqual(merge.options["default"], "Merge")
        self.assertEqual((rebase.kind, rebase.text), ("confirm", "Rebase main onto wip?"))
        self.assertIn("rewrites the commits of main", rebase.info)
        self.assertEqual(rebase.options["yes"], "Rebase")  # Cancel the default

        for box in (merge, rebase):
            self.assertIn("aborted and nothing changes", box.info)

    def test_a_detached_head_is_named_head(self):
        self.session.head = None
        self.request(BranchOp.MERGE, "wip", None)
        self.assertEqual(self.asked[0].text, "Merge wip into HEAD?")
