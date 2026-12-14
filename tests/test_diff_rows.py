import unittest

from rzgit.git.git_models import DiffLine, FileDiff, Hunk, LineKind
from rzgit.ui.panels.diff_rows import (
    MAX_LINE_CHARS,
    NO_NEWLINE,
    build_rows,
    fold_built,
    WORD_MAX_LENGTH,
    DiffRow,
    RowKind,
    TextPos,
    FOLD_KEEP,
    FOLD_MIN_LINES,
    fold,
    new_line_at,
    split_partners,
    symbol_line_at,
    split_rows,
    stretches,
    unified_partners,
    unified_rows,
    headed_rows,
    headed_split_rows,
    word_spans,
    copy_text,
    touched_rows,
    difference_from,
    difference_starts,
    joined_hunks,
)
from rzgit.core.diff_request import split_hunks

C, A, R = LineKind.CONTEXT, LineKind.ADDED, LineKind.REMOVED
K = RowKind
HEADER = "@@ -1,4 +1,4 @@"
DIFF = FileDiff("f", (Hunk(HEADER, 1, 1, (
    DiffLine(C, 1, 1, "same"),
    DiffLine(R, 2, None, "old 1"),
    DiffLine(R, 3, None, "old 2"),
    DiffLine(A, None, 2, "new 1"),
    DiffLine(C, 4, 3, "end"),
    DiffLine(A, None, 4, "tail", no_newline=True),
)),))


class NewLineAtTests(unittest.TestCase):
    """The line Open with VS Code opens a row at (RZG-96)."""

    def test_a_row_s_own_new_line_else_the_next_else_the_last(self):
        hidden = (DiffRow(K.CONTEXT, "x", 5, 7), DiffRow(K.CONTEXT, "y", 6, 8))
        rows = (DiffRow(K.HUNK, "@@"), DiffRow(K.CONTEXT, "a", 1, 1),
                DiffRow(K.REMOVED, "b", 2, None), DiffRow(K.ADDED, "c", None, 2),
                DiffRow(K.FOLD, "2 lines", hidden=hidden), DiffRow(K.REMOVED, "z", 9, None),
                DiffRow(K.FILLER))
        self.assertEqual([new_line_at(rows, n) for n in range(len(rows))],
                         [1, 1, 2, 2, 7, 8, 8])
        self.assertEqual(new_line_at(rows, 99), 8)

    def test_none_without_new_lines(self):
        self.assertIsNone(new_line_at((DiffRow(K.REMOVED, "gone", 1, None),), 0))
        self.assertIsNone(new_line_at((), 0))
        self.assertEqual(new_line_at(unified_rows(DIFF), 0), 1)  # the hunk's first line


class SymbolLineAtTests(unittest.TestCase):
    """The symbol Go to Definition in VS Code looks up (RZG-75)."""

    def test_a_code_rows_symbol_and_its_new_line(self):
        rows = unified_rows(DIFF)  # @@, same, old 1, old 2, new 1, end, tail, note
        self.assertEqual(symbol_line_at(rows, TextPos(1, 2)), ("same", 1))
        self.assertEqual(symbol_line_at(rows, TextPos(2, 1)), ("old", 2))  # removed: the next new line
        self.assertEqual(symbol_line_at(rows, TextPos(4, 3)), ("new", 2))

    def test_none_off_a_symbol_or_a_code_row(self):
        rows = unified_rows(DIFF)
        self.assertEqual(symbol_line_at(rows, TextPos(2, 5)), ("", None))  # on "1"
        self.assertEqual(symbol_line_at(rows, TextPos(0, 3)), ("", None))  # the hunk header
        self.assertEqual(symbol_line_at(rows, TextPos(7, 3)), ("", None))  # the note
        self.assertEqual(symbol_line_at(rows, TextPos(99, 0)), ("", None))
        folded = (DiffRow(K.FOLD, "⋯ 9 unchanged lines"),)
        self.assertEqual(symbol_line_at(folded, TextPos(0, 4)), ("", None))


