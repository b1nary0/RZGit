import unittest

from rzgit.ui.layout.split_sizes import fitted, lend, shares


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



    # ---- fitted (RZG-90) -------------------------------------------------

    def test_fitted_gives_each_what_it_asks_and_the_filler_the_rest(self):
        self.assertEqual(fitted(300, [40, 60, 50], filler=1), [40, 210, 50])
        self.assertEqual(fitted(300, [40, None, 50], filler=None), [250, 0, 50])  # first shown

    def test_fitted_filler_hidden_falls_back_to_the_first_shown(self):
        self.assertEqual(fitted(100, [None, 20, 30], filler=0), [0, 70, 30])

    def test_fitted_filler_needs_only_its_least_and_takes_what_is_left(self):
        """A long branch list doesn't squeeze the others: Branches scrolls instead."""
        self.assertEqual(fitted(300, [900, 60, 50], filler=0, least=30), [190, 60, 50])
        self.assertEqual(fitted(300, [900, 150, 140], filler=0, least=30), [28, 140, 132])
        self.assertEqual(fitted(300, [20, 60], filler=0, least=30), [240, 60])  # asks less

    def test_fitted_shrinks_all_in_proportion_when_they_dont_fit(self):
        # The filler asks for its least here too: no jump where the others stop fitting.
        self.assertEqual(fitted(100, [100, 50, 50], filler=0, least=30), [23, 38, 39])
        self.assertEqual(fitted(300, [900, 135, 135], filler=0, least=30), [30, 135, 135])
        self.assertEqual(fitted(300, [900, 136, 135], filler=0, least=30), [29, 135, 136])

    def test_fitted_asks_at_most_the_whole_split(self):
        # 500 counts as 100 when they share: [5, 100, 50] of 100, not [5, 500, 50].
        self.assertEqual(fitted(100, [10, 500, 50], filler=0, least=5), [3, 64, 33])

    def test_fitted_with_nothing_shown_or_no_room(self):
        self.assertEqual(fitted(100, [None, None], filler=None), [0, 0])
        self.assertEqual(fitted(0, [10, 20], filler=0), [0, 0])

if __name__ == "__main__":
    unittest.main()
