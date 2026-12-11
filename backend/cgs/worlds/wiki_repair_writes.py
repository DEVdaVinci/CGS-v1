"""Apply explicit, evidenced repair edits under the existing world transaction."""

from uuid import UUID

from django.db.models import Q
from cgs.api import CgsError, resource_unavailable
from .models import WikiAbilityAssignment, WikiAssertion, WikiGrantEvaluation, WikiRepairApplication
from .wiki_repair_candidates import replacement_grants
from .wiki import at_tick, entry_for, reject, typed_assertion
from .wiki_schema import MAX_CLOCK
from .services import digest_json


ASSERTION_STATE = ("id", "entry_id", "field", "qualifier_id", "value", "recorded_unit", "unit_source_id",
                   "from_tick", "until_tick", "source", "citation_id", "author_only", "opened_by_id", "closed_by_id")


def canonical_repair_time(effective):
    if effective.get("kind") == "constraints":
        return {**effective, "terms": sorted(effective["terms"], key=digest_json)}
    return effective


def logical_edit_key(edit):
    # Reassigning and cancelling change the same scheduled commitment.
    field = "assignment" if edit["field"] == "assigned_grant" else edit["field"]
    return (edit["subject"]["id"], field, digest_json(edit["qualifier"]),
        digest_json(canonical_repair_time(edit["effective"])))


def _state(record, fields):
    return {key: str(value) if isinstance(value := getattr(record, key), UUID) else value for key in fields}


def _point_rating(wiki, edit, source, before):
    subject = edit["subject"]
    character = entry_for(wiki, subject["id"])
    qualifier, value = edit["qualifier"], edit["value"]
    terms = edit["effective"].get("terms", [])
    if (subject["kind"] != "character" or character.kind not in ("person", "organism")
        or edit["action"] != "set" or not qualifier or qualifier["kind"] != "trait"
        or value["kind"] != "quantity" or value["unit"] != "rating_level"
        or edit["effective"]["kind"] != "constraints" or len(terms) != 1 or terms[0]["kind"] != "exact"):
        reject("INVALID_RATING_REPAIR", "Use a typed rating correction at one exact time.")
    if source is None:
        reject("REPAIR_SOURCE_REQUIRED", "Choose a source for each proposed historical rating correction.")
    tick = terms[0]["tick"]
    end = tick + 1 if tick < MAX_CLOCK else None
    arguments = typed_assertion(character, "actual_rating", value["decimal"], qualifier["id"], tick=tick)
    from .wiki_rule_reads import read_effective_ratings
    _, evidence = read_effective_ratings(character, tick, {qualifier["id"]})
    evidence_ids = [fact.id for fact in evidence.get(qualifier["id"], ())]
    private = source.author_only or WikiAssertion.objects.filter(pk__in=evidence_ids).filter(
        Q(author_only=True) | Q(entry__author_only=True)).exists()
    current = list(at_tick(WikiAssertion.objects.filter(entry=character, field="actual_rating", qualifier_id=qualifier["id"]), tick))
    point = None
    for fact in current:
        before.append({"kind": "assertion", **_state(fact, ASSERTION_STATE)})
        original = {key: getattr(fact, key) for key in ASSERTION_STATE if key != "id"}
        if fact.from_tick == tick and fact.until_tick == end:
            # Preserve linked record identity, with the prior content in the
            # application and original immutable evaluation snapshots.
            fact.value = arguments["value"]
            fact.citation = source
            fact.source = "Reviewed repair"
            fact.author_only = fact.author_only or private
            fact.save(update_fields=["value", "citation", "source", "author_only"])
            point = fact
        elif fact.from_tick == tick:
            WikiAssertion.objects.create(**{**original, "from_tick": end, "opened_by_id": None})
            fact.value = arguments["value"]
            fact.until_tick = end
            fact.closed_by_id = None
            fact.citation = source
            fact.source = "Reviewed repair"
            fact.author_only = fact.author_only or private
            fact.save(update_fields=["value", "until_tick", "closed_by", "citation", "source", "author_only"])
            point = fact
        else:
            fact.until_tick = tick
            fact.closed_by_id = None
            fact.save(update_fields=["until_tick", "closed_by"])
            if end is not None and (original["until_tick"] is None or original["until_tick"] > end):
                WikiAssertion.objects.create(**{**original, "from_tick": end, "opened_by_id": None})
    if point is None:
        point = WikiAssertion.objects.create(**arguments, from_tick=tick, until_tick=end,
                                            citation=source, source="Reviewed repair", author_only=private)
    return character.pk, "actual_rating"


