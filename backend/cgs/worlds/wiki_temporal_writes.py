"""Typed temporal evidence operations for the canonical writer.

Public registration is gated by the compatible runtime and retired-login
proof; all operations use the shared candidate/publication transaction.
"""

from .models import (WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary,
                     WikiEvent, WikiEventOrderEvidence, WikiSlotHistoryCoverage)
from .wiki import entry_for, reject, typed_assertion, typed_value, value_slot
from .wiki_schema import FIELDS, MAX_CLOCK


def _basis(wiki, data):
    if data.get("basis") != "world_authored_canon":
        reject("CANONICAL_BASIS_REQUIRED", "Explicitly record a canonical account, independently of claims and edit permission.")
    return entry_for(wiki, data["source_id"], "source")


def _event(wiki, identity):
    event = WikiEvent.objects.filter(wiki=wiki, pk=identity).exclude(node_kind="group").first()
    if event is None:
        reject("INVALID_OCCURRENCE", "Choose an occurrence in this world.")
    return event


def _position(wiki, data, name):
    position = data[name]
    if position.get("kind") == "tick" and set(position) == {"kind", "tick"}:
        tick = position["tick"]
        if type(tick) is int and 0 <= tick <= MAX_CLOCK:
            return tick, None
    if position.get("kind") == "event" and set(position) == {"kind", "event_id"}:
        return None, _event(wiki, position["event_id"])
    reject("INVALID_TEMPORAL_POSITION", "Choose an exact tick or a named occurrence.")


def _latest(query, identity):
    row = query.filter(pk=identity).first()
    if row is None or query.filter(supersedes=row).exists():
        reject("TEMPORAL_EVIDENCE_CHANGED", "Reopen the current evidence revision before correcting it.")
    return row


def _require_distinct_standing_end(assertion, event):
    if assertion.opened_by_id == event.pk:
        reject("SAME_EVENT_EMPTY_INTERVAL", "A standing value cannot start and end at the same occurrence boundary.")


def write_event_order(wiki, data):
    source = _basis(wiki, data)
    before, after = _event(wiki, data["before_id"]), _event(wiki, data["after_id"])
    previous = _latest(WikiEventOrderEvidence.objects.filter(wiki=wiki), data["revision_id"]) if data.get("revision_id") else None
    args = {"order_id": previous.order_id, "supersedes": previous} if previous else {}
    row = WikiEventOrderEvidence.objects.create(wiki=wiki, before=before, after=after, source=source,
        basis=data["basis"], active=data.get("active", True), source_edit=wiki.edit_counter + 1, **args)
    # Include both sides of a corrected edge, even when it splits the previous
    # component. Ordering supplies neither a field effect nor producer closure.
    from .wiki_temporal_validity import temporal_affected_slots
    events = {before.pk, after.pk}
    if previous is not None:
        events.update((previous.before_id, previous.after_id))
    return row.pk, temporal_affected_slots(wiki, event_ids=events)


def write_history_coverage(wiki, data):
    source = _basis(wiki, data)
    entry = entry_for(wiki, data["entry_id"])
    field = data["field"]
    definition = FIELDS.get(field)
    if definition is None or entry.kind not in definition.kinds:
        reject("INVALID_FIELD", "Choose a field belonging to the subject.")
    qualifier_id = data.get("qualifier_id")
    if qualifier_id is not None:
        if definition.qualifier_kind is None:
            reject("INVALID_QUALIFIER", "This field has no qualifier.")
        qualifier_id = entry_for(wiki, qualifier_id, definition.qualifier_kind).pk
    elif definition.qualifier_required:
        reject("INVALID_QUALIFIER", "Choose this slot's qualifier.")
    selection, member = data.get("selection", "slot"), data.get("member_value")
    if selection == "collection":
        if not definition.many or member is not None:
            reject("INVALID_COLLECTION_COVERAGE", "Choose a repeated field and cover the whole collection without one member value.")
    elif selection == "slot":
        if definition.many != (member is not None):
            reject("INVALID_MEMBER_COVERAGE", "Choose one repeated member or one scalar slot.")
        if definition.many:
            member = typed_value(entry, field, member)
    else:
        reject("INVALID_COVERAGE_SELECTION", "Choose one slot/member or the whole repeated collection.")
    if data.get("scope") != "all_producers":
        reject("COMPLETE_PRODUCER_SCOPE_REQUIRED", "Explicitly account for all producers and changes in this scope.")
    start_tick, start_event = _position(wiki, data, "from")
    end_tick, end_event = _position(wiki, data, "through")
    if start_tick is not None and end_tick is not None and start_tick > end_tick:
        reject("EMPTY_COVERAGE_SCOPE", "The coverage must start no later than its inclusive end.")
    previous = _latest(WikiSlotHistoryCoverage.objects.filter(entry__wiki=wiki), data["revision_id"]) if data.get("revision_id") else None
    if previous and (previous.entry_id, previous.field, previous.qualifier_id, previous.member_value, previous.selection) != (
            entry.pk, field, qualifier_id, member, selection):
        reject("COVERAGE_IDENTITY_CHANGED", "Create separate coverage for a different slot, member or collection.")
    args = {"coverage_id": previous.coverage_id, "supersedes": previous} if previous else {}
    row = WikiSlotHistoryCoverage.objects.create(entry=entry, field=field, qualifier_id=qualifier_id, member_value=member,
        selection=selection, initial_state_complete=data.get("initial_state_complete", False),
        from_tick=start_tick, from_event=start_event, through_tick=end_tick, through_event=end_event,
        source=source, scope=data["scope"], basis=data["basis"], active=data.get("active", True),
        source_edit=wiki.edit_counter + 1, **args)
    return row.pk, {(entry.pk, field)}


