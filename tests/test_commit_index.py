import unittest
from datetime import datetime, timezone

from rzgit.core.commit_index import CommitIndex, index_of, is_append, is_prepend
from rzgit.git.git_models import Commit

DATE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def commits(*names: str) -> tuple[Commit, ...]:
    return tuple(Commit(name * 40, "A", DATE, name) for name in names)


class CommitIndexTests(unittest.TestCase):
    """Each loaded commit's position by sha (RZG-153)."""

    def test_a_commit_is_found_by_its_sha(self):
        history = commits("a", "b", "c")
        index = CommitIndex(history)
        self.assertEqual([index.position(c.sha) for c in history], [0, 1, 2])
        self.assertIs(index.get("b" * 40), history[1])
        self.assertEqual(index.position("z" * 40), -1)
        self.assertIsNone(index.get("z" * 40))
        self.assertIn("c" * 40, index)
        self.assertNotIn("z" * 40, index)
        self.assertNotIn(history[0], index)  # shas, not commits

    def test_a_page_carries_the_index_on(self):
        history = commits("a", "b")
        index = CommitIndex(history)
        index.position("a" * 40)  # built
        rows = index._rows
        longer = history + commits("c")
        index.update(longer)
        self.assertIs(index.commits, longer)
        self.assertIs(index._rows, rows)  # carried on, not built again
        self.assertEqual(index.position("c" * 40), 2)

    def test_commits_put_before_carry_the_index_on(self):
        # RZG-138: a HEAD move that only added commits keeps the loaded objects.
        history = commits("c", "d")
        index = CommitIndex(history)
        index.position("c" * 40)  # built
        rows = index._rows
        longer = commits("a", "b") + history
        index.update(longer)
        self.assertIs(index._rows, rows)  # carried on, not built again
        self.assertEqual([index.position(c.sha) for c in longer], [0, 1, 2, 3])
        page = longer + commits("e")
        index.update(page)
        self.assertEqual([index.position(c.sha) for c in page], [0, 1, 2, 3, 4])
        top = commits("z") + page
        index.update(top)
        self.assertEqual([index.position(c.sha) for c in top], [0, 1, 2, 3, 4, 5])
        self.assertIs(index.get("d" * 40), history[1])
        self.assertEqual(index.position("y" * 40), -1)
        index.update(commits("q"))  # a reload: built again from 0
        self.assertEqual((index.position("q" * 40), index.position("a" * 40)), (0, -1))

    def test_commits_put_before_an_index_not_built_yet_are_found(self):
        index = CommitIndex(commits("c"))
        longer = commits("a", "b") + index.commits
        index.update(longer)
        self.assertEqual([index.position(c.sha) for c in longer], [0, 1, 2])

    def test_a_prepend_ends_with_the_very_same_commits(self):
        old = commits("c", "d")
        self.assertTrue(is_prepend(old, commits("a") + old))
        self.assertFalse(is_prepend(old, old))  # nothing added
        self.assertFalse(is_prepend(old, commits("a", "c", "d")))  # read again
        self.assertFalse(is_prepend(old, commits("a", "b") + old[1:]))  # the same last one only
        self.assertFalse(is_prepend(old, old + commits("e")))  # a page
        self.assertFalse(is_prepend((), commits("a")))

    def test_a_reload_starts_again(self):
        index = CommitIndex(commits("a", "b"))
        index.position("a" * 40)
        reloaded = commits("n", "a", "b")  # new objects: a commit on top
        index.update(reloaded)
        self.assertEqual([index.position(c.sha) for c in reloaded], [0, 1, 2])

    def test_an_append_is_told_from_a_reload_by_its_ends(self):
        old = commits("a", "b", "c")
        self.assertTrue(is_append(old, old + commits("d")))
        self.assertTrue(is_append((), old))
        self.assertTrue(is_append(old, old))
        self.assertFalse(is_append(old, commits("a", "b", "c", "d")))  # equal, not the same
        self.assertFalse(is_append(old, old[:2]))
        self.assertFalse(is_append(old, commits("n") + old))

    def test_index_of_shares_an_index_only_for_its_own_commits(self):
        history = commits("a")
        shared = CommitIndex(history)
        self.assertIs(index_of(history, shared), shared)
        other = index_of(commits("a"), shared)
        self.assertIsNot(other, shared)
        self.assertEqual(other.position("a" * 40), 0)
