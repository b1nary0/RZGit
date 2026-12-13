import unittest

from rzgit.ui.layout.split_sizes import lend, shares


class SplitSizesTests(unittest.TestCase):
    """The plain size arithmetic of collapsing and swapping panes (spec §6.2)."""

    def test_shares_follow_the_weights_and_the_last_takes_the_rest(self):
        self.assertEqual(shares(100, [1, 1, 1]), [33, 33, 34])
        self.assertEqual(shares(10, [3, 1]), [7, 3])

    def test_lend_takes_from_the_shown_pane_before(self):
        self.assertEqual(lend([100, 0, 50], 2, 0), [150, 0, 0])  # the hidden one is skipped
        self.assertEqual(lend([100, 50], 0, 0), [0, 150])  # first: the one after

    def test_lend_gives_back_to_the_pane_before(self):
        self.assertEqual(lend([150, 0], 1, 50), [100, 50])

    def test_lend_never_empties_the_neighbour(self):
        self.assertEqual(lend([60, 0], 1, 59), [1, 59])
        self.assertIsNone(lend([60, 0], 1, 60))  # it would be left with nothing
        self.assertIsNone(lend([0, 0, 40], 2, 10))  # no shown neighbour


if __name__ == "__main__":
    unittest.main()
