"""Explicit property-source policies over one already captured history region.

The caller supplies scoped, in-memory readers. This module neither queries
canonical state nor enables authoring a policy before its compatible readers.
"""
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal

from .wiki_expressions import InvalidExpression, evaluate_expression, signature
from .wiki_work_budget import charge_nodes


PARENT_FIELDS = ("character_class", "species", "extra_class", "inherits_from")
MAX_SOURCE_NODES = 128
MAX_SOURCE_DEPTH = 16
MODIFIER_OPERATIONS = {"add": "O09", "multiply": "O11", "replace": None}


@dataclass(frozen=True)
class PropertyPolicy:
    version: int
    inheritance: str
    parent_fields: tuple[str, ...]
    modifiers: str


def _literal(bindings, key, kind):
    node = bindings.get(key, {})
    value = node.get("value", {})
    if node.get("kind") != "const" or value.get("kind") != kind:
        raise InvalidExpression("Declare the property's typed source and modifier policies.")
    return value


def property_policy(definition):
    """Decode a new policy without reinterpreting an older explicit-value law."""
    bindings = definition["expression"]["bindings"]
    inheritance = _literal(bindings, "inheritance", "text")["value"]
    version = definition.get("format_version", 1)
    if version == 1 and inheritance == "none":
        return PropertyPolicy(1, "none", (), "none")
    if version != 5 or definition["purpose"] != "property":
        raise InvalidExpression("Retain the compatible versioned property-policy reader.")
    required = {"kinds", "unit", "unit_label", "inheritance", "inheritance_fields", "source_precedence", "modifiers"}
    if set(bindings) != required:
        raise InvalidExpression("Declare every property policy explicitly.")
    if _literal(bindings, "source_precedence", "text")["value"] != "own_then_peers":
        raise InvalidExpression("Choose direct values before comparing linked source values.")
    members = _literal(bindings, "inheritance_fields", "collection")["members"]
    if any(member.get("kind") != "text" for member in members):
        raise InvalidExpression("Choose named, typed inheritance relationships.")
    fields = tuple(member["value"] for member in members)
    if len(set(fields)) != len(fields) or any(field not in PARENT_FIELDS for field in fields):
        raise InvalidExpression("Choose distinct supported inheritance relationships.")
    if inheritance not in ("none", "linked_sources_v1") or bool(fields) != (inheritance == "linked_sources_v1"):
        raise InvalidExpression("Choose explicit values only, or name the linked source relationships.")
    modifiers = _literal(bindings, "modifiers", "text")["value"]
    if modifiers not in ("none", "ordered_v1"):
        raise InvalidExpression("Choose the compatible authored modifier-combination policy.")
    return PropertyPolicy(5, inheritance, fields, modifiers)


def _unresolved(code):
    return {"state": "undetermined", "value": None, "evidence": [], "code": code}


def _evidence(rows):
    result = []
    for row in rows:
        for evidence in row.get("evidence", []):
            if evidence not in result:
                result.append(deepcopy(evidence))
    return result


def _combine(rows):
    if any(row["state"] == "conflict" for row in rows):
        return {"state": "conflict", "value": None, "evidence": _evidence(rows)}
    if any(row["state"] not in ("value", "absent") for row in rows):
        causes = {code for row in rows for code in (row.get("code"), *row.get("causes", []))
            if code and code != "PROPERTY_LINKED_VALUE_UNRESOLVED"}
        if any(row["state"] == "missing" for row in rows):
            causes.add("PROPERTY_VALUE_REQUIRED")
        return {**_unresolved("PROPERTY_LINKED_VALUE_UNRESOLVED"),
            "evidence": _evidence(rows), "causes": sorted(causes)}
    known = [row for row in rows if row["state"] == "value"]
    if not known:
        return {"state": "missing", "value": None, "evidence": _evidence(rows)}
    signatures = set()
    for row in known:
        value = row["value"]
        if value.get("kind") != "quantity":
            raise InvalidExpression("A property source must supply a typed quantity.")
        signatures.add((value["unit"], Decimal(value["decimal"])))
    return {"state": "value" if len(signatures) == 1 else "conflict",
        "value": deepcopy(known[0]["value"]) if len(signatures) == 1 else None,
        "evidence": _evidence(rows)}


