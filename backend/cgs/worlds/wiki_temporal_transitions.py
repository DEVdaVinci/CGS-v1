"""Shared predecessor and first-producer selection for dated W1 changes."""
from cgs.api import CgsError
from .wiki_temporal import SharedPlacement, UpperBound, ZERO
from .wiki_temporal_ordered import compare_positions, decode_condition, event_position
from .wiki_work_budget import charge_nodes


APPLIED_END_PROFILE = "cgs.w1-next-producer-end.v1"


def graph_from(snapshot):
    data = snapshot["graph"]
    return SharedPlacement(data["points"], [UpperBound(row["left"], row["right"], row["upper"], tuple(row["evidence"]))
                                           for row in data["constraints"]])


def start_of(row):
    if row["from_tick"] is not None:
        return {"kind": "tick", "tick": row["from_tick"]}
    return {"kind": "event", "event_id": row["opened_by_id"],
            **({"step_id": row["step_id"]} if row.get("step_id") else {})}


def relation(graph, left, right, upper=0):
    if left["kind"] == right["kind"] == "tick":
        return "proven" if left["tick"] - right["tick"] <= upper else "refuted"
    if left["kind"] == "tick":
        margin = 0 if right.get("step_id") and upper == -1 else upper
        term = UpperBound(ZERO, right["event_id"], margin - left["tick"])
    elif right["kind"] == "tick":
        margin = -1 if left.get("step_id") and upper == 0 else upper
        term = UpperBound(left["event_id"], ZERO, right["tick"] + margin)
    else:
        term = compare_positions(event_position(left["event_id"], left.get("step_id")),
                                 event_position(right["event_id"], right.get("step_id")), inclusive=upper == 0)
    return graph.decide(term).state


def first_future(graph, declarations, tick, *, exclude=()):
    """Select a proven first subsequent producer without inventing its date."""
    query, candidates, uncertain = {"kind": "tick", "tick": tick}, [], False
    for row in declarations:
        charge_nodes()
        if row["id"] in exclude or row.get("persistence") == "instant":
            continue
        boundary = start_of(row)
        if relation(graph, query, boundary, -1) == "proven":
            candidates.append({"producer": row["id"], "boundary": boundary})
        elif relation(graph, boundary, query) != "proven":
            uncertain = True
    if uncertain:
        return {"state": "undetermined"}
    if not candidates:
        return {"state": "unbounded"}
    earliest = [row for row in candidates if all(relation(graph, row["boundary"], other["boundary"]) == "proven"
                                               for other in candidates)]
    if not earliest:
        return {"state": "undetermined"}
    selected = min(earliest, key=lambda row: (row["boundary"]["kind"], row["producer"]))
    return {"state": "selected", **selected}


def select_transition(resolution, snapshot, tick):
    graph = graph_from(snapshot)
    if resolution.state not in ("value", "absent"):
        raise CgsError(422, "TRANSITION_STATE_UNRESOLVED", "Establish one independent effective value or a complete absence before applying this change.")
    possible, certain = [], []
    for row in snapshot["records"]:
        charge_nodes()
        terms = [decode_condition(term) for term in row["validity"]]
        state = graph.conjunction(terms).state
        if state != "refuted":
            possible.append(row["id"])
        if state == "proven":
            certain.append(row["id"])
    current = None
    if resolution.state == "value":
        if len(certain) != 1 or possible != certain:
            raise CgsError(422, "AMBIGUOUS_TRANSITION", "The change needs one independently effective predecessor, even when overlapping records agree.")
        current = next(row for row in snapshot["declarations"] if row["id"] == certain[0])
        if current.get("persistence") == "instant":
            current = None
    if current:
        if relation(graph, {"kind": "tick", "tick": tick}, start_of(current)) == "proven":
            raise CgsError(422, "AMBIGUOUS_TRANSITION", "Another value starts at the same boundary. Review that transition first.")
        boundary = next((row for row in snapshot["boundaries"] if row["assertion_id"] == current["id"] and row["active"]), None)
        if boundary:
            event = next(row for row in snapshot["events"] if row["id"] == boundary["event_id"])
            ending = event["name"] + (f" at {event['tick']}" if event["tick"] is not None else " at its recorded occurrence")
            message = f"{current['value']} is active at {tick}. Its declared ending is {ending}. Review that declaration before applying this change."
            raise CgsError(422, "HISTORY_END_REVIEW_REQUIRED", message, [{
                "code": "HISTORY_END_REVIEW_REQUIRED", "message": message,
                "related_record": {"kind": "history_boundary", "id": boundary["id"], "entry_id": current["entry_id"]}}])
    elif possible and resolution.state != "value":
        raise CgsError(422, "TRANSITION_STATE_UNRESOLVED", "Recorded predecessor applicability remains unresolved.")
    future = first_future(graph, snapshot["declarations"], tick, exclude=[current["id"]] if current else [])
    if future["state"] == "undetermined":
        raise CgsError(422, "TRANSITION_END_UNRESOLVED", "The first later producer is unresolved. Review the relevant ordering before applying a definite split.")
    return current, future


def apply_temporal_transition(wiki, account_id, fact, event, mode):
    from .models import WikiAppliedTransitionEnd, WikiAssertion
    from .wiki import reject
    from .wiki_schema import FIELDS
    from .wiki_temporal_reads import read_author_direct_temporal_slot
    result, snapshot = read_author_direct_temporal_slot(wiki.pk, account_id, fact.entry_id, fact.field,
        source_edit=wiki.edit_counter, tick=event.tick, qualifier_id=fact.qualifier_id,
        member_value=fact.value if FIELDS[fact.field].many else None)
    previous, future = select_transition(result, snapshot, event.tick)
    if mode == "add" and previous:
        reject("ALREADY_EFFECTIVE", "This membership already applies at the event time.")
    if mode == "end" and (not previous or previous["value"] != fact.value):
        reject("MISSING_EFFECTIVE_VALUE", "Choose the independently effective value.")
    expiry = previous["until_tick"] if previous else None
    closed_by = previous["closed_by_id"] if previous else None
    if previous:
        old = WikiAssertion.objects.get(pk=previous["id"])
        old.until_tick, old.closed_by = event.tick, event
        old.save(update_fields=["until_tick", "closed_by"])
    if mode == "end":
        return
    fact.from_tick, fact.until_tick = event.tick, expiry
    fact.opened_by, fact.closed_by_id = event, closed_by
    fact.save()
    if future["state"] == "selected":
        WikiAppliedTransitionEnd.objects.create(assertion=fact, applied_event=event,
            next_producer_id=future["producer"],
            boundary_event_id=future["boundary"].get("event_id"), source_edit=wiki.edit_counter + 1,
            profile=APPLIED_END_PROFILE, capture={"kind": "applied_transition_end_capture", "version": 1,
                "profile": APPLIED_END_PROFILE, "selected": future, "inputs": snapshot})
