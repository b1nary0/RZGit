"""A log record's format and its parser together, so they can't disagree (spec §4.1,
"Records", RZG-136).

A reader declares its fields once, each name with its git placeholder; the
``--format`` argument and the parse come from the same declaration. Fields are
joined by ``%x00`` in ``-z`` output: a NUL can't be in a field (git cuts a message
at one), so a message holding any other byte, ``\\x1e`` and ``\\x1f`` included, is
just text. Free text (``%B``, ``%s``, ``%gs``) is at most one field, the last.
A ``CommitReader`` reads what every commit-like record shares (sha, parents,
author, date), unpacked into ``Commit`` or ``Stash``; one is made per parse, and
shares the strings and timezones its records repeat. Plain Python.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import TypedDict

from rzgit.git.git_runner import GitError, display_text

# Placeholders whose text is the author's own, of any length and with newlines: at
# most one in a format, and last, where an unexpected byte can only end it.
FREE_TEXT = frozenset({"%B", "%b", "%s", "%gs", "%N"})


@dataclass(frozen=True)
class LogFormat:
    """``fields``: each name with its placeholder, in output order."""

    fields: Mapping[str, str]

    def __post_init__(self) -> None:
        placeholders = list(self.fields.values())
        free = [i for i, p in enumerate(placeholders) if p in FREE_TEXT]

        if free and free != [len(placeholders) - 1]:
            raise ValueError(f"free text must be the one last field: {placeholders}")

    @property
    def size(self) -> int:
        return len(self.fields)

    @property
    def arg(self) -> str:
        """git's ``--format=`` argument."""
        return "--format=" + "%x00".join(self.fields.values())

    def parse(self, record: Sequence[str]) -> dict[str, str]:
        """One record's fields by name. Raises GitError if it has too few or too many."""
        if len(record) != self.size:
            raise GitError(f"Unexpected git output: {len(record)} fields, not {self.size}")

        return dict(zip(self.fields, record, strict=True))

    def records(self, out: str) -> Iterator[dict[str, str]]:
        """The records of ``-z`` output, each ended by a NUL."""
        fields = out.split("\0")

        if fields and fields[-1] == "":  # -z ends each record with a NUL
            fields.pop()

        if len(fields) % self.size:
            raise GitError(f"Unexpected git output: {len(fields)} fields, "
                           f"not a multiple of {self.size}")

        for at in range(0, len(fields), self.size):
            yield self.parse(fields[at:at + self.size])

    def head(self, fields: Sequence[str]) -> tuple[dict[str, str], list[str]]:
        """The record that starts ``fields`` (``git show``'s format before its file
        list), and the fields after it."""
        return self.parse(fields[:self.size]), list(fields[self.size:])


class CommitFields(TypedDict):
    """What every commit-like record shares: unpacked into ``Commit`` or ``Stash``."""

    sha: str
    author: str
    date: datetime
    parents: tuple[str, ...]


class CommitReader:
    """Reads the shared fields of records with ``sha``, ``parents``, ``author`` and
    ``date``: the one place they're read (``Commit(**reader.fields(r), subject=…)``).

    One per parse (spec §9, RZG-167): a parent's sha is the same string object as
    that commit's own ``sha``, each author name is held once, and each UTC offset
    has one timezone (``fromisoformat`` makes a new one for each date otherwise).
    With slots, 480 → 313 B a commit: ~17 MB less at 100k."""

    def __init__(self) -> None:
        self._strings: dict[str, str] = {}  # each sha and author name, the first copy
        self._zones: dict[str, tzinfo | None] = {}  # each date's offset → its timezone

    def _one(self, text: str) -> str:
        return self._strings.setdefault(text, text)

    def fields(self, record: Mapping[str, str]) -> CommitFields:
        one = self._one
        text = record["date"]
        date = datetime.fromisoformat(text)
        zone = self._zones.setdefault(text[19:], date.tzinfo)  # after YYYY-MM-DDTHH:MM:SS

        if zone is not date.tzinfo:
            date = date.replace(tzinfo=zone)

        return CommitFields(sha=one(record["sha"]), author=one(display_text(record["author"])),
                            date=date, parents=tuple(map(one, record["parents"].split())))
