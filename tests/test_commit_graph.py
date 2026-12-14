import random
import unittest
from datetime import datetime, timezone

from rzgit.core.commit_graph import GRAPH_MAX_LANES, CommitGraph, GraphRow
from rzgit.git.git_models import Commit

DATE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def commits(spec: str) -> list[Commit]:
    """``"c:b a b:a a:"``: each commit, newest first, with its parents after the colon."""
    out = []

    for item in spec.split():
        sha, _, parents = item.partition(":")
        out.append(Commit(sha, "A", DATE, sha, parents=tuple(p for p in parents.split(",") if p)))

    return out


def rows(graph: CommitGraph) -> list[GraphRow]:
    return [graph.row(i) for i in range(len(graph))]


def tips(graph: CommitGraph) -> list[dict[int, int]]:
    """Each row's ``line_tip`` for each lane passing its top."""
    return [{lane: graph.line_tip(lane, i) for lane, _b, _c in row.upper}
            for i, row in enumerate(rows(graph))]


def walked_tip(graph: CommitGraph, lane: int, index: int) -> int:
    """``line_tip`` the slow way: up from ``index`` along what feeds ``lane`` below
    each row to where its line began, then (a merge's line) down to its first dot."""
    r = index - 1

    while True:
        row = graph.row(r)
        upper = {a for a, _b, _c in row.upper}

        if row.lane == lane:
            continues = bool(row.lower) and row.lower[0][:2] == (lane, lane)

            if not continues:
                break  # its first parent went elsewhere: a merge's line opened the lane
            if lane not in upper:
                return r  # a branch tip
        elif (lane, lane) not in {line[:2] for line in row.lower}:
            break  # the line comes from this row's dot: a merge's

        r -= 1

    while True:  # a merge's line: down to the dot it reaches
        r += 1
        row = graph.row(r)

        if row.lane == lane:
            return r
        if (lane, lane) not in {line[:2] for line in row.lower}:
            return -1  # it joined another lane first: no dot of its own


