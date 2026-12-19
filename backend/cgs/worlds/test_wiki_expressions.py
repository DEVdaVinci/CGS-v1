from unittest import TestCase
from uuid import uuid4

from .wiki_expressions import InvalidExpression, evaluate_expression, validate_expression


def literal(kind, **values):
    return {"kind": "const", "value": {"kind": kind, **values}}


def call(operator, *args, **bindings):
    return {"kind": "call", "operator": operator, "clause": str(uuid4()), "args": list(args), "bindings": bindings}


def quantity(value, unit="kg"):
    return literal("quantity", decimal=value, unit=unit)


class TypedExpressionTests(TestCase):
    def test_collection_transport_does_not_infer_set_or_sequence_comparison(self):
        value = literal("collection", members=[quantity("1")["value"]])
        with self.assertRaisesRegex(InvalidExpression, "comparison profile"):
            validate_expression(call("O03.EQ", value, value), lambda *args: None, {})

    def test_conflicting_relationship_candidates_do_not_become_a_false_lookup(self):
        target = {"id": str(uuid4()), "kind": "place"}
        expression = call("O07", subject=literal("ref", ref={"id": str(uuid4()), "kind": "place"}),
            field=literal("text", value="located_in"), target=literal("ref", ref=target), coverage=literal("boolean", value=True))
        validate_expression(expression, lambda *args: ("ref", "place"), {})
        value = evaluate_expression(expression, {}, lambda *args: ([{"kind": "unknown", "reason": "Conflicting locations"}], [], {}))[0]
        self.assertEqual(value["kind"], "unknown")

    def run_expression(self, expression):
        validate_expression(expression, lambda *args: None, {})
        return evaluate_expression(expression, {}, lambda *args: ([], [], {}))[0]

    def test_exact_units_arithmetic_and_classification(self):
        total = call("O09", quantity("400"), quantity("100000", "g"))
        scaled = call("O11", total, quantity("2", "scalar"))
        self.assertEqual(self.run_expression(scaled), {"kind": "quantity", "decimal": "1000.000", "unit": "kg"})
        expression = call("O03.LE", total, quantity("0.5", "tonne"))
        self.assertEqual(self.run_expression(expression), {"kind": "boolean", "value": True})
        self.assertEqual(self.run_expression(call("O08", quantity("750", "g"), unit=literal("text", value="kg"))),
                         {"kind": "quantity", "decimal": "0.750", "unit": "kg"})

    def test_invalid_types_and_unused_branch_are_rejected(self):
        for expression in (
            call("O03.LE", quantity("1"), quantity("1", "cm")),
            call("O09", quantity("1"), literal("boolean", value=True)),
            call("O15", literal("boolean", value=True), quantity("1"), literal("text", value="bad")),
            call("O04"),
        ):
            with self.assertRaises(InvalidExpression):
                self.run_expression(expression)

    def test_unknown_conditional_preserves_both_arms_without_visiting_them(self):
        selector = {"kind": "role", "name": "selection"}
        subject = literal("ref", ref={"id": str(uuid4()), "kind": "item"})
        mass = call("O02", subject=subject, field=literal("text", value="mass_kg"))
        declared = quantity("0.500", "kg")
        expression = call("O15", selector, mass, declared)
        self.assertEqual(validate_expression(expression, lambda *args: ("quantity", "kg"),
            {"selection": ("boolean", None)}), ("quantity", "kg"))

        def no_read(*args):
            self.fail("Unselected value arms must not perform a read.")

        unknown = {"kind": "unknown", "reason": "Selection is unresolved."}
        value, reasons, dependencies = evaluate_expression(expression, {"selection": unknown}, no_read,
            describe_conditional_values=True)
        self.assertEqual(value["kind"], "unknown")
        self.assertEqual(dependencies, [])
        reason, = reasons
        self.assertEqual((reason["code"], reason["clause"], reason["evidence"]),
            ("CONDITIONAL_VALUE_ALTERNATIVES", expression["clause"], []))
        self.assertEqual(reason["actual"]["members"], [
            {"kind": "text", "value": "when_true"}, {"kind": "unknown", "reason": "The O02 expression was not evaluated."},
            {"kind": "text", "value": "when_false"}, declared["value"],
        ])
        self.assertEqual(evaluate_expression(expression, {"selection": unknown}, no_read), (value, [], []))
        self.assertEqual(evaluate_expression(expression, {"selection": {"kind": "boolean", "value": False}}, no_read,
            describe_conditional_values=True), (declared["value"], [], []))

    def test_division_is_exact_or_explicitly_unsupported(self):
        self.assertEqual(self.run_expression(call("O12", quantity("9"), quantity("2", "scalar")))["decimal"], "4.5")
        for divisor in ("0", "3"):
            with self.assertRaises(InvalidExpression):
                self.run_expression(call("O12", quantity("1"), quantity(divisor, "scalar")))

    def test_node_and_depth_bounds(self):
        expression = literal("boolean", value=True)
        for _ in range(34):
            expression = call("O06", expression)
        with self.assertRaises(InvalidExpression):
            self.run_expression(expression)
