"""Source-pinned author reads for direct canonical slots with event boundaries.

This adapter is intentionally separate from audience projection. It grants no
actor access and is not enabled as an old numeric Wiki reader's fallback.
"""

import json
from contextlib import closing

from django.db import connection, transaction
from django.db.models import Q, Subquery

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import (WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiEntry, WikiEvent,
                     WikiEventOrderEvidence, WikiEventStep, WikiSlotHistoryCoverage, WikiWorld)
from .wiki import wiki_access
from .wiki_schema import FIELDS, MAX_CLOCK
from .wiki_temporal import TemporalProfileExceeded, MAX_POINTS, SOLVER_PROFILE, ZERO, SharedPlacement, UpperBound
from .wiki_temporal_slots import MAX_RECORDS, MAX_VALIDITY_TERMS, StandingRecord, resolve_standing
from .wiki_temporal_ordered import QUERY_ORDER, compare_positions, decode_condition, encode_condition, event_clock, event_position
from .wiki_temporal_source import temporal_visible_source
from .wiki_work_budget import charge_nodes, retain_output


QUERY = "@query-position"
MAX_EVIDENCE = 1024


def _rows(query, limit, label):
    result = []
    with closing(query.iterator(chunk_size=64)) as stream:
        for row in stream:
            charge_nodes()
            result.append(row)
            if len(result) > limit:
                raise TemporalProfileExceeded(label)
    return result


def _current(model, identity, source_edit, **scope):
    latest = model.objects.filter(source_edit__lte=source_edit, **scope).order_by(identity, "-source_edit", "pk")
    return model.objects.filter(pk__in=Subquery(latest.distinct(identity).values("pk")))


def _bad_source():
    raise CgsError(503, "TEMPORAL_SOURCE_UNAVAILABLE", "The canonical temporal evidence needs review.")


def _source(row, world_id):
    if row.basis != "world_authored_canon" or row.source.kind != "source" or str(row.source.wiki_id) != str(world_id):
        _bad_source()


_term = encode_condition


def _row_data(row, fields):
    return {field: str(getattr(row, field)) if field.endswith("_id") and getattr(row, field) is not None
            else getattr(row, field) for field in fields}


def outstanding_exact_dates(events):
    """Editorial requirement, separate from the derived slot's domain value."""
    return [{"code": "EXACT_DATE_REQUIRED", "event_id": str(row["id"])} for row in events
            if row.get("requires_exact_date", False)
            and (row["date_precision"] != "exact" or row["tick"] is None)]


def _position_at_most(left_tick, left_event, right_tick, right_event, evidence=(), *, query_order=None):
    if left_event is None and right_event is None:
        return UpperBound(ZERO, ZERO, right_tick - left_tick, evidence)
    if left_event is None:
        return UpperBound(ZERO, event_clock(str(right_event)), -left_tick, evidence)
    if right_event is None:
        return UpperBound(event_clock(str(left_event)), ZERO, right_tick, evidence)
    return compare_positions(str(left_event), str(right_event), inclusive=True, evidence=evidence,
                             left_order=query_order if left_event == QUERY else None,
                             right_order=query_order if right_event == QUERY else None)


def _coverage_position(row, prefix):
    event_id = getattr(row, prefix + "_event_id")
    return event_position(event_id, getattr(row, prefix + "_step_id")) if event_id is not None else None


def _coverage_proof(graph, coverages, start_tick, start_event, query_point, *, not_after_query=False):
    possibilities = []
    query_order = QUERY_ORDER if QUERY_ORDER in graph.points else None
    for row in coverages:
        if not row.active:
            continue
        refs = (str(row.pk), str(row.source_id))
        conditions = [_position_at_most(row.from_tick, _coverage_position(row, "from"), start_tick, start_event, refs),
                      _position_at_most(None, query_point, row.through_tick, _coverage_position(row, "through"), refs,
                                        query_order=query_order)]
        if not_after_query:
            conditions.append(_position_at_most(start_tick, start_event, None, query_point, query_order=query_order))
        possibilities.append(StandingRecord.capture(str(row.pk), True, conditions, refs))
    if not possibilities:
        return ()
    # This exhausts the declared coverage candidates, not fictional producers.
    # True can arise only from an explicitly authored all-producer declaration.
    refs = tuple(str(row.pk) for row in coverages if row.active)
    result = resolve_standing(graph, possibilities, coverage_evidence=refs)
    return refs if result.state == "value" and result.value_json == "true" else ()