class CommitGraphTests(unittest.TestCase):
    def test_a_straight_history_is_one_lane(self):
        graph = CommitGraph(commits("c:b b:a a:"))
        c, b, a = rows(graph)
        self.assertEqual([r.lane for r in (c, b, a)], [0, 0, 0])
        self.assertEqual(c.upper, ())  # the tip: nothing above it
        self.assertEqual(c.lower, ((0, 0, c.color),))
        self.assertEqual(b.upper, ((0, 0, c.color),))
        self.assertEqual(a.lower, ())  # the first commit: its lane ends
        self.assertEqual({r.color for r in (c, b, a)}, {c.color})
        self.assertEqual([r.width for r in (c, b, a)], [1, 1, 1])

    def test_a_merge_opens_a_lane_for_its_other_parent_and_it_joins_at_the_fork(self):
        # m merges x (a side branch off a) into b.
        graph = CommitGraph(commits("m:b,x b:a x:a a:"))
        m, b, x, a = rows(graph)
        self.assertEqual((m.lane, b.lane, x.lane, a.lane), (0, 0, 1, 0))
        side = m.lower[1][2]
        self.assertEqual(m.lower, ((0, 0, m.color), (0, 1, side)))  # the merge line
        self.assertNotEqual(side, m.color)
        self.assertEqual(b.lower, ((0, 0, m.color), (1, 1, side)))  # x's lane passes by
        self.assertEqual(x.color, side)
        self.assertEqual(x.lower, ((1, 0, m.color), (0, 0, m.color)))  # the fork: x's lane joins a's
        self.assertEqual(a.upper, ((0, 0, m.color),))
        self.assertEqual(m.width, 2)
        self.assertEqual(a.width, 1)

    def test_a_line_s_tip_is_where_it_began(self):
        """RZG-82: a branch tip, or what a merge's line comes down to; then -1 for a
        line whose first dot isn't worked out yet."""
        graph = CommitGraph(commits("m:b,x b:a x:a a:"))
        self.assertEqual(graph.line_tip(1, 2), -1)  # x's row isn't worked out yet
        self.assertEqual(graph.line_tip(0, 1), -1)  # nor anything
        graph.row(0)
        self.assertEqual(graph.line_tip(0, 1), 0)  # m: the tip of lane 0
        self.assertEqual(graph.line_tip(1, 2), -1)  # m's merge line: x not reached yet
        rows(graph)
        self.assertEqual(graph.line_tip(1, 2), 2)  # x itself
        self.assertEqual(graph.line_tip(1, 3), 2)
        self.assertEqual(graph.line_tip(0, 3), 0)
        self.assertEqual(graph.line_tip(5, 3), -1)  # no such lane

    def test_tips_match_a_walk_in_any_history(self):
        rng = random.Random(82)

        for trial in range(100):
            graph = CommitGraph(random_history(rng, rng.randint(2, 60)))

            with self.subTest(trial=trial):
                for i, row in enumerate(rows(graph)):
                    for lane, _b, _c in row.upper:
                        self.assertEqual(graph.line_tip(lane, i), walked_tip(graph, lane, i))

    def test_a_lane_right_of_a_fork_joins_the_left_one(self):
        # Tips t (lane 0) and u (lane 1) share the parent p.
        graph = CommitGraph(commits("t:p u:p p:"))
        t, u, p = rows(graph)
        self.assertEqual((t.lane, u.lane), (0, 1))
        self.assertEqual(u.lower, ((1, 0, t.color), (0, 0, t.color)))  # joins the lane waiting for p
        self.assertEqual(p.lane, 0)

    def test_the_left_lane_is_kept_when_the_right_one_waits_first(self):
        # u (lane 1) waits for p; then t, in lane 0, has p as its first parent: lane 1
        # joins lane 0, and lane 0 carries on with t's colour.
        graph = CommitGraph(commits("s:t,u u:p t:p p:"))
        s, u, t, p = rows(graph)
        self.assertEqual((s.lane, u.lane, t.lane, p.lane), (0, 1, 0, 0))
        self.assertEqual(t.lower, ((0, 0, s.color), (1, 0, u.color)))
        self.assertEqual(p.upper, ((0, 0, s.color),))

    def test_an_octopus_merge_opens_a_lane_per_other_parent(self):
        graph = CommitGraph(commits("m:a,b,c a: b: c:"))
        m = graph.row(0)
        self.assertEqual([line[:2] for line in m.lower], [(0, 0), (0, 1), (0, 2)])
        self.assertEqual(len({line[2] for line in m.lower}), 3)
        self.assertEqual(m.width, 3)
        self.assertEqual([graph.row(i).lane for i in (1, 2, 3)], [0, 1, 2])

    def test_a_merge_into_a_lane_already_waiting_joins_it(self):
        # x waits in lane 1 (from m1); m2 merges x too: no third lane.
        graph = CommitGraph(commits("m1:m2,x m2:a,x x:a a:"))
        m1, m2, *_ = rows(graph)
        self.assertEqual(m2.lower[:2], ((0, 0, m1.color), (0, 1, m1.lower[1][2])))
        self.assertEqual(max(r.width for r in rows(graph)), 2)

    def test_a_free_lane_is_reused_and_lanes_never_move(self):
        # Two side branches one after the other: the second takes lane 1 again.
        graph = CommitGraph(commits("m2:m1,y y:m1 m1:a,x x:a a:"))
        lanes = [r.lane for r in rows(graph)]
        self.assertEqual(lanes, [0, 1, 0, 1, 0])

    def test_a_new_lane_takes_a_colour_no_open_lane_has(self):
        graph = CommitGraph(commits("m:a,b,c,d a: b: c: d:"), colors=4)
        self.assertEqual(sorted(line[2] for line in graph.row(0).lower), [0, 1, 2, 3])

    def test_a_new_lane_skips_colours_still_open_even_far_away(self):
        # Four colours, used by m's lanes; d's and c's lanes close. When a's merge opens
        # lane 2, the next in turn (0) is lane 0's: not a neighbour, but still open.
        graph = CommitGraph(commits("m:a,b,c,d d: c: a:z,y b: y: z:"), colors=4)
        a = graph.row(3)
        self.assertEqual(a.color, 0)
        self.assertIn((0, 2, 2), a.lower)

    def test_a_lane_keeps_its_colour_down_the_column(self):
        graph = CommitGraph(commits("m:b,x b:c x:y y:c c:"))
        m, b, x, y, _c = rows(graph)
        side = x.color
        self.assertEqual(y.color, side)
        self.assertTrue(all(line[2] == m.color for line in b.lower if line[0] == 0))
        self.assertIn((1, 1, side), b.lower)

    def test_a_parent_named_twice_is_one_line(self):
        graph = CommitGraph(commits("m:a,a a:"))
        self.assertEqual(graph.row(0).lower, ((0, 0, graph.row(0).color),))

    def test_rows_are_worked_out_when_first_asked_for(self):
        graph = CommitGraph(commits("d:c c:b b:a a:"))
        self.assertEqual(graph.rows_built, 0)
        graph.row(1)
        self.assertEqual(graph.rows_built, 2)

        with self.assertRaises(IndexError):
            graph.row(4)

    def test_build_works_out_rows_a_slice_at_a_time_and_keeps_the_widest(self):
        # m merges x: rows m, b and x span two lanes; a and the tip t one.
        graph = CommitGraph(commits("t:m m:b,x b:a x:a a:"))
        self.assertEqual((graph.widest, graph.complete), (0, False))
        self.assertFalse(graph.build(1))
        self.assertEqual((graph.rows_built, graph.widest), (1, 1))
        self.assertFalse(graph.build(2))
        self.assertEqual((graph.rows_built, graph.widest), (3, 2))
        self.assertTrue(graph.build(10))  # stops at the last row
        self.assertEqual((graph.rows_built, graph.widest), (5, 2))
        self.assertTrue(graph.complete)
        self.assertEqual(graph.widest, max(r.width for r in rows(graph)))

    def test_a_row_keeps_only_drawn_lines_and_its_full_width(self):
        # RZG-158: an octopus merge of ten parents opens ten lanes side by side.
        wide = GRAPH_MAX_LANES + 2
        parents = [f"p{i}" for i in range(wide)]
        graph = CommitGraph(commits(f"m:{','.join(parents)} " + " ".join(f"{p}:r" for p in parents)
                                    + " r:"))
        m, p0 = graph.row(0), graph.row(1)
        self.assertEqual(m.width, wide)  # its lines into lanes 8 and 9 start in lane 0: kept
        self.assertEqual(len(m.lower), wide)
        self.assertEqual(p0.width, wide)  # the full width, so the row fades
        self.assertEqual([a for a, _b, _c in p0.upper], list(range(GRAPH_MAX_LANES)))
        self.assertTrue(all(min(a, b) < GRAPH_MAX_LANES for a, b, _c in p0.lower))
        self.assertEqual(graph.widest, wide)

    def test_rows_share_their_lines(self):
        # b and c pass x's lane by, with the same lanes open: the same line, the same tuple.
        graph = CommitGraph(commits("x:r a:b b:c c:r r:"))
        _x, _a, b, c, _r = rows(graph)
        self.assertIs(b.upper, c.upper)
        self.assertEqual(b.lower[1], (0, 0, b.upper[0][2]))
        self.assertIs(b.lower[1], c.lower[1])

    def test_a_row_made_directly_works_out_its_width(self):
        self.assertEqual(GraphRow(1, 0, ((0, 0, 0),), ((1, 3, 2),)).width, 4)
        self.assertEqual(GraphRow(1, 0, (), (), 9).width, 9)

    def test_asking_for_a_row_counts_towards_the_widest(self):
        graph = CommitGraph(commits("m:b,x b:a x:a a:"))
        graph.row(2)
        self.assertEqual((graph.rows_built, graph.widest), (3, 2))

    def test_a_page_carries_on_where_the_last_ended(self):
        spec = commits("m:b,x b:c x:c c:d,y d:e y:e e:")
        whole = rows(CommitGraph(spec))

        for cut in range(1, len(spec)):
            paged = CommitGraph(spec[:cut])
            first = rows(paged)  # the first page, drawn
            paged.extend(spec[cut:])
            self.assertEqual(rows(paged), whole, cut)
            self.assertTrue(all(a is b for a, b in zip(first, rows(paged))), cut)

    def test_a_tip_below_another_branch_opens_a_lane(self):
        # Two unrelated histories (a tip found further down: --date-order, a second root).
        graph = CommitGraph(commits("a: z:"))
        a, z = rows(graph)
        self.assertEqual((a.lane, z.lane), (0, 0))  # a's lane ended: z reuses it
        self.assertEqual(z.upper, ())
        self.assertEqual(z.width, 1)  # a lone commit: no lines at all