class UnifiedRowsTests(unittest.TestCase):
    def test_each_line_once_with_both_numbers(self):
        self.assertEqual(unified_rows(DIFF), (
            DiffRow(K.HUNK, HEADER),
            DiffRow(K.CONTEXT, "same", 1, 1),
            DiffRow(K.REMOVED, "old 1", 2, None),
            DiffRow(K.REMOVED, "old 2", 3, None),
            DiffRow(K.ADDED, "new 1", None, 2),
            DiffRow(K.CONTEXT, "end", 4, 3),
            DiffRow(K.ADDED, "tail", None, 4),
            DiffRow(K.NOTE, NO_NEWLINE),
        ))

    def test_rows_know_their_hunk_and_line(self):
        rows = unified_rows(DIFF)
        self.assertEqual([(r.hunk, r.line) for r in rows],
                         [(0, None), (0, 0), (0, 1), (0, 2), (0, 3), (0, 4), (0, 5), (None, None)])
        left, right = split_rows(DIFF)
        self.assertEqual([r.line for r in left if r.kind is K.REMOVED], [1, 2])
        self.assertEqual([r.line for r in right if r.kind is K.ADDED], [3, 5])

    def test_characters_that_would_split_a_row_are_shown_as_symbols(self):
        diff = FileDiff("f", (Hunk(HEADER, 1, 1, (DiffLine(A, None, 1, "a\rb\u2029c\r"),)),))
        self.assertEqual(unified_rows(diff)[1].text, "a␍b¶c␍")

        for alone, shown in (("a\u2028b", "a␤b"), ("a\u2029b", "a¶b")):  # each on its own
            diff = FileDiff("f", (Hunk(HEADER, 1, 1, (DiffLine(A, None, 1, alone),)),))
            self.assertEqual(unified_rows(diff)[1].text, shown)

    def test_a_plain_line_keeps_its_own_string(self):
        """RZG-166: translating every line made a copy of each (~1.8 MB at 20k lines)."""
        line = DiffLine(A, None, 1, "plain text\twith a tab")
        row = unified_rows(FileDiff("f", (Hunk(HEADER, 1, 1, (line,)),)))[1]
        self.assertIs(row.text, line.text)
        self.assertIsNone(row.raw)

    def test_no_hunks_no_rows(self):
        self.assertEqual(unified_rows(FileDiff("f")), ())


class DifferenceTests(unittest.TestCase):
    """Next and Previous Difference (RZG-106): blocks of changed lines."""

    def test_a_block_is_a_run_of_changed_rows_on_either_side(self):
        self.assertEqual(difference_starts(unified_rows(DIFF)), (2, 6))
        left, right = split_rows(DIFF)
        self.assertEqual(difference_starts(left), difference_starts(right))
        self.assertEqual(difference_starts(right), (2, 5))
        self.assertEqual(difference_starts(()), ())

    def test_a_no_newline_note_doesnt_split_a_block(self):
        diff = FileDiff("f", (Hunk("@@ -1,2 +1,2 @@", 1, 1, (
            DiffLine(C, 1, 1, "same"),
            DiffLine(R, 2, None, "last", no_newline=True),
            DiffLine(A, None, 2, "last"),
        )),))
        rows = unified_rows(diff)
        self.assertEqual([r.kind for r in rows[2:]], [K.REMOVED, K.NOTE, K.ADDED])
        self.assertEqual(difference_starts(rows), (2,))
        self.assertEqual(difference_starts(unified_rows(DIFF) + rows[1:2]), (2, 6))  # not after one

    def test_next_and_previous_from_the_caret_or_the_top(self):
        starts = (4, 10, 20)

        for row, caret, ahead, back in ((0, True, 4, None), (4, True, 10, None),
                                        (4, False, 4, None), (5, True, 10, 4),
                                        (12, False, 20, 10), (20, True, None, 10),
                                        (25, False, None, 20)):
            with self.subTest(row=row, caret=caret):
                self.assertEqual(difference_from(starts, row, 1, caret=caret), ahead)
                self.assertEqual(difference_from(starts, row, -1, caret=caret), back)

        self.assertIsNone(difference_from((), 0, 1, caret=False))


