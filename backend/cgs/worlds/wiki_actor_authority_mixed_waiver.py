"""Bound the joint effects of partially taught modifier families on one question."""
from copy import deepcopy
from itertools import product
import json
from uuid import NAMESPACE_URL, uuid5

from .wiki_actor_authority_lineage import derive_initial_anchors
from .wiki_actor_authority_multiple_journal import derive_typed_journal
from .wiki_authority import AuthorityProfileExceeded, MAX_AUTHORITY_READS
from .wiki_authority_definitions import atom, nodes
from .wiki_expressions import InvalidExpression, evaluate_expression
from .wiki_temporal import ZERO, SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_temporal_expressions import _point
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_work_budget import charge_nodes


MIXED_WAIVER_PROFILE = "cgs.taught-mixed-waiver-bound.v1"
JOINT_WAIVER_PROFILE = "cgs.taught-mixed-waiver-bound.v2"
MODIFIER_PROFILE = "cgs.taught-mixed-modifier-bound.v3"
MAX_METADATA_CASES = 64
MAX_TARGETS = 64


def derive_mixed_waiver(records, evidence, *, joint=False, modifiers=False):
    instruments = [row for row in records if row["definition"]["purpose"] == "instrument"]
    domains = {row["definition"]["family"]: row["definition"]["result_domain"] for row in instruments}
    extended = modifiers and bool({"priority", "replacement"} & set(domains.values()))
    kinds = ("waiver", "priority", "replacement") if extended else ("waiver",)
    modifier_families = {family for family, domain in domains.items() if domain in kinds}
    if not modifier_families or (len(modifier_families) != 1 and not joint):
        return None
    effects = {family: derive_typed_journal([row for row in instruments if row["definition"]["family"] == family],
        evidence, _opaque_family=family, _allow_positions=joint, _modifier=extended) for family in sorted(modifier_families)}
    if not any(case["order"]["opaque_representatives"] for effect in effects.values() for case in effect["cases"]):
        return None
    if not extended and any(row["definition"].get("result_domain") not in ("waiver", "issuing_authority") for row in instruments):
        raise InvalidExpression("Retain the compatible linked-effect reader for this other modifier kind.")
    families = sorted({row["definition"]["family"] for row in instruments})
    journals = [effects[identity] if identity in effects else derive_typed_journal(
        [row for row in instruments if row["definition"]["family"] == identity], evidence, _issuing_family=identity,
        _allow_positions=joint)
        for identity in families]
    total = 1
    for journal in journals:
        total *= len(journal["cases"])
        if total > MAX_METADATA_CASES:
            raise AuthorityProfileExceeded("The mixed waiver bound exceeds its 64-metadata-case profile.")
    cases = []
    for combination in product(*(journal["cases"] for journal in journals)):
        charge_nodes()
        cases.append({"orders": {journal["family"]: case["order"] for journal, case in zip(journals, combination)},
            "hypotheses": {journal["family"]: case["hypothesis"] for journal, case in zip(journals, combination)}})
    if extended:
        return {"profile": MODIFIER_PROFILE, "modifier_domains": {key: domains[key] for key in sorted(effects)},
            "journals": journals, "cases": cases}
    if joint and (len(effects) > 1 or any(row.get("unnamed_count") for row in journals)):
        return {"profile": JOINT_WAIVER_PROFILE, "waiver_families": sorted(effects), "journals": journals, "cases": cases}
    return {"profile": MIXED_WAIVER_PROFILE, "waiver_family": next(iter(effects)), "journals": journals, "cases": cases}


