"""Repository text is plain text (spec §8, RZG-121), and every box goes through
``Prompts`` (RZG-141): the rule holds in the code, and each part of it fires."""

from __future__ import annotations

import ast
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "rzgit"
BOXES = SRC / "ui" / "widgets" / "message_box.py"
_QT_BOXES = {"QMessageBox", "QInputDialog"}


def plain_text_breaks(source: str, *, in_boxes: bool = False) -> list[str]:
    """Where ``source`` breaks the rule, as "line: what":
    - outside ``message_box.py`` (``in_boxes``), no ``QMessageBox`` or ``QInputDialog``
      at all, and no ``MessageBox`` built or called: use ``Prompts``;
    - every ``setToolTip()`` text is a string literal or a ``plain_tip(...)`` call."""
    breaks = []

    for node in ast.walk(ast.parse(source)):
        if not in_boxes and isinstance(node, ast.Name) and node.id in _QT_BOXES:
            breaks.append(f"{node.lineno}: {node.id}: use Prompts")

        if not isinstance(node, ast.Call):
            continue

        func = node.func

        if not in_boxes and _names_message_box(func):
            breaks.append(f"{node.lineno}: MessageBox(...): use Prompts")

        if (isinstance(func, ast.Attribute) and func.attr == "setToolTip" and node.args
                and not _plain(node.args[-1])):
            breaks.append(f"{node.lineno}: setToolTip of computed text: use plain_tip()")

    return breaks


def _names_message_box(func: ast.expr) -> bool:
    """``MessageBox`` or ``MessageBox.x``."""
    if isinstance(func, ast.Attribute):
        func = func.value

    return isinstance(func, ast.Name) and func.id == "MessageBox"


def _plain(text: ast.expr) -> bool:
    """A string literal, a ``plain_tip(...)`` call, or a choice between them."""
    if isinstance(text, ast.IfExp):
        return _plain(text.body) and _plain(text.orelse)

    literal = isinstance(text, ast.Constant) and isinstance(text.value, str)
    plain = (isinstance(text, ast.Call) and isinstance(text.func, ast.Name)
             and text.func.id == "plain_tip")
    return literal or plain


class PlainTextCodebaseTests(unittest.TestCase):
    def test_the_code_follows_the_rule(self):
        found = [
            f"{path.relative_to(ROOT)}:{line}"
            for path in sorted(SRC.rglob("*.py"))
            for line in plain_text_breaks(path.read_text(encoding="utf-8"),
                                          in_boxes=path == BOXES)
        ]
        self.assertEqual(found, [])


class PlainTextRuleTests(unittest.TestCase):
    def breaks(self, code: str, **kwargs) -> list[str]:
        return plain_text_breaks(textwrap.dedent(code), **kwargs)

    def test_a_qt_box_or_input_dialog(self):
        self.assertEqual(self.breaks("box = QMessageBox(icon, title, text)"),
                         ["1: QMessageBox: use Prompts"])
        self.assertEqual(self.breaks("x = QMessageBox.StandardButton.Ok"),
                         ["1: QMessageBox: use Prompts"])
        self.assertEqual(self.breaks("from PySide6.QtWidgets import QInputDialog\n"
                                     "QInputDialog.getText(parent, 'T', 'Name:')"),
                         ["2: QInputDialog: use Prompts"])

    def test_a_message_box_built_or_called(self):
        self.assertEqual(self.breaks("box = MessageBox(icon, 'T', text)"),
                         ["1: MessageBox(...): use Prompts"])
        self.assertEqual(self.breaks("MessageBox.warning(parent, 'T', text)"),
                         ["1: MessageBox(...): use Prompts"])

    def test_boxes_are_allowed_in_message_box_and_prompts_anywhere(self):
        self.assertEqual(self.breaks("MessageBox(QMessageBox.Icon.Warning, 'T', text)\n"
                                     "QInputDialog.getText(parent, 'T', 'Name:')",
                                     in_boxes=True), [])
        self.assertEqual(self.breaks("prompts.confirm(self, 'T', text, yes='Drop')"), [])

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
