"""Current-source compilation of versioned W1 next-producer expiry records."""
from dataclasses import replace

from django.db.models import Q

from .models import WikiAppliedTransitionEnd, WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary
from .services import digest_json
from .wiki_schema import FIELDS
from .wiki_temporal import SharedPlacement, UpperBound, ZERO
from .wiki_temporal_ordered import QUERY_ORDER, compare_positions, event_clock, event_position
from .wiki_temporal_transitions import APPLIED_END_PROFILE, first_future
from .wiki_work_budget import charge_nodes


def compile_temporal_source(wiki, visible, facts, anchors, boundaries, seeds, *, tick=None, occurrence_id=None, step_id=None, unbound_query=False):
    """One compiler for reader, observation, findings and hierarchy consumers.

    Independent actual ends keep their own meaning. A derived W1 expiry is a
    cap selected from the current producer inventory, with its old selection
    retained separately for replay/audit.
    """
    from .wiki_temporal_reads import (_bad_source, _current, _rows, MAX_RECORDS,
        capture_temporal_position_graph, compile_temporal_assertions, include_occurrence_steps)
    requested = [row.pk for row in facts]
    ends = _rows(WikiAppliedTransitionEnd.objects.filter(assertion_id__in=requested, source_edit__lte=visible)
        .select_related("assertion__entry", "applied_event", "next_producer__entry", "boundary_event").order_by("id"),
        MAX_RECORDS, "applied transition ends")
    inventory = facts
    if ends:
        scopes = Q(pk__in=requested)
        for end in ends:
            fact = end.assertion
            scope = Q(entry_id=fact.entry_id, field=fact.field, qualifier_id=fact.qualifier_id)
            if FIELDS[fact.field].many:
                scope &= Q(value=fact.value)
            scopes |= scope
        inventory = _rows(WikiAssertion.objects.filter(scopes, entry__wiki=wiki).select_related("entry").order_by("id"),
                          MAX_RECORDS, "applied next-producer inventory")
        ids = [row.pk for row in inventory]
        anchors = {row.assertion_id: row for row in _rows(WikiAssertionAnchor.objects.filter(assertion_id__in=ids,
            source_edit__lte=visible).select_related("source"), MAX_RECORDS, "applied producer anchors")}
        boundaries = {row.assertion_id: row for row in _rows(_current(WikiAssertionEventBoundary, "assertion_id", visible,
            assertion_id__in=ids).select_related("source"), MAX_RECORDS, "applied producer boundaries")}
        # Include other derived producers in the same slots, retaining one
        # independent base graph for all current first-boundary selections.
        ends = _rows(WikiAppliedTransitionEnd.objects.filter(assertion_id__in=ids, source_edit__lte=visible)
            .select_related("assertion__entry", "applied_event", "next_producer__entry", "boundary_event").order_by("id"),
            MAX_RECORDS, "applied producer end inventory")
        from .wiki_temporal_reads import _source
        for row in [*anchors.values(), *boundaries.values()]:
            _source(row, wiki.pk)
        if any((row.from_tick is None) != (row.pk in anchors) for row in inventory):
            _bad_source()
        seeds = set(seeds)
        seeds.update(str(identity) for row in inventory for identity in (row.opened_by_id, row.closed_by_id) if identity)
        seeds.update(str(row.event_id) for row in boundaries.values() if row.active)
    points, constraints, events, orders, point = capture_temporal_position_graph(
        wiki, visible, seeds, tick=tick, occurrence_id=occurrence_id, unbound_query=unbound_query)
    point = include_occurrence_steps(wiki, visible, points, constraints, events, point, step_id=step_id)
    records, declarations, intrinsic = compile_temporal_assertions(inventory, anchors, boundaries, point, points=points)
    query_order = QUERY_ORDER if QUERY_ORDER in points else None
    clock_point = event_clock(point)
    constraints = [*constraints, *intrinsic]
    if not ends:
        return records, declarations, SharedPlacement(points, constraints), events, orders, point, []
    base = SharedPlacement(points, constraints)
    records_by_id = {row.identity: row for row in records}
    declarations_by_id = {row["id"]: row for row in declarations}
    points, metadata = set(points), []
    for end in ends:
        charge_nodes()
        fact = end.assertion
        captured = end.capture
        if (end.profile != APPLIED_END_PROFILE or captured.get("kind") != "applied_transition_end_capture"
                or captured.get("version") != 1 or captured.get("profile") != APPLIED_END_PROFILE
                or captured.get("inputs", {}).get("world") != str(wiki.pk)
                or captured.get("selected", {}).get("producer") != str(end.next_producer_id)
                or str(end.applied_event.wiki_id) != str(wiki.pk) or str(end.next_producer.entry.wiki_id) != str(wiki.pk)
                or (end.boundary_event and str(end.boundary_event.wiki_id) != str(wiki.pk))
                or fact.from_tick is None or fact.opened_by_id != end.applied_event_id):
            _bad_source()
        row = declarations_by_id[str(fact.pk)]
        producers = [item for item in declarations if (item["entry_id"], item["field"], item["qualifier_id"]) ==
                     (row["entry_id"], row["field"], row["qualifier_id"])
                     and (not FIELDS[fact.field].many or item["value"] == row["value"])]
        selected = first_future(base, producers, fact.from_tick, exclude=[str(fact.pk)])
        boundary = selected.get("boundary")
        refs = (str(end.pk), str(end.applied_event_id), selected.get("producer", str(end.next_producer_id)))
        if selected["state"] == "undetermined":
            unresolved = "@applied-end:" + str(end.pk)
            points.add(unresolved)
            boundary = {"kind": "unresolved", "point": unresolved}
            term = UpperBound(clock_point, unresolved, -1, refs)
            constraints.append(UpperBound(ZERO, unresolved, -fact.from_tick - 1, refs))
        elif selected["state"] == "selected":
            if boundary["kind"] == "tick":
                term = UpperBound(clock_point, ZERO, boundary["tick"] - 1, refs)
            else:
                cap = event_position(boundary["event_id"], boundary.get("step_id"))
                term = compare_positions(point, cap, inclusive=False, evidence=refs, left_order=query_order)
                coarse = 0 if boundary.get("step_id") else -1
                constraints.append(UpperBound(ZERO, boundary["event_id"], -fact.from_tick + coarse, refs))
        else:
            term = None
        original = records_by_id[str(fact.pk)]
        if term:
            declared_end = boundaries.get(fact.pk)
            if declared_end and declared_end.active:
                # An independently declared actual end must precede every
                # applicable derived expiry; it is not merely another cap.
                end_point = str(declared_end.event_id)
                if boundary["kind"] == "tick":
                    constraints.append(UpperBound(end_point, ZERO, boundary["tick"], refs))
                else:
                    constraints.append(UpperBound(end_point, boundary.get("event_id", boundary.get("point")), 0, refs))
            records_by_id[original.identity] = replace(original, validity=(*original.validity, term),
                evidence=tuple(sorted(set(original.evidence) | set(refs))))
        metadata.append({"id": str(end.pk), "assertion_id": str(fact.pk), "applied_event_id": str(end.applied_event_id),
            "next_producer_id": str(end.next_producer_id), "boundary_event_id": str(end.boundary_event_id) if end.boundary_event_id else None,
            "source_edit": end.source_edit, "profile": end.profile, "capture_digest": digest_json(end.capture),
            "state": selected["state"], "current_producer_id": selected.get("producer"), "boundary": boundary})
    graph = SharedPlacement(points, constraints)
    return ([records_by_id[str(identity)] for identity in requested],
            [declarations_by_id[str(identity)] for identity in requested], graph, events, orders, point, metadata)
