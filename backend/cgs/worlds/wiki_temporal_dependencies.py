"""Bounded potential influence inventories, independent of a witness date.

Keep ordinary slot keys for compatible older workers. A versioned marker is
published only with the complete connected occurrence inventory for a context.
"""
from django.db import connection
from django.db.models import Q

from .models import WikiAppliedTransitionEnd, WikiAssertion, WikiAssertionEventBoundary, WikiSlotHistoryCoverage
from .wiki_schema import FIELDS
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_reads import _current, _rows, capture_temporal_position_graph
from .wiki_temporal_source import temporal_visible_source
from .wiki_work_budget import charge_nodes


TEMPORAL_INDEX_MARKER = "temporal:captured-context.v1"
EVENT_PREFIX = "temporal:event:"


def captured_addresses(deps, snapshot):
    """Retain consumed dynamic addresses as well as the compiled selectors."""
    pending = [snapshot]
    while pending:
        value = pending.pop()
        charge_nodes()
        if isinstance(value, list):
            pending.extend(value)
            continue
        if not isinstance(value, dict):
            continue
        slot = value.get("slot")
        if isinstance(slot, dict) and slot.get("field") in FIELDS:
            deps.field(slot["entry_id"], slot["field"], 0, None)
        dependency = value.get("dependency")
        if isinstance(dependency, dict) and dependency.get("field") in FIELDS:
            deps.field(dependency["subject"]["id"], dependency["field"], 0, None)
        deps.temporal_events.update(row["id"] for row in value.get("events", []) if isinstance(row, dict) and row.get("id"))
        for key in ("snapshot", "captures", "reads", "fixed_reads", "positions", "temporal_reads", "authorities", "legacy"):
            if key in value:
                pending.append(value[key])


def compile_temporal_dependencies(deps):
    """A missing field still subscribes; time changes use its full graph.

    Read all possible producers and inheritance links for each potential slot,
    including W1 numeric event anchors and coverage without positive facts.
    Bounds cause conservative fallback; an unfinished inventory gets no marker.
    """
    visited = set()
    while not deps.fallback_reason:
        slots = {(subject, key[5:]) for key, subject, _, _ in deps.rows if key.startswith("slot:")}
        pending = slots - visited
        if not pending:
            break
        for subject, field in sorted(pending, key=str):
            charge_nodes()
            if field not in FIELDS:
                raise ValueError("A temporal selector needs its declared field.")
            deps.field(subject, field, 0, None)
        visited.update(pending)
    if deps.fallback_reason:
        return
    # These intervals describe possible influence. They assign no fictional
    # date. A future first zone connection can introduce a missing past slot.
    deps.rows = {(key, subject, 0, None) if key.startswith(("slot:", "zone:")) else (key, subject, start, end)
                 for key, subject, start, end in deps.rows}
    scope = Q(pk__in=[])
    coverage_scope = Q(pk__in=[])
    for subject, field in visited:
        member = Q(field=field)
        if subject is not None:
            member &= Q(entry_id=subject)
        scope |= member
        coverage_scope |= member
    from .wiki_analysis_indexes import MAX_DEPENDENCIES
    facts = _rows(WikiAssertion.objects.filter(scope, entry__wiki=deps.wiki).order_by("pk"),
                  MAX_DEPENDENCIES, "temporal dependency producers")
    ids = [row.pk for row in facts]
    visible = temporal_visible_source(deps.wiki.pk, deps.wiki.edit_counter, nested=connection.in_atomic_block)
    boundaries = _rows(_current(WikiAssertionEventBoundary, "assertion_id", visible,
        assertion_id__in=ids).order_by("pk"), MAX_DEPENDENCIES, "temporal dependency boundaries")
    ends = _rows(WikiAppliedTransitionEnd.objects.filter(assertion_id__in=ids, source_edit__lte=visible).order_by("pk"),
                 MAX_DEPENDENCIES, "temporal dependency derived ends")
    coverages = _rows(_current(WikiSlotHistoryCoverage, "coverage_id", visible, entry__wiki=deps.wiki)
        .filter(coverage_scope).order_by("pk"), MAX_DEPENDENCIES, "temporal dependency coverage")
    seeds = set(deps.temporal_events)
    seeds.update(str(identity) for row in facts for identity in (row.opened_by_id, row.closed_by_id) if identity)
    seeds.update(str(row.event_id) for row in boundaries)
    seeds.update(str(identity) for row in ends for identity in (row.applied_event_id, row.boundary_event_id) if identity)
    seeds.update(str(identity) for row in coverages for identity in (row.from_event_id, row.through_event_id) if identity)
    _, _, events, orders, _ = capture_temporal_position_graph(deps.wiki, visible, seeds, tick=0)
    for event in events:
        deps.add(EVENT_PREFIX + str(event.pk))
    for row in orders.values():
        # Inactive adjacent evidence can be corrected to connect a new path.
        deps.add(EVENT_PREFIX + str(row.before_id))
        deps.add(EVENT_PREFIX + str(row.after_id))
        deps.add("meta:name", row.source_id)
    for fact in facts:
        deps.add("meta:name", fact.entry_id)
        if fact.citation_id:
            deps.add("meta:name", fact.citation_id)
    for row in (*boundaries, *coverages):
        deps.add("meta:name", row.source_id)
    if not deps.fallback_reason:
        deps.add(TEMPORAL_INDEX_MARKER)