def apply_access_assignment_edit(wiki, grant, edit, account_id, before):
    if edit["field"] == "ability_access":
        terms = edit["effective"].get("terms", [])
        if (edit["subject"] != {"id": str(grant.pk), "kind": "grant"} or edit["action"] != "end"
            or edit["qualifier"] is not None or edit["effective"]["kind"] != "constraints"
            or len(terms) != 1 or terms[0]["kind"] != "lower" or not terms[0]["inclusive"]):
            reject("INVALID_ACCESS_REPAIR", "End this grant from one explicit inclusive time.")
        start = terms[0]["tick"]
        if start < grant.learned_at or grant.ended_at is not None:
            reject("INVALID_ACCESS_END", "Choose an open grant and a time on or after acquisition.")
        before.append({"kind": "grant", **_state(grant, ("id", "learned_at", "ended_at", "source"))})
        grant.ended_at = start
        grant.save(update_fields=["ended_at"])
    elif edit["field"] in ("assigned_grant", "assignment"):
        assignment = WikiAbilityAssignment.objects.filter(pk=edit["subject"]["id"], grant=grant).first()
        if (assignment is None or edit["subject"]["kind"] != "ability_assignment" or edit["qualifier"] is not None
            or edit["effective"] != {"kind": "constraints", "terms": [{"kind": "exact", "tick": assignment.tick}]}):
            reject("INVALID_ASSIGNMENT_REPAIR", "Choose a planned assignment on this grant at its recorded time.")
        before.append({"kind": "ability_assignment", **_state(assignment, ("id", "grant_id", "tick", "required", "cancelled"))})
        if edit["field"] == "assignment" and edit["action"] == "remove":
            assignment.cancelled = True
        elif edit["field"] == "assigned_grant" and edit["action"] == "set":
            ref = edit["value"]
            if ref["kind"] != "ref" or ref["ref"]["kind"] != "grant":
                reject("INVALID_REPLACEMENT_GRANT", "Choose a typed replacement grant.")
            replacement = replacement_grants(grant, assignment.tick).filter(pk=ref["ref"]["id"]).first()
            from .wiki_grant_evaluations import evaluate_grant_rules
            if (replacement is None or replacement.pk == grant.pk
                or evaluate_grant_rules(replacement, "acquisition", replacement.learned_at, account_id=account_id)[0] != "passed"):
                reject("REPLACEMENT_INELIGIBLE", "Choose a different active grant with passing acquisition at the assignment time.")
            assignment.grant = replacement
            assignment.cancelled = False
        else:
            reject("INVALID_ASSIGNMENT_REPAIR", "Choose reassignment or cancellation.")
        assignment.save(update_fields=["grant", "cancelled"])
    else:
        reject("UNSUPPORTED_REPAIR_EDIT", "Choose a supported rating, access or assignment edit.")


def validate_access_assignment_goals(grant, policy, before):
    if policy == "strict":
        if grant.ended_at is not None and grant.assignments.filter(cancelled=False, tick__gte=grant.ended_at).exists():
            reject("DEPENDENT_ASSIGNMENT_UNRESOLVED", "Reassign or cancel every assignment affected by ending access.")
        cancelled = [item["id"] for item in before if item["kind"] == "ability_assignment"]
        if WikiAbilityAssignment.objects.filter(pk__in=cancelled, required=True, cancelled=True).exists():
            reject("REQUIRED_ASSIGNMENT_CANCELLED", "Reassign the required assignment or explicitly save its unresolved commitment with a flag.")


