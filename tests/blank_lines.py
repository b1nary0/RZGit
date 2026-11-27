"""The blank-line rule of spec §11, checked and fixed on the source with ``ast`` (no imports run).

Importing this module has no side effects. From the repository root:

    python -m tests.blank_lines PATH...         list the breaks; exit status 1 if there are any
    python -m tests.blank_lines --fix PATH...   fix them in place, then list any that are left

The fixer adds the blank lines the rule asks for and removes the ones it forbids. It leaves
a file unchanged if its AST would change. A comment detached from the structure it heads is
only reported: where it goes is for a person to decide.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

STRUCTURES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith,
              ast.Try, ast.TryStar, ast.Match)
JUMPS = (ast.Return, ast.Raise, ast.Continue, ast.Break)
# The nodes whose first statement, if it's a string, is a docstring.
DOCSTRING_OWNERS = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
# The fields that hold a block of statements (handlers and cases hold their own ``body``).
BLOCK_FIELDS = ("body", "orelse", "finalbody")

_PART_KEYWORD = re.compile(r"\s*(?:elif|else|finally)\b")


@dataclass(frozen=True)
class _Break:
    """One break of the rule, and its fix: a blank line above ``insert_above``, or the
    blank lines ``delete`` removed."""

    line: int
    kind: str
    insert_above: int | None = None
    delete: tuple[int, ...] = ()

    def __str__(self) -> str:
        return f"{self.line}: {self.kind}"


# ---- reading the source --------------------------------------------------------


def is_guard(node: ast.stmt) -> bool:
    """An ``if`` with no ``else`` whose body is a single return, raise, continue or break."""
    return (isinstance(node, ast.If) and not node.orelse and len(node.body) == 1
            and isinstance(node.body[0], JUMPS))


def _blocks(tree: ast.AST) -> Iterator[tuple[ast.AST, str, list[ast.stmt]]]:
    """Every block (statement list) in the tree, with the node and field that hold it."""
    for node in ast.walk(tree):
        for field in BLOCK_FIELDS:
            block = getattr(node, field, None)

            if isinstance(block, list) and block and all(isinstance(s, ast.stmt) for s in block):
                yield node, field, block


def _follows_docstring(owner: ast.AST, field: str, block: list[ast.stmt], index: int) -> bool:
    """Is ``block[index]`` the statement right after a docstring? The docstring is part of the
    header, so that statement counts as the first of its block."""
    first = block[0]
    return (index == 1 and field == "body" and isinstance(owner, DOCSTRING_OWNERS)
            and isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str))


def _start(node: ast.stmt) -> int:
    """The first line of a statement, its decorators included."""
    decorators = getattr(node, "decorator_list", None) or []
    return min([node.lineno, *(d.lineno for d in decorators)])


def _end(node: ast.stmt) -> int:
    assert node.end_lineno is not None  # set by ast.parse
    return node.end_lineno


def _blank_lines(lines: list[str], first: int, last: int) -> tuple[int, ...]:
    """The blank lines among lines ``first`` to ``last`` (1-based, both included)."""
    return tuple(n for n in range(first, last + 1) if not lines[n - 1].strip())


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip())


def _is_comment_at(text: str, indent: int) -> bool:
    return text.lstrip().startswith("#") and _indent(text) == indent


def _head(lines: list[str], node: ast.stmt, floor: int) -> int:
    """The first line of a statement's own comment block (the comment lines at its indentation
    directly above it, no higher than ``floor``), or of the statement if it has none."""
    start = _start(node)
    indent = _indent(lines[start - 1])
    head = start

    while head > floor and _is_comment_at(lines[head - 2], indent):
        head -= 1

    return head


# ---- the rules -----------------------------------------------------------------


def _around(lines: list[str], owner: ast.AST, field: str, block: list[ast.stmt],
            index: int) -> Iterator[_Break]:
    """The breaks above and below the structure ``block[index]``."""
    node = block[index]
    prev = block[index - 1] if index else None
    nxt = block[index + 1] if index + 1 < len(block) else None
    floor = _end(prev) + 1 if prev else 1
    yield from _detached_comment(lines, node, floor)

    if prev is not None and is_guard(prev) and is_guard(node):
        if blanks := _blank_lines(lines, _end(prev) + 1, _start(node) - 1):
            yield _Break(node.lineno, "blank line inside a guard run", delete=blanks)
    elif (prev is not None and not _follows_docstring(owner, field, block, index)
          and not _blank_lines(lines, _end(prev) + 1, _start(node) - 1)):
        yield _Break(node.lineno, "no blank line above", insert_above=_head(lines, node, floor))

    if (nxt is not None and not (is_guard(node) and is_guard(nxt))
            and not _blank_lines(lines, _end(node) + 1, _start(nxt) - 1)):
        below = _head(lines, nxt, _end(node) + 1)
        yield _Break(node.lineno, "no blank line below", insert_above=below)


def _detached_comment(lines: list[str], node: ast.stmt, floor: int) -> Iterator[_Break]:
    """A comment, then a blank line, then the structure the comment heads."""
    start = _start(node)
    above = start - 1

    while above >= floor and not lines[above - 1].strip():
        above -= 1

    if floor <= above < start - 1 and _is_comment_at(lines[above - 1], _indent(lines[start - 1])):
        yield _Break(above, "comment detached from the structure below")


def _keyword_line(lines: list[str], end: int, first: ast.stmt) -> int:
    """The line of the ``elif``, ``else`` or ``finally`` that opens the part whose first
    statement is ``first``, searched up from it to just below line ``end``."""
    for number in range(_start(first), end, -1):
        if _PART_KEYWORD.match(lines[number - 1]):
            return number

    raise ValueError(f"no elif/else/finally above line {first.lineno}")


def _parts(lines: list[str], node: ast.stmt) -> list[tuple[int, int]]:
    """(last line of the part before, keyword line) for each elif/else/except/finally/case."""
    if isinstance(node, ast.Match):
        return [(_end(before.body[-1]), case.pattern.lineno)
                for before, case in zip(node.cases, node.cases[1:])]

    pairs = []

    if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While)) and node.orelse:
        end = _end(node.body[-1])
        pairs.append((end, _keyword_line(lines, end, node.orelse[0])))

    if isinstance(node, (ast.Try, ast.TryStar)):
        end = _end(node.body[-1])

        for handler in node.handlers:
            pairs.append((end, handler.lineno))
            end = _end(handler.body[-1])

        if node.orelse:
            pairs.append((end, _keyword_line(lines, end, node.orelse[0])))
            end = _end(node.orelse[-1])

        if node.finalbody:
            pairs.append((end, _keyword_line(lines, end, node.finalbody[0])))

    return pairs


def _breaks(source: str) -> list[_Break]:
    tree = ast.parse(source)
    # Not splitlines(): that also splits on U+2028 and U+2029, which Python doesn't.
    lines = source.split("\n")
    found: list[_Break] = []

    for owner, field, block in _blocks(tree):
        for index, node in enumerate(block):
            if not isinstance(node, STRUCTURES):
                continue

            found.extend(_around(lines, owner, field, block, index))

            for end, keyword in _parts(lines, node):
                if blanks := _blank_lines(lines, end + 1, keyword - 1):
                    found.append(_Break(keyword, "blank line between parts", delete=blanks))

    return sorted(found, key=lambda found_break: found_break.line)


# ---- the public functions ------------------------------------------------------


def blank_line_breaks(source: str) -> list[str]:
    """Each break of the rule in ``source``, as ``"<line>: <what's wrong>"``."""
    return [str(found) for found in _breaks(source)]


def fix_blank_lines(source: str) -> str:
    """``source`` with the blank lines the rule asks for added and the ones it forbids
    removed. Raises ValueError if that would change the AST."""
    breaks = _breaks(source)
    inserts = {found.insert_above for found in breaks if found.insert_above is not None}
    deletes = {number for found in breaks for number in found.delete}
    out = []

    for number, text in enumerate(source.split("\n"), start=1):
        if number in inserts:
            out.append("")

        if number not in deletes:
            out.append(text)

    fixed = "\n".join(out)

    if ast.dump(ast.parse(fixed)) != ast.dump(ast.parse(source)):
        raise ValueError("fixing the blank lines would change the AST")

    return fixed


# ---- the command ---------------------------------------------------------------


def _python_files(paths: list[Path]) -> Iterator[Path]:
    for path in paths:
        if path.is_dir():
            yield from sorted(f for f in path.rglob("*.py") if "__pycache__" not in f.parts)
        else:
            yield path


def main(argv: list[str]) -> int:
    fix = "--fix" in argv
    left = fixed_files = 0

    for path in _python_files([Path(arg) for arg in argv if arg != "--fix"]):
        source = path.read_text(encoding="utf-8")

        if fix:
            try:
                fixed = fix_blank_lines(source)
            except ValueError as error:
                print(f"{path}: {error}; left unchanged")
                left += 1
                continue

            if fixed != source:
                path.write_text(fixed, encoding="utf-8")
                source = fixed
                fixed_files += 1

        for found in blank_line_breaks(source):
            print(f"{path}:{found}")
            left += 1

    if fix:
        print(f"{fixed_files} files fixed, {left} breaks left")

    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
