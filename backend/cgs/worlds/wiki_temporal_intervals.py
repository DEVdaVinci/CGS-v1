"""Exact numeric query-answer intervals from complete symbolic region proofs."""
import json
from hashlib import sha256

from .wiki_schema import MAX_CLOCK
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_regions import MAX_REGIONS
from .wiki_work_budget import charge_nodes


class ProjectionProgress:
    def __init__(self, state=None, save=None):
        self.state, self.save = state or {}, save

    def restore(self, graph, resolution, point):
        key = sha256(json.dumps({"graph": graph.snapshot(), "point": point,
            "leaves": [[[term.left, term.right, term.upper] for term in row.conditions] for row in resolution.alternatives]},
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if self.state and (self.state.get("profile") != "cgs.query-projection.v1" or self.state.get("input") != key):
            raise ValueError("A query projection cursor cannot cross captured graphs or leaves.")
        rows = self.state.get("complete", [])
        if len(rows) > len(resolution.alternatives):
            raise ValueError("The query projection cursor has an invalid prefix.")
        return key, list(rows)

    def commit(self, key, rows):
        state = {"profile": "cgs.query-projection.v1", "input": key, "complete": rows}
        if self.save is not None:
            self.save(state)
        self.state = state


def project_region_intervals(graph, resolution, point, classify, *, minimum=0, maximum=MAX_CLOCK, progress=None):
    """Project every completed leaf, then aggregate all feasible leaves per tick.

    classify selects the conclusion to compare. Captured leaf IDs remain in
    each interval even if two different proofs support the same conclusion.
    A query endpoint is not an assigned occurrence date.
    """
    if type(minimum) is not int or type(maximum) is not int or not 0 <= minimum <= maximum <= MAX_CLOCK:
        raise ValueError("Choose an inclusive query domain on the existing clock.")
    if not resolution.alternatives:
        if resolution.state != "conflict":
            raise ValueError("A complete feasible proof needs its regional alternatives.")
        return [{"from_tick": minimum, "until_tick": None if maximum == MAX_CLOCK else maximum + 1,
            "conclusions": [], "cases": [], "conflict": True, "evidence": list(resolution.evidence)}]
    if len(resolution.alternatives) > MAX_REGIONS:
        raise TemporalProfileExceeded("temporal projected regions")
    fingerprint, projections = progress.restore(graph, resolution, point) if progress is not None else (None, [])
    ranges, endpoints = [], {minimum, maximum + 1}
    for index, row in enumerate(resolution.alternatives):
        charge_nodes()
        if index >= len(projections):
            projection = graph.fork(row.conditions).project_integer(point)
            if projection.state != "feasible":
                raise ValueError("A completed feasible leaf cannot project an inconsistent graph.")
            projections.append({"minimum": projection.minimum, "maximum": projection.maximum, "evidence": list(projection.evidence)})
            if progress is not None:
                progress.commit(fingerprint, projections)
        projection = projections[index]
        start, end = max(minimum, projection["minimum"]), min(maximum + 1, projection["maximum"] + 1)
        if start >= end:
            continue
        conclusion = classify(row.value)
        key = json.dumps(conclusion, sort_keys=True, separators=(",", ":"), allow_nan=False)
        ranges.append((index, start, end, key, conclusion, row.value, projection["evidence"]))
        endpoints.update((start, end))
    result = []
    points = sorted(endpoints)
    for start, end in zip(points, points[1:]):
        charge_nodes()
        active = [row for row in ranges if row[1] <= start < row[2]]
        if not active:
            raise ValueError("The complete temporal proof leaves an uncovered query interval.")
        unique = {row[3]: row[4] for row in active}
        result.append({"from_tick": start, "until_tick": None if end == MAX_CLOCK + 1 else end,
            "conclusions": [unique[key] for key in sorted(unique)], "cases": [row[0] for row in active],
            "conflict": any(row[5].state == "conflict" for row in active),
            "evidence": sorted({ref for row in active for ref in (*row[5].evidence, *row[6])})})
    return result
