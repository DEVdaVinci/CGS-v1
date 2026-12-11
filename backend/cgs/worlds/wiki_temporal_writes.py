"""Typed temporal evidence operations for the canonical writer.

Public registration is gated by the compatible runtime and retired-login
proof; all operations use the shared candidate/publication transaction.
"""

from contextlib import contextmanager

from django.db.models import Q

from .models import (WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary,
                     WikiEvent, WikiEventOrderEvidence, WikiEventStep, WikiSlotHistoryCoverage)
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


def _step(event, identity):
    if identity is None:
        return None
    step = WikiEventStep.objects.filter(event=event, pk=identity).first()
    if step is None:
        reject("INVALID_EVENT_STEP", "Choose a named position belonging to this occurrence.")
    return step


def _position(wiki, data, name):
    position = data[name]
    if position.get("kind") == "tick" and set(position) == {"kind", "tick"}:
        tick = position["tick"]
        if type(tick) is int and 0 <= tick <= MAX_CLOCK:
            return tick, None, None
    if position.get("kind") == "event" and set(position) == {"kind", "event_id"}:
        return None, _event(wiki, position["event_id"]), None
    if position.get("kind") == "event_step" and set(position) == {"kind", "event_id", "step_id"}:
        event = _event(wiki, position["event_id"])
        return None, event, _step(event, position["step_id"])
    reject("INVALID_TEMPORAL_POSITION", "Choose an exact tick, an occurrence, or its named position.")


def _latest(query, identity):
    row = query.filter(pk=identity).first()
    if row is None or query.filter(supersedes=row).exists():
        reject("TEMPORAL_EVIDENCE_CHANGED", "Reopen the current evidence revision before correcting it.")
    return row


def _standing_end_problem(wiki, assertion, event, step):
    anchor = WikiAssertionAnchor.objects.filter(assertion=assertion).select_related("step").first()
    if anchor and anchor.persistence == "instant":
        return "INSTANT_HAS_NO_END", "An instantaneous fact applies only at its point and has no separate ending."
    start_ordinal = anchor.step.ordinal if anchor and anchor.step else 0
    end_ordinal = step.ordinal if step else 0
    if step and assertion.until_tick is not None:
        return "FINITE_END_RELATION_REQUIRED", "An ending inside an occurrence does not identify the existing clock expiry."
    if assertion.opened_by_id == event.pk:
        if start_ordinal == end_ordinal:
            return "SAME_EVENT_EMPTY_INTERVAL", "A standing value cannot start and end at the same occurrence boundary."
        if start_ordinal > end_ordinal:
            return "IMPOSSIBLE_STANDING_INTERVAL", "The selected ending position precedes the start in this occurrence."
        return

    from .wiki_temporal import SharedPlacement, UpperBound, ZERO
    from .wiki_temporal_reads import capture_temporal_position_graph
    from .wiki_temporal_source import temporal_visible_source

    end = str(event.pk)
    # A named later position may follow a clock boundary without the parent
    # occurrence moving to a later tick. Equal clock dates alone order neither
    # of two positions from different occurrences.
    clock_limit = 0 if step else -1
    opening = assertion.opened_by if assertion.from_tick is None else None
    earliest_start = (opening.tick if opening.tick is not None else opening.start_tick) if opening else assertion.from_tick
    latest_end = event.tick if event.tick is not None else event.end_tick
    if earliest_start is not None and latest_end is not None and earliest_start - latest_end > clock_limit:
        return "IMPOSSIBLE_STANDING_INTERVAL", "The recorded evidence places this ending at or before the start."
    if assertion.from_tick is None:
        start = str(assertion.opened_by_id)
        seeds, condition = {start, end}, UpperBound(start, end, clock_limit)
    else:
        seeds, condition = {end}, UpperBound(ZERO, end, -assertion.from_tick + clock_limit)
    visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=True)
    points, constraints, _, _, _ = capture_temporal_position_graph(wiki, visible, seeds, unbound_query=True)
    if SharedPlacement(points, constraints).decide(condition).state == "refuted":
        return "IMPOSSIBLE_STANDING_INTERVAL", "The recorded evidence places this ending at or before the start."
    return None


def _validate_standing_end(wiki, assertion, event, step):
    problem = _standing_end_problem(wiki, assertion, event, step)
    if problem:
        reject(*problem)


