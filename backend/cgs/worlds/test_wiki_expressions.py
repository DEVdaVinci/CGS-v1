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
