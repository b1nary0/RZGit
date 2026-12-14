"""The size arithmetic of a splitter's panes when panels collapse or swap
(spec §6.2), or are fitted to their rows (RZG-90): plain functions on lists of
sizes, no Qt."""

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


def fitted(total: int, wants: list[int | None], filler: int | None,
           least: int = 1) -> list[int]:
    """Sizes for panes asking ``wants`` heights (None: hidden, 0) out of ``total``,
    each asking at most ``total`` (RZG-90). ``filler`` (the first shown pane, if None
    or hidden) takes what is left, so it needs only ``least`` (its header and a row):
    when the others fit beside that, each gets what it asks and the filler the rest.
    When not, all share ``total`` in proportion to what they ask, the filler ``least``,
    so the sizes don't jump where the others stop fitting."""
    sizes = [0] * len(wants)
    shown = [i for i, want in enumerate(wants) if want is not None]

    if not shown or total <= 0:
        return sizes

    asks = [max(1, min(wants[i] or 0, total)) for i in shown]
    fill = shown.index(filler) if filler in shown else 0
    others = sum(asks) - asks[fill]
    asks[fill] = max(1, min(least, asks[fill]))  # it takes what is left: it needs no more

    if others + asks[fill] <= total:
        for i, ask in zip(shown, asks):
            sizes[i] = ask

        sizes[shown[fill]] = total - others
    else:
        for i, share in zip(shown, shares(total, asks)):
            sizes[i] = share

    return sizes