def resolve_property_sources(subject, policy, read_direct, read_parents, *, finalize=None):
    """Resolve an authored source graph using callbacks for this same region.

    Missing direct values permit the explicitly chosen fallback. An unknown or
    conflicting direct value does not. Every selected peer must then supply a
    value or established non-applicability; missing coefficients stay unknown.
    A finalizer applies each source's own
    authored modifiers before a dependent subject compares that source value.
    The returned node map preserves raw inputs separately from effective ones.
    """
    if policy.modifiers != "none" and finalize is None:
        raise InvalidExpression("This modifier policy requires its compatible effective-value reader.")
    nodes, memo = {}, {}

    def visit(identity, path):
        charge_nodes()
        if identity in memo:
            return deepcopy(memo[identity])
        if identity in path:
            return _unresolved("PROPERTY_SOURCE_CYCLE")
        if len(path) >= MAX_SOURCE_DEPTH or len(nodes) >= MAX_SOURCE_NODES:
            return _unresolved("PROPERTY_SOURCE_SCOPE_UNFINISHED")
        direct = deepcopy(read_direct(identity))
        node = {"subject": identity, "raw": direct, "parents": [], "relationship_evidence": []}
        nodes[identity] = node
        baseline = direct
        if direct["state"] == "missing" and policy.inheritance == "linked_sources_v1":
            selection = read_parents(identity, policy.parent_fields)
            node["relationship_evidence"] = deepcopy(selection.get("evidence", []))
            if selection["state"] != "value":
                baseline = {**_unresolved("PROPERTY_SOURCE_RELATIONSHIPS_UNRESOLVED"),
                    "evidence": deepcopy(selection.get("evidence", []))}
            else:
                parents = list(dict.fromkeys(selection["parents"]))
                if len(parents) > MAX_SOURCE_NODES:
                    baseline = _unresolved("PROPERTY_SOURCE_SCOPE_UNFINISHED")
                else:
                    node["parents"] = parents
                    baseline = _combine([visit(parent, (*path, identity)) for parent in parents])
                    baseline["evidence"] = _evidence([baseline, selection])
        node["baseline"] = deepcopy(baseline)
        effective = finalize(identity, deepcopy(baseline)) if finalize is not None else baseline
        node["effective"] = deepcopy(effective)
        memo[identity] = deepcopy(effective)
        return deepcopy(effective)

    result = visit(subject, ())
    return result, nodes


def apply_property_modifiers(baseline, modifiers):
    """Apply each explicit order exactly once to a supported baseline."""
    result = deepcopy(baseline)
    ordered = sorted(modifiers, key=lambda item: (item["position"], item["id"]))
    result["modifiers"] = deepcopy(ordered)
    if any("support" in row for row in ordered):
        groups = {}
        for row in ordered:
            if row.get("support_state") == "inactive":
                continue
            key = (row["position"], row["id"])
            if row.get("support", {}).get("combination") == "any_active":
                key = (row["position"], row["operation"], row["operand"]["unit"], Decimal(row["operand"]["decimal"]))
            if key not in groups or row["support_state"] == "active":
                groups[key] = row
        ordered = list(groups.values())
        if any(row.get("support_state") == "unknown" for row in ordered):
            return {**result, "state": "undetermined", "value": None, "code": "PROPERTY_SUPPORT_UNRESOLVED"}
    if len({row["position"] for row in ordered}) != len(ordered):
        return {**result, "state": "conflict", "value": None, "code": "PROPERTY_MODIFIER_ORDER_CONFLICT"}
    if result["state"] != "value":
        return result
    value = result["value"]
    for row in ordered:
        charge_nodes()
        operand = row["operand"]
        operation = MODIFIER_OPERATIONS[row["operation"]]
        required = "scalar" if row["operation"] == "multiply" else value["unit"]
        if signature(operand) != ("quantity", required):
            raise InvalidExpression("Use the modifier's declared quantity unit.")
        if operation is None:
            value = operand
        else:
            value, _, _ = evaluate_expression({"kind": "call", "operator": operation, "clause": row["id"],
                "args": [{"kind": "const", "value": value}, {"kind": "const", "value": operand}], "bindings": {}}, {}, None)
    return {**result, "value": value}
