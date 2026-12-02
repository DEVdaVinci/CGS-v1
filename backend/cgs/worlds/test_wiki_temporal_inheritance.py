import json
from unittest import TestCase

from .wiki_temporal import SharedPlacement, UpperBound
from .wiki_temporal_slots import StandingRecord
from .wiki_temporal_inheritance import InheritedFact, evaluate_inherited_inventory


class TemporalInheritanceTests(TestCase):
    def test_fixed_inventory_limit_is_named_instead_of_an_evaluator_error(self):
        from .wiki_temporal import TemporalProfileExceeded
        from .wiki_temporal_inheritance import prepare_inherited_inventory, MAX_INVENTORY_ENTRIES
        with self.assertRaises(TemporalProfileExceeded):
            prepare_inherited_inventory("actor", "actual_rating", [],
                {"actor": "person", **{str(i): "class" for i in range(MAX_INVENTORY_ENTRIES)}}, lambda *args: None)

    def fact(self, identity, entry, field, value, validity=(), *, qualifier=None, standing=False):
        return InheritedFact(entry, field, qualifier, None, standing,
            StandingRecord.capture(identity, value, validity, (identity,)))

    def corpus(self, change="o", end="o"):
        return [self.fact("own", "actor", "actual_rating", "10", [UpperBound("d", end, -1)], qualifier="trait"),
            self.fact("class-a-link", "actor", "character_class", "a", [UpperBound("d", change, -1)]),
            self.fact("class-b-link", "actor", "character_class", "b", [UpperBound(change, "d", 0)], standing=True),
            self.fact("a-rating", "a", "actual_rating", "5", qualifier="trait"),
            self.fact("b-rating", "b", "actual_rating", "10", qualifier="trait")]

    def test_actual_precedence_preserves_the_shared_event_invariant(self):
        coverage = lambda *args: ("stipulated-complete-history",)
        kinds = {"actor": "person", "a": "class", "b": "class"}
        result = evaluate_inherited_inventory(SharedPlacement(["o", "d"]), "actor", "actual_rating", self.corpus(),
            kinds, coverage, qualifier_id="trait")
        self.assertEqual((result.state, json.loads(result.value_json)), ("value", {"value": "10", "unit": None}))
        self.assertEqual(len(result.alternatives), 2)
        self.assertNotIn("a-rating", result.evidence)
        self.assertIn("own", result.evidence)
        self.assertIn("b-rating", result.evidence)
        independent = evaluate_inherited_inventory(SharedPlacement(["c", "e", "d"]), "actor", "actual_rating",
            self.corpus("c", "e"), kinds, coverage, qualifier_id="trait")
        self.assertEqual(independent.state, "undetermined")
        self.assertEqual({json.loads(leaf.value.value_json)["value"] for leaf in independent.alternatives}, {"5", "10"})

    def test_parent_coverage_is_not_required_on_the_masked_own_branch(self):
        def coverage(frame, purpose, *_):
            return ("own-absence",) if purpose == "own_absence" else None
        result = evaluate_inherited_inventory(SharedPlacement(["o", "d"]), "actor", "actual_rating", self.corpus(),
            {"actor": "person", "a": "class", "b": "class"}, coverage, qualifier_id="trait")
        self.assertEqual(result.state, "undetermined")
        self.assertEqual({leaf.value.state for leaf in result.alternatives}, {"value", "undetermined"})
        self.assertNotIn("a-rating", result.evidence)
        self.assertNotIn("b-rating", result.evidence)

    def test_joint_parent_cycles_and_direct_masking_use_the_existing_slot_rules(self):
        facts = [self.fact("actor-a", "actor", "character_class", "a"),
            self.fact("a-b", "a", "inherits_from", "b"),
            self.fact("b-a", "b", "inherits_from", "a", [UpperBound("o", "d", 0)])]
        args = (SharedPlacement(["o", "d"]), "actor", "actual_rating", facts,
                {"actor": "person", "a": "class", "b": "class"}, lambda *args: ("complete",))
        result = evaluate_inherited_inventory(*args, qualifier_id="trait")
        self.assertEqual(result.state, "undetermined")
        self.assertEqual({leaf.value.state for leaf in result.alternatives}, {"absent", "conflict"})
        own = self.fact("explicit-own", "actor", "actual_rating", "12", qualifier="trait")
        masked = evaluate_inherited_inventory(args[0], args[1], args[2], [*facts, own], args[4],
            lambda *args: None, qualifier_id="trait")
        self.assertEqual(json.loads(masked.value_json)["value"], "12")
        self.assertEqual(len(masked.alternatives), 1)
