"""Bounded typed predicates and exact arithmetic shared across rule domains."""

from decimal import Decimal, DecimalException, Inexact, localcontext
from uuid import NAMESPACE_URL, uuid5
from .wiki_work_budget import charge_nodes


class InvalidExpression(ValueError):
    pass


class UnsupportedCalculation(InvalidExpression):
    """A valid runtime question exceeds supported exact arithmetic."""


UNITS = {"g": ("mass", Decimal("0.001")), "kg": ("mass", Decimal(1)),
         "tonne": ("mass", Decimal(1000)), "cm": ("length", Decimal("0.01")),
         "m": ("length", Decimal(1))}
COMPARISONS = {"EQ", "NE", "LT", "LE", "GT", "GE"}


def compatible(left, right, *, units=UNITS):
    if left[0] == right[0] == "collection":
        return left[1] is None or right[1] is None or compatible(left[1], right[1], units=units)
    return left == right or (left[0] == right[0] == "quantity" and left[1] in units and right[1] in units
                             and units[left[1]][0] == units[right[1]][0])


def compare(relation, left, right):
    """The same comparison primitive serves rating, load and other predicates."""
    return {"EQ": lambda: left == right, "NE": lambda: left != right,
            "LT": lambda: left < right, "LE": lambda: left <= right,
            "GT": lambda: left > right, "GE": lambda: left >= right}[relation]()


def signature(value):
    kind = value["kind"]
    if kind == "quantity":
        number = Decimal(value["decimal"])
        if not number.is_finite() or len(number.as_tuple().digits) > 50 or abs(number.adjusted()) > 100:
            raise InvalidExpression("Quantity is outside the exact numeric profile.")
        return kind, value["unit"]
    if kind == "ref":
        return kind, value["ref"]["kind"]
    if kind in ("boolean", "text"):
        return kind, None
    if kind == "collection":
        types = []
        for member in value["members"]:
            charge_nodes()
            types.append(signature(member))
        if len(types) > 512 or any(item != types[0] for item in types):
            raise InvalidExpression("A bounded collection needs homogeneous typed members.")
        return "collection", types[0] if types else None
    raise InvalidExpression("Choose a supported typed literal.")


