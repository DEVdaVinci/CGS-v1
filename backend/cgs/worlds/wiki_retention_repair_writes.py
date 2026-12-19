"""Typed continuing-assessment repairs through the existing atomic writer."""
from django.db.models import Q

from cgs.api import CgsError, resource_unavailable
from .models import WikiRetentionEvaluation, WikiRetentionRepairApplication
from .wiki import entry_for, reject
from .wiki_repair_interval_writes import write_rating_interval
from .wiki_repair_writes import apply_access_assignment_edit, validate_access_assignment_goals, logical_edit_key


def current_retention(wiki, identity, goal="continuing_eligibility"):
    evaluation = WikiRetentionEvaluation.objects.select_related("grant__character", "grant__ability").filter(
        pk=identity, source_edit__lte=wiki.edit_counter, grant__character__wiki=wiki, grant__ability__wiki=wiki).first()
    if evaluation is None:
        raise resource_unavailable()
    # Publication can expose the prepared successor inside this transaction.
    # The chosen repair root belongs to the pinned pre-change source instead.
    newest = evaluation.grant.retention_evaluations.filter(source_edit__lte=wiki.edit_counter).order_by("-source_edit").first()
    if goal not in ("continuing_eligibility", "access_dependents"):
        reject("INVALID_RETENTION_REPAIR_GOAL", "Choose continuing eligibility or the remaining access dependents.")
    eligible = evaluation.status in ("failed", "unresolved")
    if goal == "access_dependents":
        eligible = (evaluation.status == "outside" and evaluation.grant.ended_at is not None
            and evaluation.from_tick >= evaluation.grant.ended_at and access_dependents(evaluation.grant).exists())
    if not eligible or newest.source_edit != evaluation.source_edit:
        raise CgsError(409, "STALE_RETENTION_FINDING", "Open the current unresolved continuing-eligibility interval.")
    return evaluation


def access_dependents(grant):
    return grant.assignments.filter(tick__gte=grant.ended_at).filter(Q(cancelled=False) | Q(cancelled=True, required=True))


def apply_retention_repair(wiki, command, account_id=None):
    from .wiki_retention_repair_history import require_repair_schema
    require_repair_schema()
    if command.get("branch", str(wiki.pk)) != str(wiki.pk):
        reject("UNSUPPORTED_RULE_BRANCH", "Choose this Wiki's canonical branch.")
    goal = command.get("goal", "continuing_eligibility")
    evaluation = current_retention(wiki, command["base_evaluation"], goal)
    source = None
    if "source" in command:
        if command["source"]["kind"] != "source":
            reject("INVALID_REPAIR_SOURCE", "Choose a Source record for the continuing repair.")
        source = entry_for(wiki, command["source"]["id"], "source")
    if len(command["edits"]) > 128:
        reject("REPAIR_EDIT_LIMIT", "Apply no more than 128 explicit edits together.")
    metadata = {"kind": "retention_repair_goal", "goal": goal}
    if command["version"] >= 2:
        metadata["version"] = command["version"]
    before, affected, seen = [metadata], set(), set()
    for edit in command["edits"]:
        source_edit = edit["effective"].get("kind") == "source_record"
        identity = ("source_record", edit["effective"]["record"]["id"]) if source_edit else logical_edit_key(edit)
        if identity in seen:
            reject("DUPLICATE_REPAIR_EDIT", "Choose one final value for each rating or assignment over the reviewed interval.")
        seen.add(identity)
        if edit["field"] == "actual_rating":
            if source_edit:
                if goal != "continuing_eligibility":
                    reject("INVALID_REPAIR_SUBJECT", "Review original-record corrections for a continuing-eligibility goal.")
                if command["version"] < 2:
                    reject("RETENTION_SOURCE_READER_REQUIRED", "Use the source-record repair contract before correcting an original record.")
                from .wiki_retention_source_writes import write_source_rating
                affected.update(write_source_rating(wiki, edit, source, before))
            else:
                if goal != "continuing_eligibility" or edit["subject"] != {"kind": "character", "id": str(evaluation.grant.character_id)}:
                    reject("INVALID_REPAIR_SUBJECT", "Correct the continuing finding's own holder for the eligibility goal.")
                affected.add(write_rating_interval(wiki, edit, source, before, evaluation.from_tick, evaluation.until_tick))
        else:
            apply_access_assignment_edit(wiki, evaluation.grant, edit, account_id, before)
    validate_access_assignment_goals(evaluation.grant, command["policy"], before)
    from .wiki_repair_context import capture_replacement_checks
    capture_replacement_checks(wiki, command, before)
    if goal == "access_dependents" and command["policy"] == "strict" and access_dependents(evaluation.grant).exists():
        reject("DEPENDENT_ASSIGNMENT_UNRESOLVED", "Resolve every remaining assignment or required commitment after access ended.")
    application = WikiRetentionRepairApplication.objects.create(base_evaluation=evaluation, source=source,
        source_edit=wiki.edit_counter + 1, from_tick=evaluation.from_tick, until_tick=evaluation.until_tick,
        edits=command["edits"], before_state=before, policy=command["policy"])
    return application.pk, affected


def finalize_retention_repair(wiki, identity):
    application = WikiRetentionRepairApplication.objects.select_related("base_evaluation__grant").get(pk=identity)
    grant = application.base_evaluation.grant
    newest = grant.retention_evaluations.order_by("-source_edit").first()
    rows = grant.retention_evaluations.filter(source_edit=newest.source_edit).filter(
        Q(until_tick__isnull=True) | Q(until_tick__gt=application.from_tick))
    if application.until_tick is not None:
        rows = rows.filter(from_tick__lt=application.until_tick)
    rows = list(rows.order_by("from_tick"))
    cursor, complete = application.from_tick, False
    for row in rows:
        allowed = row.status == "passed" or (row.status == "outside" and grant.ended_at is not None and grant.ended_at <= application.from_tick)
        if row.from_tick > cursor or not allowed:
            break
        if row.until_tick is None or application.until_tick is not None and row.until_tick >= application.until_tick:
            complete = True
            break
        cursor = max(cursor, row.until_tick)
    if application.policy == "strict" and not complete:
        reject("RETENTION_REPAIR_GOAL_UNRESOLVED", "This plan does not establish continuing eligibility over the whole reviewed interval.")
    application.successor_evaluation = rows[0] if rows else None
    from .wiki_repair_context import finish_replacement_checks
    fields = ["successor_evaluation"]
    finish_replacement_checks(application, fields)
    application.save(update_fields=fields)