class SplitRowsTests(unittest.TestCase):
    def test_removed_and_added_runs_pair_up_and_the_shorter_is_padded(self):
        left, right = split_rows(DIFF)
        self.assertEqual(len(left), len(right))
        self.assertEqual([(l.kind, l.text, r.kind, r.text) for l, r in zip(left, right)], [
            (K.HUNK, HEADER, K.HUNK, HEADER),
            (K.CONTEXT, "same", K.CONTEXT, "same"),
            (K.REMOVED, "old 1", K.ADDED, "new 1"),
            (K.REMOVED, "old 2", K.FILLER, ""),
            (K.CONTEXT, "end", K.CONTEXT, "end"),
            (K.FILLER, "", K.ADDED, "tail"),
            (K.FILLER, "", K.NOTE, NO_NEWLINE),
        ])

    def test_removed_after_added_starts_a_new_pair(self):
        diff = FileDiff("f", (Hunk(HEADER, 1, 1, (
            DiffLine(A, None, 1, "a"), DiffLine(R, 1, None, "r"), DiffLine(A, None, 2, "b"),
        )),))
        left, right = split_rows(diff)
        self.assertEqual([(l.text, r.text) for l, r in zip(left[1:], right[1:])],
                         [("", "a"), ("r", "b")])


class WholeFileRowTests(unittest.TestCase):
    """RZG-61: a whole added or deleted file shows unified (spec §5.4)."""

    ADDED = FileDiff("n", (Hunk("@@ -0,0 +1,2 @@", 0, 1, (
        DiffLine(A, None, 1, "a"), DiffLine(A, None, 2, "b"))),))
    DELETED = FileDiff("d", (Hunk("@@ -1,2 +0,0 @@", 1, 0, (
        DiffLine(R, 1, None, "a"), DiffLine(R, 2, None, "b"))),))

    def test_a_whole_added_or_deleted_file(self):
        self.assertEqual(self.ADDED.whole_file, "added")
        self.assertEqual(self.DELETED.whole_file, "deleted")

    def test_lines_appended_to_a_file_are_not_a_whole_file(self):
        appended = FileDiff("f", (Hunk("@@ -2,0 +3,1 @@", 2, 3, (DiffLine(A, None, 3, "c"),)),))
        self.assertIsNone(appended.whole_file)
        cut = FileDiff("f", (Hunk("@@ -3,1 +2,0 @@", 3, 2, (DiffLine(R, 3, None, "c"),)),))
        self.assertIsNone(cut.whole_file)

    def test_a_diff_with_both_sides_or_no_hunks(self):
        self.assertIsNone(DIFF.whole_file)
        self.assertIsNone(FileDiff("e").whole_file)
        mixed = FileDiff("m", (Hunk("@@ -0,0 +1,2 @@", 0, 1, (
            DiffLine(A, None, 1, "a"), DiffLine(R, 1, None, "b"))),))
        self.assertIsNone(mixed.whole_file)


def whole_diff(n, changed):
    """A whole-file diff of ``n`` lines, the lines numbered in ``changed`` (from 1)
    replaced, cut into hunks as the worker does."""
    lines = []

    for i in range(1, n + 1):
        if i in changed:
            lines += [DiffLine(R, i, None, f"old {i}"), DiffLine(A, None, i, f"new {i}")]
        else:
            lines.append(DiffLine(C, i, i, f"line {i}"))

    return split_hunks(FileDiff("f", (Hunk(f"@@ -1,{n} +1,{n} @@", 1, 1, tuple(lines)),)))