def _initial_proof(graph, coverages, query_point):
    possibilities = []
    query_order = QUERY_ORDER if QUERY_ORDER in graph.points else None
    for row in coverages:
        if row.active and row.initial_state_complete:
            refs = (str(row.pk), str(row.source_id))
            terms = [_position_at_most(row.from_tick, _coverage_position(row, "from"), None, query_point, refs,
                                       query_order=query_order),
                     _position_at_most(None, query_point, row.through_tick, _coverage_position(row, "through"), refs,
                                       query_order=query_order)]
            possibilities.append(StandingRecord.capture(str(row.pk), True, terms, refs))
    if not possibilities:
        return ()
    refs = tuple(row.identity for row in possibilities)
    result = resolve_standing(graph, possibilities, coverage_evidence=refs)
    return refs if result.state == "value" and result.value_json == "true" else ()


def capture_temporal_position_graph(wiki, visible_edit, seeds, *, tick=None, occurrence_id=None, unbound_query=False):
    """Capture authorized canonical event dates/order, never a witness date."""
    world_id = wiki.pk
    pending, visited, orders = set(seeds), set(), {}
    order_query = _current(WikiEventOrderEvidence, "order_id", visible_edit, wiki=wiki).select_related("source")
    while pending:
        if len(visited | pending) > MAX_POINTS:
            raise TemporalProfileExceeded("temporal connected events")
        found = _rows(order_query.filter(Q(before_id__in=pending) | Q(after_id__in=pending)).order_by("id"),
                      MAX_EVIDENCE, "temporal order evidence")
        next_points = set()
        for row in found:
            _source(row, world_id)
            orders[row.pk] = row
            if len(orders) > MAX_EVIDENCE:
                raise TemporalProfileExceeded("temporal order evidence")
            if row.active:
                next_points.update((str(row.before_id), str(row.after_id)))
        visited.update(pending)
        pending = next_points - visited
    endpoints = {event_id for row in orders.values() for event_id in (row.before_id, row.after_id)}
    if WikiEvent.objects.filter(wiki=wiki, pk__in=endpoints).count() != len(endpoints):
        raise resource_unavailable()
    events = _rows(WikiEvent.objects.filter(pk__in=visited, wiki=wiki).order_by("id"), MAX_POINTS, "temporal events")
    if {str(event.pk) for event in events} != visited or any(event.node_kind == "group" for event in events):
        raise resource_unavailable()
    constraints = []
    for event in events:
        name, refs = str(event.pk), (str(event.pk),)
        if event.date_precision == "exact":
            if event.tick is None:
                _bad_source()
            constraints.extend((UpperBound(name, ZERO, event.tick, refs), UpperBound(ZERO, name, -event.tick, refs)))
        elif event.date_precision == "bounded":
            if event.start_tick is None or event.end_tick is None or event.start_tick > event.end_tick:
                _bad_source()
            constraints.extend((UpperBound(name, ZERO, event.end_tick, refs), UpperBound(ZERO, name, -event.start_tick, refs)))
        elif event.date_precision != "unknown" or any(value is not None for value in (event.tick, event.start_tick, event.end_tick)):
            _bad_source()
    for row in orders.values():
        if row.active:
            constraints.append(UpperBound(str(row.before_id), str(row.after_id), -1, (str(row.pk), str(row.source_id))))
    point = str(occurrence_id) if occurrence_id is not None else QUERY
    if occurrence_id is None:
        visited.add(point)
        if not unbound_query:
            constraints.extend((UpperBound(point, ZERO, tick), UpperBound(ZERO, point, -tick)))
    return visited, constraints, events, orders, point


