"""The blank-line rule of spec §11: the codebase follows it, and each rule fires (RZG-113)."""

from __future__ import annotations

import ast
import textwrap
import unittest
from pathlib import Path

from tests.blank_lines import blank_line_breaks, fix_blank_lines

ROOT = Path(__file__).resolve().parent.parent
CHECKED = ("src", "tests", "docs/screenshots")


def breaks(code: str) -> list[str]:
    return blank_line_breaks(textwrap.dedent(code))


def fixed(code: str) -> str:
    return fix_blank_lines(textwrap.dedent(code))


class CodebaseTests(unittest.TestCase):
    def test_codebase_follows_the_rule(self):
        found = [
            f"{path.relative_to(ROOT)}:{line}"
            for folder in CHECKED
            for path in sorted((ROOT / folder).rglob("*.py"))
            for line in blank_line_breaks(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(found, [], "fix with: python -m tests.blank_lines --fix "
                         + " ".join(CHECKED))


class RuleTests(unittest.TestCase):
    def test_a_blank_line_above_and_below(self):
        self.assertEqual(breaks("""\
            x = 1
            if x:
                pass
            y = 2
            """), ["2: no blank line above", "2: no blank line below"])
        self.assertEqual(breaks("""\
            x = 1

            if x:
                pass

            y = 2
            """), [])

    def test_every_structure_counts(self):
        for header in ("if x:", "for i in x:", "while x:", "with x:", "async with x:",
                       "async for i in x:", "match x:\n    case 1:"):
            with self.subTest(header):
                body = "    " * (header.count("\n") + 1) + "pass"
                code = f"async def f():\n    x = 1\n{textwrap.indent(header, '    ')}\n    {body}\n"
                self.assertEqual(breaks(code), ["3: no blank line above"])

        self.assertEqual(breaks("x = 1\ntry:\n    pass\nexcept E:\n    pass\n"),
                         ["2: no blank line above"])

    def test_first_and_last_in_a_block_are_exempt(self):
        self.assertEqual(breaks("""\
            def f(x):
                if x:
                    pass
            """), [])

    def test_a_docstring_is_part_of_the_header(self):
        self.assertEqual(breaks('''\
            def f(x):
                """Doc."""
                if x:
                    pass
            '''), [])
        # A string first in an if's body isn't a docstring.
        self.assertEqual(breaks("""\
            if a:
                "text"
                if b:
                    pass
            """), ["3: no blank line above"])

    def test_the_last_jump_of_a_block_is_set_off_too(self):
        self.assertEqual(breaks("""\
            def f(x):
                for i in x:
                    pass
                return x
            """), ["2: no blank line below"])

    def test_a_comment_belongs_to_the_structure_below(self):
        self.assertEqual(breaks("""\
            x = 1

            # Heads the loop.
            for i in x:
                pass
            """), [])
        self.assertEqual(fixed("""\
            x = 1
            # Heads the loop.
            for i in x:
                pass
            """), "x = 1\n\n# Heads the loop.\nfor i in x:\n    pass\n")

    def test_a_comment_in_the_body_stays_in_it(self):
        self.assertEqual(fixed("""\
            for i in x:
                pass
                # About the pass.
            y = 1
            """), "for i in x:\n    pass\n    # About the pass.\n\ny = 1\n")

    def test_a_detached_comment_is_reported_not_moved(self):
        code = """\
            x = 1
            # Heads the loop.

            for i in x:
                pass
            """
        self.assertEqual(breaks(code), ["2: comment detached from the structure below"])
        self.assertEqual(fixed(code), textwrap.dedent(code))

    def test_a_guard_run_is_one_group(self):
        self.assertEqual(breaks("""\
            def f(a, b):
                if a:
                    return 1
                if not b:
                    raise ValueError
                # Comments may sit inside the run.
                if b > 2:
                    return 2

                return 3
            """), [])
        split = """\
            def f(a, b):
                if a:
                    return 1

                if b:
                    return 2

                return 3
            """
        self.assertEqual(breaks(split), ["5: blank line inside a guard run"])
        self.assertEqual(breaks(fixed(split)), [])

    def test_what_isnt_a_guard(self):
        # With an else, or two statements, or a body that isn't a jump.
        for body in ("    return 1\nelse:\n    return 2", "    x()\n    return 1", "    x()"):
            with self.subTest(body):
                code = f"if a:\n    return 0\nif b:\n{body}\n"
                self.assertEqual(breaks(code), ["1: no blank line below", "3: no blank line above"])

    def test_no_blank_line_between_parts(self):
        for keyword in ("elif b:", "else:"):
            with self.subTest(keyword):
                self.assertEqual(breaks(f"if a:\n    x()\n\n{keyword}\n    y()\n"),
                                 ["4: blank line between parts"])

        self.assertEqual(breaks("try:\n    x()\n\nexcept E:\n    y()\n\nelse:\n    z()\n\nfinally:\n    w()\n"),
                         ["4: blank line between parts", "7: blank line between parts",
                          "10: blank line between parts"])
        self.assertEqual(breaks("match x:\n    case 1:\n        pass\n\n    case _:\n        pass\n"),
                         ["5: blank line between parts"])
        self.assertEqual(breaks("for i in x:\n    pass\n\nelse:\n    y()\n"), ["4: blank line between parts"])

    def test_parts_are_checked_across_comments(self):
        code = """\
            if a:
                x()

                # About the else.
            else:
                y()
            """
        self.assertEqual(breaks(code), ["5: blank line between parts"])
        self.assertEqual(fixed(code), "if a:\n    x()\n    # About the else.\nelse:\n    y()\n")

    def test_expressions_dont_count(self):
        self.assertEqual(breaks("""\
            x = [i for i in y if i]
            z = a if b else c
            w = {k: v for k, v in z if v}
            """), [])

    def test_lines_are_split_only_on_newlines(self):
        # U+2028 in a string: splitlines() would split there and misread every later line.
        self.assertEqual(breaks('s = "a\u2028b"\n\nif s:\n    pass\n'), [])

    def test_the_fix_adds_above_decorators_and_keeps_the_ast(self):
        code = textwrap.dedent("""\
            x = 1
            if x:
                pass
            @decorator
            def f():
                pass
            """)
        result = fix_blank_lines(code)
        self.assertEqual(result, "x = 1\n\nif x:\n    pass\n\n@decorator\ndef f():\n    pass\n")
        self.assertEqual(ast.dump(ast.parse(result)), ast.dump(ast.parse(code)))
        self.assertEqual(blank_line_breaks(result), [])


if __name__ == "__main__":
    unittest.main()
