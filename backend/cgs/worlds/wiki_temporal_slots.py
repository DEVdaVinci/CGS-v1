"""Resolve a source-authorized slot over the same admissible event histories.

The source adapter supplies independently established coverage and authorized
records. This module cannot turn a database scan into fictional completeness.
"""

from dataclasses import dataclass
import json

from .wiki_schema import MAX_CLOCK
from .wiki_temporal import TemporalProfileExceeded, SharedPlacement, UpperBound
from .wiki_temporal_ordered import TemporalAlternatives
from .wiki_work_budget import charge_nodes


MAX_RECORDS = 32
MAX_VALIDITY_TERMS = 16


@dataclass(frozen=True)
class StandingRecord:
    identity: str
    value_json: str
    validity: tuple[UpperBound | TemporalAlternatives, ...]
    evidence: tuple[str, ...] = ()

    @classmethod
    def capture(cls, identity, value, validity=(), evidence=()):
        terms = []
        for term in validity:
            charge_nodes()
            terms.append(term)
            if len(terms) > MAX_VALIDITY_TERMS:
                raise TemporalProfileExceeded("standing validity terms")
            if not isinstance(term, (UpperBound, TemporalAlternatives)):
                raise ValueError("Standing validity uses typed temporal conditions.")
        return cls(identity, json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False),
                   tuple(terms), tuple(evidence))


@dataclass(frozen=True)
class StandingResolution:
    state: str  # value, absent, conflict, or undetermined
    value_json: str | None
    possible_values: tuple[str, ...]
    evidence: tuple[str, ...]
    conditional_conflicts: tuple[tuple[str, str], ...] = ()
    possible_states: tuple[str, ...] = ()


def _negate(term):
    # All point differences lie in [-MAX_CLOCK, MAX_CLOCK]. Normalize the
    # complement into that domain, including predicates that are always false.
    return UpperBound(term.right, term.left,
        max(-MAX_CLOCK - 1, min(MAX_CLOCK, -term.upper - 1)), term.evidence)


def _inactive_possible(graph, records):
    """Satisfy NOT(validity) for every record, preserving shared correlations."""
    choices = []
    for record in records:
        charge_nodes()
        state = graph.conjunction(record.validity).state
        if state == "refuted":
            continue
        if state in ("conflict", "proven"):
            return False
        candidates = tuple(_negate(term) for term in record.validity
                           if graph.decide(_negate(term)).state != "refuted")
        if not candidates:
            return False
        choices.append((record, candidates))
    if not choices:
        return True
    record, candidates = min(choices, key=lambda item: (len(item[1]), item[0].identity))
    rest = tuple(item for item, _ in choices if item.identity != record.identity)
    return any(_inactive_possible(graph.fork([term]), rest) for term in candidates)


def resolve_standing(graph: SharedPlacement, records, *, coverage_evidence=()):
    rows, identities = [], set()
    for row in records:
        charge_nodes()
        if not isinstance(row, StandingRecord) or not row.identity or row.identity in identities:
            raise ValueError("Use independently identified standing records.")
        identities.add(row.identity)
        rows.append(row)
        if len(rows) > MAX_RECORDS:
            raise TemporalProfileExceeded("standing records")
    rows.sort(key=lambda row: row.identity)
    base = graph.conjunction(())
    if base.state == "conflict":
        return StandingResolution("conflict", None, (), base.evidence)
    possible = [row for row in rows if graph.conjunction(row.validity).state != "refuted"]
    values = tuple(sorted({row.value_json for row in possible}))
    evidence = tuple(sorted({*coverage_evidence, *(ref for row in rows for ref in row.evidence),
                             *(ref for edge in graph.constraints for ref in edge.evidence)}))
    # Absence-sensitive persistence requires an independently authored and
    # authorized coverage basis, even if the supplied inventory has one value.
    if not coverage_evidence:
        return StandingResolution("undetermined", None, values, evidence)
    if any(any(isinstance(term, TemporalAlternatives) for term in row.validity) for row in possible):
        return _resolve_ordered(graph, possible, values, evidence)
    outcomes = []
    for value in values:
        others = tuple(row for row in possible if row.value_json != value)
        if any(_inactive_possible(graph.fork(row.validity), others)
               for row in possible if row.value_json == value):
            outcomes.append(("value", value))
    if _inactive_possible(graph, possible):
        outcomes.append(("absent", None))
    collisions = []
    for index, first in enumerate(possible):
        for second in possible[index + 1:]:
            charge_nodes()
            if first.value_json != second.value_json and graph.conjunction((*first.validity, *second.validity)).state != "refuted":
                collisions.append((first.identity, second.identity))
    if collisions:
        outcomes.append(("conflict", None))
    if not outcomes:
        # This is an invariant failure, never a semantic unknown or completed
        # result. A feasible placement must have at least one slot category.
        raise RuntimeError("A feasible temporal slot has no classified history.")
    state, value = outcomes[0] if len(outcomes) == 1 else ("undetermined", None)
    return StandingResolution(state, value, values, evidence, tuple(collisions) if len(outcomes) > 1 else (),
                              tuple(sorted({kind for kind, _ in outcomes})))


def _resolve_ordered(graph, records, values, evidence):
    from .wiki_temporal_regions import RegionalValue, evaluate_regions

    def classify(frame):
        active = [row for row in records if frame.active(row)]
        known = {row.value_json for row in active}
        if not known:
            return RegionalValue("absent")
        if len(known) == 1:
            return RegionalValue("value", next(iter(known)))
        collisions = [(first.identity, second.identity) for index, first in enumerate(active)
                      for second in active[index + 1:] if first.value_json != second.value_json]
        return RegionalValue("conflict", details={"collisions": collisions})

    resolution = evaluate_regions(graph, classify)
    states = tuple(sorted({item.value.state for item in resolution.alternatives}))
    pairs = tuple(sorted({tuple(pair) for item in resolution.alternatives
                          for pair in (item.value.details or {}).get("collisions", ())}))
    return StandingResolution(resolution.state, resolution.value_json, values,
                              tuple(sorted(set(evidence) | set(resolution.evidence))),
                              pairs if resolution.state == "undetermined" else (), states)
