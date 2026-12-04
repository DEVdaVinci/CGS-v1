"""Scoped authority in one shared placement, using captured canonical inputs."""
import json
from uuid import NAMESPACE_URL, uuid5

from .wiki_authority_profiles import authority_capture_supported, shared_authority_capture
from .wiki_temporal import ZERO, SharedPlacement, UpperBound
from .wiki_temporal_expressions import _atom, _point as _expression_point
from .wiki_temporal_inventory import prepare_captured_temporal_slot
from .wiki_temporal_reads import QUERY, _term, _row_data, capture_temporal_position_graph
from .wiki_temporal_regions import RegionalValue, evaluate_regions


def _point(query):
    return QUERY if query["kind"] == "range" else _expression_point(query)


class _QueryFrame:
    def __init__(self, frame, query):
        self.frame, self.point = frame, _point(query)

    def test(self, term):
        return self.frame.test(UpperBound(self.point if term.left == QUERY else term.left,
            self.point if term.right == QUERY else term.right, term.upper, term.evidence))

    def active(self, record):
        return all(self.test(term) for term in record.validity)


def capture_authority_position(wiki, visible, query):
    occurrence = query.get("id")
    points, terms, events, orders, unused = capture_temporal_position_graph(wiki, visible,
        {occurrence} if occurrence else set(), tick=query.get("tick"), occurrence_id=occurrence, unbound_query=query["kind"] == "range")
    return {"query": query, "graph": SharedPlacement(points, terms).snapshot(),
        "events": [{"id": str(row.pk), **_row_data(row, ("name", "date_precision", "tick", "start_tick", "end_tick", "requires_exact_date"))} for row in events],
        "orders": [{"id": str(row.pk), "source_id": str(row.source_id)} for row in orders.values()]}


def prepare_temporal_authority(snapshot, *, _initial_anchors=None, _taught_journals=None, _opaque_power=None):
    """No SQL, live definitions, independent date choices or representative ticks."""
    from .wiki_authority import resolve_authority_adoptions
    if not authority_capture_supported(snapshot) or not shared_authority_capture(snapshot):
        raise ValueError("Retain the compatible shared authority reader.")
    points, constraints, readers = set(), {}, {}
    def merge(graph, query):
        def alias(name):
            return _point(query) if name == QUERY else name
        points.update(alias(name) for name in graph.points)
        for term in graph.constraints:
            constraints.setdefault((alias(term.left), alias(term.right), term.upper), set()).update(term.evidence)
    for position in snapshot.get("positions", []):
        data = position["graph"]
        merge(SharedPlacement(data["points"], [UpperBound(term["left"], term["right"], term["upper"], tuple(term["evidence"]))
            for term in data["constraints"]]), position["query"])
    for row in snapshot.get("temporal_reads", []):
        captured = row["snapshot"]
        if captured["world"] != snapshot["frame"]["world"] or captured["source_edit"] != snapshot["source_edit"]:
            raise ValueError("Use one source for the complete authority question.")
        graph, reader = prepare_captured_temporal_slot(captured)
        query = captured["query"]
        merge(graph, query)
        readers[row["key"]] = reader, row["type"], query
    graph = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())])

    def evaluate(region):
        conflicts = []
        def read(key, subject, field, qualifier, tick):
            if key not in readers:
                return None
            reader, kind, query = readers[key]
            value = reader(_QueryFrame(region, query))
            if value.state == "conflict":
                conflicts.append(key)
            atom = _atom(json.loads(value.value_json), kind) if value.state == "value" else {
                "kind": "unknown", "reason": "Required temporal evidence is unresolved."}
            refs = [{"id": identity, "kind": "temporal_evidence"} for identity in value.evidence]
            dependency = {"subject": subject, "field": field, "qualifier": qualifier, "query": query,
                "temporal": True, "evidence": list(value.evidence), "empty": value.state == "absent"}
            return [atom], refs, dependency
        precedence = {}
        def applicable(definition, query):
            from .wiki_rule_revisions import _rule_bounds, matches_rule_time
            terms = definition["effective"]["terms"]
            numeric = [term for term in terms if term["kind"] != "relative"]
            relative = [term for term in terms if term["kind"] == "relative"]
            if not isinstance(query, dict):
                if not matches_rule_time(numeric, query):
                    return False
                query = {"kind": "tick", "tick": query}
            else:
                lower, upper = _rule_bounds(numeric)
                point = _point(query)
                if not (region.test(UpperBound(ZERO, point, -lower)) and region.test(UpperBound(point, ZERO, upper))):
                    return False
            point = _point(query)
            return all(region.test(UpperBound(point, term["event"], -1, (term["event"],))) if term["order"] == "before"
                else region.test(UpperBound(term["event"], point, -1, (term["event"],))) for term in relative)

        def before(first, second):
            def position(value):
                return (_point(value), 0) if isinstance(value, dict) else (ZERO, value)
            left, left_offset = position(first)
            right, right_offset = position(second)
            evidence = tuple(sorted({value["id"] for value in (first, second)
                if isinstance(value, dict) and value["kind"] == "occurrence"}))
            return region.test(UpperBound(left, right, right_offset - left_offset - 1, evidence))
        if _opaque_power is not None and hasattr(_opaque_power, "resolve_in_region"):
            result, dependencies = _opaque_power.resolve_in_region(snapshot, region=region, audit=precedence,
                temporal_read=read, temporal_applicable=applicable, _initial_anchors=_initial_anchors,
                _taught_journals=_taught_journals)
        else:
            result, dependencies = resolve_authority_adoptions(snapshot, audit=precedence,
                temporal_read=read, temporal_applicable=applicable, temporal_before=before, _initial_anchors=_initial_anchors,
                _taught_journals=_taught_journals, _opaque_power=_opaque_power)
        details = {"result": result, "dependencies": dependencies, "precedence": precedence}
        evidence = tuple(sorted({ref["id"] for reason in result["reasons"] for ref in reason["evidence"]}))
        outcome = result["outcome"]
        if conflicts:
            return RegionalValue("conflict", evidence=evidence, details=details)
        if outcome is None:
            return RegionalValue("absent", evidence=evidence, details=details)
        if outcome["value"]["kind"] == "unknown":
            return RegionalValue("undetermined", evidence=evidence, details=details)
        return RegionalValue("value", json.dumps(outcome, sort_keys=True, separators=(",", ":")), evidence, details)

    return graph, evaluate


