"""Saved qualification is context for an active-access assignment repair."""
from uuid import uuid4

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
