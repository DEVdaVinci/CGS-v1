"""Versioned author preview for candidate rating prerequisites."""

import json
from functools import cache
from pathlib import Path
from uuid import uuid4

from jsonschema import Draft202012Validator

from cgs.api import CgsError

from .wiki import wiki_access
from .wiki_rule_eligibility import UnsupportedEligibilityExpression
from .wiki_rule_reads import evaluate_author_rating_requirements


RATING_REGISTRY_V1 = "00000000-0000-4000-8000-000000000019"


@cache
def _preview_validator():
    path = Path(__file__).resolve().parents[3] / "docs/ed-01/integration-v1.schema.json"
    definitions = json.loads(path.read_text(encoding="utf-8"))["$defs"]
    return Draft202012Validator({"$ref": "#/$defs/Preview", "$defs": definitions})


def _quantity(value):
    return {"kind": "quantity", "decimal": format(value, "f"), "unit": "rating_level"}


def _result(frame, *, applicability="applies", computation="complete", outcome=None, reasons=()):
    return {
        "kind": "result", "version": 1, "frame": frame, "revisions": [],
        "applicability": applicability, "computation": computation, "outcome": outcome,
        "reasons": list(reasons), "effects": [], "coverage": "complete", "outstanding": [],
        "visible_dependencies": [],
    }


def _reason(code, clause=None, actual=None, expected=None):
    return {
        "id": str(uuid4()), "code": code, "clause": clause, "actual": actual, "expected": expected,
        "evidence": [], "parents": [],
    }


def _matches_time(terms, tick):
    for term in terms:
        bound = term["tick"]
        if term["kind"] == "exact" and tick != bound:
            return False
        if term["kind"] == "lower" and tick < bound + (not term["inclusive"]):
            return False
        if term["kind"] == "upper" and tick > bound - (not term["inclusive"]):
            return False
    return True


def _within_shape_limits(request):
    pending = [(request, 0)]
    count = 0
    while pending:
        item, depth = pending.pop()
        count += 1
        if depth > 32 or count + len(pending) > 16_384:
            return False
        if isinstance(item, dict):
            pending.extend((value, depth + 1) for value in item.values())
        elif isinstance(item, list):
            pending.extend((value, depth + 1) for value in item)
    return True


def preview_rating_candidate(world_id, account_id, request):
    wiki_access(world_id, account_id)
    if not _within_shape_limits(request) or not _preview_validator().is_valid(request):
        raise CgsError(422, "VALIDATION_FAILED", "Provide a valid version 1 rule preview.")
    frame = request["frame"]
    if frame["world"] != str(world_id):
        raise CgsError(422, "VALIDATION_FAILED", "The preview must use this Wiki's world.")

    def unsupported(code):
        return _result(frame, applicability="undetermined", computation="unsupported", reasons=[_reason(code)])

    selection = request["definition"]
    terms = frame["time"].get("terms", [])
    if (
        selection["kind"] != "candidate" or frame["perspective"] != {"kind": "canon"}
        or frame["branch"] != str(world_id) or frame["time"]["kind"] != "constraints"
        or len(terms) != 1 or terms[0]["kind"] != "exact" or request["overlay"]
    ):
        return unsupported("UNSUPPORTED_PREVIEW_FRAME")

    definition = selection["definition"]
    if definition["registry"] != RATING_REGISTRY_V1:
        return unsupported("UNSUPPORTED_OPERATOR_REGISTRY")
    holder = request["bindings"].get("holder")
    if (
        request["purpose"] != "acquisition" or definition["purpose"] != "acquisition"
        or definition["roles"] != {"holder": "character"} or definition.get("stages")
        or definition.get("result_domain", "eligibility") != "eligibility"
        or not holder or holder["kind"] != "character" or request["subject"] != holder
        or len(request["bindings"]) != 1
    ):
        return unsupported("UNSUPPORTED_PREVIEW_BINDING")

    effective = definition["effective"]
    effective_terms = effective.get("terms", [])
    if effective["kind"] != "constraints" or any(
        term["kind"] not in ("exact", "lower", "upper") for term in effective_terms
    ):
        return unsupported("UNSUPPORTED_EFFECTIVE_TIME")
    tick = terms[0]["tick"]
    if not _matches_time(effective_terms, tick):
        return _result(frame, applicability="outside")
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
    return _result(frame, outcome={"type": "eligibility", "value": value}, reasons=[
        _reason(
            codes[check.status], check.requirement.clause,
            _quantity(check.actual) if check.actual is not None else None,
            _quantity(check.requirement.minimum),
        )
        for check in eligibility.checks
    ])
