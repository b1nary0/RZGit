"""LogFormat: a log record's format and parser in one declaration (spec §4.1,
"Records", RZG-136)."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from rzgit.git.log_format import CommitReader, LogFormat
from rzgit.git.repo import GitError, Repo
from tests.support import commit_file, git, make_repo

FMT = LogFormat({"sha": "%H", "author": "%an", "message": "%B"})


class LogFormatTests(unittest.TestCase):
    def test_the_argument_joins_the_placeholders_in_order(self):
        self.assertEqual(FMT.arg, "--format=%H%x00%an%x00%B")
        self.assertEqual(FMT.size, 3)

    def test_a_record_is_read_by_name(self):
        self.assertEqual(FMT.parse(["abc", "Ann", "hi\n"]),
                         {"sha": "abc", "author": "Ann", "message": "hi\n"})

    def test_a_record_of_the_wrong_size_is_a_git_error(self):
        for record in (["abc", "Ann"], ["abc", "Ann", "hi", "more"]):
            with self.subTest(record=record), self.assertRaises(GitError):
                FMT.parse(record)

    def test_records_of_z_output(self):
        out = "a\0Ann\0one \x1e two \x1f\n\0b\0Bo\0x\0"
        self.assertEqual([r["message"] for r in FMT.records(out)], ["one \x1e two \x1f\n", "x"])
        self.assertEqual(list(FMT.records("")), [])

        with self.assertRaisesRegex(GitError, "not a multiple of 3"):
            list(FMT.records("a\0Ann\0"))

    def test_head_splits_the_record_from_what_follows(self):
        record, rest = FMT.head(["a", "Ann", "msg", "M", "f.txt"])
        self.assertEqual((record["message"], rest), ("msg", ["M", "f.txt"]))

    def test_free_text_is_one_field_and_last(self):
        for fields in ({"message": "%B", "sha": "%H"}, {"subject": "%s", "message": "%B"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                LogFormat(fields)

        LogFormat({"sha": "%H", "refs": "%D"})  # none is fine

    def test_commit_fields(self):
        fields = CommitReader().fields({"sha": "abc", "parents": "p1 p2", "author": "caf\udce9",
                                        "date": "2026-01-02T03:04:05+01:00"})
        self.assertEqual(fields["parents"], ("p1", "p2"))
        self.assertEqual(fields["author"], "caf�")  # shown only
        self.assertEqual(fields["date"], datetime.fromisoformat("2026-01-02T03:04:05+01:00"))

    def test_one_reader_holds_each_repeated_value_once(self):
        """RZG-167: a parent is its commit's own sha object; names and timezones repeat."""
        def record(sha, parents, author, date):  # new strings each time, as git's output
            return {"sha": "".join(sha), "parents": " ".join(parents),
                    "author": "".join(author), "date": "".join(date)}

        reader = CommitReader()
        child = reader.fields(record("c1", ["p1"], "Ann", "2026-01-02T03:04:05+01:00"))
        parent = reader.fields(record("p1", ["r1", "r2"], "Ann", "2026-01-01T09:00:00+01:00"))
        other = reader.fields(record("r1", [], "Bo", "2025-12-31T09:00:00-05:00"))
        self.assertIs(child["parents"][0], parent["sha"])
        self.assertIs(parent["parents"][0], other["sha"])
        self.assertIs(child["author"], parent["author"])
        self.assertIs(child["date"].tzinfo, parent["date"].tzinfo)
        self.assertEqual(parent["date"], datetime.fromisoformat("2026-01-01T09:00:00+01:00"))
        self.assertEqual(other["date"].utcoffset(), timedelta(hours=-5))  # its own offset
        later = CommitReader().fields(record("c1", [], "Ann", "2026-01-02T03:04:05+01:00"))
        self.assertIsNot(later["sha"], child["sha"])  # per parse: nothing kept between reads


class ReaderTests(unittest.TestCase):
    """Each reader with a message holding the old separators (\\x1e, \\x1f) and newlines."""

    MESSAGE = "one \x1e two \x1f three\n\nbody \x1e\x1f end"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = make_repo(Path(self._tmp.name) / "repo")
        commit_file(self.path, "a.txt", "1", "first")
        # Author and committer differ in every field, so no field can stand in for another.
        people = {"GIT_AUTHOR_NAME": "Ann", "GIT_AUTHOR_EMAIL": "ann@example.com",
                  "GIT_AUTHOR_DATE": "2020-01-02T03:04:05+00:00",
                  "GIT_COMMITTER_NAME": "Cy", "GIT_COMMITTER_EMAIL": "cy@example.com",
                  "GIT_COMMITTER_DATE": "2021-06-07T08:09:10+00:00"}

        with mock.patch.dict(os.environ, people):
            commit_file(self.path, "a.txt", "2", self.MESSAGE)

        self.repo = Repo(self.path)

    def test_log(self):
        newest, first = self.repo.log()
        self.assertEqual(newest.subject, "one \x1e two \x1f three")
        self.assertEqual((newest.author, newest.date.year), ("Ann", 2020))  # the author's
        self.assertEqual(newest.parents, (first.sha,))
        self.assertEqual(first.subject, "first")

    def test_a_parent_is_its_commit_s_own_sha_in_every_read(self):
        """RZG-167: one CommitReader per read, so a parent is the same object as its
        commit's sha (only equal ones from separate reads)."""
        head = self.repo.head_sha()
        reads = {"log": self.repo.log(), "stream_log": list(self.repo.stream_log(head)),
                 "search_log": [c for c, *_ in self.repo.search_log()]}

        for name, (newest, first) in reads.items():
            with self.subTest(read=name):
                self.assertIs(newest.parents[0], first.sha)

    def test_search_log(self):
        (commit, email, refs, message), _ = list(self.repo.search_log())
        self.assertEqual(message, self.MESSAGE)
        self.assertEqual(commit.subject, "one \x1e two \x1f three")
        self.assertIn("HEAD", refs)
        self.assertEqual((commit.author, email, commit.date.year), ("Ann", "ann@example.com", 2020))

    def test_commit_details_and_files(self):
        sha = self.repo.head_sha()
        details = self.repo.commit_details(sha)
        self.assertEqual(details.message, self.MESSAGE)
        self.assertEqual((details.author, details.author_email, details.author_date.year),
                         ("Ann", "ann@example.com", 2020))
        self.assertEqual((details.committer, details.committer_email, details.committer_date.year),
                         ("Cy", "cy@example.com", 2021))
        files, same = self.repo.commit_files_and_details(sha)
        self.assertEqual((same, [f.path for f in files]), (details, ["a.txt"]))

    def test_stashes(self):
        (self.path / "a.txt").write_text("3")
        git(self.path, "stash", "push", "-m", "wip \x1e \x1f")
        (stash,) = self.repo.stashes()
        self.assertEqual(stash.message, "wip \x1e \x1f")
        self.assertEqual((stash.index, stash.untracked, len(stash.parents)), (0, False, 2))
