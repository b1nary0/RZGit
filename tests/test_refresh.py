"""What each command reloads: one table (spec §4.1, RZG-137)."""

import unittest

from rzgit.core.git_commands import CommandKind, GitCommand
from rzgit.core.refresh import EMPTY, PARTS, RELOADS, RESET, Refresh, reloads


class ReloadsTests(unittest.TestCase):
    def test_every_command_kind_has_an_entry(self):
        self.assertEqual(set(RELOADS), set(CommandKind))

    def test_new_branch_reloads_what_switch_does_only_when_it_switches(self):
        plain = GitCommand(CommandKind.CREATE_BRANCH, branch="main", new_name="x")
        switching = GitCommand(CommandKind.CREATE_BRANCH, branch="main", new_name="x", switch=True)
        self.assertEqual(reloads(plain), Refresh.BRANCHES)
        self.assertEqual(reloads(switching), reloads(GitCommand(CommandKind.SWITCH, branch="x")))

    def test_what_a_few_commands_reload(self):
        self.assertEqual(reloads(GitCommand(CommandKind.STAGE, ("a",))), Refresh.STATUS)
        self.assertEqual(reloads(GitCommand(CommandKind.SWITCH, branch="x")), Refresh.ALL)
        # Amend reloads what Commit does (RZG-156): a new commit, not everything.
        self.assertEqual(RELOADS[CommandKind.AMEND], RELOADS[CommandKind.COMMIT])
        self.assertNotIn(Refresh.STASHES, RELOADS[CommandKind.COMMIT])

    def test_no_command_reloads_last_commit(self):
        # LAST_COMMIT is read only when asked for (the commit panel's amend).
        self.assertFalse(any(Refresh.LAST_COMMIT in parts for parts in RELOADS.values()))


class PartsTests(unittest.TestCase):
    def test_every_part_has_an_order_and_an_empty_value(self):
        singles = [part for part in Refresh if part is not Refresh.ALL]
        self.assertEqual(set(PARTS), set(singles))
        self.assertEqual(set(EMPTY), set(singles))
        self.assertEqual(RESET, Refresh.ALL | Refresh.LAST_COMMIT)


if __name__ == "__main__":
    unittest.main()