def _modifier_choices(journal, requirements, records):
    """Upper bound on net effects. No hypothetical instrument enters evidence."""
    choices = {()}
    for family, domain in sorted(journal["modifier_domains"].items()):
        orders = [case["orders"][family] for case in journal["cases"]]
        targets = set(requirements) if any(order["opaque_representatives"] for order in orders) else {
            records[row["id"]]["definition"]["expression"]["bindings"]["clause"]["value"]["ref"]["id"]
            for order in orders for row in order["representatives"]} & set(requirements)
        expanded = set(choices)
        for target in sorted(targets):
            # Modifying another instrument can suppress an effect. The absent
            # branch already includes that possibility. Only a declared direct
            # priority can displace a governing requirement.
            bindings = requirements[target]["bindings"]
            if domain == "priority" and "when_displaced" not in bindings:
                continue
            if domain == "replacement":
                effects = ("true", "false", "unknown")
            else:
                key = "when_displaced" if domain == "priority" else "when_waived"
                effects = ("true" if atom(bindings[key], "boolean")["value"] else "false", "unknown")
            for prior, effect in product(choices, effects):
                charge_nodes()
                values = dict(prior)
                values[target] = effect if values.get(target, effect) == effect else "unknown"
                expanded.add(tuple(sorted(values.items())))
                if len(expanded) > MAX_TARGETS:
                    raise AuthorityProfileExceeded("The joint modifier bound exceeds its 64 distinct effect combinations.")
        choices = expanded
    return sorted(choices, key=lambda value: (len(value), value))


def _requirement_value(node, visit, target, extended):
    if node.get("operator") != "O14.requirement":
        return None
    if extended:
        value = dict(target).get(node["clause"])
        if value == "unknown":
            return {"kind": "unknown", "reason": "The permitted modifiers may conflict."}
        if value is not None:
            return {"kind": "boolean", "value": value == "true"}
    elif node["clause"] in target:
        return atom(node["bindings"]["when_waived"], "boolean")
    return visit(node["args"][0])


def _targets(journal, requirements, records):
    """Each family can waive at most one clause, including a whole group."""
    if journal["profile"] == MODIFIER_PROFILE:
        return _modifier_choices(journal, requirements, records)
    if journal["profile"] == MIXED_WAIVER_PROFILE:
        if len(requirements) + 1 > MAX_TARGETS:
            raise AuthorityProfileExceeded("The mixed waiver bound exceeds its 64-target profile.")
        return [(), *((key,) for key in sorted(requirements))]
    choices = {()}
    for family in journal["waiver_families"]:
        orders = [case["orders"][family] for case in journal["cases"]]
        if any(order["opaque_representatives"] for order in orders):
            targets = requirements
        else:
            targets = {records[row["id"]]["definition"]["expression"]["bindings"]["clause"]["value"]["ref"]["id"]
                for order in orders for row in order["representatives"]} & set(requirements)
        expanded = set(choices)
        for prior in choices:
            for target in targets:
                charge_nodes()
                expanded.add(tuple(sorted({*prior, target})))
                if len(expanded) > MAX_TARGETS:
                    raise AuthorityProfileExceeded("The joint waiver bound exceeds its 64 distinct target combinations.")
        choices = expanded
    return sorted(choices, key=lambda value: (len(value), value))


def _applicable(definition, tick, region):
    from .wiki_rule_revisions import matches_rule_time
    terms = definition["effective"]["terms"]
    if not matches_rule_time([term for term in terms if term["kind"] != "relative"], tick):
        return False
    point = _point({"kind": "tick", "tick": tick})
    return all(region.test(UpperBound(point, term["event"], -1, (term["event"],)))
        if term["order"] == "before" else region.test(UpperBound(term["event"], point, -1, (term["event"],)))
        for term in terms if term["kind"] == "relative")


def _context_possible(order, records, bindings, tick, region):
    # A sufficient certificate only: no reachable amendment means neither
    # amendment adoption role checks nor different-issuer displacement occurs.
    # Unknown bodies may be inactive, so they never suppress an older candidate.
    for representative in sorted([*order["representatives"], *order["opaque_representatives"]],
            key=lambda item: item["logical_revision"], reverse=True):
        charge_nodes()
        row = records.get(representative["id"])
        if row is not None:
            definition = row["definition"]
            scope = definition.get("enactment", {})
            if scope.get("kind") == "exact_scope" and scope["bindings"] != bindings:
                continue
            if not _applicable(definition, tick, region):
                continue
        if representative["logical_intent"] == "amendment":
            return True
        if row is not None:
            return False
    return False


def _placement_graph(snapshot):
    if snapshot["placement"].get("query") != {"kind": "tick", "tick": snapshot["tick"]}:
        raise InvalidExpression("Retain the selected question's exact captured query position.")
    data = snapshot["placement"]["graph"]
    return SharedPlacement(data["points"], [UpperBound(term["left"], term["right"], term["upper"], tuple(term["evidence"]))
        for term in data["constraints"]])


