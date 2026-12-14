"""The rows a diff is shown as, unified or side by side (spec §5.4).

Plain Python, no Qt: DiffView paints rows by their kind, and these functions
decide which rows there are, which changed rows pair up, and which of a pair's
words changed. The whole-file view (RZG-60) also places hunk headers its own
way and folds long unchanged stretches.

**Long lines** (RZG-125): a line over ``MAX_LINE_CHARS`` shows its start and
"… (n more characters)", so one minified line can't make the view lay out a
megabyte. ``raw`` keeps the whole line: Copy takes it (a selection past the cut
reaches the line's end), and staging and patches read the ``FileDiff``, never
the rows. Find and word highlights see only what is shown.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum
from functools import lru_cache
import re
from types import MappingProxyType

from rzgit.core.symbol_at import symbol_at
from rzgit.git.git_models import DiffLine, FileDiff, LineKind

NO_NEWLINE = "\\ No newline at end of file"
MAX_LINE_CHARS = 10_000  # a longer line shows its start (decided 2026-12-12)


class RowKind(StrEnum):
    HUNK = "hunk"  # the "@@ -1,4 +1,5 @@" header
    CONTEXT = "context"
    ADDED = "added"
    REMOVED = "removed"
    FILLER = "filler"  # side by side: where the other side has a line
    NOTE = "note"  # "\ No newline at end of file"
    FOLD = "fold"  # whole file: "⋯ 24 unchanged lines" in place of them


FoldKey = tuple[int | None, int | None]  # a stretch's first folded line: its old and new numbers


@dataclass(frozen=True)
class DiffRow:
    kind: RowKind
    text: str = ""
    old_no: int | None = None
    new_no: int | None = None
    # Where it is in the FileDiff: a hunk header's hunk; a line's hunk and line.
    # Position, not content, so rows still compare by what they show.
    hunk: int | None = field(default=None, compare=False)
    line: int | None = field(default=None, compare=False)
    fold: FoldKey | None = field(default=None, compare=False)  # a fold row's stretch
    # The line's own text when ``text`` shows it otherwise (a CR as "␍"), for copying.
    raw: str | None = field(default=None, compare=False)
    hidden: tuple[DiffRow, ...] = field(default=(), compare=False)  # a fold row's rows


_FILLER = DiffRow(RowKind.FILLER)
_NOTE = DiffRow(RowKind.NOTE, NO_NEWLINE)
_KINDS = MappingProxyType({LineKind.CONTEXT: RowKind.CONTEXT, LineKind.ADDED: RowKind.ADDED,
          LineKind.REMOVED: RowKind.REMOVED})
# A text view starts a new row at these; show them as symbols instead, so rows
# and lines stay one to one (a CRLF line end shows as "␍").
_VISIBLE = str.maketrans({"\r": "␍", "\u2028": "␤", "\u2029": "¶"})
_INVISIBLE = re.compile("[\r\u2028\u2029]")  # a line to translate: most need no copy


def unified_rows(diff: FileDiff) -> tuple[DiffRow, ...]:
    """One column: each line once, with its old and new numbers."""
    rows: list[DiffRow] = []

    for h, hunk in enumerate(diff.hunks):
        rows.append(DiffRow(RowKind.HUNK, hunk.header, hunk=h))

        for i, line in enumerate(hunk.lines):
            rows.extend(_rows(line, h, i))

    return tuple(rows)


def split_rows(diff: FileDiff) -> tuple[tuple[DiffRow, ...], tuple[DiffRow, ...]]:
    """Old on the left, new on the right; both sides have the same number of rows.

    A run of removed lines is paired with the run of added lines after it,
    and the shorter side is padded with filler.
    """
    left: list[DiffRow] = []
    right: list[DiffRow] = []
    removed: list[DiffRow] = []
    added: list[DiffRow] = []

    def flush() -> None:
        for i in range(max(len(removed), len(added))):
            left.append(removed[i] if i < len(removed) else _FILLER)
            right.append(added[i] if i < len(added) else _FILLER)

        removed.clear()
        added.clear()

    for h, hunk in enumerate(diff.hunks):
        header = DiffRow(RowKind.HUNK, hunk.header, hunk=h)
        left.append(header)
        right.append(header)

        for i, line in enumerate(hunk.lines):
            if line.kind is LineKind.REMOVED:
                if added:  # removed after added: a new pair of runs
                    flush()

                removed.extend(_rows(line, h, i))
            elif line.kind is LineKind.ADDED:
                added.extend(_rows(line, h, i))
            else:
                flush()
                rows = _rows(line, h, i)
                left.extend(rows)
                right.extend(rows)

        flush()

    return tuple(left), tuple(right)


# ---- the whole file (RZG-60) -------------------------------------------------

FOLD_MIN_LINES = 20  # an unchanged stretch longer than this can be folded
FOLD_KEEP = 3  # unchanged lines kept in view next to a change when it is
_CHANGES = (RowKind.ADDED, RowKind.REMOVED, RowKind.FILLER)


def headed_rows(diff: FileDiff, headers: str) -> tuple[DiffRow, ...]:
    """``unified_rows`` with the hunk headers ``headers`` asks for (``HunkHeaders``,
    in ``app_actions``: "full", "slim" or "off") where no lines are skipped before
    a hunk (``joined_hunks``); a full header everywhere else (RZG-98)."""
    return _place_headers(headers, joined_hunks(diff), unified_rows(diff))[0]


def headed_split_rows(diff: FileDiff, headers: str
                      ) -> tuple[tuple[DiffRow, ...], tuple[DiffRow, ...]]:
    """``split_rows`` with the hunk headers ``headers`` asks for, on both sides."""
    left, right = _place_headers(headers, joined_hunks(diff), *split_rows(diff))
    return left, right


def joined_hunks(diff: FileDiff) -> frozenset[int]:
    """The hunks with no lines skipped before them: the first if it starts at line 1,
    and each that starts where the one before ends (a run of unchanged lines cut
    in two, or the whole file). Only before the others does a full header tell of
    a gap (RZG-98)."""
    joined: set[int] = set()
    old_next = 1  # the old line after the hunk before; skipped lines are on both sides

    for k, hunk in enumerate(diff.hunks):
        if hunk.old_start <= old_next:  # before it only as 0: an empty old file
            joined.add(k)

        old_next = hunk.old_start + sum(line.kind is not LineKind.ADDED for line in hunk.lines)

    return frozenset(joined)


def _place_headers(headers: str, joined: Collection[int],
                   *sides: Sequence[DiffRow]) -> list[tuple[DiffRow, ...]]:
    """Rows of one or two sides that line up: a ``joined`` hunk's full header stays,
    a slim one goes before its first changed row (on either side), or with "off"
    none; another hunk's full header always stays."""
    if headers == "full":
        return [tuple(rows) for rows in sides]

    out: list[list[DiffRow]] = [[] for _ in sides]
    seen: set[int] = set()

    for n in range(len(sides[0])):
        if sides[0][n].kind is RowKind.HUNK and sides[0][n].hunk in joined:
            continue

        hunk = next((rows[n].hunk for rows in sides
                     if rows[n].kind in _CHANGES and rows[n].hunk is not None), None)

        if headers == "slim" and hunk is not None and hunk in joined and hunk not in seen:
            seen.add(hunk)

            for rows in out:
                rows.append(DiffRow(RowKind.HUNK, "", hunk=hunk))

        for rows, side in zip(out, sides):
            rows.append(side[n])

    return [tuple(rows) for rows in out]