def apply_reviewed_repair(wiki, command, account_id=None):
    if command.get("branch", str(wiki.pk)) != str(wiki.pk):
        reject("UNSUPPORTED_RULE_BRANCH", "Choose this Wiki's canonical branch.")
    evaluation = WikiGrantEvaluation.objects.select_related("grant__character", "grant__ability").filter(
        pk=command["base_evaluation"], source_edit__lte=wiki.edit_counter, grant__character__wiki=wiki, grant__ability__wiki=wiki,
    ).first()
    if evaluation is None:
        raise resource_unavailable()
    published = evaluation.grant.evaluations.filter(source_edit__lte=wiki.edit_counter).order_by("-source_edit").first()
    if evaluation.status not in ("failed", "unresolved") or published.pk != evaluation.pk:
        raise CgsError(409, "STALE_GRANT_FINDING", "Reopen the current unresolved grant finding before applying a repair.")
    source = None
    if "source" in command:
        if command["source"]["kind"] != "source":
            reject("INVALID_REPAIR_SOURCE", "Choose a Source record for the repair.")
        source = entry_for(wiki, command["source"]["id"], "source")
    edits = command["edits"]
    if len(edits) > 128:
        reject("REPAIR_EDIT_LIMIT", "Apply no more than 128 explicit edits together.")
    before, affected, seen = [], set(), set()
    grant = evaluation.grant
    proposed_traits = {edit["qualifier"]["id"] for edit in edits if edit["field"] == "actual_rating" and edit["qualifier"]}
    operational_goals = command.get("operational_goals")
    if proposed_traits or operational_goals:
        from .models import WikiRuleRevision
        from .wiki_repair_conditions import FixedRatingConstraints
        from .wiki_rule_eligibility import compile_rating_requirements
        traits = set(proposed_traits)
        if operational_goals:
            revisions = WikiRuleRevision.objects.filter(family__entry_id=grant.ability_id,
                pk__in=[row["revision_id"] for row in evaluation.rules])
            traits.update(condition.trait_id for revision in revisions
                for condition in compile_rating_requirements(revision.definition["expression"]).conditions)
        fixed = FixedRatingConstraints(evaluation, traits, wiki.edit_counter, operational_goals or ())
        if operational_goals:
            before.append({"kind": "operational_goals", "version": 2, "checks": [
                {"before": identity, "check": str(fixed.available[identity].check_id)} for identity in sorted(fixed.selected)]})
        if proposed_traits:
            if not fixed.complete and command["policy"] == "strict":
                reject("REPAIR_FEASIBILITY_SCOPE_UNFINISHED", "Review or explicitly flag a repair with unexamined feasibility checks.")
            mandatory = [{"before": str(row.pk), "check": str(row.check_id)} for row, reads in fixed.rows
                if row.revision.definition["purpose"] == "feasibility" and reads & proposed_traits]
            if mandatory or not fixed.complete:
                before.append({"kind": "mandatory_rating_checks", "checks": mandatory, "complete": fixed.complete})
    for edit in edits:
        identity = logical_edit_key(edit)
        if identity in seen:
            reject("DUPLICATE_REPAIR_EDIT", "Choose one final value for each repaired slot and time.")
        seen.add(identity)
        if edit["field"] == "actual_rating":
            if edit["subject"]["id"] != str(grant.character_id):
                reject("INVALID_REPAIR_SUBJECT", "This repair must correct the finding's holder.")
            if edit["effective"] != {"kind": "constraints", "terms": [{"kind": "exact", "tick": evaluation.learned_at}]}:
                reject("INVALID_RATING_REPAIR", "Correct ratings at the selected acquisition finding's exact time.")
            affected.add(_point_rating(wiki, edit, source, before))
        else:
            apply_access_assignment_edit(wiki, grant, edit, account_id, before)
    validate_access_assignment_goals(grant, command["policy"], before)
    from .wiki_repair_context import capture_replacement_checks
    capture_replacement_checks(wiki, command, before)
    application = WikiRepairApplication.objects.create(base_evaluation=evaluation, source=source,
        source_edit=wiki.edit_counter + 1, edits=edits, before_state=before, policy=command["policy"])
    return application.pk, affected


def finalize_repair(wiki, application_id):
    application = WikiRepairApplication.objects.select_related("base_evaluation__grant").get(pk=application_id)
    grant = application.base_evaluation.grant
    latest = grant.evaluations.order_by("-source_edit").first()
    if application.policy == "strict" and grant.ended_at is None and latest.status != "passed":
        reject("REPAIR_GOAL_UNRESOLVED", "This plan still leaves the acquisition finding unresolved.")
    application.successor_evaluation = latest
    fields = ["successor_evaluation"]
    grouped = {group["kind"]: group for group in application.before_state
        if group["kind"] in ("operational_goals", "mandatory_rating_checks")}
    if grouped:
        from .models import WikiRuleEvaluation
        from .wiki_operational_rules import check_status
        checks = {goal["check"] for group in grouped.values() for goal in group["checks"]}
        rows = WikiRuleEvaluation.objects.filter(check_id__in=checks, subject_id=grant.character_id,
            tick=grant.learned_at, source_edit__lte=application.source_edit
        ).order_by("check_id", "-source_edit", "id").distinct("check_id")
        current = {str(row.check_id): row for row in rows}
        for kind, group in grouped.items():
            for goal in group["checks"]:
                row = current.get(goal["check"])
                if row is None:
                    raise resource_unavailable()
                goal.update(after=str(row.pk), status=check_status(row.result))
                if application.policy != "strict" or goal["status"] == "passed":
                    continue
                if kind == "mandatory_rating_checks":
                    reject("REPAIR_FEASIBILITY_UNRESOLVED", "A mandatory feasibility check still needs a passing result.")
                reject("OPERATIONAL_GOAL_UNRESOLVED", "The selected compliance check still needs a passing result.")
        fields.append("before_state")
    from .wiki_repair_context import finish_replacement_checks
    finish_replacement_checks(application, fields)
    application.save(update_fields=fields)


def attach_repair_receipt(operation, identity, receipt):
    from .models import WikiOperationalRepairApplication, WikiRetentionRepairApplication
    model = {"apply_repair": WikiRepairApplication, "apply_retention_repair": WikiRetentionRepairApplication,
        "apply_operational_repair": WikiOperationalRepairApplication}[operation]
    model.objects.filter(pk=identity).update(receipt=receipt)