def _question_period(snapshot):
    def evaluate(region):
        return RegionalValue("value", "true") if _applicable(snapshot["definition"], snapshot["tick"], region) else RegionalValue("absent")
    return evaluate_regions(_placement_graph(snapshot), evaluate)


def _evaluate(snapshot):
    extended = snapshot.get("version") == 3
    joint = snapshot.get("version") == 2 or extended
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) not in (
            ("actor_mixed_waiver_snapshot", 1, MIXED_WAIVER_PROFILE),
            ("actor_mixed_waiver_snapshot", 2, JOINT_WAIVER_PROFILE),
            ("actor_mixed_waiver_snapshot", 3, MODIFIER_PROFILE)):
        raise InvalidExpression("Retain this mixed-waiver evidence reader.")
    records = {row["id"]: row for row in snapshot["records"]}
    definition = snapshot["definition"]
    if (records[snapshot["selected_revision"]]["definition"] != definition
            or derive_initial_anchors(snapshot["records"], snapshot["lesson_evidence"]) != snapshot["lineage"]
            or snapshot["journal"]["profile"] != snapshot["profile"]
            or derive_mixed_waiver(snapshot["records"], snapshot["lesson_evidence"], joint=joint, modifiers=extended) != snapshot["journal"]):
        raise InvalidExpression("Retain the selected question and every validated mixed journal case.")
    predicate = definition["expression"]["args"][0]
    requirements = {node["clause"]: node for node in nodes(predicate) if node.get("operator") == "O14.requirement"}
    period = _question_period(snapshot)
    has_applicable = any(leaf.value.state == "value" for leaf in period.alternatives)
    def read(subject, field, qualifier):
        key = json.dumps([subject, field, qualifier], sort_keys=True)
        if key not in snapshot["reads"]:
            raise InvalidExpression("Retain every permitted field consumed by the mixed waiver bound.")
        return deepcopy(snapshot["reads"][key])
    alternatives, reasons = [], []
    for target in _targets(snapshot["journal"], requirements, records) if has_applicable else []:
        charge_nodes()
        def requirement(node, visit):
            return _requirement_value(node, visit, target, extended)
        value, diagnostics, unused = evaluate_expression(predicate, snapshot["bindings"], read, special_value=requirement)
        alternatives.append({"effects": dict(target), "value": value} if extended else
            {"target_clauses": list(target), "value": value} if joint else
            {"target_clause": target[0] if target else None, "value": value})
        if not target:
            reasons = deepcopy(diagnostics)
            for diagnostic in reasons:
                diagnostic["code"] = "RAW_" + diagnostic["code"]
    values = {item["value"].get("value") for item in alternatives if item["value"]["kind"] == "boolean"}
    invariant = len(values) == 1 and all(item["value"]["kind"] == "boolean" for item in alternatives)
    graph = _placement_graph(snapshot)
    def evaluate(region):
        if not _applicable(definition, snapshot["tick"], region):
            return RegionalValue("absent", details={"applicability": "outside", "contexts": []})
        families = sorted(snapshot["journal"]["modifier_domains"]) if extended else (
            snapshot["journal"]["waiver_families"] if joint else [snapshot["journal"]["waiver_family"]])
        contexts = [_context_possible(case["orders"][family], records, snapshot["bindings"], snapshot["tick"], region)
            for case in snapshot["journal"]["cases"] for family in families]
        details = {"applicability": "applies", "contexts": contexts}
        if not invariant or any(contexts):
            return RegionalValue("undetermined", details=details)
        return RegionalValue("value", json.dumps({"kind": "boolean", "value": next(iter(values))},
            sort_keys=True, separators=(",", ":")), details=details)
    resolution = evaluate_regions(graph, evaluate)
    applicability = {leaf.value.details["applicability"] for leaf in resolution.alternatives}
    outcome = None if resolution.state == "absent" else {"type": definition.get("result_domain", definition["purpose"]),
        "value": json.loads(resolution.value_json) if resolution.state == "value" else {"kind": "unknown",
            "reason": "Conflicting permitted timing evidence." if resolution.state == "conflict" else
                "The disclosed modifiers do not establish one conclusion." if extended else
                "The permitted waiver or its amendment authority does not establish one conclusion."}}
    evidence = [{"kind": "artifact_observation", "id": identity} for identity in sorted({identity
        for identities in snapshot["lesson_evidence"].values() for identity in identities})]
    evidence.extend(item for item in snapshot["timing_evidence"] if item["id"] in resolution.evidence)
    if resolution.state in ("absent", "conflict"):
        reasons = []
    reasons.append({"id": str(uuid5(NAMESPACE_URL, snapshot["profile"] + resolution.state)),
        "code": ("AUTHORITY_JOINT_MODIFIER_" if extended else "AUTHORITY_JOINT_WAIVER_" if joint else "AUTHORITY_MIXED_WAIVER_") + resolution.state.upper(),
        "clause": definition["expression"]["clause"],
        "actual": outcome["value"] if outcome else None, "expected": None, "parents": [], "evidence": evidence})
    proof = {"alternatives": alternatives, "state": resolution.state, "regions": [{"conditions": [
        {"left": term.left, "right": term.right, "upper": term.upper, "evidence": list(term.evidence)}
        for term in leaf.conditions], "state": leaf.value.state, "value_json": leaf.value.value_json,
        "details": leaf.value.details} for leaf in resolution.alternatives]}
    return {"applicability": next(iter(applicability)) if len(applicability) == 1 else "undetermined",
        "computation": "complete", "outcome": outcome, "reasons": reasons, "revisions": sorted(records)}, proof


