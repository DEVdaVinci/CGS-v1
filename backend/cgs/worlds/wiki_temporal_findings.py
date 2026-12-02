"""Canonical overlap findings with symbolic scopes, without invented dates."""

from .models import WikiAppliedTransitionEnd, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiWorld
from .wiki_temporal import TemporalProfileExceeded, SharedPlacement
from .wiki_temporal_reads import (MAX_RECORDS, _bad_source, _current, _rows, _source, _term,
    capture_temporal_position_graph, compile_temporal_assertions)
from .wiki_temporal_source import temporal_visible_source
from .wiki_work_budget import charge_nodes
from .services import digest_json


def symbolic_overlap_findings(assertions):
    """Return None for the unchanged numeric path, or explicit scoped findings.

    This internal writer adapter consumes already authorized canonical rows.
    Conflict needs two incompatible positive records, not absence coverage.
    """
    if not assertions:
        return None
    identities = [row.pk for row in assertions]
    annotated = [getattr(row, "_wiki_temporal_boundary_present", None) for row in assertions]
    has_boundary = (any(annotated) if all(value is not None for value in annotated) else
                    WikiAssertionEventBoundary.objects.filter(assertion_id__in=identities).exists() or
                    WikiAppliedTransitionEnd.objects.filter(assertion_id__in=identities).exists())
    if not (any(row.from_tick is None for row in assertions) or has_boundary):
        return None
    if len(assertions) > MAX_RECORDS:
        raise TemporalProfileExceeded("symbolic conflict records")
    wiki = WikiWorld.objects.get(pk=assertions[0].entry.wiki_id)
    visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=True)
    anchors = {row.assertion_id: row for row in _rows(WikiAssertionAnchor.objects.filter(
        assertion_id__in=identities, source_edit__lte=visible).select_related("source"), MAX_RECORDS, "conflict anchors")}
    boundaries = {row.assertion_id: row for row in _rows(_current(WikiAssertionEventBoundary, "assertion_id", visible,
        assertion_id__in=identities).select_related("source"), MAX_RECORDS, "conflict boundaries")}
    for row in (*anchors.values(), *boundaries.values()):
        _source(row, wiki.pk)
    if any((row.from_tick is None) != (row.pk in anchors) for row in assertions):
        _bad_source()
    seeds = {str(row.opened_by_id) for row in assertions if row.opened_by_id}
    seeds.update(str(row.event_id) for row in boundaries.values() if row.active)
    from .wiki_applied_ends import compile_temporal_source
    records, declarations, graph, events, orders, point, applied = compile_temporal_source(
        wiki, visible, assertions, anchors, boundaries, seeds, unbound_query=True)
    findings = []
    base = graph.conjunction(())
    if base.state == "conflict":
        ids = sorted(record.identity for record in records)
        details = {"kind": "temporal_finding_scope", "version": 1, "source_edit": visible,
            "graph": graph.snapshot(), "conditions": [], "state": "conflicting_temporal_evidence",
            "evidence": list(base.evidence), "declarations": declarations}
        key = "temporal:" + ":".join(ids)
        if len(key) > 100:
            key = "temporal:sha256:" + digest_json(ids)
        return [(key, "CANON_CONFLICT", ids, None, None, details)]
    for index, first in enumerate(records):
        for second in records[index + 1:]:
            charge_nodes()
            if first.value_json == second.value_json:
                continue
            terms = (*first.validity, *second.validity)
            decision = graph.conjunction(terms)
            if decision.state == "refuted":
                continue
            ids = sorted((first.identity, second.identity))
            details = {"kind": "temporal_finding_scope", "version": 1, "source_edit": visible,
                "graph": graph.snapshot(), "conditions": [_term(term) for term in terms],
                "state": "conflicting_temporal_evidence" if decision.state == "conflict" else "possible_overlap",
                "evidence": sorted(set((*first.evidence, *second.evidence, *decision.evidence))),
                "declarations": [row for row in declarations if row["id"] in ids]}
            findings.append(("canon:" + ":".join(ids), "CANON_CONFLICT", ids, None, None, details))
    return findings