def context_diff(first, last, changed):
    """Lines ``first`` to ``last`` read as one hunk (wide context), the lines in
    ``changed`` replaced, cut into hunks as the worker does."""
    lines = []

    for i in range(first, last + 1):
        if i in changed:
            lines += [DiffLine(R, i, None, f"old {i}"), DiffLine(A, None, i, f"new {i}")]
        else:
            lines.append(DiffLine(C, i, i, f"line {i}"))

    count = last - first + 1
    return split_hunks(FileDiff("f", (Hunk(f"@@ -{first},{count} +{first},{count} @@ f()",
                                           first, first, tuple(lines)),)))


class JoinedHunksTests(unittest.TestCase):
    """RZG-98: a full header tells of skipped lines; elsewhere the Hunk Headers mode."""

    SHARED = context_diff(10, 80, {30, 60})  # cut at line 45/46; lines 1 to 9 skipped

    def headers(self, rows):
        return [(r.text, r.hunk, rows[n + 1].text) for n, r in enumerate(rows)
                if r.kind is K.HUNK]

    def test_which_hunks_have_no_lines_skipped_before_them(self):
        self.assertEqual(joined_hunks(whole_diff(80, {30, 60})), {0, 1})
        self.assertEqual(len(self.SHARED.hunks), 2)
        self.assertEqual(joined_hunks(self.SHARED), {1})
        self.assertEqual(joined_hunks(DIFF), {0})  # from line 1
        apart = FileDiff("f", (*context_diff(27, 33, {30}).hunks, *context_diff(57, 63, {60}).hunks))
        self.assertEqual(joined_hunks(apart), set())
        one_apart = FileDiff("f", (*context_diff(27, 33, {30}).hunks,
                                   *context_diff(35, 41, {38}).hunks))  # line 34 skipped
        self.assertEqual(joined_hunks(one_apart), set())
        touching = FileDiff("f", (*context_diff(27, 33, {30}).hunks,
                                  *context_diff(34, 40, {37}).hunks))
        self.assertEqual(joined_hunks(touching), {1})
        added = FileDiff("f", (Hunk("@@ -0,0 +1,1 @@", 0, 1, (DiffLine(A, None, 1, "a"),)),))
        self.assertEqual(joined_hunks(added), {0})
        removed = FileDiff("f", (Hunk("@@ -1,1 +0,0 @@", 1, 0, (DiffLine(R, 1, None, "a"),)),))
        self.assertEqual(joined_hunks(removed), {0})
        self.assertEqual(joined_hunks(FileDiff("e")), set())

    def test_shared_context_follows_the_mode_after_a_gap_a_full_header_stays(self):
        first = self.SHARED.hunks[0].header
        self.assertEqual(self.headers(headed_rows(self.SHARED, "full")),
                         [(first, 0, "line 10"), (self.SHARED.hunks[1].header, 1, "line 46")])
        self.assertEqual(self.headers(headed_rows(self.SHARED, "slim")),
                         [(first, 0, "line 10"), ("", 1, "old 60")])
        self.assertEqual(self.headers(headed_rows(self.SHARED, "off")), [(first, 0, "line 10")])
        self.assertEqual([r for r in headed_rows(self.SHARED, "off") if r.kind is not K.HUNK],
                         [r for r in unified_rows(self.SHARED) if r.kind is not K.HUNK])

    def test_side_by_side_both_sides_get_the_same_headers(self):
        for headers in ("full", "slim", "off"):
            with self.subTest(headers=headers):
                left, right = headed_split_rows(self.SHARED, headers)
                self.assertEqual(len(left), len(right))
                self.assertEqual([n for n, r in enumerate(left) if r.kind is K.HUNK],
                                 [n for n, r in enumerate(right) if r.kind is K.HUNK])
                self.assertEqual([r.text for r in left if r.kind is K.HUNK],
                                 [h for h, _k, _next in self.headers(headed_rows(self.SHARED, headers))])