def include_occurrence_steps(wiki, visible, points, constraints, events, point, *, step_id=None):
    steps = _rows(WikiEventStep.objects.filter(event__in=events, source_edit__lte=visible)
        .select_related("source").order_by("event_id", "ordinal", "pk"), MAX_POINTS, "ordered occurrence positions")
    previous = {}
    for step in steps:
        _source(step, wiki.pk)
        position = event_position(step.event_id, step.pk)
        refs = (str(step.pk), str(step.source_id))
        earlier = previous.get(step.event_id)
        constraints.append(UpperBound(earlier or ZERO, position, -1, refs))
        previous[step.event_id] = position
        points.add(position)
    if step_id is not None:
        point = event_position(point, step_id)
        if point not in points:
            raise resource_unavailable()
    if point == QUERY and steps:
        points.add(QUERY_ORDER)
    by_event = {event.pk: [] for event in events}
    for step in steps:
        by_event[step.event_id].append({"id": str(step.pk), **_row_data(
            step, ("name", "ordinal", "source_id", "source_edit", "basis"))})
    for event in events:
        event._ordered_steps = by_event[event.pk]
    return point


def compile_temporal_assertions(facts, anchors, boundaries, point, *, points=None):
    """Compile point facts and half-open standing intervals from the same evidence."""
    query_order = QUERY_ORDER if point == QUERY and points and QUERY_ORDER in points else None
    clock_point = event_clock(point)
    from .wiki_unit_declarations import authored_unit_field

    legacy = {fact.qualifier_id for fact in facts if authored_unit_field(fact.field)
        and FIELDS[fact.field].qualifier_kind == "resource" and not fact.unit_version_id and not fact.unit_is_intrinsic}
    declared = set(WikiAssertion.objects.filter(entry_id__in=legacy, field="unit").values_list("entry_id", flat=True))
    intrinsic_legacy = legacy - declared
    constraints = []
    records, raw = [], []
    for fact in facts:
        anchor, boundary = anchors.get(fact.pk), boundaries.get(fact.pk)
        refs = [str(fact.pk)]
        if anchor:
            if fact.opened_by_id is None or anchor.persistence not in ("standing", "instant"):
                _bad_source()
            refs.extend((str(anchor.source_id), str(fact.opened_by_id)))
            position = event_position(fact.opened_by_id, anchor.step_id)
            if anchor.step_id:
                if points is None or position not in points:
                    _bad_source()
                refs.append(str(anchor.step_id))
            start = compare_positions(position, point, inclusive=True, evidence=tuple(refs), right_order=query_order)
            if fact.until_tick is not None:
                constraints.append(UpperBound(str(fact.opened_by_id), ZERO, fact.until_tick - 1, tuple(refs)))
        else:
            start = UpperBound(ZERO, clock_point, -fact.from_tick, tuple(refs))
        validity = [start]
        instant = anchor is not None and anchor.persistence == "instant"
        if instant:
            if fact.until_tick is not None or boundary is not None:
                _bad_source()
            validity.append(compare_positions(point, position, inclusive=True, evidence=tuple(refs), left_order=query_order))
        if fact.until_tick is not None:
            validity.append(UpperBound(clock_point, ZERO, fact.until_tick - 1, (str(fact.pk),)))
        if boundary and boundary.active:
            end = event_position(boundary.event_id, boundary.step_id)
            boundary_refs = (str(boundary.pk), str(boundary.source_id), str(boundary.event_id))
            if boundary.step_id:
                if points is None or end not in points:
                    _bad_source()
                boundary_refs += (str(boundary.step_id),)
            # This canonical declaration identifies the assertion's actual end.
            # A finite numeric end is another declaration of that same bound,
            # never an implicit cap or a silently replaced expiry.
            if fact.until_tick is not None:
                if boundary.step_id:
                    _bad_source()
                constraints.extend((UpperBound(end, ZERO, fact.until_tick, boundary_refs),
                                    UpperBound(ZERO, end, -fact.until_tick, boundary_refs)))
            validity.append(compare_positions(point, end, inclusive=False, evidence=boundary_refs, left_order=query_order))
            # Substep order refines equal clock dates. A canonical standing
            # extent retains that possibility rather than inserting a tick.
            coarse = 0 if boundary.step_id else -1
            end_clock = event_clock(end)
            if anchor and str(fact.opened_by_id) == end_clock:
                local = compare_positions(position, end, inclusive=False, evidence=boundary_refs)
                constraints.append(local)
            else:
                constraints.append(UpperBound(str(fact.opened_by_id), end_clock, coarse, boundary_refs) if anchor
                                   else UpperBound(ZERO, end_clock, -fact.from_tick + coarse, boundary_refs))
            refs.extend(boundary_refs)
        packet = {"value": fact.value, "unit": fact.recorded_unit}
        if authored_unit_field(fact.field):
            packet["unit_pins"] = [{"unit_version": str(fact.unit_version_id) if fact.unit_version_id else None,
                "unit_is_intrinsic": fact.unit_is_intrinsic or fact.qualifier_id in intrinsic_legacy,
                "unit_label": fact.recorded_unit}]
        record = StandingRecord.capture(str(fact.pk), packet, validity, refs)
        records.append(record)
        raw.append({"id": str(fact.pk), **_row_data(fact, ("entry_id", "field", "qualifier_id", "value", "recorded_unit",
            "from_tick", "until_tick", "opened_by_id", "closed_by_id", "source", "citation_id", "author_only")),
            **({"persistence": "instant"} if instant else {}),
            **({"step_id": str(anchor.step_id)} if anchor and anchor.step_id else {})})
    return records, raw, constraints


