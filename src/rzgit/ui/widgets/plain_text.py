"""Repository text shown as plain text: labels, tooltips, long lines cut (spec §8, RZG-121).

Qt reads a string as HTML when its first line looks like a tag, and a ref name,
file name or message can be anything. A tooltip has no plain mode, so its text
is escaped here instead.
"""

from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

# A line longer than this is cut in the middle when shown (a box, a tooltip).
LINE_LIMIT = 500


def elide_line(line: str, limit: int = LINE_LIMIT) -> str:
    """``line``, or its start and end around "…" when it is longer than ``limit``."""
    if len(line) <= limit:
        return line

    keep = limit - 1
    return line[:keep - keep // 2] + "…" + line[len(line) - keep // 2:]


def elide_lines(text: str, limit: int = LINE_LIMIT) -> str:
    """``text`` with each line over ``limit`` characters cut in the middle."""
    return "\n".join(elide_line(line, limit) for line in text.split("\n"))


def plain_label(text: str = "") -> QLabel:
    """A QLabel that shows ``text``, and any text set later, as it is (not AutoText)."""
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    return label


def plain_tip(text: str) -> str:
    """A tooltip that shows ``text`` as it is, long lines cut. Qt reads a tooltip as
    rich text only when it holds a tag, so a text with no "<" is kept as it is
    (it looks as before); one with "<" is escaped, its line breaks kept. An empty
    text stays empty, so no tooltip shows."""
    text = elide_lines(text)

    if "<" not in text:
        return text

    lines = (html.escape(line) for line in text.split("\n"))
    return "<p style='white-space:pre-wrap'>" + "<br>".join(lines) + "</p>"
