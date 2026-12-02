from itertools import combinations, product
from unittest import TestCase

from .wiki_temporal import MAX_CONSTRAINTS, MAX_POINTS, ZERO, SharedPlacement, UpperBound, _Ledger
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, current_budget, work_budget


class SharedPlacementTests(TestCase):
    def test_integer_projection_matches_every_feasible_query_and_preserves_correlation(self):
        points = ("opening", "other", "query")
        choices = [UpperBound("opening", "other", -1), UpperBound("query", "opening", -1),
            UpperBound("other", "query", 0), UpperBound("query", ZERO, 0)]
        for size in range(len(choices) + 1):
            for selected in combinations(choices, size):
                bounds = [UpperBound(point, ZERO, 3, ("finite-clock",)) for point in points]
                graph = SharedPlacement(points, [*bounds, *selected])
                histories = [{ZERO: 0, **dict(zip(points, values))} for values in product(range(4), repeat=3)]
                queries = {row["query"] for row in histories if all(
                    row[edge.left] - row[edge.right] <= edge.upper for edge in [*bounds, *selected])}
                projection = graph.project_integer("query")
                if queries:
                    self.assertEqual(projection.state, "feasible")
                    self.assertEqual(set(range(projection.minimum, projection.maximum + 1)), queries)
                else:
                    self.assertEqual((projection.state, projection.minimum, projection.maximum), ("conflict", None, None))
        with self.assertRaises(ValueError):
            SharedPlacement(points).project_integer(ZERO)

    def test_early_departure_and_potential_closing_use_one_placement(self):
        before = UpperBound("opening", "departure", -1, ("order-opening-departure",))
        graph = SharedPlacement(["opening", "departure"], [before])
        after_start = UpperBound("opening", "departure", 0)
        decision = graph.decide(after_start)
        self.assertEqual(decision.state, "proven")
        self.assertEqual(decision.evidence, ("order-opening-departure",))
        # Strict order does not establish an elapsed duration of one tick.
        self.assertEqual(graph.decide(UpperBound("departure", "opening", 1)).state, "undetermined")
        potential_close = SharedPlacement(["opening", "departure", "closing"], [before,
            UpperBound("opening", "closing", -1, ("closing-after-opening",))])
        active = [after_start, UpperBound("departure", "closing", -1)]
        self.assertEqual(potential_close.conjunction(active).state, "undetermined")
        close_after = potential_close.fork([UpperBound("departure", "closing", -1, ("close-after-departure",))])
        self.assertEqual(close_after.conjunction(active).state, "proven")
        close_at_departure = potential_close.fork([
            UpperBound("departure", "closing", 0), UpperBound("closing", "departure", 0)])
        self.assertEqual(close_at_departure.conjunction(active).state, "refuted")

    def test_shared_identity_contradictions_and_tick_zero(self):
        graph = SharedPlacement(["opening", "departure"])
        opposite = [UpperBound("opening", "departure", -1, ("before",)),
                    UpperBound("departure", "opening", -1, ("after",))]
        self.assertEqual([graph.decide(edge).state for edge in opposite], ["undetermined"] * 2)
        self.assertEqual(graph.conjunction(opposite).state, "refuted")
        impossible = graph.fork(opposite).decide(UpperBound("opening", "opening", 0))
        self.assertEqual(impossible.state, "conflict")
        self.assertEqual(set(impossible.evidence), {"before", "after"})
        zero = SharedPlacement(["opening"], [UpperBound("opening", ZERO, 0, ("exact-zero",))])
        self.assertEqual(zero.decide(UpperBound(ZERO, "opening", 0)).state, "proven")
        self.assertEqual(zero.decide(UpperBound("opening", ZERO, -1)).state, "refuted")
        empty = zero.fork([UpperBound(ZERO, "opening", -1, ("strictly-positive",))])
        self.assertEqual(empty.decide(UpperBound("opening", ZERO, 0)).state, "conflict")

    def test_matches_exhaustive_integer_histories(self):
        # Independent oracle enumerates every placement, without shortest paths.
        points = ("a", "b", "c")
        bounded = [UpperBound(point, ZERO, 2, ("finite-clock",)) for point in points]
        edges = [UpperBound(a, b, upper, (f"{a}-{b}-{upper}",))
                 for a in points for b in points if a != b for upper in (-1, 0)]
        predicates = [UpperBound(a, b, upper) for a in points for b in points if a != b for upper in (-1, 0, 1)]
        checked = 0
        for size in range(4):
            for selected in combinations(edges, size):
                assignments = [{ZERO: 0, **dict(zip(points, values))} for values in product(range(3), repeat=3)]
                histories = [values for values in assignments if all(
                    values[edge.left] - values[edge.right] <= edge.upper for edge in selected)]
                graph = SharedPlacement(points, [*bounded, *selected])
                for predicate in predicates:
                    outcomes = {values[predicate.left] - values[predicate.right] <= predicate.upper for values in histories}
                    expected = "conflict" if not outcomes else "proven" if outcomes == {True} else "refuted" if outcomes == {False} else "undetermined"
                    self.assertEqual(graph.decide(predicate).state, expected, (selected, predicate))
                    checked += 1
        self.assertEqual(checked, 5382)

    def test_snapshot_and_outline_order_do_not_change_meaning(self):
        edge = UpperBound("o", "d", -1, ("canonical-order",))
        first = SharedPlacement(["o", "d"], [edge])
        reordered = SharedPlacement(["d", "o"], [edge])
        self.assertEqual(first.snapshot(), reordered.snapshot())
        snapshot = first.snapshot()
        reopened = SharedPlacement(snapshot["points"], [UpperBound(row["left"], row["right"], row["upper"],
            tuple(row["evidence"])) for row in snapshot["constraints"]])
        self.assertEqual(reopened.decide(edge), first.decide(edge))
        snapshot["points"].append("unrelated")
        snapshot["constraints"][0]["evidence"].append("changed-copy")
        self.assertNotEqual(snapshot, first.snapshot())

    def test_limits_remain_unfinished_and_forks_share_the_parent(self):
        with self.assertRaises(WorkBudgetExceeded):
            SharedPlacement((str(i) for i in range(MAX_POINTS + 1)))
        edge = UpperBound("a", "b", 0)
        with self.assertRaises(WorkBudgetExceeded):
            SharedPlacement(["a", "b"], (edge for _ in range(MAX_CONSTRAINTS + 1)))
        graph = SharedPlacement(["a", "b"], _ledger=_Ledger(12))
        with self.assertRaises(WorkBudgetExceeded):
            for _ in range(20):
                child = graph.fork([edge])
                self.assertIs(child._ledger, graph._ledger)
        limits = {"nodes": 3, "queries": 1, "bytes": 1024, "seconds": 5}
        with self.assertRaises(WorkBudgetExceeded):
            with work_budget(WorkBudget(limits)):
                SharedPlacement(["a", "b"]).decide(edge)
        self.assertIsNone(current_budget())

    def test_rejects_missing_points_and_inexact_or_reserved_inputs(self):
        for upper in (True, 0.5, "0"):
            with self.assertRaises(ValueError):
                UpperBound("a", "b", upper)
        with self.assertRaises(ValueError):
            SharedPlacement([ZERO])
        with self.assertRaises(ValueError):
            SharedPlacement(["a"], [UpperBound("a", "missing", 0)])