def replay_temporal_authority(snapshot, *, audit=None, progress=None, _initial_anchors=None, _taught_journals=None, _opaque_power=None):
    graph, evaluate = prepare_temporal_authority(snapshot, _initial_anchors=_initial_anchors, _taught_journals=_taught_journals,
        _opaque_power=_opaque_power)
    resolution = evaluate_regions(graph, evaluate, progress=progress)
    diagnostics = [leaf.value.details for leaf in resolution.alternatives if leaf.value.details]
    from .wiki_rule_preview import _result
    applicability = {row["result"]["applicability"] for row in diagnostics}
    result = _result(snapshot["frame"], applicability=next(iter(applicability)) if len(applicability) == 1 else "undetermined",
        revisions=sorted({identity for row in diagnostics for identity in row["result"]["revisions"]}))
    result["outcome"] = json.loads(resolution.value_json) if resolution.state == "value" else None if resolution.state == "absent" else {
        "type": snapshot["definition"].get("result_domain", snapshot["definition"]["purpose"]), "value": {"kind": "unknown",
            "reason": "Conflicting temporal evidence." if resolution.state == "conflict" else "Authority depends on unresolved temporal evidence."}}
    regions = [{"conditions": [_term(term) for term in leaf.conditions], "state": leaf.value.state,
        "value": json.loads(leaf.value.value_json) if leaf.value.value_json else None,
        "evidence": list(leaf.value.evidence), "details": leaf.value.details}
        for leaf in resolution.alternatives]
    if audit is not None:
        audit.update(profile=snapshot["profile"], regions=regions)
    inputs = {key: value for key, value in snapshot.items() if key not in ("precedence", "regions")}
    inputs["revisions"] = [row for row in snapshot["revisions"] if row["id"] in result["revisions"]]
    identity = str(uuid5(NAMESPACE_URL, json.dumps(inputs, sort_keys=True, separators=(",", ":"))))
    evidence = [{"id": identity, "kind": "temporal_snapshot"}]
    code = ("LAW_SCOPE_OUTSIDE" if snapshot["version"] == 7 and resolution.state == "absent" else
        "AUTHORITY_TEMPORAL_CONFLICT" if resolution.state == "conflict" else
        "AUTHORITY_TEMPORAL_PROVEN" if resolution.state == "value" else "AUTHORITY_TEMPORAL_UNDETERMINED")
    result["reasons"] = [{"id": str(uuid5(NAMESPACE_URL, identity + code)), "clause": snapshot["definition"]["expression"]["clause"],
        "code": code, "actual": result["outcome"]["value"] if result["outcome"] else None,
        "expected": None, "evidence": evidence, "parents": []}]
    findings = {reason["id"]: reason for row in diagnostics for reason in row["result"]["reasons"]
        if reason["code"] == "RECORDED_CORRECTION_APPLIED" or snapshot["version"] == 7 and (
            reason["code"].startswith(("LAW_CLASS_SCOPE_", "LAW_ADOPTION_")) or reason["code"] == "LAW_POWER_NOT_YET_ISSUED")}
    result["reasons"].extend(findings.values())
    result["visible_dependencies"] = evidence
    dependencies = list({json.dumps(row, sort_keys=True): row for diagnostic in diagnostics for row in diagnostic["dependencies"]}.values())
    return result, dependencies
