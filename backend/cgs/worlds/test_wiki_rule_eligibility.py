from decimal import Decimal
from unittest import TestCase
from uuid import uuid4

from .wiki_rule_eligibility import UnsupportedEligibilityExpression, evaluate_rating_requirements


def ward_step_expression(a="a", b="b"):
    def comparison(trait, minimum):
        read = {
            "kind": "call",
            "operator": "O02",
            "clause": str(uuid4()),
            "args": [],
            "bindings": {
                "subject": {"kind": "role", "name": "holder"},
                "field": {"kind": "const", "value": {"kind": "text", "value": "actual_rating"}},
                "qualifier": {"kind": "const", "value": {"kind": "ref", "ref": {"kind": "trait", "id": trait}}},
            },
        }
        threshold = {
            "kind": "const",
            "value": {"kind": "quantity", "decimal": minimum, "unit": "rating_level"},
        }
        return {"kind": "call", "operator": "O03.GE", "clause": str(uuid4()), "args": [read, threshold], "bindings": {}}

    return {
        "kind": "call", "operator": "O04", "clause": str(uuid4()),
        "args": [comparison(a, "5"), comparison(b, "10")], "bindings": {},
    }


class RatingEligibilityTests(TestCase):
    def test_any_rating_passes_when_either_alternative_satisfies_its_minimum(self):
        expression = ward_step_expression()
        expression["operator"] = "O05"
        expression["args"][0]["args"][1]["value"]["decimal"] = "10"
        for a, b, expected in (
            (5, 5, "failed"), (10, 5, "passed"), (5, 10, "passed"),
            (5, None, "unresolved"), (10, None, "passed"),
        ):
            with self.subTest(a=a, b=b):
                values = {"a": Decimal(a), "b": Decimal(b) if b is not None else None}
                result = evaluate_rating_requirements(expression, values.__getitem__)
                self.assertEqual(result.status, expected)
                self.assertEqual(result.requirements.clause, expression["clause"])

    def test_ward_step_uses_distinct_traits(self):
        expression = ward_step_expression()
        a, b = (
            term["args"][0]["bindings"]["qualifier"]["value"]["ref"]["id"]
            for term in expression["args"]
        )
        self.assertNotEqual(a, b)
        for first, second, expected in (
            (10, 5, "failed"),
            (5, 10, "passed"),
            (5, None, "unresolved"),
            (4, None, "failed"),
        ):
            with self.subTest(first=first, second=second):
                ratings = {a: Decimal(first), b: Decimal(second) if second is not None else None}
                result = evaluate_rating_requirements(expression, ratings.__getitem__)
                self.assertEqual(result.status, expected)
                self.assertEqual([check.actual for check in result.checks], [ratings[a], ratings[b]])

    def test_intentional_trait_reuse_remains_valid_for_two_distinct_clauses(self):
        expression = ward_step_expression()
        first, second = [term["args"][0]["bindings"]["qualifier"]["value"]["ref"] for term in expression["args"]]
        second["id"] = first["id"]
        result = evaluate_rating_requirements(expression, {first["id"]: Decimal(10)}.__getitem__)
        self.assertEqual(result.status, "passed")
        self.assertEqual([check.actual for check in result.checks], [Decimal(10), Decimal(10)])
        self.assertEqual(len({check.requirement.clause for check in result.checks}), 2)

    def test_incompatible_threshold_stops_before_rating_reads(self):
        expression = ward_step_expression()
        expression["args"][1]["args"][1]["value"]["unit"] = "Focus"

        def read_rating(_trait_id):
            self.fail("An unsupported expression should fail before reading evidence")

        with self.assertRaises(UnsupportedEligibilityExpression):
            evaluate_rating_requirements(expression, read_rating)
