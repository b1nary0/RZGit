"""What a find bar searches for (spec §5.4): the query (``FindQuery``), the find
bars' toggles (``FindOptions``), and what History's filter makes of a query
(``filter_terms``, ``sha_prefix``). Plain Python: what a query means is the
repository's data, so it lives in core (§2); where it matches in a view is ui's."""

from __future__ import annotations

import re
from dataclasses import dataclass

_SHA_PREFIX = re.compile(r"[0-9a-fA-F]{4,40}")


@dataclass
class FindOptions:
    """The find bars' toggles (spec §5.4): one for the app, made by app.py and
    shared through PanelContext, so every new bar starts from the last choice.
    Kept while the app runs, not saved."""

    case: bool = False
    word: bool = False
    regex: bool = False
    keep: bool = False


@dataclass(frozen=True)
class FindQuery:
    text: str = ""
    case: bool = False  # match case
    word: bool = False  # whole words only
    regex: bool = False

    @property
    def joinable(self) -> bool:
        """The pattern can't match a line break, so it can search every row at once."""
        return not self.regex

    def pattern(self) -> re.Pattern[str] | None:
        """The compiled query; None when there's nothing to find. Raises
        ``ValueError`` for a regex that doesn't compile."""
        if not self.text:
            return None

        body = self.text if self.regex else re.escape(self.text)

        if self.word:
            body = rf"(?<!\w)(?:{body})(?!\w)"

        try:
            return re.compile(body, 0 if self.case else re.IGNORECASE)
        except re.error as e:
            raise ValueError(str(e)) from e


def sha_prefix(text: str) -> str | None:
    """``text`` as a SHA prefix (4 to 40 hex digits, lowercased), or None."""
    return text.lower() if _SHA_PREFIX.fullmatch(text) else None


def filter_terms(query: FindQuery) -> tuple[re.Pattern[str], ...]:
    """History's filter query as the patterns a commit must all match (spec §5.4):
    each word on its own, in any order, or with .* the whole text as one. Raises
    ``ValueError`` for a regex that doesn't compile."""
    if query.regex:
        pattern = query.pattern()
        return () if pattern is None else (pattern,)

    words = dict.fromkeys(query.text.split())  # each once, in order
    return tuple(p for word in words if (p := FindQuery(word, query.case, query.word).pattern()))
