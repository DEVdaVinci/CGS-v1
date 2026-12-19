"""Internal canonical-writer checks of a selected assertion at an exact time."""

from .models import WikiAppliedTransitionEnd, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiSlotHistoryCoverage
from .wiki_schema import FIELDS
from .wiki_temporal import SharedPlacement
from .wiki_temporal_ordered import event_position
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
    return assertion_validities_at(wiki, [fact], tick=tick)[0]


def assertion_validities_at(wiki, facts, *, tick=None, occurrence_id=None, step_id=None):
    """Classify an already authorized slot's assertions against one placement."""
    visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=True)
    ids = [fact.pk for fact in facts]
    anchors = {row.assertion_id: row for row in WikiAssertionAnchor.objects.filter(
        assertion_id__in=ids, source_edit__lte=visible).select_related("source")}
    boundaries = {row.assertion_id: row for row in _current(
        WikiAssertionEventBoundary, "assertion_id", visible, assertion_id__in=ids).select_related("source")}
    if any((fact.from_tick is None) != (fact.pk in anchors) for fact in facts):
        _bad_source()
    for row in (*anchors.values(), *boundaries.values()):
        _source(row, wiki.pk)
    if tick is not None and not anchors and not boundaries and not WikiAppliedTransitionEnd.objects.filter(
            assertion_id__in=ids, source_edit__lte=visible).exists():
        return ["proven" if fact.from_tick <= tick and (fact.until_tick is None or tick < fact.until_tick)
                else "refuted" for fact in facts]

    coverages = []
    if anchors:
        fact = facts[0]
        query = _current(WikiSlotHistoryCoverage, "coverage_id", visible, entry_id=fact.entry_id,
            field=fact.field, qualifier_id=fact.qualifier_id).filter(selection="slot")
        query = query.filter(member_value=fact.value) if FIELDS[fact.field].many else query.filter(member_value__isnull=True)
        coverages = _rows(query.select_related("source"), 1024, "assertion producer evidence")
        for row in coverages:
            _source(row, wiki.pk)
    seeds = {str(fact.opened_by_id) for fact in facts if fact.pk in anchors}
    seeds.update(str(row.event_id) for row in boundaries.values() if row.active)
    seeds.update(str(identity) for row in coverages for identity in (row.from_event_id, row.through_event_id) if identity)
    if occurrence_id is not None:
        seeds.add(str(occurrence_id))
    from .wiki_applied_ends import compile_temporal_source
    records, _, graph, _, _, point, _ = compile_temporal_source(
        wiki, visible, facts, anchors, boundaries, seeds, tick=tick, occurrence_id=occurrence_id, step_id=step_id)
    states = []
    for fact, record in zip(facts, records, strict=True):
        state = graph.conjunction(record.validity).state
        anchor = anchors.get(fact.pk)
        if state == "proven" and anchor and not _coverage_proof(
                graph, coverages, None, event_position(fact.opened_by_id, anchor.step_id), point):
            state = "undetermined"
        states.append(state)
    return states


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
