"""Versioned author preview for candidate rating prerequisites."""

from uuid import uuid4

from cgs.api import CgsError

from .wiki import wiki_access
from .wiki_expressions import InvalidExpression
from .wiki_rule_eligibility import RATING_REGISTRY_V1, UnsupportedEligibilityExpression, compile_rating_requirements
from .wiki_rule_reads import evaluate_author_rating_requirements
from .wiki_rule_revisions import matches_rule_time, read_rule_revision
from .wiki_rule_wire import has_duplicate_rule_clause, rule_validator, within_rule_shape_limits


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


def project_author_result(frame, *, revisions, reasons, effects, outcome, dependencies=(), computation="complete", limit_code="ACTION_PROJECTION_LIMIT"):
    revisions = list(dict.fromkeys(revisions))
    evidence = sorted({identity for dependency in dependencies for identity in dependency.get("evidence", [])})
    evidence_refs = {row["id"]: row for dependency in dependencies for row in dependency.get("evidence_refs", [])}
    if (len(revisions) > 512 or len(reasons) > 512 or len(effects) > 512 or len(evidence) > 512
            or any(len(reason["evidence"]) > 512 for reason in reasons)):
        result = _result(frame, revisions=revisions[:512], computation="exhausted", reasons=[_reason(limit_code)])
        result.update(coverage="partial", outstanding=["Definition, diagnostic, effect or evidence projection limit reached."])
        return result
    result = _result(frame, revisions=revisions, reasons=reasons, effects=effects, outcome=outcome, computation=computation)
    result["visible_dependencies"] = [evidence_refs.get(identity, {"id": identity, "kind": "assertion"}) for identity in evidence]
    return result


