import unittest
from datetime import datetime, timezone

from rzgit.core.commit_index import CommitIndex, index_of, is_append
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


if __name__ == "__main__":
    unittest.main()