def capture_mixed_waiver(definition, bindings, tick, selected_revision, records, by_revision, reader,
        lineage, journal, placement, timing_evidence):
    if placement is None:
        point = _point({"kind": "tick", "tick": tick})
        placement = [{"query": {"kind": "tick", "tick": tick}, "graph": SharedPlacement([point],
            [UpperBound(point, ZERO, tick), UpperBound(ZERO, point, -tick)]).snapshot()}]
    if len(placement) != 1 or placement[0]["query"] != {"kind": "tick", "tick": tick}:
        raise InvalidExpression("Retain one shared permitted placement for this selected question.")
    reads = {}
    def read(subject, field, qualifier):
        key = json.dumps([subject, field, qualifier], sort_keys=True)
        if key not in reads:
            if len(reads) >= MAX_AUTHORITY_READS:
                raise AuthorityProfileExceeded("The mixed waiver bound exceeds its 64-field-read profile.")
            reads[key] = deepcopy(reader.read(subject, field, qualifier))
        return deepcopy(reads[key])
    extended = journal["profile"] == MODIFIER_PROFILE
    version = 3 if extended else 2 if journal["profile"] == JOINT_WAIVER_PROFILE else 1
    snapshot = deepcopy({"kind": "actor_mixed_waiver_snapshot", "version": version, "profile": journal["profile"],
        "definition": definition, "bindings": bindings, "tick": tick, "selected_revision": selected_revision,
        "records": records, "lesson_evidence": {identity: row["lessons"] for identity, row in by_revision.items()},
        "lineage": lineage, "journal": journal, "placement": placement[0], "reads": reads, "timing_evidence": timing_evidence})
    try:
        period = _question_period(snapshot)
    except TemporalProfileExceeded as error:
        raise AuthorityProfileExceeded(str(error)) from error
    predicate = definition["expression"]["args"][0]
    requirements = {node["clause"]: node for node in nodes(predicate) if node.get("operator") == "O14.requirement"}
    has_applicable = any(leaf.value.state == "value" for leaf in period.alternatives)
    # A conditional expression may read a different branch after a waiver.
    for target in _targets(journal, requirements, {row["id"]: row for row in records}) if has_applicable else []:
        charge_nodes()
        def requirement(node, visit):
            return _requirement_value(node, visit, target, extended)
        evaluate_expression(predicate, bindings, read, special_value=requirement)
    snapshot["reads"] = deepcopy(reads)
    try:
        result, snapshot["proof"] = _evaluate(snapshot)
    except TemporalProfileExceeded as error:
        raise AuthorityProfileExceeded(str(error)) from error
    return result, snapshot


def replay_mixed_waiver(snapshot):
    if snapshot.get("proof") is None:
        raise InvalidExpression("Unfinished mixed-waiver work is not a captured conclusion.")
    result, proof = _evaluate(snapshot)
    if proof != snapshot["proof"]:
        raise InvalidExpression("Retain every mixed waiver alternative, context and placement.")
    return result