def preview_rating_candidate(world_id, account_id, request, *, author_rating_profile=None, authority_work_scope=None):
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
        or frame["branch"] != str(world_id) or request["overlay"]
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
        if has_duplicate_rule_clause(definition):
            return unsupported("DUPLICATE_EXPRESSION_CLAUSE")
    if (request["bindings"].keys() | request.get("inputs", {}).keys()) - definition["roles"].keys():
        return unsupported("UNSUPPORTED_PREVIEW_BINDING")
    if request.get("inputs") and definition.get("format_version") != 2:
        return unsupported("UNSUPPORTED_TYPED_INPUT_FORMAT")
    if "outputs" in definition and definition.get("format_version") != 2:
        return unsupported("UNSUPPORTED_DEFINITION_FORMAT")
    from .wiki_authority_definitions import AUTHORITY_REGISTRY
    from .wiki_preview_profiles import AUTHOR_AUTHORITY_PROFILE
    if author_rating_profile == AUTHOR_AUTHORITY_PROFILE and definition["registry"] != AUTHORITY_REGISTRY:
        raise CgsError(409, "PREVIEW_PROVIDER_UNAVAILABLE", "Retain the preview's exact registered provider.")
    if definition["registry"] == AUTHORITY_REGISTRY:
        if authority_work_scope is False or author_rating_profile not in (None, AUTHOR_AUTHORITY_PROFILE):
            raise CgsError(409, "PREVIEW_PROVIDER_UNAVAILABLE", "This authority preview requires its explicit compatible provider.")
        if request["purpose"] != definition["purpose"] or definition["purpose"] not in ("compliance", "feasibility", "decision", "acquisition", "retention"):
            return unsupported("UNSUPPORTED_AUTHORITY_PREVIEW")
        qualification = definition["purpose"] in ("acquisition", "retention")
        if request["bindings"].get("holder" if qualification else "subject") != request["subject"]:
            return unsupported("UNSUPPORTED_PREVIEW_BINDING")
        from .wiki_authority import authority_result
        from .wiki_temporal_work import temporal_continuation
        return authority_result(world_id, account_id, definition, request["bindings"], frame, revisions,
            _query={"kind": "tick", "tick": terms[0]["tick"]} if qualification and len(terms) == 1 and terms[0]["kind"] == "exact" else None,
            _candidate=selection["kind"] == "candidate", _cache=temporal_continuation())[0]
    from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1, temporal_operational_result
    if definition["registry"] == TEMPORAL_REGISTRY_V1:
        if (frame["time"]["kind"] != "undefined" and
                (len(terms) != 1 or terms[0]["kind"] != "exact")):
            return unsupported("UNSUPPORTED_PREVIEW_FRAME")
        if (request["purpose"] not in ("compliance", "feasibility", "progression") or definition["purpose"] != request["purpose"]
                or request["bindings"].get("subject") != request["subject"] or request.get("inputs")):
            return unsupported("UNSUPPORTED_PREVIEW_BINDING")
        return temporal_operational_result(world_id, account_id, definition, request["bindings"], frame, revisions)[0]
    if frame["time"]["kind"] != "constraints" or len(terms) != 1 or terms[0]["kind"] != "exact":
        return unsupported("UNSUPPORTED_PREVIEW_FRAME")
    if definition["registry"] != RATING_REGISTRY_V1:
        return unsupported("UNSUPPORTED_OPERATOR_REGISTRY")
    if request["purpose"] == definition["purpose"] == "mechanism":
        from .wiki_mechanisms import mechanism_preview
        return mechanism_preview(world_id, account_id, definition, request, revisions, provider_profile=author_rating_profile)
    from .wiki_operational_rules import OPERATIONAL_PURPOSES, operational_result
    if request["purpose"] in OPERATIONAL_PURPOSES and definition["purpose"] == request["purpose"]:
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
                world_id, account_id, definition, request["bindings"], tick, frame["source_edit"], request.get("inputs"), provider_profile=author_rating_profile,
            )
        except InvalidExpression:
            return unsupported("UNSUPPORTED_ACTIVATION_EXPRESSION")
        value = {"kind": "unknown", "reason": code} if allowed is None else {"kind": "boolean", "value": allowed}
        unsupported = any(reason["code"] in ("OPERATION_CALCULATION_UNSUPPORTED", "UNSUPPORTED_WORKING_HISTORY", "STAGE_PREDICATE_UNSUPPORTED", "STAGE_CALCULATION_UNSUPPORTED") for reason in reasons)
        return project_author_result(frame, revisions=[*revisions, *(item["definition_revision"] for item in dependencies if "definition_revision" in item)],
            reasons=reasons, effects=[] if unsupported else effects, dependencies=dependencies,
            outcome=None if unsupported else {"type": "activation_eligibility", "value": value}, computation="unsupported" if unsupported else "complete")
    if (
        request["purpose"] not in ("acquisition", "retention") or definition["purpose"] != request["purpose"]
        or definition["roles"] != {"holder": "character"} or definition.get("stages")
        or definition.get("result_domain", "eligibility") != "eligibility"
        or len(request["bindings"]) != 1
    ):
        return unsupported("UNSUPPORTED_PREVIEW_BINDING")
    try:
        if selection["kind"] == "candidate":
            compile_rating_requirements(definition["expression"], require_closed_operands=True)
        eligibility = evaluate_author_rating_requirements(
            world_id, account_id, holder["id"], tick, definition["expression"],
            expected_edit=frame["source_edit"], ability_id=definition["entry"],
            definition=definition, revision_id=revisions[0] if revisions else None, provider_profile=author_rating_profile,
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
    capture_id = getattr(eligibility, "capture_id", None)
    if capture_id is not None:
        code = ("TEMPORAL_INPUT_CONFLICT" if eligibility.temporal_state == "conflict" else
            "TEMPORAL_VALUE_UNDETERMINED" if eligibility.status == "unresolved" else "TEMPORAL_VALUE_PROVEN")
        reasons.insert(0, _reason(code, definition["expression"].get("clause"), actual=value,
            evidence=[{"id": capture_id, "kind": "temporal_snapshot"}]))
    result = _result(frame, revisions=revisions, outcome={"type": "eligibility", "value": value}, reasons=reasons)
    if capture_id is not None:
        result["visible_dependencies"] = [{"id": capture_id, "kind": "temporal_snapshot"}]
    return result
