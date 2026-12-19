"""Evaluate pure state/precedence rules over feasible shared activation regions.

Source adapters fetch and authorize one bounded evidence inventory first. A
callback consumes that inventory in memory; it must not query mutable records
or choose a representative numeric tick for an unknown occurrence.
"""

from dataclasses import dataclass
from hashlib import sha256
import json

from .wiki_schema import MAX_CLOCK
from .wiki_temporal import TemporalProfileExceeded, SharedPlacement, UpperBound
from .wiki_work_budget import charge_nodes


REGION_PROFILE = "cgs.shared-activation-regions.v1"
MAX_REGIONS = 256
MAX_DEPTH = 64


@dataclass(frozen=True)
class RegionalValue:
    state: str  # value, absent, conflict, or undetermined
    value_json: str | None = None
    evidence: tuple[str, ...] = ()
    details: dict | None = None

    @classmethod
    def known(cls, value, evidence=()):
        return cls("value", json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False), tuple(evidence))


@dataclass(frozen=True)
class RegionalOutcome:
    conditions: tuple[UpperBound, ...]
    value: RegionalValue


@dataclass(frozen=True)
class RegionResolution:
    state: str
    value_json: str | None
    alternatives: tuple[RegionalOutcome, ...]
    evidence: tuple[str, ...]


class _NeedSplit(Exception):
    def __init__(self, condition):
        self.condition = condition


class RegionFrame:
    def __init__(self, graph, conditions=()):
        self.graph = graph
        self.conditions = conditions
        self.proof_evidence = set()

    def test(self, condition):
        charge_nodes()
        if not isinstance(condition, UpperBound):
            from .wiki_temporal_ordered import TemporalAlternatives
            if not isinstance(condition, TemporalAlternatives):
                raise ValueError("Use a typed regional condition.")
            return any(all(self.test(atom) for atom in branch) for branch in condition)
        decision = self.graph.decide(condition)
        if decision.state == "undetermined":
            # This is a branch assumption, not newly authored order evidence.
            raise _NeedSplit(UpperBound(condition.left, condition.right, condition.upper))
        if decision.state == "conflict":
            raise RuntimeError("An infeasible activation region reached its evaluator.")
        self.proof_evidence.update(decision.evidence)
        return decision.state == "proven"

    def active(self, record):
        return all(self.test(condition) for condition in record.validity)


def _complement(condition):
    return UpperBound(condition.right, condition.left,
                      max(-MAX_CLOCK - 1, min(MAX_CLOCK, -condition.upper - 1)))


def _term_data(term):
    return [term.left, term.right, term.upper, list(term.evidence)]


def _term_from(data):
    return UpperBound(data[0], data[1], data[2], tuple(data[3]))


class RegionProgress:
    """Private source-pinned cursor. A completed prefix is never an outcome."""
    def __init__(self, state=None, save=None):
        self.state, self.save = state or {}, save

    def restore(self, graph):
        digest = sha256(json.dumps(graph.snapshot(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if not self.state:
            return digest, [((), graph)], []
        if self.state.get("profile") != REGION_PROFILE or self.state.get("graph") != digest:
            raise ValueError("A temporal region cursor cannot cross source graphs or providers.")
        pending = []
        for row in self.state["pending"]:
            conditions = tuple(_term_from(term) for term in row)
            pending.append((conditions, graph.fork(conditions)))
        complete = [RegionalOutcome(tuple(_term_from(term) for term in row["conditions"]),
            RegionalValue(row["state"], row["value_json"], tuple(row["evidence"]), row.get("details")))
            for row in self.state["complete"]]
        if len(pending) + len(complete) > MAX_REGIONS or any(len(row[0]) > MAX_DEPTH for row in pending):
            raise ValueError("The temporal cursor exceeds its pinned region profile.")
        return digest, pending, complete

    def commit(self, digest, pending, complete):
        state = {"profile": REGION_PROFILE, "graph": digest,
            "pending": [[_term_data(term) for term in conditions] for conditions, _ in pending],
            "complete": [{"conditions": [_term_data(term) for term in row.conditions], "state": row.value.state,
                "value_json": row.value.value_json, "evidence": list(row.value.evidence), "details": row.value.details}
                for row in complete]}
        if self.save is not None:
            self.save(state)
        self.state = state


def evaluate_regions(graph: SharedPlacement, evaluator, *, progress=None):
    """Split lazily on consumed predicates and retain all conditional paths.

    Resource exhaustion propagates as unfinished computation. Partial leaves
    cannot establish an aggregate value; queue checkpointing belongs to the
    enclosing source-pinned work adapter.
    """
    base = graph.conjunction(())
    if base.state == "conflict":
        return RegionResolution("conflict", None, (), base.evidence)
    digest, pending, complete = progress.restore(graph) if progress is not None else (None, [((), graph)], [])
    while pending:
        charge_nodes()
        conditions, region = pending.pop()
        try:
            frame = RegionFrame(region, conditions)
            value = evaluator(frame)
        except _NeedSplit as split:
            if len(conditions) >= MAX_DEPTH:
                raise TemporalProfileExceeded("temporal split depth")
            if len(pending) + len(complete) + 2 > MAX_REGIONS:
                raise TemporalProfileExceeded("temporal activation regions")
            opposite = _complement(split.condition)
            # An undecided integer inequality has feasible true and false
            # branches. Both retain the same event identities and work ledger.
            pending.append(((*conditions, opposite), region.fork([opposite])))
            pending.append(((*conditions, split.condition), region.fork([split.condition])))
            if progress is not None:
                progress.commit(digest, pending, complete)
            continue
        if not isinstance(value, RegionalValue) or value.state not in ("value", "absent", "conflict", "undetermined"):
            raise ValueError("Return an explicit typed regional outcome.")
        if (value.state == "value") != (value.value_json is not None):
            raise ValueError("Only a determined value carries a value payload.")
        if value.value_json is not None:
            json.loads(value.value_json)
        value = RegionalValue(value.state, value.value_json,
            (*value.evidence, *sorted(frame.proof_evidence - set(value.evidence))), value.details)
        complete.append(RegionalOutcome(conditions, value))
        if progress is not None:
            progress.commit(digest, pending, complete)
    kinds = {(item.value.state, item.value.value_json) for item in complete}
    state, value = next(iter(kinds)) if len(kinds) == 1 else ("undetermined", None)
    evidence = tuple(sorted({ref for item in complete for ref in item.value.evidence}))
    return RegionResolution(state, value, tuple(complete), evidence)