class WholeRowsTests(unittest.TestCase):
    """RZG-60: the whole file's hunk headers and folds."""

    DIFF = whole_diff(80, {30, 60})  # two hunks, cut at line 45/46

    def headers(self, rows):
        return [(n, r.text, r.hunk) for n, r in enumerate(rows) if r.kind is K.HUNK]

    def test_full_headers_are_where_the_hunks_meet(self):
        rows = headed_rows(self.DIFF, "full")
        self.assertEqual(rows, unified_rows(self.DIFF))
        self.assertEqual([h[1] for h in self.headers(rows)],
                         [h.header for h in self.DIFF.hunks])

    def test_slim_headers_have_no_text_and_sit_above_each_first_change(self):
        rows = headed_rows(self.DIFF, "slim")
        found = self.headers(rows)
        self.assertEqual([(t, h) for _n, t, h in found], [("", 0), ("", 1)])

        for n, _t, _h in found:
            self.assertIs(rows[n + 1].kind, K.REMOVED)
            self.assertIs(rows[n - 1].kind, K.CONTEXT)

    def test_off_has_no_headers_and_every_line(self):
        rows = headed_rows(self.DIFF, "off")
        self.assertEqual(self.headers(rows), [])
        self.assertEqual(len(rows), 82)

    def test_side_by_side_sides_get_the_same_headers(self):
        for headers in ("full", "slim", "off"):
            left, right = headed_split_rows(self.DIFF, headers)
            self.assertEqual(len(left), len(right))
            self.assertEqual(self.headers(left), self.headers(right))

        left, right = headed_split_rows(self.DIFF, "slim")
        n = self.headers(left)[0][0]
        self.assertEqual((left[n + 1].kind, right[n + 1].kind), (K.REMOVED, K.ADDED))

    def test_long_unchanged_stretches_keep_three_lines_next_to_a_change(self):
        rows = headed_rows(self.DIFF, "slim")
        found = stretches(rows)
        # Lines 1-29 (at the top: none kept above), 31-59 and 61-80 (at the end).
        self.assertEqual([s.key for s in found], [(1, 1), (34, 34)])
        self.assertEqual([s.lines for s in found], [29 - FOLD_KEEP, 29 - 2 * FOLD_KEEP])
        self.assertEqual(rows[found[0].end].new_no, 27)
        self.assertLessEqual(80 - 61 + 1, FOLD_MIN_LINES)  # so the last one can't fold

    def test_the_numbers_are_parameters(self):
        """They are settings (spec §8.2)."""
        rows = headed_rows(self.DIFF, "slim")
        self.assertEqual(len(stretches(rows, min_lines=15)), 3)  # 61-80 too
        found = stretches(rows, keep_lines=5)
        self.assertEqual([s.lines for s in found], [29 - 5, 29 - 10])
        self.assertEqual(stretches(rows, min_lines=30), [])

    def test_a_stretch_with_nothing_left_to_fold_isnt_one(self):
        rows = headed_rows(self.DIFF, "slim")
        # 31-59 is 29 lines: keeping 15 on each side leaves none.
        self.assertEqual([s.key for s in stretches(rows, keep_lines=15)], [(1, 1)])

    def test_a_header_inside_a_stretch_doesnt_break_it(self):
        full = stretches(headed_rows(self.DIFF, "full"))
        self.assertEqual([(s.key, s.lines) for s in full],
                         [(s.key, s.lines) for s in stretches(headed_rows(self.DIFF, "slim"))])

    def test_fold_and_unfold(self):
        rows = headed_rows(self.DIFF, "off")
        found = stretches(rows)
        folded, marks = fold(rows, found, {(34, 34)})
        self.assertEqual(len(folded), len(rows) - found[1].lines + 1)
        row = next(r for r in folded if r.kind is K.FOLD)
        self.assertEqual((row.text, row.fold, row.old_no, row.new_no),
                         (f"⋯ {found[1].lines} unchanged lines", (34, 34), None, None))
        self.assertEqual(marks, {0: (1, 1)})  # the other stretch can still be folded
        self.assertEqual(fold(rows, found, set()), (rows, {0: (1, 1), found[1].start: (34, 34)}))

    def test_side_by_side_folds_both_sides_at_the_same_rows(self):
        left, right = headed_split_rows(self.DIFF, "full")
        found = stretches(left)
        self.assertEqual(found, stretches(right))
        keys = {s.key for s in found}
        (a, marks_a), (b, marks_b) = fold(left, found, keys), fold(right, found, keys)
        self.assertEqual(len(a), len(b))
        self.assertEqual([n for n, r in enumerate(a) if r.kind is K.FOLD],
                         [n for n, r in enumerate(b) if r.kind is K.FOLD])
        self.assertEqual((marks_a, marks_b), ({}, {}))


