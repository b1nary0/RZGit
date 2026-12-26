import os
import time
import unittest
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QLocale

from rzgit.git.git_models import short_sha
from rzgit.ui.display_text import (ISO, ISO_SECONDS, LOCALE, ahead_text, behind_text, count_phrase,
                                   format_date, full_date, head_label)
from tests.support import not_on_windows, qt_app

# 14:05:09 where it was made (UTC-5) is 00:35:09 the next day in India (UTC+5:30).
WHEN = datetime(2026, 11, 17, 14, 5, 9, tzinfo=timezone(timedelta(hours=-5)))


def setUpModule():
    qt_app()


class CountPhraseTests(unittest.TestCase):
    def test_one_or_many_with_the_thousands_separated(self):
        self.assertEqual(count_phrase(1, "changed file", "changed files"), "1 changed file")
        self.assertEqual(count_phrase(0, "file", "files"), "0 files")
        self.assertEqual(count_phrase(1234, "commit", "commits"), "1,234 commits")


class HeadLabelTests(unittest.TestCase):
    def test_the_branch_a_fresh_branch_a_detached_head_and_one_not_read(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(head_label("main", sha), "main")
        self.assertEqual(head_label("main", None), "main (no commits)")
        self.assertEqual(head_label(None, sha), "detached at 01234567")
        self.assertEqual(head_label(None, None), "detached HEAD")

    def test_ahead_and_behind(self):
        self.assertEqual(ahead_text(3), "↑3")
        self.assertEqual(ahead_text(1234), "↑1,234")
        self.assertEqual(behind_text(1234), "↓1,234")

    def test_short_sha(self):
        self.assertEqual(short_sha("0123456789abcdef"), "01234567")


@not_on_windows("a process can't change its time zone there")
class DateTests(unittest.TestCase):
    def in_zone(self, zone: str) -> None:
        saved = os.environ.get("TZ")
        self.addCleanup(time.tzset)
        self.addCleanup(lambda: os.environ.__setitem__("TZ", saved) if saved is not None
                        else os.environ.pop("TZ", None))
        os.environ["TZ"] = zone
        time.tzset()

    def test_local_time_in_each_format(self):
        self.in_zone("Asia/Kolkata")
        self.assertEqual(format_date(WHEN, ISO), "2026-11-18 00:35")
        self.assertEqual(format_date(WHEN, ISO_SECONDS), "2026-11-18 00:35:09")
        self.assertEqual(format_date(WHEN, "unknown"), "2026-11-18 00:35")  # as ISO
        saved = QLocale()
        self.addCleanup(QLocale.setDefault, saved)
        QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.assertTrue(format_date(WHEN, LOCALE).startswith("11/18/26 12:35"))

    def test_the_full_time_keeps_its_own_offset(self):
        self.in_zone("Asia/Kolkata")
        self.assertEqual(full_date(WHEN), "2026-11-17 14:05:09 -05:00")
        west = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(-timedelta(hours=5, minutes=30)))
        self.assertEqual(full_date(west), "2026-01-02 03:04:05 -05:30")
