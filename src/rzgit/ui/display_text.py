"""How small values read in the UI, in one place so the wording can't drift (§11):
"n things", a branch's ↑n and ↓n, the head, and dates.

Dates are shown in local time, in the Date format setting's format (spec §8.2): History's
Date column, Commit Details and the Stashes tooltip. The commit's own time, with its
offset, is ``full_date``, for tooltips.
"""

from __future__ import annotations

from datetime import datetime
from types import MappingProxyType

from PySide6.QtCore import QDate, QDateTime, QLocale, QTime

from rzgit.core.preferences import Setting, declare
from rzgit.git.git_models import short_sha

ISO, ISO_SECONDS, LOCALE = "iso", "iso_seconds", "locale"
DATE_FORMAT = declare(Setting(
    "history/date_format", ISO, "Date format", page="History",  # the key saved choices have
    choices=((ISO, "2026-11-17 14:05"), (ISO_SECONDS, "2026-11-17 14:05:09"),
             (LOCALE, "The locale's short format")),
    help="How History, Commit Details and Stashes show dates, in local time."))
_STRFTIME = MappingProxyType({ISO: "%Y-%m-%d %H:%M", ISO_SECONDS: "%Y-%m-%d %H:%M:%S"})


def count_phrase(n: int, one: str, many: str) -> str:
    """``1 changed file``, ``1,234 changed files``: ``n`` and ``one`` or ``many``."""
    return f"{n:,} {one if n == 1 else many}"


def ahead_text(n: int) -> str:
    """``↑3``: commits a branch has that its upstream doesn't (Push, Worktrees)."""
    return f"↑{n:,}"


def behind_text(n: int) -> str:
    """``↓3``: commits its upstream has that the branch doesn't (Pull, Worktrees)."""
    return f"↓{n:,}"


def head_label(head: str | None, sha: str | None) -> str:
    """The head as it reads everywhere: the branch, a fresh repository's branch, a
    detached HEAD at its commit, or a HEAD not read (yet)."""
    if head is not None:
        return head if sha is not None else f"{head} (no commits)"
    if sha is not None:
        return f"detached at {short_sha(sha)}"

    return "detached HEAD"


def format_date(date: datetime, date_format: str) -> str:
    """``date`` in local time, in ``date_format`` (one of ``DATE_FORMAT``'s choices)."""
    local = date.astimezone()

    if date_format == LOCALE:
        when = QDateTime(QDate(local.year, local.month, local.day),
                         QTime(local.hour, local.minute, local.second))
        return QLocale().toString(when, QLocale.FormatType.ShortFormat)

    return local.strftime(_STRFTIME.get(date_format, _STRFTIME[ISO]))


def full_date(date: datetime) -> str:
    """The time as git has it, with its offset: ``2026-11-16 21:50:03 +01:00``."""
    text = date.strftime("%Y-%m-%d %H:%M:%S %z")  # ... +0100
    return f"{text[:-2]}:{text[-2:]}"
