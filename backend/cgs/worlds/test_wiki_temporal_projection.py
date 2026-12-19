from itertools import product
from random import Random
from unittest import TestCase

from .wiki_temporal import ZERO, SharedPlacement, UpperBound
from .wiki_temporal_projection import project_exists


class TemporalProjectionTests(TestCase):
    def test_independent_finite_oracle_preserves_exact_existential_placements(self):
        random = Random(7103)
        names = (ZERO, "a", "b", "q")
        examined = 0
        for _ in range(40):
            bounds = [UpperBound(name, ZERO, 3) for name in names[1:]]
            for index in range(5):
                left, right = random.sample(names, 2)
                bounds.append(UpperBound(left, right, random.randint(-3, 3), (f"input-{index}",)))
            graph = SharedPlacement(names[1:], bounds)
            projected = project_exists(graph, "q")
            for a, b in product(range(4), repeat=2):
                expected = False
                for q in range(4):
                    values = {ZERO: 0, "a": a, "b": b, "q": q}
                    if all(values[term.left] - values[term.right] <= term.upper for term in bounds):
                        expected = True
                        break
                fixed = [UpperBound("a", ZERO, a), UpperBound(ZERO, "a", -a),
                         UpperBound("b", ZERO, b), UpperBound(ZERO, "b", -b)]
                actual = projected.fork(fixed).conjunction(()).state != "conflict"
                self.assertEqual(actual, expected, (bounds, a, b))
                examined += 1
        self.assertEqual(examined, 640)

    def test_cycle_scope_projects_to_authored_order_without_a_representative_tick(self):
        base = SharedPlacement(["o", "e", "q"])
        # First edge holds before o; the opposite edge starts at e.
        cycle = base.fork([UpperBound("q", "o", -1, ("a-to-b",)),
                           UpperBound("e", "q", 0, ("b-to-a",))])
        guard = project_exists(cycle, "q")
        self.assertEqual(guard.decide(UpperBound("e", "o", -1)).state, "proven")
        plain = project_exists(base, "q")
        self.assertEqual(plain.conjunction(guard.constraints).state, "undetermined")
        impossible = SharedPlacement(["o", "q"], [UpperBound("q", "o", -1), UpperBound("o", "q", 0)])
        self.assertEqual(project_exists(impossible, "q").conjunction(()).state, "conflict")
        guaranteed = SharedPlacement(["q"], [UpperBound(ZERO, "q", -5), UpperBound("q", ZERO, 9)])
        self.assertEqual(project_exists(guaranteed, "q").conjunction(()).state, "proven")

    def test_tick_zero_origin_and_negative_base_are_not_erased(self):
        exact_zero = SharedPlacement(["q", "a"], [UpperBound("q", ZERO, 0), UpperBound("a", "q", 0)])
        projected = project_exists(exact_zero, "q")
        self.assertEqual(projected.decide(UpperBound("a", ZERO, 0)).state, "proven")
        contradiction = SharedPlacement(["q", "a"], [UpperBound("q", "a", -1, ("first",)),
                                                    UpperBound("a", "q", -1, ("second",))])
        result = project_exists(contradiction, "q").conjunction(())
        self.assertEqual(result.state, "conflict")
        self.assertTrue({"first", "second"} <= set(result.evidence))
        with self.assertRaises(ValueError):
            project_exists(exact_zero, ZERO)
