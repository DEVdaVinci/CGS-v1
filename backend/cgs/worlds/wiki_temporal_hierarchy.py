"""Jointly active asserted hierarchy cycles, with no invented witness date."""

from collections import defaultdict
from dataclasses import dataclass

from .models import WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary
from .wiki_schema import MAX_CLOCK
from .wiki_temporal import SOLVER_PROFILE, SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_temporal_projection import PROJECTION_PROFILE, project_exists
from .wiki_temporal_ordered import QUERY_ORDER, TemporalAlternatives, decode_condition, encode_condition, project_ordered_exists
from .wiki_temporal_reads import (QUERY, _bad_source, _current, _row_data, _rows, _source,
    capture_temporal_position_graph, compile_temporal_assertions)
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_source import temporal_visible_source
from .wiki_work_budget import charge_nodes


HIERARCHY_PROFILE = "cgs.asserted-temporal-hierarchy.v1"
MAX_EDGES = 256
MAX_PATHS = 4096
MAX_CYCLES = 64
MAX_DEPTH = 64


@dataclass(frozen=True)
class TemporalEdge:
    identity: str
    source: str
    target: str
    validity: tuple[UpperBound | TemporalAlternatives, ...]
    evidence: tuple[str, ...] = ()


def _term(term):
    if isinstance(term, TemporalAlternatives):
        return encode_condition(term)
    return [term.left, term.right, term.upper, list(term.evidence)]


def _bound(data):
    return decode_condition(data) if isinstance(data, dict) else UpperBound(data[0], data[1], data[2], tuple(data[3]))


def assess_hierarchy(graph, edges, sources, *, question=QUERY):
    """Inspect declared edges reachable from affected roots.

    A cycle needs some common instant. Eliminating that instant gives a guard
    on the authored event placements, rather than choosing a sample date or
    calling a cycle conditional merely because it is absent at other times.
    This checks the asserted graph; it does not certify fictional completeness.
    """
    inventory = defaultdict(list)
    for index, edge in enumerate(edges):
        charge_nodes()
        if index >= MAX_EDGES:
            raise TemporalProfileExceeded("hierarchy edge inventory")
        inventory[edge.source].append(edge)
    retained = project_exists(graph, question)
    ordered = QUERY_ORDER in retained.points
    if ordered:
        retained = project_exists(retained, QUERY_ORDER)
    if retained.conjunction(()).state == "conflict":
        return {"state": "conflict", "scope": "asserted_graph", "cycles": [],
                "evidence": list(retained.conjunction(()).evidence)}
    cycles, examined = {}, 0
    for source in sorted(set(sources)):
        pending = [(source, (source,), (), ())]
        while pending:
            target, visited, path, terms = pending.pop()
            for edge in inventory[target]:
                charge_nodes()
                examined += 1
                if examined > MAX_PATHS:
                    raise TemporalProfileExceeded("hierarchy path exploration")
                extended, conditions = (*path, edge), (*terms, *edge.validity)
                if graph.conjunction(conditions).state == "refuted":
                    continue
                if edge.target == source:
                    ids = tuple(item.identity for item in extended)
                    identity = min(ids[offset:] + ids[:offset] for offset in range(len(ids)))
                    if identity in cycles:
                        continue
                    if len(cycles) >= MAX_CYCLES:
                        raise TemporalProfileExceeded("hierarchy cycle inventory")
                    if ordered or any(isinstance(term, TemporalAlternatives) for term in conditions):
                        _, guard = project_ordered_exists(graph, conditions, (question, QUERY_ORDER))
                        guard_conditions = (guard,)
                    else:
                        guard_conditions = project_exists(graph.fork(conditions), question).constraints
                    relation = retained.conjunction(guard_conditions)
                    cycles[identity] = {"record_ids": list(ids), "entries": [source, *(item.target for item in extended)],
                        "state": "certain" if relation.state == "proven" else "possible",
                        "conditions": [_term(term) for term in guard_conditions],
                        "evidence": sorted({ref for item in extended for ref in item.evidence} | set(relation.evidence))}
                elif edge.target not in visited:
                    if len(visited) >= MAX_DEPTH:
                        raise TemporalProfileExceeded("hierarchy path depth")
                    pending.append((edge.target, (*visited, edge.target), extended, conditions))
    if not cycles:
        return {"state": "acyclic", "scope": "asserted_graph", "cycles": [], "evidence": []}

    # Several conditional cycles may jointly cover every placement. Classify
    # their union instead of assuming that one individual guard must be certain.
    def has_cycle(frame):
        return RegionalValue.known(any(all(frame.test(_bound(term)) for term in cycle["conditions"])
                                      for cycle in cycles.values()))
    result = evaluate_regions(retained, has_cycle)
    state = "certain_cycle" if result.state == "value" and result.value_json == "true" else "possible_cycle"
    return {"state": state, "scope": "asserted_graph", "cycles": list(cycles.values()),
            "evidence": sorted(set(result.evidence) | {ref for cycle in cycles.values() for ref in cycle["evidence"]})}