def read_author_direct_temporal_slot(world_id, account_id, entry_id, field, *, source_edit,
                                    qualifier_id=None, member_value=None, tick=None, occurrence_id=None, step_id=None,
                                    _collection_inventory=False, _unbound_query=False):
    if type(source_edit) is not int or source_edit < 0:
        raise CgsError(422, "INVALID_TEMPORAL_SOURCE", "Choose an explicit source revision.")
    if ((step_id is not None and occurrence_id is None) or
            (_unbound_query and (tick is not None or occurrence_id is not None)) or
            (not _unbound_query and ((tick is None) == (occurrence_id is None))) or
            (tick is not None and (type(tick) is not int or not 0 <= tick <= MAX_CLOCK))):
        raise CgsError(422, "INVALID_TEMPORAL_POSITION", "Choose one exact tick or occurrence position.")
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.filter(pk=world_id).first()
        if wiki is None:
            raise resource_unavailable()
        if wiki.edit_counter != source_edit:
            raise CgsError(409, "STALE_WIKI", "Reopen the current temporal evidence.", conflict_revision=wiki.edit_counter)
        visible_edit = temporal_visible_source(world_id, source_edit, nested=nested)
        entry = WikiEntry.objects.filter(pk=entry_id, wiki=wiki).first()
        definition = FIELDS.get(field)
        if entry is None or definition is None or entry.kind not in definition.kinds:
            raise resource_unavailable()
        if definition.qualifier_required and qualifier_id is None:
            raise CgsError(422, "INVALID_TEMPORAL_SLOT", "Choose the slot's declared qualifier.")
        if qualifier_id is not None and not WikiEntry.objects.filter(pk=qualifier_id, wiki=wiki,
            kind=definition.qualifier_kind).exists():
            raise resource_unavailable()
        if _collection_inventory and (not definition.many or member_value is not None):
            raise CgsError(422, "INVALID_TEMPORAL_COLLECTION", "Choose a whole repeated field inventory.")
        if not _collection_inventory and definition.many != (member_value is not None):
            raise CgsError(422, "INVALID_TEMPORAL_SLOT", "Choose one exact repeated membership or one scalar slot.")
        if definition.many and not _collection_inventory and definition.value_kind == "reference" and not WikiEntry.objects.filter(
                pk=member_value, wiki=wiki, kind__in=definition.target_kinds).exists():
            raise resource_unavailable()
        facts_query = WikiAssertion.objects.filter(entry=entry, field=field, qualifier_id=qualifier_id).order_by("id")
        if definition.many and not _collection_inventory:
            facts_query = facts_query.filter(value=member_value)
        facts = _rows(facts_query, MAX_RECORDS, "temporal slot assertions")
        if definition.value_kind == "reference":
            targets = {fact.value for fact in facts}
            if WikiEntry.objects.filter(wiki=wiki, pk__in=targets, kind__in=definition.target_kinds).count() != len(targets):
                raise resource_unavailable()
        ids = [fact.pk for fact in facts]
        anchors = {row.assertion_id: row for row in _rows(WikiAssertionAnchor.objects.filter(
            assertion_id__in=ids, source_edit__lte=visible_edit).select_related("source"), MAX_RECORDS, "temporal anchors")}
        boundaries = {row.assertion_id: row for row in _rows(_current(WikiAssertionEventBoundary, "assertion_id", visible_edit,
            assertion_id__in=ids).select_related("source"), MAX_RECORDS, "temporal boundaries")}
        coverage_query = _current(WikiSlotHistoryCoverage, "coverage_id", visible_edit, entry__wiki=wiki).filter(
            entry=entry, field=field, qualifier_id=qualifier_id)
        if not _collection_inventory:
            coverage_query = (coverage_query.filter(Q(selection="collection") | Q(selection="slot", member_value=member_value))
                if definition.many else coverage_query.filter(selection="slot", member_value__isnull=True))
        coverages = _rows(coverage_query.select_related("source").order_by("id"), MAX_RECORDS, "temporal coverage")
        for row in [*anchors.values(), *boundaries.values(), *coverages]:
            _source(row, world_id)
        if any((fact.from_tick is None) != (fact.pk in anchors) for fact in facts):
            _bad_source()
        seeds = {str(event_id) for fact in facts for event_id in (fact.opened_by_id, fact.closed_by_id) if event_id}
        seeds.update(str(row.event_id) for row in boundaries.values())
        seeds.update(str(event_id) for row in coverages for event_id in (row.from_event_id, row.through_event_id) if event_id)
        if occurrence_id is not None:
            seeds.add(str(occurrence_id))
        from .wiki_applied_ends import compile_temporal_source
        records, raw, graph, events, orders, point, applied = compile_temporal_source(
            wiki, visible_edit, facts, anchors, boundaries, seeds, tick=tick, occurrence_id=occurrence_id,
            step_id=step_id, unbound_query=_unbound_query)
        # First classify the supplied inventory hypothetically. This does not
        # certify fictional closure; the separate coverage proof below must pass.
        resolution, closure_refs, closed = None, set(), False
        if not _collection_inventory:
            hypothetical = resolve_standing(graph, records, coverage_evidence=(str(entry.pk),))
            initial = _initial_proof(graph, coverages, point)
            closed = True
            for fact, record in zip(facts, records):
                if graph.conjunction(record.validity).state == "refuted":
                    continue
                # Preserve positive legacy numeric declarations. Event-created
                # standing effects need independent producer coverage.
                proof = (str(fact.pk),) if fact.from_tick is not None else (initial or _coverage_proof(
                    graph, coverages, None, event_position(fact.opened_by_id, anchors[fact.pk].step_id), point))
                closed = closed and bool(proof)
                closure_refs.update(proof)
            if "absent" in hypothetical.possible_states:
                proof = set(initial)
                for fact in facts:
                    if fact.until_tick is not None:
                        proof.update(_coverage_proof(graph, coverages, fact.until_tick, None, point, not_after_query=True))
                    boundary = boundaries.get(fact.pk)
                    if boundary and boundary.active:
                        proof.update(_coverage_proof(graph, coverages, None,
                            event_position(boundary.event_id, boundary.step_id), point, not_after_query=True))
                    anchor = anchors.get(fact.pk)
                    if anchor and anchor.persistence == "instant":
                        proof.update(_coverage_proof(graph, coverages, None,
                            event_position(fact.opened_by_id, anchor.step_id), point, not_after_query=True))
                    for end in applied:
                        if end["assertion_id"] != str(fact.pk) or end["state"] != "selected":
                            continue
                        cap = end["boundary"]
                        cap_event = cap.get("event_id")
                        proof.update(_coverage_proof(graph, coverages, cap.get("tick"),
                            event_position(cap_event, cap.get("step_id")) if cap_event else None,
                            point, not_after_query=True))
                closed = closed and bool(proof)
                closure_refs.update(proof)
            resolution = resolve_standing(graph, records, coverage_evidence=tuple(sorted(closure_refs)) if closed else ())
        snapshot = {"kind": "canonical_temporal_collection_inventory" if _collection_inventory else "canonical_temporal_slot_snapshot", "version": 2 if _unbound_query else 1,
            "world": str(world_id), "branch": str(world_id), "source_edit": visible_edit,
            "source_mode": "candidate" if visible_edit != source_edit else "canon",
            "slot": {"entry_id": str(entry.pk), "field": field, "qualifier_id": str(qualifier_id) if qualifier_id else None,
                     "member_value": member_value},
            "query": position_descriptor(tick=tick, occurrence_id=occurrence_id, step_id=step_id, unbound=_unbound_query),
            "graph": graph.snapshot(), "records": [{"id": row.identity, "value_json": row.value_json,
                "validity": [_term(term) for term in row.validity], "evidence": list(row.evidence)} for row in records],
            "coverage_evidence": sorted(closure_refs) if closed else [], "declarations": raw,
            **({"applied_ends": applied} if applied else {}),
            "anchors": [{"declaration_kind": "canonical_history", **_row_data(row, ("assertion_id", "source_id", "basis", "persistence", "source_edit")),
                         **({"step_id": str(row.step_id)} if row.step_id else {})} for row in anchors.values()],
            "events": [{"id": str(row.pk), **_row_data(row, ("name", "date_precision", "tick", "start_tick", "end_tick", "requires_exact_date", "source", "citation_id")),
                        **({"ordered_steps": row._ordered_steps} if row._ordered_steps else {})} for row in events],
            "orders": [{"id": str(row.pk), **_row_data(row, ("order_id", "before_id", "after_id", "source_id", "basis", "source_edit", "active", "supersedes_id"))} for row in orders.values()],
            "boundaries": [{"id": str(row.pk), "declaration_kind": "canonical_history",
                            **_row_data(row, ("assertion_id", "event_id", "source_id", "basis", "source_edit", "active", "supersedes_id")),
                            **({"step_id": str(row.step_id)} if row.step_id else {})} for row in boundaries.values()],
            "coverages": [{"id": str(row.pk), **_row_data(row, ("coverage_id", "entry_id", "field", "qualifier_id", "member_value", "selection", "initial_state_complete", "from_tick", "from_event_id", "through_tick", "through_event_id", "scope", "source_id", "basis", "source_edit", "active", "supersedes_id")),
                            **{key: str(getattr(row, key)) for key in ("from_step_id", "through_step_id") if getattr(row, key)}} for row in coverages],
        }
        snapshot["outstanding_requirements"] = outstanding_exact_dates(snapshot["events"])
        retain_output(snapshot)
        # A surrounding canonical writer holds the world lock; a surrounding
        # repeatable-read request has one snapshot. Also fence a plain nested
        # READ COMMITTED caller against mixing two committed source heads.
        if WikiWorld.objects.get(pk=world_id).edit_counter != source_edit:
            raise CgsError(409, "STALE_WIKI", "The temporal source changed while it was read.")
        return resolution, snapshot