class LongLineTests(unittest.TestCase):
    """A line over MAX_LINE_CHARS shows its start; Copy takes all of it (RZG-125)."""

    LONG = "\r" + "x" * (MAX_LINE_CHARS + 14_999)  # 25,000 characters, a CR first
    DIFF = FileDiff("f", (Hunk("@@ -1 +1,2 @@", 1, 1, (
        DiffLine(R, 1, None, "a" * MAX_LINE_CHARS),  # at the cap: as it is
        DiffLine(A, None, 1, LONG),
        DiffLine(A, None, 2, "end"),
    )),))

    def test_its_start_and_how_much_more(self):
        rows = unified_rows(self.DIFF)
        self.assertEqual(rows[2].text,
                         "␍" + "x" * (MAX_LINE_CHARS - 1) + "… (15,000 more characters)")
        self.assertEqual(rows[2].raw, self.LONG)
        self.assertEqual((rows[1].text, rows[1].raw), ("a" * MAX_LINE_CHARS, None))
        _left, right = split_rows(self.DIFF)
        self.assertEqual(right[1].text, rows[2].text)

    def test_copy_takes_the_whole_line(self):
        rows = unified_rows(self.DIFF)
        shown = len(rows[2].text)
        self.assertEqual(copy_text(rows, TextPos(2, 0), TextPos(2, shown)), self.LONG)
        self.assertEqual(copy_text(rows, TextPos(1, 0), TextPos(3, 3)),
                         "\n".join(["a" * MAX_LINE_CHARS, self.LONG, "end"]))
        self.assertEqual(copy_text(rows, TextPos(2, MAX_LINE_CHARS + 3), TextPos(3, 1)), "\ne")
        # Within the shown start: those characters.
        self.assertEqual(copy_text(rows, TextPos(2, 0), TextPos(2, 3)), "\rxx")
        self.assertEqual(copy_text(rows, TextPos(2, 10), TextPos(2, MAX_LINE_CHARS + 5)),
                         self.LONG[10:])