def validate_expression(root, read_type, roles, *, units=UNITS, typed_read=None, special_type=None):
    remaining = 512

    def visit(node, depth=0):
        charge_nodes()
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > 32:
            raise InvalidExpression("Expression exceeds 512 nodes or depth 32.")
        if special_type is not None:
            result = special_type(node, lambda item: visit(item, depth + 1))
            if result is not None:
                return result
        if node["kind"] == "const":
            return signature(node["value"])
        if node["kind"] == "role":
            if node["name"] not in roles:
                raise InvalidExpression("Bind every referenced role.")
            declared = roles[node["name"]]
            return declared if isinstance(declared, tuple) else ("ref", declared)
        op, args, bindings = node["operator"], node["args"], node["bindings"]
        child = lambda item: visit(item, depth + 1)
        if op in ("O02", "O07"):
            if args or not {"subject", "field"} <= bindings.keys():
                raise InvalidExpression("A field read requires a subject and field.")
            allowed = {"subject", "field", "qualifier"} | ({"target", "coverage"} if op == "O07" else set())
            if bindings.keys() - allowed:
                raise InvalidExpression("Unknown field-read operand.")
            subject = child(bindings["subject"])
            field = bindings["field"]
            if subject[0] != "ref" or field["kind"] != "const" or field["value"]["kind"] != "text":
                raise InvalidExpression("Choose a typed subject and literal field key.")
            qualifier = child(bindings["qualifier"]) if "qualifier" in bindings else None
            result = typed_read(node, subject[1], qualifier, op == "O07") if typed_read else read_type(subject[1], field["value"]["value"], qualifier, op == "O07")
            if op == "O07":
                if "target" not in bindings or "coverage" not in bindings:
                    raise InvalidExpression("Choose a compatible link target and coverage predicate.")
                target = child(bindings["target"])
                if result == ("ref", "entity"):
                    from .wiki_schema import ACTORS, FIELDS
                    kinds = ACTORS if target == ("ref", "character") else (target[1],)
                    if target[0] != "ref" or not set(kinds) <= set(FIELDS[field["value"]["value"]].target_kinds):
                        raise InvalidExpression("Choose a compatible relationship endpoint.")
                elif target != result:
                    raise InvalidExpression("Choose a compatible relationship endpoint.")
                if child(bindings["coverage"]) != ("boolean", None):
                    raise InvalidExpression("Lookup coverage must be Boolean.")
                return "boolean", None
            return result
        types = [child(arg) for arg in args]
        if op.startswith("O03.") and op[4:] in COMPARISONS and len(types) == 2 and not bindings:
            if types[0][0] == "collection" or types[1][0] == "collection":
                raise InvalidExpression("Collection equality/order needs a registered comparison profile.")
            if not compatible(*types, units=units) or (op[4:] not in ("EQ", "NE") and types[0][0] != "quantity"):
                raise InvalidExpression("Comparison operands need compatible types and units.")
            return "boolean", None
        if op in ("O04", "O05", "O06") and not bindings:
            if not types or (op == "O06" and len(types) != 1) or any(t != ("boolean", None) for t in types):
                raise InvalidExpression("Boolean operators require predicates.")
            return "boolean", None
        if op in ("O09", "O10", "O11", "O12") and len(types) == 2 and not bindings:
            if types[0][0] != "quantity" or types[1][0] != "quantity":
                raise InvalidExpression("Arithmetic requires quantities.")
            if (op in ("O09", "O10") and not compatible(*types, units=units)) or (
                op in ("O11", "O12") and types[1][1] != "scalar"
            ):
                raise InvalidExpression("Use compatible quantities or a dimensionless scalar.")
            return types[0]
        if op == "O08" and len(types) == 1 and set(bindings) == {"unit"}:
            unit = bindings["unit"]
            if unit["kind"] != "const" or unit["value"]["kind"] != "text":
                raise InvalidExpression("Choose a literal registered unit.")
            result = "quantity", unit["value"]["value"]
            if types[0][0] != "quantity" or not compatible(types[0], result, units=units):
                raise InvalidExpression("Conversion requires compatible registered units.")
            return result
        if op == "O15" and len(types) == 3 and not bindings:
            if types[0] != ("boolean", None) or (types[1] != types[2] and not (
                    types[1][0] == types[2][0] == "collection" and compatible(types[1], types[2], units=units))):
                raise InvalidExpression("Conditional branches need identical result types.")
            return types[2] if types[1] == ("collection", None) else types[1]
        raise InvalidExpression("Unsupported operator or operand shape.")

    try:
        return visit(root)
    except (KeyError, TypeError, DecimalException) as error:
        raise InvalidExpression("Provide every typed operand with valid numeric values.") from error