@dataclass(frozen=True)
class Stretch:
    """The foldable part of a long unchanged stretch: rows ``start`` to ``end``
    (not included), holding ``lines`` unchanged lines (and maybe a header)."""

    key: FoldKey
    start: int
    end: int
    lines: int


def stretches(rows: Sequence[DiffRow], min_lines: int = FOLD_MIN_LINES,
              keep_lines: int = FOLD_KEEP) -> list[Stretch]:
    """The stretches of ``rows`` that can be folded: unchanged runs (hunk headers
    don't break one) of more than ``min_lines`` lines, less ``keep_lines`` lines
    next to a change on either side; a run with nothing left isn't one. Side by
    side, either side's rows give the same stretches."""
    found: list[Stretch] = []
    context: list[int] = []
    seen_change = False

    def end_run(at_end: bool) -> None:
        keep = context[keep_lines if seen_change else 0:
                       len(context) - (0 if at_end else keep_lines)]

        if len(context) > min_lines and keep:
            first = rows[keep[0]]
            found.append(Stretch((first.old_no, first.new_no), keep[0], keep[-1] + 1, len(keep)))

        context.clear()

    for n, row in enumerate(rows):
        if row.kind is RowKind.CONTEXT:
            context.append(n)
        elif row.kind is not RowKind.HUNK:
            end_run(at_end=row.kind is RowKind.NOTE and _only_notes(rows, n))
            seen_change = seen_change or row.kind in _CHANGES

    end_run(at_end=True)
    return found