class CopyTextTests(unittest.TestCase):
    """RZG-73: what a text selection copies (spec §5.4 "Text selection")."""

    ROWS = unified_rows(DIFF)  # header, same, old 1, old 2, new 1, end, tail, note

    def copy(self, start, end, rows=None):
        return copy_text(rows or self.ROWS, TextPos(*start), TextPos(*end))

    def test_code_only_without_headers_and_notes(self):
        self.assertEqual(self.copy((0, 0), (7, len(NO_NEWLINE))),
                         "same\nold 1\nold 2\nnew 1\nend\ntail")

    def test_partial_first_and_last_rows_and_either_order(self):
        self.assertEqual(self.copy((2, 4), (4, 3)), "1\nold 2\nnew")
        self.assertEqual(self.copy((4, 3), (2, 4)), "1\nold 2\nnew")

    def test_within_one_row_what_it_shows_a_header_too(self):
        self.assertEqual(self.copy((1, 1), (1, 3)), "am")
        self.assertEqual(self.copy((0, 3), (0, 6)), "-1,")

    def test_a_whole_line_ends_with_its_newline(self):
        self.assertEqual(self.copy((1, 0), (2, 0)), "same\n")
        self.assertEqual(list(touched_rows(self.ROWS, TextPos(1, 0), TextPos(2, 0))), [1])
        self.assertEqual(list(touched_rows(self.ROWS, TextPos(1, 4), TextPos(3, 1))), [2, 3])

    def test_side_by_side_filler_is_skipped(self):
        left, _right = split_rows(DIFF)
        self.assertIn(K.FILLER, [r.kind for r in left])
        self.assertEqual(copy_text(left, TextPos(0, 0), TextPos(len(left) - 1, 0)),
                         "same\nold 1\nold 2\nend")

    def test_a_carriage_return_is_copied_as_one(self):
        diff = FileDiff("f", (Hunk("@@ -1 +1 @@", 1, 1, (DiffLine(A, None, 1, "x\r"),)),))
        rows = unified_rows(diff)
        self.assertEqual(rows[1].text, "x␍")
        self.assertEqual(copy_text(rows, TextPos(0, 0), TextPos(1, 2)), "x\r")
        self.assertIsNone(self.ROWS[1].raw)  # only kept when it differs

    def test_a_fold_row_copies_its_hidden_lines(self):
        diff = whole_diff(80, {30, 60})
        rows = headed_rows(diff, "full")
        found = stretches(rows)
        folded, _marks = fold(rows, found, {found[1].key})
        n = next(i for i, r in enumerate(folded) if r.kind is K.FOLD)
        hidden = [r.text for r in rows[found[1].start:found[1].end] if r.kind is K.CONTEXT]
        self.assertEqual(copy_text(folded, TextPos(n - 1, 0), TextPos(n + 1, 0)),
                         "\n".join([folded[n - 1].text, *hidden, ""]))
        self.assertEqual(copy_text(folded, TextPos(n, 0), TextPos(n, 1)), "\n".join(hidden))
        # Ending at its start, or starting at its end, leaves it out.
        self.assertNotIn(hidden[0], copy_text(folded, TextPos(n - 1, 0), TextPos(n, 0)))
        end = len(folded[n].text)
        self.assertNotIn(hidden[0], copy_text(folded, TextPos(n, end), TextPos(n + 1, 2)))


