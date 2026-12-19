"""Evaluate actual taught bodies under every writer-valid private order case."""
from copy import deepcopy
import json
from uuid import NAMESPACE_URL, uuid5

from .wiki_actor_authority_journal import JOURNAL_PROFILE, derive_taught_journal
from .wiki_actor_authority_lineage import _validate_kernel, derive_initial_anchors
from .wiki_authority import AuthorityContextRequired, AuthorityProfileExceeded, replay_authority_question
from .wiki_expressions import InvalidExpression
from .wiki_temporal import TemporalProfileExceeded
from .wiki_work_budget import charge_nodes


def _question_applicability(authority):
    from .wiki_rule_revisions import matches_rule_time
    from .wiki_temporal import UpperBound
    from .wiki_temporal_expressions import _point
    from .wiki_temporal_regions import RegionalValue, evaluate_regions
    terms = authority["definition"]["effective"]["terms"]
    tick = authority["frame"]["time"]["terms"][0]["tick"]
    if not matches_rule_time([term for term in terms if term["kind"] != "relative"], tick):
        return "outside", {"numeric": False}
    relative = [term for term in terms if term["kind"] == "relative"]
    if not relative:
        return "applies", {"numeric": True}
    from .wiki_authority_temporal import prepare_temporal_authority
    graph, unused = prepare_temporal_authority(authority)
    point = _point({"kind": "tick", "tick": tick})
    def evaluate(region):
        return RegionalValue.known(all(region.test(UpperBound(point, term["event"], -1, (term["event"],)))
            if term["order"] == "before" else region.test(UpperBound(term["event"], point, -1, (term["event"],)))
            for term in relative))
    try:
        resolution = evaluate_regions(graph, evaluate)
    except TemporalProfileExceeded as error:
        raise AuthorityProfileExceeded(str(error)) from error
    applicability = ("applies" if json.loads(resolution.value_json) else "outside") if resolution.state == "value" else "undetermined"
    proof = {"state": resolution.state, "regions": [{"conditions": [[term.left, term.right, term.upper, list(term.evidence)]
        for term in leaf.conditions], "state": leaf.value.state, "value_json": leaf.value.value_json,
        "evidence": list(leaf.value.evidence)} for leaf in resolution.alternatives]}
    return applicability, proof


def evaluate_taught_journal(authority, lineage, journal):
    return _evaluate_journal(authority, lineage, journal, derive_taught_journal)