def _only_notes(rows: Sequence[DiffRow], n: int) -> bool:
    return all(row.kind is RowKind.NOTE for row in rows[n:])


def difference_starts(rows: Sequence[DiffRow]) -> tuple[int, ...]:
    """The first row of each difference: a run of changed rows (added, removed, or
    a side's filler), which a "No newline" note doesn't break (RZG-106). Side by
    side, either side's rows give the same."""
    starts: list[int] = []
    in_run = False

    for n, row in enumerate(rows):
        if row.kind in _CHANGES:
            if not in_run:
                starts.append(n)

            in_run = True
        elif row.kind is not RowKind.NOTE:
            in_run = False

    return tuple(starts)


def difference_from(starts: Sequence[int], row: int, delta: int, *, caret: bool) -> int | None:
    """The first row of the next difference (``delta`` 1) or the previous one (-1)
    from ``row``, or None past the last or before the first. ``row`` is the caret's
    (a difference there is the current one) or, with ``caret`` False, the view's top
    row (a difference starting there is the next one)."""
    if delta > 0:
        n = bisect_right(starts, row) if caret else bisect_left(starts, row)
        return starts[n] if n < len(starts) else None

    n = bisect_left(starts, row)
    return starts[n - 1] if n else None


def fold(rows: Sequence[DiffRow], found: Sequence[Stretch], folded: Collection[FoldKey]
         ) -> tuple[tuple[DiffRow, ...], dict[int, FoldKey]]:
    """``rows`` with each stretch whose key is in ``folded`` as one fold row,
    and where the others start (the rows that show a fold mark), by key."""
    out: list[DiffRow] = []
    marks: dict[int, FoldKey] = {}
    starts = {s.start: s for s in found}
    n = 0

    while n < len(rows):
        stretch = starts.get(n)

        if stretch is not None and stretch.key in folded:
            out.append(DiffRow(RowKind.FOLD, f"⋯ {stretch.lines:,} unchanged lines",
                               fold=stretch.key, hidden=tuple(rows[n:stretch.end])))
            n = stretch.end
            continue

        if stretch is not None:
            marks[len(out)] = stretch.key

        out.append(rows[n])
        n += 1

    return tuple(out), marks


@dataclass(frozen=True, eq=False)
class BuiltRows:
    """A diff's rows for one view before folding, with what folding needs: built once
    per diff and way of showing it, so a fold click only folds (RZG-163). Compared by
    identity: comparing the rows would cost what building them does."""

    sides: tuple[tuple[DiffRow, ...], ...]  # one (unified) or two (left, right)
    stretches: tuple[Stretch, ...]  # foldable; none unless the whole file
    partners: tuple[dict[int, str], ...]  # each side's paired rows → the other's text


def build_rows(diff: FileDiff, *, side_by_side: bool, whole: bool, headers: str,
               fold_min: int = FOLD_MIN_LINES, fold_kept: int = FOLD_KEEP) -> BuiltRows:
    """``diff``'s rows, unified or side by side, with ``headers``; the whole file's
    with its foldable stretches."""
    sides: tuple[tuple[DiffRow, ...], ...]

    if side_by_side:
        sides = headed_split_rows(diff, headers)
        partners: tuple[dict[int, str], ...] = split_partners(*sides)
    else:
        sides = (headed_rows(diff, headers),)
        partners = (unified_partners(sides[0]),)

    found = tuple(stretches(sides[0], fold_min, fold_kept)) if whole else ()
    return BuiltRows(sides, found, partners)


