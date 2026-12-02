"""Internal canonical-writer checks of a selected assertion at an exact time."""

from .models import WikiAppliedTransitionEnd, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiSlotHistoryCoverage
from .wiki_schema import FIELDS
from .wiki_temporal import SharedPlacement
from .wiki_temporal_reads import (_bad_source, _coverage_proof, _current, _rows, _source,
    capture_temporal_position_graph, compile_temporal_assertions)
from .wiki_temporal_source import temporal_visible_source


def assertion_validity_at(wiki, fact, tick):
    """No actor projection: the surrounding writer has authorized the source.

    A point observation captures only its selected value and question time. It
    does not implicitly disclose the private orders, bounds or producer scope
    used here to validate that the canonical source supports that point.
    """
    if tick is None:
        return "undetermined"
    if fact.from_tick is not None and getattr(fact, "_wiki_temporal_boundary_present", None) is False:
        return "proven" if fact.from_tick <= tick and (fact.until_tick is None or tick < fact.until_tick) else "refuted"
    visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=True)
    anchor = WikiAssertionAnchor.objects.filter(assertion=fact, source_edit__lte=visible).select_related("source").first()
    boundary = _current(WikiAssertionEventBoundary, "assertion_id", visible, assertion=fact).select_related("source").first()
    if (fact.from_tick is None) != bool(anchor):
        _bad_source()
    for row in (anchor, boundary):
        if row:
            _source(row, wiki.pk)
    if anchor is None and boundary is None and not WikiAppliedTransitionEnd.objects.filter(assertion=fact).exists():
        return "proven" if fact.from_tick <= tick and (fact.until_tick is None or tick < fact.until_tick) else "refuted"
    coverages = []
    if anchor:
        query = _current(WikiSlotHistoryCoverage, "coverage_id", visible, entry=fact.entry,
            field=fact.field, qualifier_id=fact.qualifier_id).filter(selection="slot")
        query = query.filter(member_value=fact.value) if FIELDS[fact.field].many else query.filter(member_value__isnull=True)
        coverages = _rows(query.select_related("source"), 1024, "observation producer evidence")
        for row in coverages:
            _source(row, wiki.pk)
    seeds = {str(fact.opened_by_id)} if anchor else set()
    if boundary and boundary.active:
        seeds.add(str(boundary.event_id))
    seeds.update(str(identity) for row in coverages for identity in (row.from_event_id, row.through_event_id) if identity)
    from .wiki_applied_ends import compile_temporal_source
    records, _, graph, _, _, point, _ = compile_temporal_source(wiki, visible, [fact],
        {fact.pk: anchor} if anchor else {}, {fact.pk: boundary} if boundary else {}, seeds, tick=tick)
    decision = graph.conjunction(records[0].validity)
    if decision.state == "proven" and anchor and not _coverage_proof(graph, coverages, None, fact.opened_by_id, point):
        return "undetermined"
    return decision.state


def temporal_affected_slots(wiki, *, event_ids=None):
    """Union the affected occurrence components; retain a safe bounded fallback."""
    from django.db import connection
    from django.db.models import Q
    from .models import WikiAssertion
    from .wiki_temporal import TemporalProfileExceeded
    from .wiki_work_budget import charge_nodes
    result = set()
    if event_ids is not None:
        visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=connection.in_atomic_block)
        try:
            _, _, events, _, _ = capture_temporal_position_graph(wiki, visible,
                {str(identity) for identity in event_ids}, tick=0)
            connected = [row.pk for row in events]
            facts = WikiAssertion.objects.filter(entry__wiki=wiki).filter(
                Q(opened_by_id__in=connected) | Q(closed_by_id__in=connected) |
                Q(event_boundaries__event_id__in=connected) |
                Q(applied_end__applied_event_id__in=connected) | Q(applied_end__boundary_event_id__in=connected))
            coverage = WikiSlotHistoryCoverage.objects.filter(entry__wiki=wiki).filter(
                Q(from_event_id__in=connected) | Q(through_event_id__in=connected))
            queries = (facts.values_list("entry_id", "field").distinct(), coverage.values_list("entry_id", "field").distinct())
        except TemporalProfileExceeded:
            # An incomplete connected component never narrows the old scope.
            queries = None
    else:
        queries = None
    if queries is None:
        queries = (WikiAssertion.objects.filter(entry__wiki=wiki).filter(
            Q(from_tick__isnull=True) | Q(event_boundaries__isnull=False) | Q(applied_end__isnull=False)).values_list("entry_id", "field").distinct(),
            WikiSlotHistoryCoverage.objects.filter(entry__wiki=wiki).values_list("entry_id", "field").distinct())
    for query in queries:
        for slot in query.iterator(chunk_size=64):
            charge_nodes()
            result.add(slot)
    return result
