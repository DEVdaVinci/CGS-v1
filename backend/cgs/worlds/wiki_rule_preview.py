"""Versioned author preview for candidate rating prerequisites."""

from uuid import uuid4

from cgs.api import CgsError

from .wiki import wiki_access
from .wiki_expressions import InvalidExpression
from .wiki_rule_eligibility import RATING_REGISTRY_V1, UnsupportedEligibilityExpression
from .wiki_rule_reads import evaluate_author_rating_requirements
from .wiki_rule_revisions import matches_rule_time, read_rule_revision
from .wiki_rule_wire import rule_validator, within_rule_shape_limits


def _quantity(value):
    return {"kind": "quantity", "decimal": format(value, "f"), "unit": "rating_level"}


def _result(frame, *, applicability="applies", computation="complete", outcome=None, reasons=(), revisions=(), effects=()):
    return {
        "kind": "result", "version": 1, "frame": frame, "revisions": list(revisions),
        "applicability": applicability, "computation": computation, "outcome": outcome,
        "reasons": list(reasons), "effects": list(effects), "coverage": "complete", "outstanding": [],
        "visible_dependencies": [],
    }


def _reason(code, clause=None, actual=None, expected=None, evidence=()):
    return {
        "id": str(uuid4()), "code": code, "clause": clause, "actual": actual, "expected": expected,
        "evidence": list(evidence), "parents": [],
    }


def preview_rating_candidate(world_id, account_id, request):
    wiki_access(world_id, account_id)
    if not within_rule_shape_limits(request) or not rule_validator("Preview").is_valid(request):
        raise CgsError(422, "VALIDATION_FAILED", "Provide a valid version 1 rule preview.")
    frame = request["frame"]
    if frame["world"] != str(world_id):
        raise CgsError(422, "VALIDATION_FAILED", "The preview must use this Wiki's world.")

    def unsupported(code):
        return _result(frame, applicability="undetermined", computation="unsupported", reasons=[_reason(code)])

    selection = request["definition"]
    terms = frame["time"].get("terms", [])
    if (
        frame["perspective"] != {"kind": "canon"}
        or frame["branch"] != str(world_id) or frame["time"]["kind"] != "constraints"
        or len(terms) != 1 or terms[0]["kind"] != "exact" or request["overlay"]
    ):
        return unsupported("UNSUPPORTED_PREVIEW_FRAME")

    revisions = []
    if selection["kind"] == "saved":
        saved = read_rule_revision(
            world_id, account_id, selection["revision"], source_edit=frame["source_edit"],
        )
        definition = saved["definition"]
        revisions.append(saved["id"])
    else:
        definition = selection["definition"]
    if definition["registry"] != RATING_REGISTRY_V1:
        return unsupported("UNSUPPORTED_OPERATOR_REGISTRY")
    if request["purpose"] in ("compliance", "feasibility") and definition["purpose"] == request["purpose"]:
        from .wiki_operational_rules import operational_result
        if request["bindings"].get("subject") != request["subject"]:
            return unsupported("UNSUPPORTED_PREVIEW_BINDING")
        return operational_result(world_id, account_id, definition, request["bindings"], frame, revisions)[0]
    holder = request["bindings"].get("holder")
    if not holder or holder["kind"] != "character" or request["subject"] != holder:
        return unsupported("UNSUPPORTED_PREVIEW_BINDING")

    effective = definition["effective"]
    effective_terms = effective.get("terms", [])
    if effective["kind"] != "constraints" or any(
        term["kind"] not in ("exact", "lower", "upper") for term in effective_terms
    ):
        return unsupported("UNSUPPORTED_EFFECTIVE_TIME")
    tick = terms[0]["tick"]
    if not matches_rule_time(effective_terms, tick):
        return _result(frame, applicability="outside", revisions=revisions)
    if request["purpose"] == definition["purpose"] == "use":
        from .wiki_action_composition import evaluate_action
        try:
            allowed, code, clause, effects, reasons, dependencies = evaluate_action(
                world_id, account_id, definition, request["bindings"], tick, frame["source_edit"],
            )
        except InvalidExpression:
            return unsupported("UNSUPPORTED_ACTIVATION_EXPRESSION")
        evidence = sorted({identity for dependency in dependencies for identity in dependency.get("evidence", [])})
        if len(reasons) > 100 or len(effects) > 512 or len(evidence) > 512:
            result = _result(frame, revisions=revisions, computation="exhausted", reasons=[_reason("ACTION_PROJECTION_LIMIT")])
            result.update(coverage="partial", outstanding=["Action diagnostics exceed the projection limit."])
            return result
        value = {"kind": "unknown", "reason": code} if allowed is None else {"kind": "boolean", "value": allowed}
        result = _result(
            frame, revisions=revisions, outcome={"type": "activation_eligibility", "value": value},
            reasons=reasons, effects=effects,
        )
        result["visible_dependencies"] = [{"id": identity, "kind": "assertion"} for identity in evidence]
        return result
    if (
        request["purpose"] not in ("acquisition", "retention") or definition["purpose"] != request["purpose"]
        or definition["roles"] != {"holder": "character"} or definition.get("stages")
        or definition.get("result_domain", "eligibility") != "eligibility"
        or len(request["bindings"]) != 1
    ):
        return unsupported("UNSUPPORTED_PREVIEW_BINDING")
    try:
        eligibility = evaluate_author_rating_requirements(
            world_id, account_id, holder["id"], tick, definition["expression"],
            expected_edit=frame["source_edit"], ability_id=definition["entry"],
        )
    except UnsupportedEligibilityExpression:
        return unsupported("UNSUPPORTED_RATING_EXPRESSION")

    value = (
        {"kind": "unknown", "reason": "A required rating is unresolved."} if eligibility.status == "unresolved"
        else {"kind": "boolean", "value": eligibility.status == "passed"}
    )
    codes = {"passed": "MINIMUM_MET", "failed": "BELOW_MINIMUM", "unresolved": "RATING_UNRESOLVED"}
    if any(len(check.evidence) > 512 for check in eligibility.checks):
        return _result(
            frame, revisions=revisions, computation="exhausted",
            reasons=[_reason("RATING_EVIDENCE_LIMIT")],
        )
    reasons = [
        _reason(
            codes[check.status], check.requirement.clause,
            _quantity(check.actual) if check.actual is not None else None,
            _quantity(check.requirement.minimum),
            evidence=[{"id": fact.id, "kind": "assertion"} for fact in check.evidence],
        )
        for check in eligibility.checks
    ]
    if eligibility.requirements.mode == "any":
        group = _reason(f"ANY_RATING_{eligibility.rating_status.upper()}", eligibility.requirements.clause)
        for reason in reasons:
            reason["parents"].append(group["id"])
        reasons.insert(0, group)
    if eligibility.requirements.quest_issuer is not None:
        award = eligibility.award
        quest = _reason("QUEST_AWARD_MET" if award else "QUEST_AWARD_ABSENT", eligibility.requirements.quest_clause)
        if award:
            quest["evidence"] = [{"id": award.award_id, "kind": "quest_award"}, {"id": award.source_id, "kind": "source"}]
        reasons.append(quest)
    return _result(frame, revisions=revisions, outcome={"type": "eligibility", "value": value}, reasons=reasons)