def record_canonical_history(wiki, data):
    """Declare sourced history; W1's applied transition remains a separate action."""
    if data.get("intent") != "canonical_history":
        reject("EXPLICIT_HISTORY_INTENT_REQUIRED", "Explicitly choose to record canonical history evidence.")
    source = _basis(wiki, data)
    event, entry = _event(wiki, data["event_id"]), entry_for(wiki, data["entry_id"])
    if data.get("persistence") != "standing":
        reject("EXPLICIT_PERSISTENCE_REQUIRED", "Record a standing canonical effect with an explicit end when it ceases.")
    field = data["field"]
    if field not in FIELDS:
        reject("INVALID_FIELD", "Choose a declared field.")
    mode = data.get("declaration")
    if mode not in ("value", "member", "end"):
        reject("INVALID_HISTORY_DECLARATION", "Declare a value, membership or end.")
    values = typed_assertion(entry, field, data["value"], data.get("qualifier_id"), tick=None,
        occurrence_id=event.pk if mode != "end" else None)
    predecessor = None
    if data.get("end_assertion_id") is not None:
        predecessor = WikiAssertion.objects.filter(entry__wiki=wiki, pk=data["end_assertion_id"]).first()
        if predecessor is None or (predecessor.entry_id, predecessor.field,
                value_slot(field, predecessor.qualifier_id, predecessor.value)) != (
                entry.pk, field, value_slot(field, values["qualifier"].pk if values["qualifier"] else None, values["value"])):
            reject("PREDECESSOR_SLOT_MISMATCH", "The predecessor must belong to the same exact typed slot.")
    if (mode == "end" and predecessor is None) or (mode == "member" and predecessor is not None):
        reject("INVALID_HISTORY_END", "Name the recorded assertion whose end is declared; a membership declaration has its own identity.")
    if (mode == "value" and FIELDS[field].many) or (mode == "member" and not FIELDS[field].many):
        reject("INVALID_HISTORY_SLOT", "Choose a scalar value or one repeated membership as declared by the field.")
    if mode == "end" and predecessor.value != values["value"]:
        reject("PREDECESSOR_VALUE_MISMATCH", "End the exact recorded predecessor value.")
    if predecessor:
        _require_distinct_standing_end(predecessor, event)
    if predecessor and predecessor.until_tick is not None and data.get("end_relation") != "same_boundary":
        reject("FINITE_END_RELATION_REQUIRED", "Review and explicitly identify this occurrence as the same recorded ending boundary. Replacing the recorded expiry requires a separate correction.")
    boundary = None
    if predecessor:
        previous = WikiAssertionEventBoundary.objects.filter(assertion=predecessor).order_by("-source_edit", "id").first()
        if previous is not None and previous.active:
            reject("PREDECESSOR_ALREADY_ENDED", "Correct the existing end explicitly instead of silently replacing it.")
        boundary = WikiAssertionEventBoundary.objects.create(assertion=predecessor, event=event, source=source,
            basis=data["basis"], source_edit=wiki.edit_counter + 1, supersedes=previous)
    if mode == "end":
        return boundary.pk, {(entry.pk, field)}
    fact = WikiAssertion.objects.create(**values, from_tick=None, until_tick=None, opened_by=event,
        author_only=data.get("author_only", False), source=data.get("source_note", ""), citation=source)
    WikiAssertionAnchor.objects.create(assertion=fact, source=source, basis=data["basis"],
        persistence="standing", source_edit=wiki.edit_counter + 1)
    return fact.pk, {(entry.pk, field)}


def correct_event_boundary(wiki, data):
    if data.get("intent") != "canonical_history":
        reject("EXPLICIT_HISTORY_INTENT_REQUIRED", "Explicitly choose to revise canonical history evidence.")
    source = _basis(wiki, data)
    previous = _latest(WikiAssertionEventBoundary.objects.filter(assertion__entry__wiki=wiki), data["revision_id"])
    if previous.assertion.until_tick is not None and data.get("end_relation") != "same_boundary":
        reject("FINITE_END_RELATION_REQUIRED", "Identify the same recorded ending boundary; this operation preserves its numeric declaration.")
    event = _event(wiki, data["event_id"])
    if data["active"]:
        _require_distinct_standing_end(previous.assertion, event)
    row = WikiAssertionEventBoundary.objects.create(assertion=previous.assertion, event=event, source=source,
        basis=data["basis"], source_edit=wiki.edit_counter + 1, active=data["active"], supersedes=previous)
    return row.pk, {(previous.assertion.entry_id, previous.assertion.field)}
