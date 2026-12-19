"""Exact existential elimination of a clock point, without choosing a date.

For example, a hierarchy cycle needs an instant at which every edge is active.
Eliminate that question point to retain the conditions on authored event dates;
then distinguish an inevitable cycle from a merely possible one.
"""

from .wiki_schema import MAX_CLOCK
from .wiki_temporal import ZERO, SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_work_budget import charge_nodes


PROJECTION_PROFILE = "cgs.existential-clock-projection.v1"


def project_exists(graph, point):
    """Return precisely those retained placements having some valid ``point``.

    Difference constraints over the integer clock are closed under eliminating
    a variable: x-point<=a and point-y<=b imply x-y<=a+b. Include the clock's
    domain bounds, so the eliminated witness stays in [0, MAX_CLOCK].
    """
    if point not in graph.points or point == ZERO:
        raise ValueError("Eliminate one explicitly declared non-origin point.")
    retained = [name for name in graph.points if name != point]
    base = graph.conjunction(())
    if base.state == "conflict":
        if len(base.evidence) > 32:
            raise TemporalProfileExceeded("projected conflict evidence")
        return SharedPlacement(retained, [UpperBound(ZERO, ZERO, -1, base.evidence)], _ledger=graph._ledger)
    bounds = {}

    def keep(left, right, upper, evidence):
        # Every remaining point, including the origin, is in the same bounded
        # domain. Values outside its possible differences normalize exactly.
        upper = max(-MAX_CLOCK - 1, min(MAX_CLOCK, upper))
        key = left, right
        existing = bounds.get(key)
        if existing is None or upper < existing[0]:
            bounds[key] = upper, set(evidence)
        elif upper == existing[0]:
            existing[1].update(evidence)
        if len(bounds[key][1]) > 32:
            raise TemporalProfileExceeded("projected constraint evidence")

    lower, upper = [], []
    for term in graph._edges:
        charge_nodes()
        if term.left == point and term.right == point:
            # A negative self-edge would already have made the base infeasible.
            continue
        if term.right == point:
            lower.append(term)
        elif term.left == point:
            upper.append(term)
        else:
            keep(term.left, term.right, term.upper, term.evidence)
    for before in lower:
        for after in upper:
            charge_nodes()
            keep(before.left, after.right, before.upper + after.upper,
                 (*before.evidence, *after.evidence))
    return SharedPlacement(retained, [UpperBound(left, right, value, tuple(sorted(refs)))
        for (left, right), (value, refs) in sorted(bounds.items())], _ledger=graph._ledger)
