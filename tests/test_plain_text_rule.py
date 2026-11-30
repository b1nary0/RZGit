"""Repository text is plain text (spec §8, RZG-121): the rule holds in the code,
and each part of it fires."""

from __future__ import annotations

import ast
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "rzgit"
WIDGETS = SRC / "ui" / "widgets"
_STATIC_BOXES = {"warning", "information", "question", "critical", "about"}


def plain_text_breaks(source: str, *, in_widgets: bool = False) -> list[str]:
    """Where ``source`` breaks the rule, as "line: what":
    - no ``QMessageBox(...)`` and no static ``QMessageBox.warning(...)`` (and the
      like) outside ``ui/widgets/``: use ``MessageBox``;
    - every ``setToolTip()`` text is a string literal or a ``plain_tip(...)`` call."""
    breaks = []

    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue

        func = node.func

        if not in_widgets:
            if isinstance(func, ast.Name) and func.id == "QMessageBox":
                breaks.append(f"{node.lineno}: QMessageBox(...): use MessageBox")

            if (isinstance(func, ast.Attribute) and func.attr in _STATIC_BOXES
                    and isinstance(func.value, ast.Name) and func.value.id == "QMessageBox"):
                breaks.append(f"{node.lineno}: QMessageBox.{func.attr}(...): use MessageBox")

        if (isinstance(func, ast.Attribute) and func.attr == "setToolTip" and node.args
                and not _plain(node.args[-1])):
            breaks.append(f"{node.lineno}: setToolTip of computed text: use plain_tip()")

    return breaks


def _plain(text: ast.expr) -> bool:
    """A string literal, a ``plain_tip(...)`` call, or a choice between them."""
    if isinstance(text, ast.IfExp):
        return _plain(text.body) and _plain(text.orelse)

    literal = isinstance(text, ast.Constant) and isinstance(text.value, str)
    plain = (isinstance(text, ast.Call) and isinstance(text.func, ast.Name)
             and text.func.id == "plain_tip")
    return literal or plain


class CodebaseTests(unittest.TestCase):
    def test_the_code_follows_the_rule(self):
        found = [
            f"{path.relative_to(ROOT)}:{line}"
            for path in sorted(SRC.rglob("*.py"))
            for line in plain_text_breaks(path.read_text(encoding="utf-8"),
                                          in_widgets=path.is_relative_to(WIDGETS))
        ]
        self.assertEqual(found, [])


class RuleTests(unittest.TestCase):
    def breaks(self, code: str, **kwargs) -> list[str]:
        return plain_text_breaks(textwrap.dedent(code), **kwargs)

    def test_a_constructed_box(self):
        self.assertEqual(self.breaks("box = QMessageBox(icon, title, text)"),
                         ["1: QMessageBox(...): use MessageBox"])

    def test_a_static_box(self):
        for name in ("warning", "information", "question", "critical"):
            with self.subTest(name):
                self.assertEqual(self.breaks(f"QMessageBox.{name}(parent, 'T', text)"),
                                 [f"1: QMessageBox.{name}(...): use MessageBox"])

    def test_boxes_are_allowed_in_widgets_and_enums_anywhere(self):
        self.assertEqual(self.breaks("QMessageBox(icon, title, text)", in_widgets=True), [])
        self.assertEqual(self.breaks("x = QMessageBox.StandardButton.Ok\n"
                                     "MessageBox(QMessageBox.Icon.Warning, 'T', text)"), [])

    def test_a_computed_tooltip(self):
        self.assertEqual(self.breaks("item.setToolTip(0, path)"),
                         ["1: setToolTip of computed text: use plain_tip()"])
        self.assertEqual(self.breaks("action.setToolTip(f'Push {name}')"),
                         ["1: setToolTip of computed text: use plain_tip()"])

    def test_literal_and_plain_tooltips(self):
        self.assertEqual(self.breaks("""\
            action.setToolTip("Refresh")
            item.setToolTip(0, plain_tip(path))
            label.setToolTip(plain_tip(f"Push {name}"))
            action.setToolTip("Fetching" if busy else plain_tip(name))
        """), [])
        self.assertEqual(self.breaks("action.setToolTip('Fetch' if idle else name)"),
                         ["1: setToolTip of computed text: use plain_tip()"])


if __name__ == "__main__":
    unittest.main()
