"""Saved qualification is context for an active-access assignment repair."""
from uuid import uuid4
from django.db.models import Q, Subquery

from cgs.api import resource_unavailable
from .models import WikiRuleEvaluation
from .wiki import reject
from .wiki_retention import retention_assessment
from .wiki_work_budget import candidate_scope, remaining_checks


MAX_REPAIR_DIAGNOSTICS = 100
CONTEXT_CODE = "REPLACEMENT_CONTINUING_CONTEXT"


def annotate_replacements(tree, requests):
    captured = {}
    for option, assignment, replacement in requests:
        option["unexamined"].extend([
            f"Replacement availability at time {assignment.tick} has not been checked.",
            "Any separately authored assignment authorization or stricter eligibility requirement remains to be checked.",
        ])
        key = (replacement.pk, assignment.tick)
        if key not in captured:
            if len(tree.data["reasons"]) >= MAX_REPAIR_DIAGNOSTICS or remaining_checks() == 0:
                captured[key] = None
            else:
                with candidate_scope():
                    assessment, status = retention_assessment(replacement, assignment.tick)
                name = replacement.character.name
                if status == "outside":
                    text = f"{name} has no governing continuing-eligibility requirement at time {assignment.tick}."
                elif assessment is None:
                    text = f"{name}'s continuing eligibility at time {assignment.tick} has no covering saved assessment."
                else:
                    text = (f"{name}'s saved continuing-eligibility assessment at time {assignment.tick} is {status}. "
                        "Reassignment leaves this existing assessment unchanged.")
                evidence = [{"kind": "grant", "id": str(replacement.pk)},
                    {"kind": "character", "id": str(replacement.character_id)}]
                if assessment is not None:
                    evidence.append({"kind": "retention_evaluation", "id": str(assessment.pk)})
                reason = {"id": str(uuid4()), "code": CONTEXT_CODE, "clause": None,
                    "actual": {"kind": "text", "value": text}, "expected": None, "evidence": evidence, "parents": []}
                captured[key] = reason
                tree.data["reasons"].append(reason)
        reason = captured[key]
        if reason is None:
            option["unexamined"].append("Additional replacement qualification context is outside this preview's diagnostic or work limit.")
            continue
        reference = {"kind": "ability_assignment", "id": str(assignment.pk)}
        if reference not in reason["evidence"]:
            reason["evidence"].append(reference)
    if requests:
        _replacement_checks(tree, requests)


def _current_checks(pairs, base_edit):
    scope = Q()
    for holder, tick in pairs:
        scope |= Q(subject_id=holder, tick=tick)
    query = WikiRuleEvaluation.objects.filter(scope, source_edit__lte=base_edit)
    latest = query.order_by("check_id", "-source_edit", "pk").distinct("check_id").values("pk")
    return query.filter(pk__in=Subquery(latest), revision__definition__purpose__in=("feasibility", "compliance"))


def _replacement_checks(tree, requests):
    from .wiki_operational_rules import check_status
    pairs = {(row.character_id, assignment.tick) for _, assignment, row in requests}
    findings = _current_checks(pairs, tree.data["base_edit"]).select_related("revision__family__entry")
    rows = list(findings.order_by("pk")[:65])
    shown = {}
    for option, assignment, grant in requests:
        limited = len(rows) > 64
        for row in rows[:64]:
            if (row.subject_id, row.tick) != (grant.character_id, assignment.tick):
                continue
            key = (row.pk, grant.pk)
            if key not in shown:
                if len(tree.data["reasons"]) >= MAX_REPAIR_DIAGNOSTICS:
                    limited = True
                    break
                reason = {"id": str(uuid4()), "code": "REPLACEMENT_CHECK", "clause": None, "parents": [],
                    "actual": {"kind": "text", "value": f"{row.revision.family.entry.name} · {check_status(row.result)} at time {row.tick}"},
                    "expected": None, "evidence": [{"kind": "grant", "id": str(grant.pk)},
                        {"kind": "character", "id": str(row.subject_id)}, {"kind": "operational_evaluation", "id": str(row.pk)}]}
                shown[key] = reason
                tree.data["reasons"].append(reason)
            target = {"kind": "ability_assignment", "id": str(assignment.pk)}
            if target not in shown[key]["evidence"]:
                shown[key]["evidence"].append(target)
        if limited:
            option["unexamined"].append("Additional replacement checks may be outside the review limit.")


def capture_replacement_checks(wiki, command, before):
    requested = command.get("replacement_checks")
    if not requested:
        return
    from .models import WikiAbilityAssignment
    targets = {edit["subject"]["id"]: edit["value"]["ref"]["id"] for edit in command["edits"]
               if edit["field"] == "assigned_grant"}
    assignments = {str(row.pk): row for row in WikiAbilityAssignment.objects.filter(
        pk__in=targets, grant__character__wiki=wiki, cancelled=False).select_related("grant")}
    if any(item["assignment"] not in assignments or targets[item["assignment"]] != item["grant"] for item in requested):
        reject("REPLACEMENT_TARGET_CHANGED", "Select checks for the final assignment and replacement.")
    pairs = {(row.grant.character_id, row.tick) for row in assignments.values()}
    rows = {str(row.pk): row for row in _current_checks(pairs, wiki.edit_counter).filter(
        pk__in=[item["evaluation"] for item in requested])}
    records = []
    for item in requested:
        assignment = assignments[item["assignment"]]
        row = rows.get(item["evaluation"])
        if not row or (row.subject_id, row.tick) != (assignment.grant.character_id, assignment.tick):
            raise resource_unavailable()
        records.append({**item, "holder": str(row.subject_id), "tick": row.tick, "check": str(row.check_id)})
    before.append({"kind": "replacement_checks", "checks": records})


def finish_replacement_checks(application, fields):
    from .wiki_operational_rules import check_status
    if not application.before_state or application.before_state[-1]["kind"] != "replacement_checks":
        return
    records = application.before_state[-1]["checks"]
    pairs = {(row["holder"], row["tick"]) for row in records}
    current = {str(row.check_id): row for row in _current_checks(pairs, application.source_edit).filter(
        check_id__in=[item["check"] for item in records])}
    for item in records:
        row = current.get(item["check"])
        if not row or (str(row.subject_id), row.tick) != (item["holder"], item["tick"]):
            raise resource_unavailable()
        item.update(after=str(row.pk), status=check_status(row.result))
        if application.policy == "strict" and item["status"] != "passed":
            reject("REPLACEMENT_CHECK_UNRESOLVED", "The selected replacement check still needs a passing result.")
    if "before_state" not in fields:
        fields.append("before_state")