def capture_hierarchy(wiki, field, sources, *, assertions=None):
    """Internal writer adapter; callers have authorized and locked this Wiki."""
    visible = temporal_visible_source(wiki.pk, wiki.edit_counter, nested=True)
    fields = ("parent_goal", "shared_parent_goal") if field == "parent_goal" else (field,)
    query = WikiAssertion.objects.filter(entry__wiki=wiki, field__in=fields)
    if field == "located_in":
        query = query.filter(entry__kind="place")
    if assertions is None:
        pending, visited, facts = set(map(str, sources)), set(), []
        while pending:
            rows = _rows(query.filter(entry_id__in=pending).select_related("entry").order_by("id"),
                         MAX_EDGES - len(facts), "hierarchy reachable assertions")
            facts.extend(rows)
            visited.update(pending)
            pending = {row.value for row in rows} - visited
    else:
        facts = list(assertions)
        if len(facts) > MAX_EDGES:
            raise TemporalProfileExceeded("hierarchy reachable assertions")
    ids = [row.pk for row in facts]
    anchors = {row.assertion_id: row for row in _rows(WikiAssertionAnchor.objects.filter(
        assertion_id__in=ids, source_edit__lte=visible).select_related("source"), MAX_EDGES, "hierarchy anchors")}
    boundaries = {row.assertion_id: row for row in _rows(_current(WikiAssertionEventBoundary, "assertion_id", visible,
        assertion_id__in=ids).select_related("source"), MAX_EDGES, "hierarchy boundaries")}
    for row in (*anchors.values(), *boundaries.values()):
        _source(row, wiki.pk)
    if any((row.from_tick is None) != (row.pk in anchors) for row in facts):
        _bad_source()
    seeds = {str(row.opened_by_id) for row in facts if row.opened_by_id}
    seeds.update(str(row.event_id) for row in boundaries.values() if row.active)
    from .wiki_applied_ends import compile_temporal_source
    records, declarations, graph, events, orders, point, applied = compile_temporal_source(
        wiki, visible, facts, anchors, boundaries, seeds, unbound_query=True)
    by_id = {str(row.pk): row for row in facts}
    edges = [TemporalEdge(record.identity, str(by_id[record.identity].entry_id), by_id[record.identity].value,
                          record.validity, record.evidence) for record in records]
    snapshot = {"kind": "canonical_hierarchy_capture", "version": 1, "profile": HIERARCHY_PROFILE,
        "projection_profile": PROJECTION_PROFILE, "world": str(wiki.pk), "source_edit": visible,
        "field": field, "sources": sorted(map(str, sources)), "question": point, "graph": graph.snapshot(),
        **({"applied_ends": applied} if applied else {}),
        "anchors": [{"declaration_kind": "canonical_history", **_row_data(row,
            ("assertion_id", "source_id", "basis", "persistence", "source_edit")),
            **({"step_id": str(row.step_id)} if row.step_id else {})} for row in anchors.values()],
        "boundaries": [{"id": str(row.pk), "declaration_kind": "canonical_history", **_row_data(row,
            ("assertion_id", "event_id", "source_id", "basis", "source_edit", "active", "supersedes_id")),
            **({"step_id": str(row.step_id)} if row.step_id else {})} for row in boundaries.values()],
        "events": [{"id": str(row.pk), **_row_data(row,
            ("name", "date_precision", "tick", "start_tick", "end_tick", "requires_exact_date", "source", "citation_id")),
            **({"ordered_steps": row._ordered_steps} if row._ordered_steps else {})} for row in events],
        "orders": [{"id": str(row.pk), **_row_data(row,
            ("order_id", "before_id", "after_id", "source_id", "basis", "source_edit", "active", "supersedes_id"))}
            for row in orders.values()],
        "declarations": declarations, "edges": [{"id": edge.identity, "source": edge.source, "target": edge.target,
            "validity": [_term(term) for term in edge.validity], "evidence": list(edge.evidence)} for edge in edges]}
    return assess_hierarchy(graph, edges, sources, question=point), snapshot


def replay_hierarchy(snapshot):
    if (snapshot.get("kind") != "canonical_hierarchy_capture" or snapshot.get("version") != 1
            or snapshot.get("profile") != HIERARCHY_PROFILE or snapshot.get("projection_profile") != PROJECTION_PROFILE):
        raise ValueError("Retain the compatible hierarchy and projection providers.")
    captured = snapshot["graph"]
    if captured["solver"] != SOLVER_PROFILE or captured["clock"] != {"minimum": 0, "maximum": MAX_CLOCK}:
        raise ValueError("Retain the compatible shared placement provider.")
    graph = SharedPlacement(captured["points"], [UpperBound(row["left"], row["right"], row["upper"],
        tuple(row["evidence"])) for row in captured["constraints"]])
    return assess_hierarchy(graph,
        [TemporalEdge(row["id"], row["source"], row["target"], tuple(_bound(term) for term in row["validity"]),
                      tuple(row["evidence"])) for row in snapshot["edges"]], snapshot["sources"], question=snapshot["question"])
