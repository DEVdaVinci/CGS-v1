"""Apply explicit, evidenced repair edits under the existing world transaction."""

from uuid import UUID

from django.db.models import Q
from cgs.api import CgsError, resource_unavailable
from .models import WikiAbilityAssignment, WikiAssertion, WikiGrantEvaluation, WikiLearnedAbility, WikiRepairApplication
from .wiki import at_tick, entry_for, reject, typed_assertion
from .wiki_schema import MAX_CLOCK


ASSERTION_STATE = ("id", "entry_id", "field", "qualifier_id", "value", "recorded_unit", "unit_source_id",
                   "from_tick", "until_tick", "source", "citation_id", "author_only", "opened_by_id", "closed_by_id")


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


def apply_reviewed_repair(wiki, command, account_id=None):
    if command.get("branch", str(wiki.pk)) != str(wiki.pk):
        reject("UNSUPPORTED_RULE_BRANCH", "Choose this Wiki's canonical branch.")
    evaluation = WikiGrantEvaluation.objects.select_related("grant__character", "grant__ability").filter(
        pk=command["base_evaluation"], grant__character__wiki=wiki, grant__ability__wiki=wiki,
    ).first()
    if evaluation is None:
        raise resource_unavailable()
    if evaluation.status not in ("failed", "unresolved") or evaluation.grant.evaluations.order_by("-source_edit").first().pk != evaluation.pk:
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
    for edit in edits:
        identity = (edit["subject"]["id"], edit["field"], str(edit["qualifier"]), str(edit["effective"]))
        if identity in seen:
            reject("DUPLICATE_REPAIR_EDIT", "Choose one final value for each repaired slot and time.")
        seen.add(identity)
        if edit["field"] == "actual_rating":
            if edit["subject"]["id"] != str(grant.character_id):
                reject("INVALID_REPAIR_SUBJECT", "This repair must correct the finding's holder.")
            affected.add(_point_rating(wiki, edit, source, before))
        elif edit["field"] == "ability_access":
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
                replacement = WikiLearnedAbility.objects.filter(pk=ref["ref"]["id"], ability=grant.ability,
                    character__wiki=wiki, learned_at__lte=assignment.tick).filter(
                    Q(ended_at__isnull=True) | Q(ended_at__gt=assignment.tick)).first()
                from .wiki_grant_evaluations import evaluate_grant_rules
                if (replacement is None or replacement.pk == grant.pk
                    or evaluate_grant_rules(replacement, "acquisition", replacement.learned_at, account_id=account_id)[0] != "passed"
                    or evaluate_grant_rules(replacement, "retention", assignment.tick, account_id=account_id)[0] not in ("passed", "outside")):
                    reject("REPLACEMENT_INELIGIBLE", "Choose a replacement with passing acquisition and continuing eligibility.")
                assignment.grant = replacement
                assignment.cancelled = False
            else:
                reject("INVALID_ASSIGNMENT_REPAIR", "Choose reassignment or cancellation.")
            assignment.save(update_fields=["grant", "cancelled"])
        else:
            reject("UNSUPPORTED_REPAIR_EDIT", "Choose a supported rating, access or assignment edit.")
    if command["policy"] == "strict":
        if grant.ended_at is not None and grant.assignments.filter(cancelled=False, tick__gte=grant.ended_at).exists():
            reject("DEPENDENT_ASSIGNMENT_UNRESOLVED", "Reassign or cancel every assignment affected by ending access.")
        cancelled = [item["id"] for item in before if item["kind"] == "ability_assignment"]
        if WikiAbilityAssignment.objects.filter(pk__in=cancelled, required=True, cancelled=True).exists():
            reject("REQUIRED_ASSIGNMENT_CANCELLED", "Reassign the required assignment or explicitly save its unresolved commitment with a flag.")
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
    application.save(update_fields=["successor_evaluation"])