def fold_built(built: BuiltRows, folded: Collection[FoldKey]
               ) -> tuple[tuple[tuple[DiffRow, ...], ...], dict[int, FoldKey],
                          tuple[dict[int, str], ...]]:
    """``built``'s sides with the stretches in ``folded`` folded (``fold``), the fold
    marks, and each side's partners at their rows' new numbers. A fold hides only
    unchanged rows, so the same rows pair up: they just move up."""
    sides = [fold(rows, built.stretches, folded) for rows in built.sides]
    gone = sorted((s.end, s.end - s.start - 1) for s in built.stretches if s.key in folded)
    ends = [end for end, _ in gone]
    before = [0]  # rows gone above the nth folded stretch's end, and so on

    for _end, count in gone:
        before.append(before[-1] + count)

    def moved(partners: Mapping[int, str]) -> dict[int, str]:
        return {n - before[bisect_right(ends, n)]: text for n, text in partners.items()}

    return (tuple(rows for rows, _ in sides), sides[0][1],
            tuple(moved(p) for p in built.partners))


def _rows(line: DiffLine, hunk: int, index: int) -> list[DiffRow]:
    text = line.text[:MAX_LINE_CHARS]  # a short line's own string, not a copy

    if _INVISIBLE.search(text):
        text = text.translate(_VISIBLE)

    if len(line.text) > MAX_LINE_CHARS:
        text += f"… ({len(line.text) - MAX_LINE_CHARS:,} more characters)"

    row = DiffRow(kind=_KINDS[line.kind], text=text, old_no=line.old_no, new_no=line.new_no,
                  hunk=hunk, line=index, raw=None if text == line.text else line.text)
    return [row, _NOTE] if line.no_newline else [row]


# ---- the line to open (RZG-96) ------------------------------------------------


def new_line_at(rows: Sequence[DiffRow], n: int) -> int | None:
    """The new-side line number to open row ``n`` at: its own; for a removed
    line, a hunk header, a filler or a fold row, the next new line (a fold row's
    first); else the last one before it. None if no row has one."""
    def lines(found: Sequence[DiffRow]) -> Iterator[DiffRow]:
        for row in found:
            yield row
            yield from row.hidden
    n = max(0, min(n, len(rows)))
    after = next((r.new_no for r in lines(rows[n:]) if r.new_no is not None), None)

    if after is not None:
        return after

    return next((r.new_no for r in reversed(list(lines(rows[:n]))) if r.new_no is not None),
                None)


# ---- the symbol to look up (RZG-75) -------------------------------------------

_CODE = (RowKind.CONTEXT, RowKind.ADDED, RowKind.REMOVED)


def symbol_line_at(rows: Sequence[DiffRow], at: TextPos) -> tuple[str, int | None]:
    """The symbol at ``at`` (a code row's identifier the column is in or next
    to) and the new-side line to look for it at (``new_line_at``); "" for none."""
    if not 0 <= at.row < len(rows) or rows[at.row].kind not in _CODE:
        return "", None

    found = symbol_at(rows[at.row].text, at.col)
    return (found[1], new_line_at(rows, at.row)) if found is not None else ("", None)


# ---- copying text (RZG-73) ---------------------------------------------------

_NOT_COPIED = (RowKind.HUNK, RowKind.FILLER, RowKind.NOTE)


@dataclass(frozen=True, order=True)
class TextPos:
    """A place in a view's text: a row, and a column in Python characters."""

    row: int
    col: int


def touched_rows(rows: Sequence[DiffRow], start: TextPos, end: TextPos) -> range:
    """The rows a text selection from ``start`` to ``end`` covers: not the row it
    ends on at column 0, nor the row it starts on at the end, when it goes on."""
    start, end = min(start, end), max(start, end)
    first, last = start.row, end.row

    if last > first and end.col == 0:
        last -= 1

    if last > first and start.col >= len(rows[first].text):
        first += 1

    return range(first, last + 1)


def copy_text(rows: Sequence[DiffRow], start: TextPos, end: TextPos) -> str:
    """The code a text selection from ``start`` to ``end`` copies: each row's own
    text, without hunk headers, filler and notes, and a fold row's hidden lines in
    its place. Within one row, what it shows (a hunk header too)."""
    start, end = min(start, end), max(start, end)

    if start.row == end.row:
        row = rows[start.row]

        if row.kind is RowKind.FOLD:
            return _hidden_text(row) if start.col < end.col else ""

        return _raw_part(row, start.col, end.col)

    touched = touched_rows(rows, start, end)
    parts: list[str] = []

    for n in range(start.row, end.row + 1):
        row = rows[n]

        if row.kind in _NOT_COPIED:
            continue

        if row.kind is RowKind.FOLD:
            parts.append(_hidden_text(row) if n in touched else "")
            continue

        parts.append(_raw_part(row, start.col if n == start.row else 0,
                               end.col if n == end.row else None))

    return "\n".join(parts)


