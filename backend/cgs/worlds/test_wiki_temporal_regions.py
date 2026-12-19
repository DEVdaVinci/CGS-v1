from graphlib import CycleError, TopologicalSorter
import json
from unittest import TestCase

from .wiki_temporal import SharedPlacement, UpperBound
from .wiki_temporal_regions import RegionProgress, RegionalValue, evaluate_regions
from .wiki_work_budget import WorkBudgetExceeded


class TemporalRegionTests(TestCase):
    def test_restart_retains_completed_regions_without_accepting_the_prefix(self):
        calls = []
        def predicate(frame):
            before = frame.test(UpperBound("d", "o", -1))
            calls.append(before)
            if not before and len(calls) == 2:
                raise WorkBudgetExceeded("test interruption after a completed leaf")
            return RegionalValue("value", json.dumps(before), ("permitted-proof",), {"case": before})
        progress = RegionProgress()
        with self.assertRaises(WorkBudgetExceeded):
            evaluate_regions(SharedPlacement(["o", "d"]), predicate, progress=progress)
        self.assertEqual(len(progress.state["complete"]), 1)
        self.assertEqual(len(progress.state["pending"]), 1)
        reopened = RegionProgress(json.loads(json.dumps(progress.state)))
        result = evaluate_regions(SharedPlacement(["o", "d"]), predicate, progress=reopened)
        self.assertEqual(calls, [True, False, False])
        self.assertEqual(result.state, "undetermined")
        self.assertIsNone(result.value_json)
        self.assertEqual(len(result.alternatives), 2)
        self.assertEqual({leaf.value.details["case"] for leaf in result.alternatives}, {True, False})
        self.assertEqual(reopened.state["pending"], [])
        with self.assertRaisesRegex(ValueError, "source graphs"):
            evaluate_regions(SharedPlacement(["o", "d"], [UpperBound("o", "d", -1)]), predicate,
                             progress=RegionProgress(progress.state))

    def test_shared_override_and_class_switch_keep_value_and_conditional_sources(self):
        def inherited(frame):
            if frame.test(UpperBound("d", "o", -1)):
                return RegionalValue.known("10", ("own-override",))
            # Parent evidence/coverage is consulted only after own value ends.
            self.assertTrue(frame.test(UpperBound("o", "d", 0)))
            return RegionalValue.known("10", ("class-b", "parent-rating", "complete-parent-coverage"))
        result = evaluate_regions(SharedPlacement(["o", "d"]), inherited)
        self.assertEqual((result.state, result.value_json), ("value", '"10"'))
        self.assertEqual(len(result.alternatives), 2)
        self.assertEqual({leaf.value.evidence for leaf in result.alternatives},
                         {("own-override",), ("class-b", "parent-rating", "complete-parent-coverage")})
        self.assertTrue(all(not condition.evidence for leaf in result.alternatives for condition in leaf.conditions))

    def test_distinct_occurrences_allow_a_real_five_or_ten_ambiguity(self):
        def inherited(frame):
            if frame.test(UpperBound("d", "override-end", -1)):
                return RegionalValue.known("10")
            return RegionalValue.known("5" if frame.test(UpperBound("d", "class-change", -1)) else "10")
        result = evaluate_regions(SharedPlacement(["override-end", "class-change", "d"]), inherited)
        self.assertEqual(result.state, "undetermined")
        self.assertEqual({leaf.value.value_json for leaf in result.alternatives}, {'"5"', '"10"'})

    def test_cycles_are_checked_on_jointly_active_edges(self):
        def acyclic_by_region(frame):
            before = frame.test(UpperBound("d", "o", -1))
            edges = {"a": {"b"}, "b": set()} if before else {"a": set(), "b": {"a"}}
            tuple(TopologicalSorter(edges).static_order())
            return RegionalValue.known(True)
        self.assertEqual(evaluate_regions(SharedPlacement(["o", "d"]), acyclic_by_region).state, "value")
        def sometimes_cyclic(frame):
            edges = {"a": {"b"}, "b": set() if frame.test(UpperBound("d", "o", -1)) else {"a"}}
            try:
                tuple(TopologicalSorter(edges).static_order())
            except CycleError:
                return RegionalValue("conflict", evidence=("cycle-a-b",))
            return RegionalValue.known(True)
        result = evaluate_regions(SharedPlacement(["o", "d"]), sometimes_cyclic)
        self.assertEqual(result.state, "undetermined")
        self.assertEqual({leaf.value.state for leaf in result.alternatives}, {"value", "conflict"})

    def test_infeasible_base_never_calls_evaluator_and_unfinished_never_returns_a_prefix(self):
        graph = SharedPlacement(["o", "d"], [UpperBound("o", "d", -1, ("first",)), UpperBound("d", "o", -1, ("second",))])
        def forbidden(_):
            self.fail("An impossible base has no admissible state to evaluate.")
        self.assertEqual(evaluate_regions(graph, forbidden).state, "conflict")
        points = ["d", *(str(i) for i in range(9))]
        def combinations(frame):
            return RegionalValue.known([frame.test(UpperBound("d", str(i), -1)) for i in range(9)])
        with self.assertRaises(WorkBudgetExceeded):
            evaluate_regions(SharedPlacement(points), combinations)
