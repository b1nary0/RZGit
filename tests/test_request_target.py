"""A target the UI asks for, without Qt (spec §4.1, RZG-137)."""

import unittest

from rzgit.core.refresh import Refresh
from rzgit.core.request_target import Answer, RequestTarget


def target(**options):
    """A target whose value is (request, read), recording what it sends."""
    sent = []
    made = RequestTarget(empty=(None, None), value=lambda request, read: (request, read),
                         emit=sent.append, **options)
    return made, sent


class RequestTargetTests(unittest.TestCase):
    def test_a_request_waits_for_a_job_and_its_answer_is_sent(self):
        t, sent = target()
        self.assertTrue(t.ask("a", repo_open=True))
        self.assertEqual(t.take(Refresh(0)), ("a", True))
        self.assertEqual(t.take(Refresh(0)), (None, False))  # taken once
        t.settle(Answer(t.generation, wanted=True, read=True, value=1))
        self.assertEqual((t.value, sent), (("a", 1), [("a", 1)]))
        t.settle(Answer(t.generation, wanted=True, read=True, value=1))
        self.assertEqual(sent, [("a", 1)])  # only changes are sent

    def test_with_no_repository_no_job_is_wanted(self):
        t, _ = target()
        self.assertFalse(t.ask("a", repo_open=False))
        self.assertEqual(t.take(Refresh.ALL), (None, False))

    def test_an_older_requests_answer_is_dropped(self):
        t, sent = target()
        t.ask("a", repo_open=True)
        old = t.generation
        t.ask("b", repo_open=True)
        t.settle(Answer(old, wanted=True, read=True, value=1))
        self.assertEqual(sent, [])

    def test_none_clears_at_once_and_drops_a_late_answer(self):
        t, sent = target()
        t.ask("a", repo_open=True)
        t.settle(Answer(t.generation, read=True, value=1))
        generation = t.generation
        self.assertFalse(t.ask(None, repo_open=True))
        self.assertEqual(sent, [("a", 1), (None, None)])
        t.settle(Answer(generation, read=True, value=2))
        self.assertEqual(t.value, (None, None))

    def test_an_unread_wanted_answer_goes_to_the_next_job(self):
        t, sent = target()
        t.ask("a", repo_open=True)
        t.take(Refresh(0))
        t.settle(Answer(t.generation, wanted=True))  # an earlier part failed
        self.assertTrue(t.pending)
        self.assertEqual((t.take(Refresh(0)), sent), (("a", True), []))

    def test_a_failed_read_sends_none(self):
        t, sent = target()
        t.ask("a", repo_open=True)
        t.settle(Answer(t.generation, wanted=True, read=True))
        self.assertEqual(sent, [("a", None)])

    def test_follows_reads_it_again_with_the_parts_it_follows(self):
        t, _ = target(follows=lambda parts, request: Refresh.STATUS in parts)
        t.ask("a", repo_open=True)
        t.take(Refresh(0))
        self.assertEqual(t.take(Refresh.BRANCHES), (None, False))
        self.assertEqual(t.take(Refresh.STATUS), ("a", False))  # not asked for: followed

    def test_with_a_key_an_equal_request_is_skipped(self):
        t, _ = target(key=lambda r: r)
        t.ask("a", repo_open=True)
        generation = t.generation
        t.take(Refresh(0))
        self.assertFalse(t.ask("a", repo_open=True))
        self.assertEqual((t.generation, t.pending), (generation, False))
        self.assertFalse(t.ask(None, repo_open=True) and t.ask(None, repo_open=True))

    def test_without_a_key_an_equal_request_is_read_again(self):
        t, _ = target()
        t.ask("a", repo_open=True)
        generation = t.generation
        self.assertTrue(t.ask("a", repo_open=True))
        self.assertEqual(t.generation, generation + 1)

    def test_drop_forgets_the_request_and_its_value(self):
        t, sent = target()
        t.ask("a", repo_open=True)
        t.settle(Answer(t.generation, read=True, value=1))
        generation = t.generation
        t.drop()
        self.assertEqual((t.request, t.pending, t.value), (None, False, (None, None)))
        t.settle(Answer(generation, read=True, value=2))
        self.assertEqual(sent, [("a", 1), (None, None)])
        t.ask("a", repo_open=True)  # asked again: the answer from before the drop is old
        t.settle(Answer(generation, read=True, value=2))
        self.assertEqual(sent, [("a", 1), (None, None)])

    def test_an_unchanged_answer_sends_nothing_and_isn_t_asked_again(self):
        t, sent = target()
        t.ask("a", repo_open=True)
        t.take(Refresh(0))
        t.settle(Answer(t.generation, read=True, value=1))
        t.settle(Answer(t.generation, wanted=True, read=True, unchanged=True))
        self.assertEqual((t.value, sent, t.pending), (("a", 1), [("a", 1)], False))