def _evaluate_journal(authority, lineage, journal, derive, *, context_for_case=None, replay_for_case=None):
    _validate_kernel(authority)
    records = authority["revisions"]
    if (derive_initial_anchors(records, lineage["lesson_evidence"]) != lineage
            or derive(records, lineage["lesson_evidence"]) != journal):
        raise InvalidExpression("Retain the exact taught journal evidence and all valid order cases.")
    known = {row["id"] for row in records}
    completed, dependencies, period = [], [], None
    domain = authority["definition"].get("result_domain", authority["definition"]["purpose"])
    for case in journal["cases"]:
        charge_nodes()
        context = context_for_case(journal, case) if context_for_case else {
            "orders": {journal["family"]: case["order"]},
            "reference_families": {hole["id"]: journal["family"] for hole in journal.get("holes", [journal.get("hole")])}}
        audit = {}
        try:
            result, consumed = (replay_for_case or replay_authority_question)(authority, audit=audit,
                _initial_anchors=lineage["initial_anchors"], _taught_journals=context)
        except AuthorityContextRequired as error:
            # A possible order requiring more authority context is retained.
            # Discarding it could turn the other order's Boolean into a claim.
            if period is None:
                period = _question_applicability(authority)
            applicability, period_proof = period
            result = {"computation": "complete", "applicability": applicability, "revisions": sorted(known),
                "outcome": {"type": domain, "value": {"kind": "unknown", "reason": "Permitted authority context is unresolved."}},
                "reasons": []}
            if applicability == "outside":
                result["outcome"] = None
            if authority.get("temporal"):
                result["reasons"] = [{"id": str(uuid5(NAMESPACE_URL, JOURNAL_PROFILE + "context")),
                    "clause": authority["definition"]["expression"]["clause"], "code": "AUTHORITY_JOURNAL_CONTEXT_REQUIRED",
                    "actual": result["outcome"]["value"] if result["outcome"] else None, "expected": None, "parents": [],
                    "evidence": [{"kind": "temporal_snapshot", "id": str(uuid5(NAMESPACE_URL, JOURNAL_PROFILE))}]}]
            consumed = []
            audit = {"context_required": str(error), "question_period": deepcopy(period_proof)}
        except TemporalProfileExceeded as error:
            raise AuthorityProfileExceeded(str(error)) from error
        if result["computation"] != "complete":
            if result["computation"] == "exhausted":
                raise AuthorityProfileExceeded("A governing-order case exceeded its complete evaluation profile.")
            raise InvalidExpression("A governing-order case could not complete its supported calculation.")
        dependencies.extend(consumed)
        completed.append({"hypothesis": case["hypothesis"], "order": case["order"], "result": result, "precedence": audit})
    if not completed:
        raise InvalidExpression("A journal with no valid history cannot establish a conclusion.")
    applicability = {row["result"]["applicability"] for row in completed}
    outcomes = {json.dumps(row["result"]["outcome"], sort_keys=True) for row in completed}
    if applicability == {"outside"}:
        outcome, code = None, "AUTHORITY_JOURNAL_ORDER_OUTSIDE"
    elif applicability == {"applies"} and len(outcomes) == 1 and completed[0]["result"]["outcome"] is not None and (
            completed[0]["result"]["outcome"]["value"]["kind"] == "boolean"):
        outcome, code = deepcopy(completed[0]["result"]["outcome"]), "AUTHORITY_JOURNAL_ORDER_PROVEN"
    else:
        outcome = {"type": domain, "value": {"kind": "unknown",
            "reason": "The taught journal or permitted authority evidence does not establish one conclusion."}}
        code = "AUTHORITY_JOURNAL_ORDER_UNRESOLVED"
    evidence = {(item["kind"], item["id"]): item for row in completed for reason in row["result"]["reasons"]
        for item in reason["evidence"] if item["kind"] != "definition_revision" or item["id"] in known}
    evidence.update({("definition_revision", identity): {"kind": "definition_revision", "id": identity}
        for identity in known})
    reason = {"id": str(uuid5(NAMESPACE_URL, JOURNAL_PROFILE + code)), "clause": authority["definition"]["expression"]["clause"],
        "code": code, "actual": outcome["value"] if outcome else None, "expected": None,
        "evidence": [evidence[key] for key in sorted(evidence)], "parents": []}
    from .wiki_rule_preview import project_author_result
    from .wiki_authority_definitions import nodes
    question_clauses = {node["clause"] for node in nodes(authority["definition"]["expression"]) if "clause" in node}
    # These are facts about the same frozen question and read frame. Keep
    # conditional instrument/adoption explanations in the private case proof.
    raw = {item["id"]: item for row in completed for item in row["result"]["reasons"]
        if item["code"].startswith("RAW_") and item["clause"] in question_clauses}
    revisions = sorted({identity for row in completed for identity in row["result"]["revisions"] if identity in known})
    dependencies = list({json.dumps(row, sort_keys=True): row for row in dependencies}.values())
    result = project_author_result(authority["frame"], revisions=revisions, reasons=[*raw.values(), reason], effects=[],
        outcome=outcome, dependencies=dependencies)
    if result["computation"] != "complete":
        raise AuthorityProfileExceeded("The complete governing-order proof exceeds its projection profile.")
    result["applicability"] = next(iter(applicability)) if len(applicability) == 1 else "undetermined"
    return result, dependencies, completed


def capture_taught_journal(authority, lineage, journal, proof):
    return deepcopy({"kind": "actor_taught_journal_snapshot", "version": 1, "profile": JOURNAL_PROFILE,
        "authority": authority, "lineage": lineage, "journal": journal, "proof": proof})


def replay_taught_journal(snapshot):
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "actor_taught_journal_snapshot", 1, JOURNAL_PROFILE) or snapshot.get("proof") is None:
        raise InvalidExpression("Retain this complete private taught-journal reader; unfinished work is not a conclusion.")
    result, dependencies, proof = evaluate_taught_journal(snapshot["authority"], snapshot["lineage"], snapshot["journal"])
    if proof != snapshot["proof"]:
        raise InvalidExpression("Retain every captured governing-order case and conditional path.")
    return result, dependencies