def _raw(row: DiffRow) -> str:
    return row.raw if row.raw is not None else row.text


def _raw_part(row: DiffRow, start: int, end: int | None) -> str:
    """What columns ``start`` to ``end`` (None: the row's end) of ``row`` copy. On a
    line cut for display, a column past the cut is the line's end."""
    raw = _raw(row)

    if end is None:
        end = len(raw)

    if len(raw) > MAX_LINE_CHARS:
        start, end = (col if col <= MAX_LINE_CHARS else len(raw) for col in (start, end))

    return raw[start:end]


def _hidden_text(row: DiffRow) -> str:
    return "\n".join(_raw(r) for r in row.hidden if r.kind not in _NOT_COPIED)


# ---- word highlights (RZG-22) ------------------------------------------------

WORD_MIN_RATIO = 0.5  # below this, a pair has too little in common to compare by words
WORD_MAX_LENGTH = 1000  # longer lines aren't compared by words
_TOKEN = re.compile(r"\w+|\s+|[^\w\s]+")

Spans = tuple[tuple[int, int], ...]  # (start, end) character ranges, in order


def unified_partners(rows: Sequence[DiffRow]) -> dict[int, str]:
    """Each paired changed row's number → its partner's text, in unified rows.

    As in side by side: the nth removed line of a run pairs with the nth added
    line of the run after it.
    """
    partners: dict[int, str] = {}
    removed: list[int] = []
    added: list[int] = []

    def flush() -> None:
        for r, a in zip(removed, added):
            partners[r] = rows[a].text
            partners[a] = rows[r].text

        removed.clear()
        added.clear()

    for n, row in enumerate(rows):
        if row.kind is RowKind.REMOVED:
            if added:
                flush()

            removed.append(n)
        elif row.kind is RowKind.ADDED:
            added.append(n)
        elif row.kind is not RowKind.NOTE:  # a note sits inside a run
            flush()

    flush()
    return partners


def split_partners(left: Sequence[DiffRow],
                   right: Sequence[DiffRow]) -> tuple[dict[int, str], dict[int, str]]:
    """For side by side: each side's paired rows → the other side's text."""
    old: dict[int, str] = {}
    new: dict[int, str] = {}

    for n, (a, b) in enumerate(zip(left, right)):
        if a.kind is RowKind.REMOVED and b.kind is RowKind.ADDED:
            old[n], new[n] = b.text, a.text

    return old, new


@lru_cache(maxsize=1024)
def word_spans(old: str, new: str) -> tuple[Spans, Spans] | None:
    """The changed character ranges of ``old`` and of ``new``, or None when the
    two have too little in common (or are too long) to compare by words. Kept for
    the last pairs asked: each of a pair's rows asks, in one view or in two (RZG-166)."""
    if len(old) > WORD_MAX_LENGTH or len(new) > WORD_MAX_LENGTH:
        return None

    a, b = _tokens(old), _tokens(new)
    matcher = SequenceMatcher(None, [t for t, _ in a], [t for t, _ in b], autojunk=False)

    if matcher.ratio() < WORD_MIN_RATIO:
        return None

    old_spans: list[tuple[int, int]] = []
    new_spans: list[tuple[int, int]] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue

        _add(old_spans, a, i1, i2)
        _add(new_spans, b, j1, j2)

    return tuple(old_spans), tuple(new_spans)


def _tokens(text: str) -> list[tuple[str, int]]:
    """``(token, start)``: runs of word characters, of whitespace, of anything else."""
    return [(m.group(), m.start()) for m in _TOKEN.finditer(text)]


def _add(spans: list[tuple[int, int]], tokens: list[tuple[str, int]], i1: int, i2: int) -> None:
    """Add tokens ``i1:i2`` as one range, joined to the last one if they touch."""
    if i1 == i2:
        return

    start = tokens[i1][1]
    end = tokens[i2 - 1][1] + len(tokens[i2 - 1][0])

    if spans and spans[-1][1] == start:
        spans[-1] = (spans[-1][0], end)
    else:
        spans.append((start, end))
