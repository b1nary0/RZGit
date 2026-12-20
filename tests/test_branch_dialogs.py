import unittest
from unittest import mock

from PySide6.QtWidgets import QWidget

from rzgit.core.remote_branch import RemoteBranch
from rzgit.core.repo_session import RepoSession
from rzgit.core.selection import Selection
from rzgit.git.git_models import Branch, FileStatus, Ref, SwitchCheck
from rzgit.ui.app_actions import AppActions, BranchOp
from rzgit.ui.branch_dialogs import BRING, FILES_LISTED, OPEN_WINDOW, STASH, BranchDialogs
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

    def answer_check(self, check):
        """The session's dry run answers the last ``check_switch`` (RZG-180)."""
        on_checked = self.session.switch_checked.connect.call_args.args[0]
        on_checked(self.session.check_switch.return_value, check)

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
        self.session.check_out_remote.reset_mock()
        self.session.status = (FileStatus(" ", "M", "a.txt"),)
        self.prompts.answers = [STASH]
        self.actions.request_check_out_remote(branch)
        self.session.check_switch.assert_called_once_with("feature", branch.ref)  # its ref
        self.answer_check(SwitchCheck())
        self.session.check_out_remote.assert_called_once_with(branch, stash=True)
        self.assertTrue(self.asked[-1].info.startswith("It tracks origin/feature.\n\n"
                                                       "You have uncommitted changes"))
        self.assertIn("RZGit: before switching to feature", self.asked[-1].info)

    def test_switching_to_the_current_branch_does_nothing(self):
        self.request(BranchOp.SWITCH, "main", "Switch")
        self.assertEqual(self.asked, [])
        self.session.switch_branch.assert_not_called()

    def switch_with_changes(self, check, answer):
        """Switch to ``done`` with two changes; the dry run finds ``check``."""
        self.session.status = (FileStatus("?", "?", "new.txt"), FileStatus(" ", "M", "a.txt"))
        self.request(BranchOp.SWITCH, "done", answer)
        self.assertEqual(self.asked, [])  # nothing asked before git has answered
        self.session.switch_branch.assert_not_called()
        self.session.check_switch.assert_called_once_with("done", "")
        self.answer_check(check)
        return self.asked[-1]

    def test_switch_with_changes_git_can_carry_brings_them_by_default(self):  # RZG-180
        box = self.switch_with_changes(SwitchCheck(), BRING)
        self.session.switch_branch.assert_called_once_with("done", stash=False)
        options = box.options
        self.assertEqual(([b for b, _role in options["buttons"]], options["default"],
                          tuple(options["disabled"])), ([BRING, STASH], BRING, ()))
        self.assertIn("2 changed files", box.info)
        self.assertIn("git can take them to done as they are", box.info)
        self.assertIn("RZGit: before switching to done", box.info)
        self.assertIn("Stashes panel", box.info)

    def test_safe_switch_can_still_stash(self):
        self.switch_with_changes(SwitchCheck(), STASH)
        self.session.switch_branch.assert_called_once_with("done", stash=True)

    def test_switch_git_would_refuse_lists_the_files_and_stashes_by_default(self):  # RZG-180
        check = SwitchCheck(blocked=True, tracked=("a.txt",), untracked=("new.txt",))
        box = self.switch_with_changes(check, STASH)
        self.session.switch_branch.assert_called_once_with("done", stash=True)
        options = box.options
        self.assertEqual(([b for b, _role in options["buttons"]], options["default"],
                          tuple(options["disabled"])), ([STASH, BRING], STASH, (BRING,)))
        self.assertIn("git can't take them to done", box.info)
        self.assertIn("\n\na.txt\nnew.txt (new file)\n\n", box.info)
        self.assertIn(f"{BRING} isn't possible", box.info)

    def test_a_long_list_of_files_in_the_way_is_cut_short(self):
        paths = tuple(f"f{n}.txt" for n in range(FILES_LISTED + 3))
        box = self.switch_with_changes(SwitchCheck(blocked=True, tracked=paths), None)
        self.assertIn(f"f{FILES_LISTED - 1}.txt\n…and 3 more", box.info)
        self.assertNotIn(f"f{FILES_LISTED}.txt", box.info)

    def test_cancelling_after_the_check_switches_nothing(self):
        self.switch_with_changes(SwitchCheck(), None)
        self.session.switch_branch.assert_not_called()

    def test_a_failed_check_asks_nothing(self):
        self.session.status = (FileStatus(" ", "M", "a.txt"),)
        self.request(BranchOp.SWITCH, "done", BRING)
        on_finished = self.session.command_finished.connect.call_args.args[0]
        on_finished(self.session.check_switch.return_value, False)  # its error is shown
        self.answer_check(SwitchCheck())  # never comes after a failure; ignored if it did
        self.assertEqual(self.asked, [])
        self.session.switch_branch.assert_not_called()

    def test_another_window_s_check_is_not_this_one_s(self):
        on_checked = self.session.switch_checked.connect.call_args.args[0]
        on_checked(object(), SwitchCheck())
        self.assertEqual(self.asked, [])

    def test_a_branch_checked_out_in_another_worktree_offers_its_window(self):  # RZG-180
        self.session.branches += (Branch("lane", False, worktree="/work/lane"),)
        self.session.status = (FileStatus(" ", "M", "a.txt"),)

        with mock.patch.object(self.actions, "request_open_worktree") as open_worktree:
            self.request(BranchOp.SWITCH, "lane", None)
            open_worktree.assert_not_called()
            self.request(BranchOp.SWITCH, "lane", OPEN_WINDOW)
            open_worktree.assert_called_once_with("/work/lane")

        box = self.asked[-1]
        self.assertEqual(box.text, "lane is checked out in another worktree.")
        self.assertIn("/work/lane", box.info)
        self.assertEqual(([b for b, _role in box.options["buttons"]], box.options["default"]),
                         ([OPEN_WINDOW], OPEN_WINDOW))
        self.session.check_switch.assert_not_called()  # no dry run, no stash, no switch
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
        self.session.delete_branch.assert_called_once_with("done", remote=None)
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
        self.session.delete_branch.assert_called_once_with("wip", force=True, remote=None)

    # ---- the remote copy (RZG-181) ------------------------------------------------

    def tracked(self, name="feature", merged=True, ahead=0, default=""):
        """A local branch ``name`` tracking origin/``name`` (``ahead``: None when gone);
        ``default``: origin/HEAD's target branch."""
        self.session.remotes = ("origin",)
        self.session.branches = (Branch("main", True, True),
                                 Branch(name, False, merged, upstream=f"origin/{name}",
                                        ahead=ahead, behind=0, remote="origin"))
        self.session.refs = (
            (Ref("refs/remotes/origin/HEAD", "c", f"refs/remotes/origin/{default}"),)
            if default else ())

    def test_a_branch_with_an_upstream_offers_its_remote_copy_unticked(self):
        self.tracked()
        self.request(BranchOp.DELETE, "feature", (True, False))
        [box] = self.asked
        self.assertEqual((box.kind, box.text, box.options["yes"], box.options["check"]),
                         ("confirm_checked", "Delete branch feature?", "Delete",
                          "Also delete origin/feature on origin"))
        self.session.delete_branch.assert_called_once_with("feature", remote=None)

    def test_ticked_the_remote_copy_goes_too(self):
        self.tracked()
        self.request(BranchOp.DELETE, "feature", (True, True))
        self.session.delete_branch.assert_called_once_with(
            "feature", remote=RemoteBranch("origin", "feature"))

    def test_ticked_then_cancelled_deletes_nothing(self):
        self.tracked()
        self.request(BranchOp.DELETE, "feature", (False, True))
        self.session.delete_branch.assert_not_called()

    def test_an_upstream_that_is_gone_is_named_and_not_offered(self):
        self.tracked(ahead=None)
        self.request(BranchOp.DELETE, "feature", True)
        [box] = self.asked
        self.assertEqual(box.kind, "confirm")
        self.assertEqual(box.info, "Its upstream origin/feature is already gone from origin.")
        self.session.delete_branch.assert_called_once_with("feature", remote=None)

    def test_the_remotes_default_branch_is_never_offered(self):
        self.tracked("trunk", default="trunk")
        self.request(BranchOp.DELETE, "trunk", True)
        [box] = self.asked
        self.assertEqual(box.kind, "confirm")
        self.assertEqual(box.info, "origin/trunk stays: it's origin's default branch.")

    def test_a_branch_without_an_upstream_or_on_a_local_one_is_asked_as_before(self):
        self.session.branches += (Branch("local", False, True, upstream="main", ahead=0,
                                         remote="."),)
        self.session.remotes = ("origin",)
        self.request(BranchOp.DELETE, "local", True)
        self.request(BranchOp.DELETE, "done", True)
        self.assertEqual([(a.kind, a.info) for a in self.asked],
                         [("confirm", ""), ("confirm", "")])

    def test_unmerged_says_where_its_commits_are(self):
        cases = [  # ahead, ticked, what the second box says
            (0, False, "Its commits that aren't in main are still on origin/feature."),
            (0, True, "Its commits that aren't in main will be lost, here and on origin."),
            (2, False, "Its commits that aren't in main will be lost."),
        ]

        for ahead, ticked, said in cases:
            with self.subTest(ahead=ahead, ticked=ticked):
                self.prompts.asked.clear()
                self.session.delete_branch.reset_mock()
                self.tracked(merged=False, ahead=ahead)
                self.request(BranchOp.DELETE, "feature", (True, ticked), True)
                self.assertEqual(self.asked[1].info, f"{said} Delete it anyway?")
                self.session.delete_branch.assert_called_once_with(
                    "feature", force=True,
                    remote=RemoteBranch("origin", "feature") if ticked else None)

    def test_delete_from_the_remote_asks_first_and_names_the_branches_tracking_it(self):
        self.tracked()
        branch = RemoteBranch("origin", "feature")
        self.prompts.answers = [False, True]
        self.actions.request_delete_remote(branch)
        self.session.delete_remote_branch.assert_not_called()
        self.actions.request_delete_remote(branch)
        self.session.delete_remote_branch.assert_called_once_with(branch)
        box = self.asked[-1]
        self.assertEqual((box.kind, box.title, box.text, box.options["yes"]),
                         ("confirm", "Delete Remote Branch", "Delete feature from origin?",
                          "Delete from origin"))
        self.assertEqual(box.info, "It goes for everyone who uses origin. "
                                   "feature tracks it and stays here.")
        self.actions.request_delete_remote(RemoteBranch("origin", "other"))
        self.assertEqual(self.asked[-1].info, "It goes for everyone who uses origin.")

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
