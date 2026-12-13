"""What a find bar searches for (spec §5.4): the query, and what History's filter
makes of it (core/find_query.py)."""

import re
import unittest

from rzgit.core.find_query import FindQuery, filter_terms, sha_prefix


class FindQueryTests(unittest.TestCase):
    def test_the_pattern(self):
        self.assertIsNone(FindQuery("").pattern())
        self.assertEqual(FindQuery("a.b").pattern().pattern, r"a\.b")
        self.assertEqual(FindQuery("a.b", regex=True).pattern().pattern, "a.b")
        self.assertTrue(FindQuery("a").pattern().flags & re.IGNORECASE)
        self.assertFalse(FindQuery("a", case=True).pattern().flags & re.IGNORECASE)
        self.assertTrue(FindQuery("a").joinable)
        self.assertFalse(FindQuery("a", regex=True).joinable)

        with self.assertRaises(ValueError):
            FindQuery("(", regex=True).pattern()

    def test_sha_prefix(self):
        self.assertEqual(sha_prefix("ABCD"), "abcd")
        self.assertIsNone(sha_prefix("abc"))  # too short
        self.assertIsNone(sha_prefix("abcg"))
        self.assertIsNone(sha_prefix("a" * 41))

    def test_filter_terms(self):
        self.assertEqual(filter_terms(FindQuery("")), ())
        terms = filter_terms(FindQuery(" fix  Parser fix", word=True))
        self.assertEqual([t.pattern for t in terms], [r"(?<!\w)(?:fix)(?!\w)",
                                                      r"(?<!\w)(?:Parser)(?!\w)"])
        self.assertTrue(all(t.flags & re.IGNORECASE for t in terms))
        self.assertFalse(filter_terms(FindQuery("a b", case=True))[0].flags & re.IGNORECASE)
        (regex,) = filter_terms(FindQuery("a b+", regex=True))  # one regex, spaces and all
        self.assertEqual(regex.pattern, "a b+")

        with self.assertRaises(ValueError):
            filter_terms(FindQuery("(", regex=True))