def random_history(rng: random.Random, size: int) -> list[Commit]:
    """A history newest first, as git might list it: branches forking off and merging."""
    made = [Commit("c0", "A", DATE, "c0")]
    tips = ["c0"]  # the branches' newest commits

    for n in range(1, size):
        sha = f"c{n}"

        if rng.random() < 0.25:  # a new branch from somewhere back
            parents: tuple[str, ...] = (rng.choice(made[-12:]).sha,)
            tips.append(sha)
        else:
            first = rng.choice(tips)
            others = [t for t in tips if t != first]
            parents = (first,)

            if others and rng.random() < 0.3:  # a merge of another branch
                parents = (first, rng.choice(others))
                tips.remove(parents[1])

            tips[tips.index(first)] = sha

        made.append(Commit(sha, "A", DATE, sha, parents=parents))

    return made[::-1]  # newest first: every commit above its parents


class PrependTests(unittest.TestCase):
    """Commits put before the first (a HEAD move that only added commits, RZG-138)."""

    def assertSameAsFresh(self, graph: CommitGraph, history: list[Commit]):
        fresh = CommitGraph(history)
        self.assertEqual(rows(graph), rows(fresh))
        self.assertEqual(graph.widest, fresh.widest)
        self.assertEqual(tips(graph), tips(fresh))  # the lines' tips too (RZG-82)

    def test_new_commits_on_a_straight_line_keep_the_old_rows(self):
        history = commits("e:d d:c c:b b:a a:")
        old = CommitGraph(history[2:])
        old.build(len(history) - 2)
        kept = old.row(1)
        graph = old.prepend(history[:2])
        self.assertIs(graph.row(3), kept)  # not worked out again
        self.assertSameAsFresh(graph, history)

    def test_a_graph_not_worked_out_yet_starts_over(self):
        history = commits("c:b b:a a:")
        graph = CommitGraph(history[1:]).prepend(history[:1])
        self.assertSameAsFresh(graph, history)

    def test_lanes_that_differ_below_the_old_first_commit_work_the_rows_out_again(self):
        # b becomes a second parent's lane above a: everything below moves.
        history = commits("m:a,x x:a a:")
        old = CommitGraph(history[2:])
        old.build(1)
        self.assertSameAsFresh(old.prepend(history[:2]), history)

    def test_any_split_of_any_history_gives_the_rows_of_a_fresh_graph(self):
        rng = random.Random(138)

        for trial in range(150):
            history = random_history(rng, rng.randint(2, 40))
            k = rng.randint(1, len(history) - 1)
            old = CommitGraph(history[k:])
            built = rng.randint(0, len(history) - k)
            old.build(built)

            with self.subTest(trial=trial, k=k, built=built):
                graph = old.prepend(history[:k])
                self.assertEqual(len(graph), len(history))
                self.assertSameAsFresh(graph, history)

    def test_commits_that_descend_from_the_first_mostly_keep_its_rows(self):
        # What a HEAD move prepends: each new commit's parents are the old first or new.
        rng, kept = random.Random(1380), 0

        for trial in range(100):
            history = random_history(rng, 30)
            added = on_top(rng, history[0].sha, rng.randint(1, 4))
            old = CommitGraph(history[:20])
            old.build(rng.randint(1, 20))
            graph = old.prepend(added)
            kept += len(graph._rows) > len(added) + 1
            graph.extend(history[20:])

            with self.subTest(trial=trial):
                self.assertSameAsFresh(graph, added + history)

        self.assertGreater(kept, 50)


def on_top(rng: random.Random, old: str, count: int) -> list[Commit]:
    """``count`` commits newest first whose parents are ``old`` or each other."""
    made: list[Commit] = []

    for n in range(count):
        shas = [old, *(c.sha for c in made)]
        parents = tuple(dict.fromkeys(rng.sample(shas, min(len(shas), rng.choice((1, 1, 2))))))
        made.append(Commit(f"n{n}", "A", DATE, f"n{n}", parents=parents))

    reachable = {made[-1].sha}  # what HEAD reaches: the newest and its ancestors

    for c in reversed(made):
        if c.sha in reachable:
            reachable.update(c.parents)

    return [c for c in reversed(made) if c.sha in reachable]
