"""Syntax colours for a diff view's rows (spec §5.4, RZG-108), from Pygments. No Qt.

The lexer comes from the file's name (``lexer_for``); a file with none stays plain.
Each side's run of rows with consecutive line numbers is lexed as one text: a
hunk's side, or the whole file while it shows unfolded (a fold, or the gap
between two hunks, starts a new one). A row is coloured from the new side's text
if it has a new line number (an added or unchanged line), else from the old
side's (a removed one); a view of the old side alone colours from the old side.

Rows are coloured when they're painted: a side's rows are listed, and a text made,
when one of their rows is first asked for, and ``lex`` pulls each text's tokens only
as far as the rows asked for, and stops at a deadline, so a long text is never lexed
in one go and a later call carries on where it stopped. A line over
``MAX_SYNTAX_CHARS`` is given to the lexer as an empty line and stays plain: it
bounds what one lexer step reads, on any repository's content.

Each Pygments token type takes its nearest parent's colour among ``Syntax``'s;
any other stays the text's.
"""

from __future__ import annotations

import time
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from rzgit.ui.panels.diff_rows import DiffRow, RowKind

if TYPE_CHECKING:  # Pygments is imported when a file's lexer is first looked for
    from pygments.lexer import Lexer

MAX_SYNTAX_CHARS = 1000  # a longer line stays plain (well under diff_rows' MAX_LINE_CHARS)


class Syntax(StrEnum):
    KEYWORD = "keyword"
    STRING = "string"
    COMMENT = "comment"
    NUMBER = "number"
    NAME = "name"  # a function's or class's name where it's defined
    OPERATOR = "operator"


SyntaxSpans = tuple[tuple[int, int, Syntax], ...]  # (start, end, kind) character ranges, in order
TokenType = Any  # Pygments' token types (pygments.token's): an untyped package
_CODE = (RowKind.CONTEXT, RowKind.ADDED, RowKind.REMOVED)


def lexer_for(path: str) -> Lexer | None:
    """The lexer for a file named ``path``, by its name; None for none."""
    from pygments.lexers import get_lexer_for_filename
    from pygments.util import ClassNotFound

    try:
        return get_lexer_for_filename(path)
    except ClassNotFound:
        return None


def syntax_of(token: TokenType) -> Syntax | None:
    """The colour of a Pygments token type: its nearest parent's among ``Syntax``'s
    (asked once per type and text)."""
    from pygments.token import Comment, Keyword, Name, Number, Operator, String

    # Checked in this order: a type takes the first whose parent it is.
    parents = ((Keyword, Syntax.KEYWORD), (String, Syntax.STRING), (Comment, Syntax.COMMENT),
               (Number, Syntax.NUMBER), (Name.Function, Syntax.NAME), (Name.Class, Syntax.NAME),
               (Operator, Syntax.OPERATOR))

    for parent, syntax in parents:
        if token in parent:
            return syntax

    return None


class _Text:
    """One text lexed as a whole, and how far its tokens have been read. A line's
    place is found from the newlines in the tokens read, as they're read."""

    def __init__(self, lines: Sequence[str], lexer: Lexer):
        if max(map(len, lines), default=0) > MAX_SYNTAX_CHARS:
            lines = [line if len(line) <= MAX_SYNTAX_CHARS else "" for line in lines]

        self.count = len(lines)
        self.spans: dict[int, list[tuple[int, int, Syntax]]] = {}  # by line: those with some
        self.done = 0  # lines whose spans are all in
        self._line = 0  # the line being read, and where it starts in the text
        self._line_start = 0
        self._tokens: Iterator[tuple[int, TokenType, str]] | None = \
            iter(lexer.get_tokens_unprocessed("\n".join(lines) + "\n"))
        self._kinds: dict[TokenType, Syntax | None] = {}

    def read(self, until: int, deadline: float) -> None:
        """Read tokens until line ``until`` is done, the text ends, or it's past
        ``deadline`` (after a few tokens at least, so each call gets further)."""
        tokens, kinds = self._tokens, self._kinds
        count = 0

        while tokens is not None and self.done <= until:
            token = next(tokens, None)

            if token is None:
                self._tokens = tokens = None
                self.done = self.count
                break

            index, kind, value = token

            if kind in kinds:
                syntax = kinds[kind]
            else:
                syntax = kinds[kind] = syntax_of(kind)

            if syntax is not None and value.strip():
                self._add(index - self._line_start, value, syntax)

            newlines = value.count("\n")

            if newlines:
                self._line += newlines
                self._line_start = index + value.rindex("\n") + 1
                self.done = self._line  # every line before this one is done

            count += 1

            if count % 64 == 0 and time.perf_counter() > deadline:
                break

    def _add(self, column: int, value: str, syntax: Syntax) -> None:
        """A token starting at ``column`` of the line being read: a span on each line it's on."""
        for k, piece in enumerate(value.split("\n")):
            if piece:
                spans = self.spans.setdefault(self._line + k, [])
                start = column if k == 0 else 0

                if spans and spans[-1][1] == start and spans[-1][2] is syntax:  # one string's pieces
                    start = spans.pop()[0]

                spans.append((start, (column if k == 0 else 0) + len(piece), syntax))