class WordSpanTests(unittest.TestCase):
    """Changed words of a removed and added pair (RZG-22, spec §5.4)."""

    def test_only_the_changed_word_is_a_span(self):
        self.assertEqual(word_spans("count = total + 1", "count = total + 2"),
                         (((16, 17),), ((16, 17),)))

    def test_tokens_are_words_spaces_and_punctuation_runs(self):
        old, new = word_spans("call(a, b);", "call(a, c);")
        self.assertEqual((old, new), (((8, 9),), ((8, 9),)))
        old, new = word_spans("x = foo_bar", "x = foo_baz")
        self.assertEqual(old, ((4, 11),))  # a whole word, not just its last letter
        old, new = word_spans("a += b", "a -= b")
        self.assertEqual(old, ((2, 4),))  # a run of punctuation is one token

    def test_an_insertion_has_a_span_on_the_new_side_only(self):
        old, new = word_spans("f(a, b)", "f(a, x, b)")
        self.assertEqual(old, ())
        self.assertEqual(new, ((5, 8),))  # "x, "

    def test_changed_tokens_in_a_row_are_one_span(self):
        old, new = word_spans("one two-three four five", "one 2+3 four five")
        self.assertEqual(old, ((4, 13),))
        self.assertEqual(new, ((4, 7),))
        old, new = word_spans("one two three four five", "one 2 3 four five")
        self.assertEqual(old, ((4, 7), (8, 13)))  # the unchanged space between splits them

    def test_identical_lines_have_no_spans(self):
        self.assertEqual(word_spans("same", "same"), ((), ()))

    def test_lines_with_little_in_common_are_not_compared(self):
        self.assertIsNone(word_spans("return value;", "if (ready) start();"))

    def test_long_lines_are_not_compared(self):
        long = "x " * (WORD_MAX_LENGTH // 2 + 1)
        self.assertIsNone(word_spans(long, long + "y"))
        self.assertIsNotNone(word_spans("x " * 10, "x " * 10 + "y"))


class PartnerTests(unittest.TestCase):
    """Which changed rows pair up, in both views (RZG-22)."""

    def test_unified_pairs_runs_like_side_by_side(self):
        rows = unified_rows(DIFF)
        # rows: 2 "old 1", 3 "old 2" removed; 4 "new 1" added; 6 "tail" added after context
        self.assertEqual(unified_partners(rows), {2: "new 1", 4: "old 1"})

    def test_unified_agrees_with_side_by_side(self):
        diff = FileDiff("f", (Hunk("@@", 1, 1, (
            DiffLine(R, 1, None, "a1"), DiffLine(R, 2, None, "a2"),
            DiffLine(A, None, 1, "b1"), DiffLine(A, None, 2, "b2"), DiffLine(A, None, 3, "b3"),
            DiffLine(R, 3, None, "c1"), DiffLine(A, None, 4, "d1"),
        )),))
        unified = unified_rows(diff)
        pairs = {unified[n].text: text for n, text in unified_partners(unified).items()}
        left, right = split_rows(diff)
        old, new = split_partners(left, right)
        split = {left[n].text: t for n, t in old.items()} | {right[n].text: t for n, t in new.items()}
        self.assertEqual(pairs, split)
        self.assertEqual(pairs, {"a1": "b1", "b1": "a1", "a2": "b2", "b2": "a2",
                                 "c1": "d1", "d1": "c1"})

    def test_a_no_newline_note_does_not_break_a_run(self):
        diff = FileDiff("f", (Hunk("@@", 1, 1, (
            DiffLine(R, 1, None, "end", no_newline=True), DiffLine(A, None, 1, "end;"),
        )),))
        rows = unified_rows(diff)
        self.assertEqual(unified_partners(rows), {1: "end;", 3: "end"})

    def test_side_by_side_pairs_only_removed_with_added(self):
        left, right = split_rows(DIFF)
        old, new = split_partners(left, right)
        self.assertEqual({left[n].text for n in old}, {"old 1"})
        self.assertEqual(set(new.values()), {"old 1"})


class BuiltRowsTests(unittest.TestCase):
    """Rows built once and folded after give what building the folded rows gives (RZG-163)."""

    def test_folding_the_built_rows_is_folding_from_scratch(self):
        diff = whole_diff(200, {30, 31, 90, 150})

        for side_by_side in (False, True):
            built = build_rows(diff, side_by_side=side_by_side, whole=True, headers="slim")
            sides = headed_split_rows(diff, "slim") if side_by_side else (headed_rows(diff, "slim"),)
            self.assertEqual(built.sides, tuple(sides))
            self.assertEqual(list(built.stretches), stretches(sides[0]))

            for folded in ([], [built.stretches[0].key], [s.key for s in built.stretches],
                           [built.stretches[-1].key]):
                rows, marks, partners = fold_built(built, folded)
                expected = [fold(side, built.stretches, folded) for side in sides]
                self.assertEqual(rows, tuple(r for r, _ in expected))
                self.assertEqual(marks, expected[0][1])
                self.assertEqual(partners, split_partners(*rows) if side_by_side
                                 else (unified_partners(rows[0]),))

    def test_the_hunks_view_has_no_stretches(self):
        built = build_rows(DIFF, side_by_side=False, whole=False, headers="full")
        self.assertEqual((built.sides, built.stretches), ((unified_rows(DIFF),), ()))
