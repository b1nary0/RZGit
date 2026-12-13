"""Find in the Diff panel (spec §5.4, RZG-74): the find bar's query searched in the
views on screen, its matches marked, and one of them the current match, which is
the text selection.

Matches are in reading order across the sides (row, then left before right). A
match inside a fold row is listed with the row it's folded under; going to it
unfolds its stretch first (``unfold``), and the panel's new rows are searched
again. At most ``MAX_MATCHES`` are listed; the bar says when there are more.

It searches the shown rows (context, changed, a fold's hidden lines), live 100 ms
after typing. Not a regex: all rows joined as one text, which is faster; a regex
row by row, so ``^`` and ``$`` are a row's ends. Python's ``re`` takes about 50 ms
per 100,000 matches; the diff size limit caps the rest, under 40 ms at the limit.
The current match is outlined around its whole word, so it doesn't rest on colour
alone.

``DiffFind`` knows the panel only through what it's given: the views on screen,
every view built so far, and a way to unfold a stretch. The panel owns the bar
(it lays it out) and calls ``search`` when its rows change.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt

from rzgit.ui.panels.diff_rows import FoldKey, TextPos
from rzgit.ui.panels.diff_view import DiffView
from rzgit.ui.widgets.find_bar import FindBar
from rzgit.ui.panels.find_match import MAX_MATCHES, FindMatch, find_matches, word_around


class DiffFind:
    def __init__(self, bar: FindBar, shown: Callable[[], Sequence[DiffView]],
                 built: Callable[[], Sequence[DiffView]],
                 unfold: Callable[[FoldKey | None], None]) -> None:
        """``shown``: the views on screen (side by side, left then right); ``built``:
        every view made so far; ``unfold``: show a folded stretch (None: just
        render again) and search the new rows."""
        self.bar = bar
        self._shown = shown
        self._built = built
        self._unfold = unfold
        self._matches: list[tuple[int, FindMatch]] = []
        self._match_index: dict[tuple[int, int, int, int], int] = {}  # a shown match's place
        self._current: int | None = None  # the match that is the text selection
        self._invalid = False  # the query doesn't compile
        self._more = False  # there are more than MAX_MATCHES matches
        self._jump = False  # Keep is on and another file was picked: go to its first match
        bar.changed.connect(lambda: self.search(jump=True))
        bar.next_requested.connect(lambda: self.step(1))
        bar.previous_requested.connect(lambda: self.step(-1))
        bar.closed.connect(self._on_closed)

    @property
    def matches(self) -> tuple[tuple[int, FindMatch], ...]:
        """The matches listed, as (side, match), in order. A read (spec §5.2)."""
        return tuple(self._matches)

    def open(self) -> None:
        """Ctrl+F: open the find bar, filled with the selected text when that is
        within one row and isn't the current match, and search."""
        was_open = self.bar.isVisible()
        text = None

        for view in self._shown():
            span = view.text_range()

            if span is not None and span[0].row == span[1].row:
                if self._place_of_selection(view) is None:
                    text = view.rows[span[0].row].text[span[0].col:span[1].col]

                break

        changed = text is not None and text != self.bar.field.text()
        self.bar.open(text)

        if changed or not was_open:
            self.search(jump=True)

    def step(self, delta: int) -> None:
        """F3 (``delta`` 1) or Shift+F3 (-1): the next or previous match, wrapping."""
        bar = self.bar

        if not bar.isVisible():
            if not bar.field.text():
                self.open()
                return

            bar.show()
            self.search()

        if bar.flush():  # the waiting search went to the first match itself
            return
        if not self._matches:
            return

        current = self._selected_match()

        if current is None:
            index = self._from_anchor(forward=delta > 0)
        else:
            index = (current + delta) % len(self._matches)

        self._go(index)

    def jump_next(self) -> None:
        """Another file was picked with Keep on: the next ``rows_changed`` goes to
        its first match."""
        self._jump = True

    def rows_changed(self) -> None:
        """The panel shows new rows: search them (going to the first match if
        ``jump_next`` asked for it)."""
        jump, self._jump = self._jump, False
        self.search(jump=jump)

    def search(self, jump: bool = False) -> None:
        """Find the bar's query in the shown views and fill the matches; with
        ``jump``, go to the first one at or after the selection or caret."""
        views = self._shown() if self.bar.isVisible() else []
        self._invalid = False
        query = self.bar.query()
        pattern = None

        if views:
            try:
                pattern = query.pattern()
            except ValueError:
                self._invalid = True

        matches = [(side, m) for side, view in enumerate(views)
                   for m in find_matches(view.rows, pattern, query.joinable, MAX_MATCHES + 1)]
        matches.sort(key=lambda sm: (*sm[1].order[:2], sm[0], sm[1].start))
        self._more = len(matches) > MAX_MATCHES
        del matches[MAX_MATCHES:]
        self._matches = matches
        self._match_index = {(side, m.row, m.start, m.end): i
                             for i, (side, m) in enumerate(matches) if m.hidden is None}

        for side, view in enumerate(views):
            spans: dict[int, list[tuple[int, int]]] = {}

            for s, m in matches:
                if s == side and m.hidden is None:
                    spans.setdefault(m.row, []).append((m.start, m.end))

            view.set_find_spans({row: tuple(found) for row, found in spans.items()})

        self._current = self._selected_match()

        if jump and matches:
            self._go(self._from_anchor(forward=True))
        else:
            self._update_count()
            self._outline_current()

    def sync_current(self) -> None:
        """A view's text selection changed: it may be a match, or no longer one."""
        if self.bar.isVisible() and self._matches:
            self._current = self._selected_match()
            self._update_count()
            self._outline_current()

    def _go(self, index: int) -> None:
        """Make match ``index`` current: the text selection, in view, unfolding its
        stretch first if it's in a fold row."""
        side, match = self._matches[index]
        views = self._shown()

        if match.hidden is not None:
            key = views[side].rows[match.row].fold
            match = FindMatch(match.row + match.hidden, match.start, match.end)
            self._unfold(key)  # searches again
            views = self._shown()
            index = self._match_index.get((side, match.row, match.start, match.end), -1)

            if index < 0:
                return

        for n, view in enumerate(views):
            if n != side:
                view.clear_text_selection()

        views[side].select_text(TextPos(match.row, match.start), TextPos(match.row, match.end))
        self._current = index
        self._update_count()
        self._outline_current()

    def _from_anchor(self, forward: bool) -> int:
        """The first match at or after the selection's start (or the caret), or with
        ``forward`` False the last before it; wrapping."""
        views = self._shown()
        side = next((n for n, v in enumerate(views) if v.text_range() is not None),
                    next((n for n, v in enumerate(views) if v.hasFocus()), 0))
        view = views[side]
        span = view.text_range()
        at = span[0] if span is not None else view.text_cursor()
        anchor = (at.row, -1, side, at.col)
        keys = [(*m.order[:2], s, m.start) for s, m in self._matches]

        if forward:
            return next((i for i, k in enumerate(keys) if k >= anchor), 0)

        return next((i for i in range(len(keys) - 1, -1, -1) if keys[i] < anchor),
                    len(keys) - 1)

    def _place_of_selection(self, view: DiffView) -> int | None:
        views = list(self._shown())
        span = view.text_range()

        if span is None or view not in views or span[0].row != span[1].row:
            return None

        start, end = span
        return self._match_index.get((views.index(view), start.row, start.col, end.col))

    def _selected_match(self) -> int | None:
        """The match that is a shown view's text selection, if one is."""
        for view in self._shown():
            index = self._place_of_selection(view)

            if index is not None:
                return index

        return None

    def _outline_current(self) -> None:
        """Outline the whole word of the current match on its side, and nothing elsewhere."""
        side, match = (self._matches[self._current] if self._current is not None
                       else (None, None))
        views = list(self._shown())

        for view in self._built():
            current = None

            if match is not None and view in views and views.index(view) == side:
                current = (match.row, *word_around(view.rows[match.row].text,
                                                   match.start, match.end))

            view.set_find_current(current)

    def _update_count(self) -> None:
        self.bar.set_count(self._current, len(self._matches), self._invalid, self._more)

    def _on_closed(self) -> None:
        self._jump = False
        self.search()  # the bar is hidden: no matches

        for view in self._built():
            view.set_find_spans({})
            view.set_find_current(None)

        views = self._shown()

        if views:
            side = next((n for n, v in enumerate(views) if v.text_range() is not None), 0)
            views[side].setFocus(Qt.FocusReason.OtherFocusReason)
