"""The height a tree view's rows take, for a panel sized to its rows (RZG-90)."""

from __future__ import annotations

from PySide6.QtWidgets import QTreeView

from rzgit.ui.theme.app_theme import ThemeMetrics


def one_row(view: QTreeView, metrics: ThemeMetrics) -> int:
    """The height of a row of ``view`` styled by ``metrics`` (the stylesheet's item
    padding and minimum height), for a view with no rows yet."""
    return max(metrics.row_min_height, view.fontMetrics().height() + 2 * metrics.row_padding)


def rows_height(view: QTreeView, limit: int, empty: int) -> int:
    """The height of ``view``'s shown rows (those under a folded heading aren't),
    ``empty`` if it has none; counted only until it reaches ``limit``, so a long list
    costs no more than what fits."""
    height = 0
    index = view.model().index(0, 0, view.rootIndex())

    while index.isValid() and height < limit:
        height += view.visualRect(index).height()
        index = view.indexBelow(index)

    return height or empty