def evaluate_expression(root, roles, read, *, units=UNITS, special_value=None, scoped_evaluation=None, lookup=None, lookup_audit=None):
    """Evaluate a validated tree; reads return (typed values, evidence, dependencies)."""
    reasons, dependencies = [], []
    unknown = {"kind": "unknown", "reason": "Required evidence is unresolved."}

    def convert(value, unit):
        number = Decimal(value["decimal"])
        return number if value["unit"] == unit else number * units[value["unit"]][1] / units[unit][1]

    def reason(node, value, actual=None, expected=None, evidence=()):
        code = "INPUT_UNRESOLVED" if value["kind"] == "unknown" else (
            "CONDITION_MET" if value.get("value") else "CONDITION_UNMET")
        reasons.append({"id": str(uuid5(NAMESPACE_URL, node["clause"] + code)), "clause": node["clause"],
                        "code": code, "actual": actual, "expected": expected, "evidence": list(evidence), "parents": []})

    def visit(node):
        charge_nodes()
        if scoped_evaluation is not None:
            scoped = scoped_evaluation(node)
            if scoped is not None:
                value, evidence, scoped_reasons, scoped_dependencies = scoped
                reasons.extend(scoped_reasons)
                dependencies.extend(scoped_dependencies)
                return value, evidence
        if special_value is not None:
            result = special_value(node, lambda item: visit(item)[0])
            if result is not None:
                return result, []
        if node["kind"] == "const":
            return node["value"], []
        if node["kind"] == "role":
            value = roles[node["name"]]
            return (value if "id" not in value else {"kind": "ref", "ref": value}), []
        op, bindings = node["operator"], node["bindings"]
        if op in ("O02", "O07"):
            subject, _ = visit(bindings["subject"])
            qualifier, _ = visit(bindings["qualifier"]) if "qualifier" in bindings else (None, [])
            if subject["kind"] == "unknown" or (qualifier and qualifier["kind"] == "unknown"):
                reason(node, unknown)
                return unknown, []
            target, target_evidence = (visit(bindings["target"]) if op == "O07" and lookup is not None else (None, []))
            if target is not None:
                values, evidence, dependency = lookup(subject["ref"], bindings["field"]["value"]["value"],
                    qualifier["ref"] if qualifier else None, target)
                evidence = evidence + target_evidence
            else:
                values, evidence, dependency = read(subject["ref"], bindings["field"]["value"]["value"],
                                                    qualifier["ref"] if qualifier else None)
            dependencies.append(dependency)
            if op == "O02":
                return (values[0] if len(values) == 1 else unknown), evidence
            if target is None:
                target, _ = visit(bindings["target"])
            certificate = None
            if target["kind"] == "unknown":
                value = unknown
            elif target in values or (target["kind"] == "ref" and any(
                    atom["kind"] == "ref" and atom["ref"]["id"] == target["ref"]["id"] and
                    (atom["ref"]["kind"] == "entity" or "character" in (atom["ref"]["kind"], target["ref"]["kind"])
                     and {atom["ref"]["kind"], target["ref"]["kind"]} <= {"character", "person", "organism"})
                    for atom in values)):
                value = {"kind": "boolean", "value": True}
            elif any(value["kind"] == "unknown" for value in values):
                value = unknown
            else:
                coverage, coverage_evidence = visit(bindings["coverage"])
                evidence = evidence + coverage_evidence
                certificate = {"value": coverage, "evidence": coverage_evidence}
                value = {"kind": "boolean", "value": False} if coverage == {"kind": "boolean", "value": True} else unknown
            if lookup_audit is not None:
                lookup_audit(node, subject["ref"], qualifier["ref"] if qualifier else None, target, values, certificate)
            reason(node, value, value, target, evidence)
            return value, evidence
        if op == "O15":
            condition, evidence = visit(node["args"][0])
            if condition["kind"] == "unknown":
                return unknown, evidence
            selected, selected_evidence = visit(node["args"][1 if condition["value"] else 2])
            return selected, evidence + selected_evidence
        results = [visit(arg) for arg in node["args"]]
        values = [value for value, _ in results]
        evidence = [item for _, items in results for item in items]
        if op in ("O04", "O05"):
            decisive = op == "O05"
            value = {"kind": "boolean", "value": decisive} if any(v == {"kind": "boolean", "value": decisive} for v in values) else (
                unknown if any(v["kind"] == "unknown" for v in values) else {"kind": "boolean", "value": not decisive})
        elif any(v["kind"] == "unknown" for v in values):
            value = unknown
        elif op == "O06":
            value = {"kind": "boolean", "value": not values[0]["value"]}
        elif op.startswith("O03."):
            left, right = values
            if left["kind"] == "quantity":
                x, y = Decimal(left["decimal"]), convert(right, left["unit"])
            elif left["kind"] == "ref":
                x, y = left["ref"], right["ref"]
            else:
                x, y = left["value"], right["value"]
            value = {"kind": "boolean", "value": compare(op[4:], x, y)}
        else:
            unit = bindings["unit"]["value"]["value"] if op == "O08" else values[0]["unit"]
            x = Decimal(values[0]["decimal"])
            y = convert(values[1], unit) if op in ("O09", "O10") else Decimal(values[1]["decimal"]) if len(values) > 1 else None
            amount = {"O08": lambda: convert(values[0], unit), "O09": lambda: x + y, "O10": lambda: x - y,
                      "O11": lambda: x * y, "O12": lambda: x / y}[op]()
            value = {"kind": "quantity", "decimal": format(amount, "f"), "unit": unit}
            signature(value)
        if op in ("O04", "O05", "O06"):
            # Logical operands are not an actual/required pair.
            reason(node, value, evidence=evidence)
        elif value["kind"] in ("boolean", "unknown"):
            reason(node, value, values[0] if values else None, values[1] if len(values) > 1 else None, evidence)
        return value, evidence

    try:
        with localcontext() as context:
            context.prec = 50
            context.traps[Inexact] = True
            result, _ = visit(root)
        return result, reasons, dependencies
    except (DecimalException, InvalidExpression) as error:
        raise UnsupportedCalculation("Arithmetic needs exact supported precision and a nonzero divisor.") from error
