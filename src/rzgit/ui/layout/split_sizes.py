"""The size arithmetic of a splitter's panes when panels collapse or swap
(spec §6.2): plain functions on lists of sizes, no Qt."""

from __future__ import annotations


def shares(total: int, weights: list[int]) -> list[int]:
    """``total`` split in proportion to ``weights``; the last takes the remainder."""
    parts = [total * w // sum(weights) for w in weights[:-1]]
    return [*parts, total - sum(parts)]


def lend(sizes: list[int], index: int, size: int) -> list[int] | None:
    """``sizes`` with pane ``index`` at ``size``, the difference taken from (or
    given to) the shown pane before it: the one it sits below or beside (the
    one after, if it is first).

    So Commit's space goes to Files when it collapses, and comes back from it,
    never from Branches. None when that pane can't make up the difference:
    Qt then shares it out as usual.
    """
    before = [j for j in range(index - 1, -1, -1) if sizes[j] > 0]
    after = [j for j in range(index + 1, len(sizes)) if sizes[j] > 0]
    neighbours = before or after

    if not neighbours:
        return None

    j = neighbours[0]
    delta = size - sizes[index]

    if delta >= sizes[j]:
        return None

    new = list(sizes)
    new[index], new[j] = size, sizes[j] - delta
    return new
