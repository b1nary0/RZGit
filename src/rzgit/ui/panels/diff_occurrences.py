"""A double-clicked word's other occurrences in the Diff panel (spec §5.4, RZG-184).

Double-clicking a word in a view selects it, as in any text; its other occurrences in
the views on screen (both sides, side by side) are then filled in the theme's
``diff_occurrence``, under Find's matches, and marked on the overview bar. Whole words,
case-sensitive, the way a double-click selects a word: ``count`` doesn't light up in
``counter``. A double-click on anything but a word (spaces, punctuation) shows none,
and a drag selection never does.

They last as long as the word stays selected: another selection, a click elsewhere,
Find going to a match, or rows that replace the text (another file, a refresh that
changed it) take them away. Rows shown again with the word still selected (the same
text) are searched again. Find's matcher and cap are used (``find_match``): at most
``MAX_MATCHES``, which keeps a huge diff responsive. Occurrences folded away are marked
on the overview bar at their fold row, and filled once unfolded.

``DiffOccurrences`` knows the panel only through what it's given: the views on screen
and every view built so far. The panel connects each view it builds (``connect``) and calls ``rows_changed`` when it
shows new rows.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from rzgit.ui.panels.diff_rows import TextPos
from rzgit.ui.panels.diff_view import DiffView
from rzgit.ui.panels.find_match import MAX_MATCHES, find_matches

_WORD = re.compile(r"\w+")


def word_pattern(word: str) -> re.Pattern[str] | None:
    """The pattern of ``word``'s whole-word occurrences; None if it isn't one word."""
    if _WORD.fullmatch(word) is None:
        return None

    return re.compile(rf"(?<!\w){re.escape(word)}(?!\w)")


class DiffOccurrences:
    def __init__(self, shown: Callable[[], Sequence[DiffView]],
                 built: Callable[[], Sequence[DiffView]]) -> None:
        """``shown``: the views on screen (side by side, left then right); ``built``:
        every view made so far."""
        self._shown = shown
        self._built = built
        # The double-clicked word: its view and selection, while it stays selected.
        self._source: tuple[DiffView, TextPos, TextPos] | None = None
        self._word = ""

    @property
    def word(self) -> str:
        """The word whose occurrences show; "" for none. A read (spec §5.2)."""
        return self._word

    def connect(self, view: DiffView) -> None:
        """Follow ``view``'s double-clicks and selection."""
        view.word_double_clicked.connect(lambda view=view: self._on_double_click(view))
        view.selectionChanged.connect(self._on_selection_changed)

    def rows_changed(self) -> None:
        """The panel shows new rows: search them while the word is still selected."""
        if self._still_selected():
            self._search()
        else:
            self.clear()

    def clear(self) -> None:
        self._source, self._word = None, ""
        self._show({}, ())

    def _on_double_click(self, view: DiffView) -> None:
        span = view.text_range()
        word = ""

        if span is not None and span[0].row == span[1].row:
            word = view.rows[span[0].row].text[span[0].col:span[1].col]

        if word_pattern(word) is None:
            self.clear()
            return

        assert span is not None  # a word
        self._source, self._word = (view, *span), word
        self._search()

    def _on_selection_changed(self) -> None:
        if self._source is not None and not self._still_selected():
            self.clear()

    def _still_selected(self) -> bool:
        """The word is its view's selection, and no other view on screen has one."""
        if self._source is None:
            return False

        view, start, end = self._source
        views = self._shown()
        return (view in views and view.text_range() == (start, end)
                and view.rows[start.row].text[start.col:end.col] == self._word
                and all(v is view or v.text_range() is None for v in views))

    def _search(self) -> None:
        pattern = word_pattern(self._word)
        views = self._shown()
        spans: dict[DiffView, dict[int, list[tuple[int, int]]]] = {v: {} for v in views}
        rows: set[int] = set()
        left = MAX_MATCHES

        for view in views:
            for match in find_matches(view.rows, pattern, True, left):
                rows.add(match.row)  # a fold row for one folded under it

                if match.hidden is None:
                    spans[view].setdefault(match.row, []).append((match.start, match.end))

                left -= 1

        self._show({v: {row: tuple(found) for row, found in by_row.items()}
                    for v, by_row in spans.items()}, rows)

    def _show(self, spans: dict[DiffView, dict[int, tuple[tuple[int, int], ...]]],
              rows: set[int] | tuple[()]) -> None:
        """Fill ``spans`` in the views on screen and mark ``rows`` on their bar; none
        in the views off screen."""
        for view in self._built():
            view.set_occurrence_spans(spans.get(view, {}))

            if view.overview.sources:  # a bar of its own or both sides'
                view.overview.set_occurrence_rows(sorted(rows) if view in spans else ())
