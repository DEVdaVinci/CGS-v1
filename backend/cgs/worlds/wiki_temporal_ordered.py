"""Typed local order layered on the existing event clock without moving it."""
from itertools import product

from .wiki_temporal import MAX_CLOCK, UpperBound, ZERO, TemporalProfileExceeded
from .wiki_work_budget import charge_nodes


QUERY_ORDER = "@query-position-order"
_STEP_PREFIX = "@event-step:"
MAX_ALTERNATIVES = 64


class TemporalAlternatives(tuple):
    """Disjunction of conjunctions of ordinary bounded placement predicates."""

    def __new__(cls, branches):
        normalized = []
        for branch in branches:
            charge_nodes()
            if len(normalized) >= MAX_ALTERNATIVES:
                raise TemporalProfileExceeded("ordered temporal alternatives")
            items = tuple(branch)
            if not all(isinstance(term, UpperBound) for term in items):
                raise ValueError("Clock and local-order comparisons need typed bounds.")
            normalized.append(items)
        return super().__new__(cls, normalized)

    def substitute(self, rename):
        return TemporalAlternatives(tuple(UpperBound(rename(term.left), rename(term.right), term.upper, term.evidence)
                                          for term in branch) for branch in self)


def alternatives(term):
    return term if isinstance(term, TemporalAlternatives) else ((term,),)


def all_alternatives(conditions):
    cases = ((),)
    for term in conditions:
        charge_nodes()
        cases = TemporalAlternatives((*prefix, *branch) for prefix, branch in product(cases, alternatives(term)))
    return cases


def negate(bound):
    return UpperBound(bound.right, bound.left, max(-MAX_CLOCK - 1, min(MAX_CLOCK, -bound.upper - 1)), bound.evidence)


def substitute_condition(condition, rename):
    if isinstance(condition, TemporalAlternatives):
        return condition.substitute(rename)
    return UpperBound(rename(condition.left), rename(condition.right), condition.upper, condition.evidence)


def encode_condition(term):
    if isinstance(term, TemporalAlternatives):
        return {"ordered_alternatives": [[encode_condition(bound) for bound in branch] for branch in term]}
    return {"left": term.left, "right": term.right, "upper": term.upper, "evidence": list(term.evidence)}


def decode_condition(data):
    if "ordered_alternatives" in data:
        return TemporalAlternatives(tuple(decode_condition(bound) for bound in branch)
                                    for branch in data["ordered_alternatives"])
    return UpperBound(data["left"], data["right"], data["upper"], tuple(data["evidence"]))


def event_position(event, step=None):
    return str(event) if step is None else _STEP_PREFIX + str(event) + ":" + str(step)


def event_clock(point):
    return point.split(":")[1] if point.startswith(_STEP_PREFIX) else point


def position_order(point):
    return point if point.startswith(_STEP_PREFIX) else ZERO


def compare_positions(left, right, *, inclusive, evidence=(), left_order=None, right_order=None):
    """Compare shared event coordinates, then declared local ordering on a tie."""
    left_clock, right_clock = event_clock(left), event_clock(right)
    left_order = position_order(left) if left_order is None else left_order
    right_order = position_order(right) if right_order is None else right_order
    upper = 0 if inclusive else -1
    if left_order == right_order:
        return UpperBound(left_clock, right_clock, upper, evidence)
    if left_clock == right_clock:
        return UpperBound(left_order, right_order, upper, evidence)
    return TemporalAlternatives((
        (UpperBound(left_clock, right_clock, -1, evidence),),
        (UpperBound(left_clock, right_clock, 0, evidence), UpperBound(right_clock, left_clock, 0, evidence),
         UpperBound(left_order, right_order, upper, evidence)),
    ))


def alias_question(point, name):
    if name == "@query-position":
        return point
    if name == QUERY_ORDER and point != "@query-position":
        return point + ":local-order"
    return name


def project_ordered_exists(graph, conditions, query_points):
    """Return the retained history graph and the guard for some shared position."""
    from .wiki_temporal_projection import project_exists

    selected = tuple(point for point in query_points if point in graph.points)

    def project(region):
        for point in selected:
            region = project_exists(region, point)
        return region

    retained = project(graph)
    clauses = []
    for branch in all_alternatives(conditions):
        region = graph.fork(branch)
        if region.conjunction(()).state == "conflict":
            continue
        guard = tuple(term for term in project(region).constraints if retained.decide(term).state != "proven")
        clauses.append(guard)
    return retained, TemporalAlternatives(clauses)
