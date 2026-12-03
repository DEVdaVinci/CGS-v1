"""Correlated possibilities are reasoning cases, never invented source records."""
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5

from .wiki_authority import AuthorityProfileExceeded
from .wiki_authority_definitions import atom, nodes
from .wiki_expressions import InvalidExpression, evaluate_expression
from .wiki_work_budget import charge_nodes


class AuthorityKnowledgeCompletion(Exception):
    def __init__(self, result, capture):
        self.result, self.capture = result, capture


def missing_waiver_completion(definition, bindings, records, missing, by_revision, reader, *, derived_lineage=None):
    families = {row["definition"]["family"] for row in missing}
    modifiers = [row for row in records if row["definition"]["purpose"] == "instrument"
        and row["definition"]["expression"]["operator"] not in ("O14.root", "O14.delegation")]
    if derived_lineage is not None:
        from .wiki_authority_revision_intent import logical_revisions
        for family in families:
            logical_revisions([row for row in records if row["definition"]["family"] == family],
                initial_anchors=derived_lineage["initial_anchors"])
    if (len(families) != 1 or not modifiers or any(row["definition"]["family"] not in families
            or row["definition"]["expression"]["operator"] != "O14.waiver" for row in modifiers)
            or derived_lineage is None and any(row["definition"].get("revision_intent", {}).get("kind") == "correction" for row in modifiers)
            or any(row["definition"]["purpose"] != "instrument" or row["definition"].get("result_domain") != "waiver"
                or row["definition"].get("revision_intent", {}).get("kind") not in (
                    ("amendment", "correction") if derived_lineage is not None else ("amendment",)) for row in missing)):
        raise InvalidExpression("This incomplete taught lineage needs its compatible linked-modifier completion reader.")
    predicate = definition["expression"]["args"][0]
    requirements = {node["clause"]: node for node in nodes(predicate) if node.get("operator") == "O14.requirement"}
    if len(requirements) + 1 > 64:
        raise AuthorityProfileExceeded("The missing-waiver completion exceeds its 64-choice profile.")
    cache, choices, raw_reasons = {}, [], []
    def read(subject, field, qualifier):
        import json
        key = json.dumps([subject, field, qualifier], sort_keys=True)
        if key not in cache:
            cache[key] = reader.read(subject, field, qualifier)
        return cache[key]
    for target in [None, *sorted(requirements)]:
        charge_nodes()
        def requirement(node, visit):
            if node.get("operator") != "O14.requirement":
                return None
            return atom(node["bindings"]["when_waived"], "boolean") if node["clause"] == target else visit(node["args"][0])
        value, reasons, unused = evaluate_expression(predicate, bindings, read, special_value=requirement)
        if target is None:
            raw_reasons = deepcopy(reasons)
            for diagnostic in raw_reasons:
                diagnostic["code"] = "RAW_" + diagnostic["code"]
        choices.append({"family": next(iter(families)), "target_clause": target, "value": value})
    values = {choice["value"].get("value") for choice in choices if choice["value"]["kind"] == "boolean"}
    settled = len(values) == 1 and all(choice["value"]["kind"] == "boolean" for choice in choices)
    outcome = {"kind": "boolean", "value": next(iter(values))} if settled else {
        "kind": "unknown", "reason": "The taught lineage does not establish its predecessor's governing effect."}
    evidence = sorted({identity for row in missing for identity in by_revision[row["id"]]["lessons"]})
    clause = definition["expression"]["clause"]
    raw_reasons.append({"id": str(uuid5(NAMESPACE_URL, clause + "missing-waiver" + ":".join(evidence))),
        "code": "AUTHORITY_LINEAGE_INVARIANT" if settled else "AUTHORITY_LINEAGE_UNRESOLVED", "clause": clause,
        "actual": outcome, "expected": None, "evidence": [{"kind": "artifact_observation", "id": identity} for identity in evidence], "parents": []})
    return {"applicability": "applies", "computation": "complete", "outcome": {
        "type": definition.get("result_domain", definition["purpose"]), "value": outcome}, "reasons": raw_reasons,
        "revisions": sorted(by_revision)}, {"kind": "actor_authority_possibilities", "version": 2 if derived_lineage is not None else 1,
            "profile": "cgs.correlated-missing-waiver.v2" if derived_lineage is not None else "cgs.correlated-missing-waiver.v1",
            **({"derived_lineage": deepcopy(derived_lineage)} if derived_lineage is not None else {}), "missing_lineage": [{"revision": row["id"],
                "predecessor": row["supersedes"], "family": row["definition"]["family"]} for row in missing],
            "alternatives": choices, "raw_value": choices[0]["value"]}