class _Side:
    """One side's code rows (by number in the view), in runs of consecutive line
    numbers; each run's text is made when one of its rows is first asked for."""

    def __init__(self, rows: list[int], numbers: list[int], lines: list[str], lexer: Lexer):
        self._rows = rows
        self._lines = lines
        self._lexer = lexer
        self._starts = [0, *(i for i in range(1, len(numbers)) if numbers[i] != numbers[i - 1] + 1)]
        self._texts: dict[int, _Text] = {}  # by run

    def find(self, n: int) -> tuple[_Text, int]:
        """Row ``n``'s text, and its line in it."""
        at = bisect_left(self._rows, n)
        run = bisect_right(self._starts, at) - 1
        text = self._texts.get(run)

        if text is None:
            start = self._starts[run]
            end = self._starts[run + 1] if run + 1 < len(self._starts) else len(self._rows)
            text = self._texts[run] = _Text(self._lines[start:end], self._lexer)

        return text, at - self._starts[run]


class SyntaxColours:
    """The syntax spans of one view's ``rows``, coloured by ``lexer``; ``old_side``:
    the view shows the old side alone (side by side's left)."""

    def __init__(self, rows: Sequence[DiffRow], lexer: Lexer, old_side: bool = False):
        self._rows = rows
        self._lexer = lexer
        self._old_side = old_side
        self._sides: dict[bool, _Side] = {}  # True: the new side

    def spans(self, n: int) -> SyntaxSpans | None:
        """Row ``n``'s spans; None while its text hasn't been read that far."""
        where = self._find(n)

        if where is None:
            return ()

        text, line = where
        return tuple(text.spans.get(line, ())) if line < text.done else None

    def lex(self, rows: Iterable[int], deadline: float) -> bool:
        """Read the texts of ``rows`` as far as them, until ``deadline`` (a
        ``time.perf_counter``; past it, the first still reads a few tokens, so each
        call gets further). Returns whether every one is done."""
        read = False

        for n in rows:
            where = self._find(n)

            if where is None or where[1] < where[0].done:
                continue
            if read and time.perf_counter() > deadline:
                return False

            text, line = where
            text.read(line, deadline)
            read = True

            if line >= text.done:
                return False

        return True

    def _find(self, n: int) -> tuple[_Text, int] | None:
        """Row ``n``'s text and line in it; None for a row that isn't code."""
        row = self._rows[n]

        if row.kind not in _CODE or (row.old_no is None and (self._old_side or row.new_no is None)):
            return None

        new = not self._old_side and row.new_no is not None  # the side it's coloured from
        side = self._sides.get(new)

        if side is None:
            side = self._sides[new] = self._side(new)

        return side.find(n)

    def _side(self, new: bool) -> _Side:
        """One side's code rows: a row with a number on that side is in its text."""
        code = [(n, number, row.text) for n, row in enumerate(self._rows)
                if row.kind in _CODE and (number := row.new_no if new else row.old_no) is not None]
        rows, numbers, lines = (list(column) for column in zip(*code, strict=True)) if code \
            else ([], [], [])
        return _Side(rows, numbers, lines, self._lexer)