def _invalid_affected_endings(wiki, events):
    endings = WikiAssertionEventBoundary.objects.filter(assertion__entry__wiki=wiki)
    if not endings.exists():
        return {}
    from .wiki_temporal_reads import MAX_EVIDENCE, _current, _rows, capture_temporal_position_graph
    from .wiki_temporal_source import temporal_visible_source
    visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=True)
    _, _, component, _, _ = capture_temporal_position_graph(wiki, visible, {str(event) for event in events},
                                                              unbound_query=True)
    event_ids = [event.pk for event in component]
    active = _current(WikiAssertionEventBoundary, "assertion_id", visible, assertion__entry__wiki=wiki).filter(
        Q(event_id__in=event_ids) | Q(assertion__opened_by_id__in=event_ids), active=True,
    ).select_related("assertion", "event", "step")
    invalid = {}
    for boundary in _rows(active, MAX_EVIDENCE, "affected canonical interval endings"):
        problem = _standing_end_problem(wiki, boundary.assertion, boundary.event, boundary.step)
        if problem:
            invalid[boundary.pk] = problem
    return invalid


@contextmanager
def preserve_standing_endings(wiki, events):
    prior = _invalid_affected_endings(wiki, events)
    yield
    after = _invalid_affected_endings(wiki, events)
    newly_impossible = after.keys() - prior.keys()
    if newly_impossible:
        _, message = after[min(newly_impossible)]
        reject("IMPOSSIBLE_STANDING_INTERVAL", message + " Review the affected canonical ending before changing this date or order.")


def write_event_step(wiki, data):
    source = _basis(wiki, data)
    event = _event(wiki, data["event_id"])
    if WikiEventStep.objects.filter(event=event, ordinal=data["ordinal"]).exists():
        reject("EVENT_STEP_ORDER_OCCUPIED", "Choose a different order position within this occurrence.")
    step = WikiEventStep.objects.create(event=event, source=source, name=data["name"], ordinal=data["ordinal"],
        basis=data["basis"], source_edit=wiki.edit_counter + 1)
    from .wiki_temporal_validity import temporal_affected_slots
    return step.pk, temporal_affected_slots(wiki, event_ids={event.pk})


def write_event_order(wiki, data):
    source = _basis(wiki, data)
    before, after = _event(wiki, data["before_id"]), _event(wiki, data["after_id"])
    previous = _latest(WikiEventOrderEvidence.objects.filter(wiki=wiki), data["revision_id"]) if data.get("revision_id") else None
    args = {"order_id": previous.order_id, "supersedes": previous} if previous else {}
    # Include both sides of a corrected edge, even when it splits the previous
    # component. Ordering supplies neither a field effect nor producer closure.
    from .wiki_temporal_validity import temporal_affected_slots
    events = {before.pk, after.pk}
    if previous is not None:
        events.update((previous.before_id, previous.after_id))
    with preserve_standing_endings(wiki, events):
        row = WikiEventOrderEvidence.objects.create(wiki=wiki, before=before, after=after, source=source,
            basis=data["basis"], active=data.get("active", True), source_edit=wiki.edit_counter + 1, **args)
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
    start_tick, start_event, start_step = _position(wiki, data, "from")
    end_tick, end_event, end_step = _position(wiki, data, "through")
    reversed_local = (start_event is not None and end_event == start_event
                      and (start_step.ordinal if start_step else 0) > (end_step.ordinal if end_step else 0))
    if reversed_local or (start_tick is not None and end_tick is not None and start_tick > end_tick):
        reject("EMPTY_COVERAGE_SCOPE", "The coverage must start no later than its inclusive end.")
    previous = _latest(WikiSlotHistoryCoverage.objects.filter(entry__wiki=wiki), data["revision_id"]) if data.get("revision_id") else None
    if previous and (previous.entry_id, previous.field, previous.qualifier_id, previous.member_value, previous.selection) != (
            entry.pk, field, qualifier_id, member, selection):
        reject("COVERAGE_IDENTITY_CHANGED", "Create separate coverage for a different slot, member or collection.")
    args = {"coverage_id": previous.coverage_id, "supersedes": previous} if previous else {}
    row = WikiSlotHistoryCoverage.objects.create(entry=entry, field=field, qualifier_id=qualifier_id, member_value=member,
        selection=selection, initial_state_complete=data.get("initial_state_complete", False),
        from_tick=start_tick, from_event=start_event, from_step=start_step,
        through_tick=end_tick, through_event=end_event, through_step=end_step,
        source=source, scope=data["scope"], basis=data["basis"], active=data.get("active", True),
        source_edit=wiki.edit_counter + 1, **args)
    return row.pk, {(entry.pk, field)}


