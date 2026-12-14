"""History's branch graph: which lane each commit is in, and the lines between
them (spec §5.4, RZG-58). Plain Python, no Qt.

Each lane holds the commit it waits for, and no two lanes wait for the same one.
Going down the commits in order (every commit above its parents):

- A commit takes the lane waiting for it. A commit no lane waits for (a branch
  tip) opens the leftmost free lane.
- Its first parent continues in its lane. If another lane already waits for that
  parent (a fork, seen from below), the two join at once, into the left one.
- Each other parent (a merge) joins the lane already waiting for it, or opens the
  leftmost free one.

Lanes never move sideways, and a free lane is reused. A new lane takes the next
colour in turn that no open lane has, and keeps it until it ends.

Rows are worked out when first asked for, or ahead of that a slice at a time
(``build``), and kept, so an appended page carries on from the open lanes and the
rows already shown never change. The graph keeps the widest row built so far
(``widest``), so nothing walks the rows to size the column (RZG-153).

Each lane's lines are kept as they're worked out (RZG-82): the row each began at
and its first dot's, so ``line_tip`` finds the tip of a line passing a row with a
bisect, without walking up to it.

Commits put before the first (a HEAD move that only added commits, RZG-138) give a
new graph (``prepend``). The first commit's row changes, since a lane now comes
into it from above; the rows below it are kept when the lanes after it are as
they were (the same shas waiting, the same colours, the same next colour), since
each row follows only from those and its commit. Otherwise the rows are worked out
again, lazily as ever.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from rzgit.git.git_models import Commit

# A line through half a row: (lane at its top, lane at its bottom, colour). In the
# top half it runs from the row's top edge to the dot's height; in the bottom half
# from the dot's height to the bottom edge. Its lanes differ where it changes lane.
Line = tuple[int, int, int]

# At most this many lanes are drawn (spec §5.4); a wider row fades out at the last one.
# A row keeps only the lines with a lane below it (RZG-158).
GRAPH_MAX_LANES = 8


@dataclass(frozen=True, slots=True)
class GraphRow:
    lane: int  # the commit's lane
    color: int  # its colour: an index into the theme's lane colours
    upper: tuple[Line, ...]  # the row's top half: the lane into the dot, and lanes passing by
    lower: tuple[Line, ...]  # its bottom half: the dot to its parents' lanes, and lanes passing by
    # How many lanes the row spans, past the cap too (so it fades); 0: from its lines.
    width: int = field(default=0, compare=False)

    def __post_init__(self) -> None:
        if not self.width:
            object.__setattr__(self, "width", _span(self.lane, self.upper, self.lower))


def _span(lane: int, upper: Iterable[Line], lower: Iterable[Line]) -> int:
    """How many lanes a row with these lines spans."""
    return 1 + max((lane, *(max(a, b) for a, b, _c in upper), *(max(a, b) for a, b, _c in lower)))


class CommitGraph:
    """The graph rows of ``commits``, in their order. ``colors`` is how many lane
    colours there are, so a new lane can take one no open lane has."""

    def __init__(self, commits: Iterable[Commit] = (), colors: int = 8):
        self._commits: list[Commit] = list(commits)
        self._colors = max(1, colors)
        self._rows: list[GraphRow] = []
        self._lanes: list[str | None] = []  # the sha each lane waits for; None: free
        self._lane_colors: list[int] = []
        self._next_color = 0
        self._widest = 0
        # Each line and each row's tuple of lines, once (RZG-158): a lane passing many
        # rows repeats the same line and, while no lane changes, the same tuple.
        self._shared: dict[object, object] = {}
        self._after_first: tuple[object, ...] | None = None  # the lanes after row 0
        # Each lane's lines, in order (RZG-82): the row each began at, and the row of
        # its first dot (a branch tip, or what a merge's line comes down to; -1: not
        # worked out yet).
        self._starts: list[list[int]] = []
        self._tips: list[list[int]] = []

    def __len__(self) -> int:
        return len(self._commits)

    def extend(self, commits: Iterable[Commit]) -> None:
        """Add commits after the last (the next page): the lanes carry on."""
        self._commits.extend(commits)

    def prepend(self, commits: Sequence[Commit]) -> CommitGraph:
        """A graph of ``commits`` followed by these (the module's docstring)."""
        graph = CommitGraph([*commits, *self._commits], self._colors)

        if not self._rows or self._after_first is None:
            return graph  # nothing worked out yet: nothing to keep

        graph.build(len(commits) + 1)  # the new rows and the old first commit's: it stops there

        if graph._state() != self._after_first:
            return CommitGraph(graph._commits, self._colors)

        graph._rows.extend(self._rows[1:])
        added = len(commits)

        for lane, (starts, tips) in enumerate(zip(self._starts, self._tips, strict=True)):
            for start, tip in zip(starts, tips, strict=True):
                if start == 0:  # began at the old first row, worked out again above
                    if tip > 0:
                        graph._reached(lane, tip + added)
                else:
                    graph._begin(lane, start + added, tip + added if tip >= 0 else -1)

        graph._lanes, graph._lane_colors = list(self._lanes), list(self._lane_colors)
        graph._next_color = self._next_color
        graph._widest = max(graph._widest, self._widest)
        return graph

    def row(self, index: int) -> GraphRow:
        """The row of the commit at ``index``, worked out (with those above it)
        if it hasn't been yet."""
        if not 0 <= index < len(self._commits):
            raise IndexError(index)

        if index >= len(self._rows):
            self.build(index + 1 - len(self._rows))

        return self._rows[index]

    def build(self, count: int) -> bool:
        """Work out up to ``count`` more rows. Returns whether every row is built."""
        rows, commits = self._rows, self._commits
        end = min(len(commits), len(rows) + max(count, 0))
        widest = self._widest

        while len(rows) < end:
            row = self._step(commits[len(rows)])
            rows.append(row)
            widest = max(widest, row.width)

            if len(rows) == 1:
                self._after_first = self._state()

        self._widest = widest
        return end == len(commits)

    def line_tip(self, lane: int, index: int) -> int:
        """The row of the first dot of the line in ``lane`` at the top of row
        ``index`` (a line that began above it): its branch tip, or what a merge's line
        comes down to. -1: none, or not worked out yet."""
        if not 0 <= lane < len(self._starts):
            return -1

        i = bisect_left(self._starts[lane], index) - 1
        return self._tips[lane][i] if i >= 0 else -1

    @property
    def rows_built(self) -> int:
        """How many rows have been worked out so far."""
        return len(self._rows)

    @property
    def complete(self) -> bool:
        """Whether every row is built."""
        return len(self._rows) == len(self._commits)

    @property
    def widest(self) -> int:
        """The most lanes any row built so far spans; 0 before the first."""
        return self._widest

    # ---- the layout ------------------------------------------------------------

    def _state(self) -> tuple[object, ...]:
        """All the next row follows from, besides its commit."""
        return tuple(self._lanes), tuple(self._lane_colors), self._next_color

    def _step(self, commit: Commit) -> GraphRow:
        lanes, colors = self._lanes, self._lane_colors
        index = len(self._rows)
        lane = self._waiting_for(commit.sha)
        # Lines only change lane in a bottom half: the top half is straight down.
        upper = tuple((i, i, colors[i]) for i, s in enumerate(lanes) if s is not None)

        if lane < 0:  # a branch tip
            lane = self._free_lane()
            colors[lane] = self._new_color(lane)
            self._begin(lane, index, index)
        else:
            self._reached(lane, index)

        color = colors[lane]
        lanes[lane] = None
        lower: list[Line] = []
        done: set[int] = set()  # lanes this row has drawn the bottom half of
        parents = tuple(dict.fromkeys(commit.parents))  # a parent named twice is one line

        if parents:
            first = parents[0]
            other = self._waiting_for(first)

            if other < 0:  # the first parent continues in this lane
                lanes[lane] = first
                lower.append((lane, lane, color))
                done.add(lane)
            elif other < lane:  # this lane joins the one left of it
                lower.append((lane, other, colors[other]))
            else:  # the lane right of it joins this one
                lanes[lane], lanes[other] = first, None
                lower += [(lane, lane, color), (other, lane, colors[other])]
                done |= {lane, other}

        for parent in parents[1:]:
            target = self._waiting_for(parent)

            if target < 0:
                target = self._free_lane()
                lanes[target] = parent
                colors[target] = self._new_color(target)
                done.add(target)
                self._begin(target, index, -1)

            lower.append((lane, target, colors[target]))

        lower.extend((i, i, colors[i]) for i, s in enumerate(lanes)
                     if s is not None and i not in done)

        while lanes and lanes[-1] is None:
            lanes.pop()
            colors.pop()

        return GraphRow(lane=lane, color=color, upper=self._drawn(upper),
                        lower=self._drawn(lower), width=_span(lane, upper, lower))

    def _begin(self, lane: int, index: int, tip: int) -> None:
        """A line begins in ``lane`` at row ``index``; ``tip``: its first dot's row."""
        while len(self._starts) <= lane:
            self._starts.append([])
            self._tips.append([])

        self._starts[lane].append(index)
        self._tips[lane].append(tip)

    def _reached(self, lane: int, index: int) -> None:
        """Row ``index`` has a dot in ``lane``: the first, if its line has none yet."""
        tips = self._tips[lane] if lane < len(self._tips) else []

        if tips and tips[-1] < 0:
            tips[-1] = index

    def _drawn(self, lines: Iterable[Line]) -> tuple[Line, ...]:
        """The lines that are drawn (a lane below the cap), each shared, as a shared
        tuple (RZG-158)."""
        shared = self._shared
        kept = tuple(shared.setdefault(line, line) for line in lines
                     if line[0] < GRAPH_MAX_LANES or line[1] < GRAPH_MAX_LANES)
        return shared.setdefault(kept, kept)  # type: ignore[return-value]

    def _waiting_for(self, sha: str) -> int:
        """The lane waiting for ``sha``, or -1."""
        try:
            return self._lanes.index(sha)
        except ValueError:
            return -1

    def _free_lane(self) -> int:
        """The leftmost free lane, made if there is none. It's marked taken (with
        an empty sha) until the caller says what it waits for."""
        lanes = self._lanes

        for i, s in enumerate(lanes):
            if s is None:
                lanes[i] = ""
                return i

        lanes.append("")
        self._lane_colors.append(0)
        return len(lanes) - 1

    def _new_color(self, lane: int) -> int:
        """The next colour in turn that no other open lane has; failing that, one
        its neighbours don't have; failing that, the next in turn."""
        lanes, colors = self._lanes, self._lane_colors
        used = {colors[i] for i, s in enumerate(lanes) if i != lane and s is not None}
        near = {colors[i] for i in (lane - 1, lane + 1)
                if 0 <= i < len(lanes) and lanes[i] is not None}
        turn = [(self._next_color + k) % self._colors for k in range(self._colors)]
        color = next((c for c in turn if c not in used),
                     next((c for c in turn if c not in near), turn[0]))
        self._next_color = (color + 1) % self._colors
        return color
