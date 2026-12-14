import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from pygments.token import Comment, Keyword, Name, Number, Operator, Punctuation, String, Text

from rzgit.ui.panels.diff_rows import MAX_LINE_CHARS, DiffRow, RowKind
from rzgit.ui.panels.syntax_colours import (MAX_SYNTAX_CHARS, Syntax, SyntaxColours, lexer_for,
                                            syntax_of)

K, S = RowKind, Syntax
LATER = float("inf")  # a deadline never reached


def context(text, old, new):
    return DiffRow(K.CONTEXT, text, old, new)


def removed(text, old):
    return DiffRow(K.REMOVED, text, old, None)


def added(text, new):
    return DiffRow(K.ADDED, text, None, new)


def coloured(rows, path="a.py", old_side=False):
    colours = SyntaxColours(rows, lexer_for(path), old_side)
    colours.lex(range(len(rows)), LATER)
    return colours


def kinds(colours, n):
    return [kind for _start, _end, kind in colours.spans(n)]


class SyntaxOfTests(unittest.TestCase):
    def test_each_type_takes_its_nearest_parent_s_colour(self):
        self.assertEqual(syntax_of(Keyword.Constant), S.KEYWORD)
        self.assertEqual(syntax_of(String.Doc), S.STRING)
        self.assertEqual(syntax_of(Comment.Single), S.COMMENT)
        self.assertEqual(syntax_of(Number.Integer), S.NUMBER)
        self.assertEqual(syntax_of(Name.Function), S.NAME)
        self.assertEqual(syntax_of(Name.Class), S.NAME)
        self.assertEqual(syntax_of(Operator.Word), S.OPERATOR)

    def test_others_keep_the_text_colour(self):
        for token in (Name, Name.Variable, Punctuation, Text):
            self.assertIsNone(syntax_of(token), token)

    def test_the_lexer_comes_from_the_file_name(self):
        self.assertEqual(lexer_for("src/app.py").name, "Python")
        self.assertEqual(lexer_for("Engine.cpp").name, "C++")
        self.assertIsNone(lexer_for("notes.unknown-extension"))


class SyntaxColoursTests(unittest.TestCase):
    def test_a_line_s_tokens(self):
        colours = coloured([added("def run(x):  # go", 1), added("    return x + 10", 2)])
        self.assertEqual(colours.spans(0), ((0, 3, S.KEYWORD), (4, 7, S.NAME),
                                            (13, 17, S.COMMENT)))
        self.assertEqual(kinds(colours, 1), [S.KEYWORD, S.OPERATOR, S.NUMBER])

    def test_a_string_over_several_rows_is_one_text(self):
        rows = [context('x = """', 1, 1), context("not code: def", 2, 2), added('"""', 3)]
        colours = coloured(rows)
        self.assertEqual(colours.spans(1), ((0, 13, S.STRING),))  # inside the string
        self.assertEqual(kinds(colours, 2), [S.STRING])

    def test_a_removed_row_is_coloured_from_the_old_side(self):
        # The old text opens a string on line 1 that the new one doesn't.
        rows = [removed('s = """', 1), added("s = 1", 1), context("def f(): pass", 2, 2),
                removed('"""', 3)]
        colours = coloured(rows)
        self.assertEqual(kinds(colours, 3), [S.STRING])  # the old side's string ends here
        self.assertEqual(kinds(colours, 2)[0], S.KEYWORD)  # from the new side: code
        self.assertEqual(kinds(colours, 1), [S.OPERATOR, S.NUMBER])

    def test_the_left_side_alone_colours_context_from_the_old_side(self):
        rows = [removed('s = """', 1), context("def f(): pass", 2, 2), removed('"""', 3)]
        self.assertEqual(kinds(coloured(rows, old_side=True), 1), [S.STRING])
        self.assertEqual(kinds(coloured(rows), 1)[0], S.KEYWORD)  # the new side has no string

    def test_a_gap_in_the_line_numbers_starts_a_new_text(self):
        # Two hunks: the first ends inside a string, the second starts at line 40.
        rows = [DiffRow(K.HUNK, "@@"), added('s = """', 1), DiffRow(K.HUNK, "@@"),
                context("def f(): pass", 40, 40)]
        colours = coloured(rows)
        self.assertEqual(kinds(colours, 3)[0], S.KEYWORD)
        self.assertEqual(colours.spans(0), ())  # a header: not code

    def test_a_coloured_line_is_never_cut_for_display(self):
        self.assertLess(MAX_SYNTAX_CHARS, MAX_LINE_CHARS)  # so its spans index the shown text

    def test_a_long_line_stays_plain_and_its_neighbours_are_coloured(self):
        long = "x = 1  # " + "y" * MAX_SYNTAX_CHARS
        colours = coloured([added("def f(): pass", 1), added(long, 2), added("return 1", 3)])
        self.assertEqual(colours.spans(1), ())
        self.assertEqual(kinds(colours, 2), [S.KEYWORD, S.NUMBER])
        self.assertEqual(kinds(colours, 0)[0], S.KEYWORD)

    def test_rows_are_lexed_only_as_far_as_asked(self):
        rows = [added(f"value_{n} = {n}", n + 1) for n in range(2000)]
        colours = SyntaxColours(rows, lexer_for("a.py"))
        self.assertIsNone(colours.spans(0))  # nothing read yet
        self.assertTrue(colours.lex([3], LATER))
        self.assertEqual(kinds(colours, 3), [S.OPERATOR, S.NUMBER])
        self.assertIsNone(colours.spans(1500))  # not read that far

    def test_a_deadline_stops_it_and_the_next_call_carries_on(self):
        rows = [added(f"value_{n} = {n}", n + 1) for n in range(5000)]
        colours = SyntaxColours(rows, lexer_for("a.py"))
        self.assertFalse(colours.lex([4999], time.perf_counter()))  # already past
        self.assertIsNone(colours.spans(4999))
        self.assertIsNotNone(colours.spans(0))  # but a few tokens were read: it gets further
        self.assertTrue(colours.lex([4999], LATER))
        self.assertEqual(kinds(colours, 4999), [S.OPERATOR, S.NUMBER])

    def test_other_rows_have_none(self):
        rows = [DiffRow(K.HUNK, "@@ -1 +1 @@"), DiffRow(K.FILLER), DiffRow(K.NOTE, "\\ No newline"),
                DiffRow(K.FOLD, "⋯ 4 unchanged lines")]
        colours = coloured(rows)
        self.assertEqual([colours.spans(n) for n in range(4)], [(), (), (), ()])


class LazyImportTests(unittest.TestCase):
    def test_the_app_starts_without_importing_pygments(self):
        """Pygments is imported when a file's lexer is first looked for, not at start."""
        src = Path(__file__).resolve().parent.parent / "src"
        code = "import sys, rzgit.app, rzgit.ui.main_window; print('pygments' in sys.modules)"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                env={**os.environ, "PYTHONPATH": str(src)}, check=True)
        self.assertEqual(result.stdout.strip(), "False")
