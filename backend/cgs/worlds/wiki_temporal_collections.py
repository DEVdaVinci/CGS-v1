"""Explicit canonical collection captures; an inventory never closes itself."""

import json

from .wiki_schema import DEFINITIONS, FIELDS
from .wiki_temporal_inventory import _Coverage, _reconstruct
from .wiki_temporal_regions import RegionalValue
from .wiki_work_budget import charge_nodes


COLLECTION_KIND = "canonical_temporal_collection_plan_input"
COLLECTION_PROFILE = "cgs.asserted-canonical-collection-state.v1"


def collection_plan_input(capture, entry_kind):
    field = capture["slot"]["field"]
    definition = FIELDS[field]
    if capture["kind"] != "canonical_temporal_collection_inventory" or not definition.many:
        raise ValueError("Capture an explicit whole repeated field inventory.")
    return {"kind": COLLECTION_KIND, "version": 1, "profile": COLLECTION_PROFILE, "perspective": "canon", "scope": "asserted",
        "world": capture["world"], "branch": capture["branch"], "source_edit": capture["source_edit"],
        "query": capture["query"], "slot": capture["slot"], "definition_kinds": list(DEFINITIONS),
        "field_catalog": {field: {"many": definition.many, "inherited": definition.inherited,
            "kinds": list(definition.kinds), "value_kind": definition.value_kind, "qualifier_kind": definition.qualifier_kind}},
        "entries": [{"id": capture["slot"]["entry_id"], "kind": entry_kind}], "captures": [capture]}


def prepare_collection_plan_input(snapshot):
    if (snapshot.get("kind") != COLLECTION_KIND or snapshot.get("version") != 1
            or snapshot.get("profile") != COLLECTION_PROFILE or snapshot.get("perspective") != "canon"
            or snapshot.get("scope") != "asserted"):
        raise ValueError("Retain the compatible canonical collection provider.")
    graph, kinds, catalog, captures, declarations, anchors, boundaries, facts = _reconstruct(snapshot)
    slot = snapshot["slot"]
    if not catalog[slot["field"]].many or slot["member_value"] is not None:
        raise ValueError("Use a whole repeated field inventory, not a selected member.")
    coverage = _Coverage(snapshot, kinds, catalog, captures, declarations, anchors, boundaries, facts)

    def evaluate(frame):
        complete = coverage(frame, "parent_collection", slot["entry_id"], slot["field"], slot["qualifier_id"], None, None)
        known, uncertain, evidence = {}, {}, set(complete or ())
        for fact in facts.values():
            charge_nodes()
            if not frame.active(fact.record):
                continue
            value = json.loads(fact.record.value_json)
            identity = json.dumps([value, fact.unit], sort_keys=True, separators=(",", ":"))
            packet = {"value": value, "unit": fact.unit}
            proof = (coverage(frame, "standing_value", fact.entry_id, fact.field, fact.qualifier_id, value, fact)
                     if fact.standing else fact.record.evidence)
            evidence.update(fact.record.evidence)
            if proof is not None:
                evidence.update(proof)
                known[identity] = packet
            else:
                uncertain[identity] = packet
        return RegionalValue.known({"scope": "asserted", "members": [known[key] for key in sorted(known)],
            "unresolved_members": [uncertain[key] for key in sorted(uncertain.keys() - known.keys())],
            "coverage": "complete" if complete else "partial"}, tuple(sorted(evidence)))

    return graph, evaluate