def position_descriptor(*, tick, occurrence_id, step_id=None, unbound=False):
    if unbound:
        return {"kind": "range"}
    if occurrence_id is None:
        return {"kind": "tick", "tick": tick}
    return {"kind": "occurrence", "id": str(occurrence_id), **({"step_id": str(step_id)} if step_id else {})}


def capture_author_temporal_collection(world_id, account_id, entry_id, field, **context):
    """Capture all recorded members and declarations without certifying closure."""
    return read_author_direct_temporal_slot(world_id, account_id, entry_id, field,
        _collection_inventory=True, **context)[1]


def replay_temporal_slot(snapshot):
    """Replay already-authorized captured inputs; callers must reauthorize reads."""
    if (snapshot.get("kind") != "canonical_temporal_slot_snapshot" or snapshot.get("version") != 1
            or snapshot.get("graph", {}).get("solver") != SOLVER_PROFILE
            or snapshot["graph"].get("clock") != {"minimum": 0, "maximum": MAX_CLOCK}):
        raise ValueError("This temporal snapshot requires its compatible pinned reader.")
    captured = snapshot["graph"]
    graph = SharedPlacement(captured["points"], (decode_condition(item) for item in captured["constraints"]))
    rows = []
    for row in snapshot["records"]:
        if len(rows) >= MAX_RECORDS or len(row["validity"]) > MAX_VALIDITY_TERMS:
            raise TemporalProfileExceeded("captured temporal records")
        json.loads(row["value_json"])
        rows.append(StandingRecord(row["id"], row["value_json"], tuple(decode_condition(item) for item in row["validity"]), tuple(row["evidence"])))
    return resolve_standing(graph, rows, coverage_evidence=tuple(snapshot["coverage_evidence"]))