def record_canonical_history(wiki, data):
    """Declare sourced history; W1's applied transition remains a separate action."""
    if data.get("intent") != "canonical_history":
        reject("EXPLICIT_HISTORY_INTENT_REQUIRED", "Explicitly choose to record canonical history evidence.")
    source = _basis(wiki, data)
    event, entry = _event(wiki, data["event_id"]), entry_for(wiki, data["entry_id"])
    step = _step(event, data.get("step_id"))
    persistence = data.get("persistence")
    if persistence not in ("standing", "instant"):
        reject("EXPLICIT_PERSISTENCE_REQUIRED", "Choose standing history or an instantaneous canonical fact.")
    field = data["field"]
    if field not in FIELDS:
        reject("INVALID_FIELD", "Choose a declared field.")
    mode = data.get("declaration")
    if mode not in ("value", "member", "end"):
        reject("INVALID_HISTORY_DECLARATION", "Declare a value, membership or end.")
    if persistence == "instant" and (mode == "end" or data.get("end_assertion_id") is not None or data.get("end_relation")):
        reject("INSTANT_HAS_NO_END", "An instantaneous fact cannot have or declare a separate ending.")
    values = typed_assertion(entry, field, data["value"], data.get("qualifier_id"), tick=None,
        occurrence_id=event.pk if mode != "end" else None, step_id=step.pk if step and mode != "end" else None)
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
        _validate_standing_end(wiki, predecessor, event, step)
    if predecessor and predecessor.until_tick is not None and data.get("end_relation") != "same_boundary":
        reject("FINITE_END_RELATION_REQUIRED", "Review and explicitly identify this occurrence as the same recorded ending boundary. Replacing the recorded expiry requires a separate correction.")
    boundary = None
    if predecessor:
        previous = WikiAssertionEventBoundary.objects.filter(assertion=predecessor).order_by("-source_edit", "id").first()
        if previous is not None and previous.active:
            reject("PREDECESSOR_ALREADY_ENDED", "Correct the existing end explicitly instead of silently replacing it.")
        boundary = WikiAssertionEventBoundary.objects.create(assertion=predecessor, event=event, step=step, source=source,
            basis=data["basis"], source_edit=wiki.edit_counter + 1, supersedes=previous)
    if mode == "end":
        return boundary.pk, {(entry.pk, field)}
    fact = WikiAssertion.objects.create(**values, from_tick=None, until_tick=None, opened_by=event,
        author_only=data.get("author_only", False), source=data.get("source_note", ""), citation=source)
    WikiAssertionAnchor.objects.create(assertion=fact, step=step, source=source, basis=data["basis"],
        persistence=persistence, source_edit=wiki.edit_counter + 1)
    return fact.pk, {(entry.pk, field)}


def correct_event_boundary(wiki, data):
    if data.get("intent") != "canonical_history":
        reject("EXPLICIT_HISTORY_INTENT_REQUIRED", "Explicitly choose to revise canonical history evidence.")
    source = _basis(wiki, data)
    previous = _latest(WikiAssertionEventBoundary.objects.filter(assertion__entry__wiki=wiki), data["revision_id"])
    if previous.assertion.until_tick is not None and data.get("end_relation") != "same_boundary":
        reject("FINITE_END_RELATION_REQUIRED", "Identify the same recorded ending boundary; this operation preserves its numeric declaration.")
    event = _event(wiki, data["event_id"])
    step = _step(event, data.get("step_id"))
    if data["active"]:
        _validate_standing_end(wiki, previous.assertion, event, step)
    row = WikiAssertionEventBoundary.objects.create(assertion=previous.assertion, event=event, step=step, source=source,
        basis=data["basis"], source_edit=wiki.edit_counter + 1, active=data["active"], supersedes=previous)
    return row.pk, {(previous.assertion.entry_id, previous.assertion.field)}
