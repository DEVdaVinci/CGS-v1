from itertools import combinations, product
from unittest import TestCase

from .wiki_temporal import ZERO, SharedPlacement, UpperBound
from .wiki_temporal_slots import MAX_RECORDS, StandingRecord, resolve_standing
from .wiki_work_budget import WorkBudgetExceeded


class StandingTemporalTests(TestCase):
    def test_early_door_standing_effect_requires_order_and_independent_coverage(self):
        before = UpperBound("o", "d", -1, ("order",))
        graph = SharedPlacement(["o", "d"], [before])
        rows = [StandingRecord.capture("closed", "Closed", [UpperBound("d", "o", -1)], ["original-closed"]),
                StandingRecord.capture("open", "Open", [UpperBound("o", "d", 0)], ["canonical-opening"])]
        known = resolve_standing(graph, rows, coverage_evidence=("authoritative-complete-producers",))
        self.assertEqual((known.state, known.value_json), ("value", '"Open"'))
        self.assertIn("canonical-opening", known.evidence)
        self.assertIn("order", known.evidence)
        self.assertEqual(resolve_standing(graph, rows).state, "undetermined")
        unknown_order = resolve_standing(SharedPlacement(["o", "d"]), rows, coverage_evidence=("complete",))
        self.assertEqual(unknown_order.state, "undetermined")
        self.assertEqual(unknown_order.possible_values, ('"Closed"', '"Open"'))
        conflict = resolve_standing(graph.fork([UpperBound("d", "o", -1, ("contradiction",))]), rows,
                                    coverage_evidence=("complete",))
        self.assertEqual(conflict.state, "conflict")

    def test_potential_close_close_at_departure_and_no_predecessor_resurrection(self):
        rows = [StandingRecord.capture("closed", "Closed", [UpperBound("d", "o", -1)]),
                StandingRecord.capture("open", "Open", [UpperBound("o", "d", 0), UpperBound("d", "c", -1)])]
        graph = SharedPlacement(["o", "d", "c"], [UpperBound("o", "d", -1), UpperBound("o", "c", -1)])
        self.assertEqual(resolve_standing(graph, rows, coverage_evidence=("complete",)).state, "undetermined")
        at_close = graph.fork([UpperBound("d", "c", 0), UpperBound("c", "d", 0)])
        self.assertEqual(resolve_standing(at_close, rows, coverage_evidence=("complete",)).state, "absent")
        after_close = graph.fork([UpperBound("c", "d", -1)])
        result = resolve_standing(after_close, rows, coverage_evidence=("complete",))
        self.assertEqual(result.state, "absent")
        self.assertNotIn('"Closed"', result.possible_values)

    def test_correlated_alternatives_can_agree_without_one_universal_record(self):
        graph = SharedPlacement(["d", "c"])
        before = StandingRecord.capture("before", "Open", [UpperBound("d", "c", -1)])
        after = StandingRecord.capture("after", "Open", [UpperBound("c", "d", 0)])
        self.assertEqual([graph.conjunction(row.validity).state for row in (before, after)], ["undetermined"] * 2)
        self.assertEqual(resolve_standing(graph, [before, after], coverage_evidence=("complete",)).state, "value")
        other = StandingRecord.capture("other", "Closed")
        self.assertEqual(resolve_standing(graph, [before, after, other], coverage_evidence=("complete",)).state, "conflict")

    def test_slot_results_match_an_independent_finite_history_oracle(self):
        points = ("o", "d", "c")
        bounds = [UpperBound(point, ZERO, 2) for point in points]
        order = [UpperBound(a, b, -1) for a in points for b in points if a != b]
        variants = [
            [StandingRecord.capture("closed", "Closed", [UpperBound("d", "o", -1)]),
             StandingRecord.capture("open", "Open", [UpperBound("o", "d", 0)])],
            [StandingRecord.capture("closed", "Closed", [UpperBound("d", "o", -1)]),
             StandingRecord.capture("open", "Open", [UpperBound("o", "d", 0), UpperBound("d", "c", -1)])],
            [StandingRecord.capture("first", "Open", [UpperBound("o", "d", 0)]),
             StandingRecord.capture("second", "Closed", [UpperBound("c", "d", 0)])],
        ]
        checked = 0
        for size in range(3):
            for selected in combinations(order, size):
                histories = [{ZERO: 0, **dict(zip(points, values))} for values in product(range(3), repeat=3)
                             if all(dict(zip(points, values))[edge.left] - dict(zip(points, values))[edge.right] <= edge.upper
                                    for edge in selected)]
                for rows in variants:
                    expected = set()
                    for history in histories:
                        active = {row.value_json for row in rows if all(history[term.left] - history[term.right] <= term.upper
                                                                      for term in row.validity)}
                        expected.add(("absent", None) if not active else ("value", next(iter(active))) if len(active) == 1
                                     else ("conflict", None))
                    state, value = ("conflict", None) if not histories else next(iter(expected)) if len(expected) == 1 else ("undetermined", None)
                    actual = resolve_standing(SharedPlacement(points, [*bounds, *selected]), rows, coverage_evidence=("complete",))
                    self.assertEqual((actual.state, actual.value_json), (state, value), (selected, rows))
                    checked += 1
        self.assertEqual(checked, 66)

    def test_empty_inventory_and_record_limit_are_explicit(self):
        self.assertEqual(resolve_standing(SharedPlacement([]), []).state, "undetermined")
        self.assertEqual(resolve_standing(SharedPlacement([]), [], coverage_evidence=("complete",)).state, "absent")
        with self.assertRaises(WorkBudgetExceeded):
            resolve_standing(SharedPlacement([]), (StandingRecord.capture(str(index), "Open") for index in range(MAX_RECORDS + 1)),
                             coverage_evidence=("complete",))

    def test_inherited_override_and_class_switch_keep_the_same_event_identity(self):
        # Before O: own 10 overrides Class A's 5. At/after O: the own
        # override ends while Class B starts and supplies 10. A's 5 is never
        # effective in an admissible shared placement of the same occurrence.
        def candidates(class_change, override_end):
            return [StandingRecord.capture("own", "10", [UpperBound("d", override_end, -1)]),
                    StandingRecord.capture("class-b", "10", [UpperBound(class_change, "d", 0),
                        UpperBound(override_end, "d", 0)]),
                    StandingRecord.capture("class-a", "5", [UpperBound("d", class_change, -1),
                        UpperBound(override_end, "d", 0)])]
        shared = resolve_standing(SharedPlacement(["o", "d"]), candidates("o", "o"), coverage_evidence=("complete",))
        self.assertEqual((shared.state, shared.value_json), ("value", '"10"'))
        self.assertNotIn('"5"', shared.possible_values)
        independent = resolve_standing(SharedPlacement(["c", "e", "d"]), candidates("c", "e"), coverage_evidence=("complete",))
        self.assertEqual(independent.state, "undetermined")
        self.assertIn('"5"', independent.possible_values)
