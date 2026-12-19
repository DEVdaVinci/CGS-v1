"""Bounded integer difference constraints for one shared event placement.

An edge expresses ``left - right <= upper``. Source adapters must authorize
and pin inputs before using this kernel; it supplies no authority or history
coverage. A witness assignment is a solver witness, never an authored date.
"""

from dataclasses import dataclass

from .wiki_schema import MAX_CLOCK
from .wiki_work_budget import WorkBudgetExceeded, charge_nodes


SOLVER_PROFILE = "cgs.integer-placement.v1"
ZERO = "@clock-origin"
MAX_POINTS = 128
MAX_CONSTRAINTS = 1024
MAX_STEPS = 262144


class TemporalProfileExceeded(WorkBudgetExceeded):
    """A fixed provider bound cannot be solved by retrying the same work."""


@dataclass(frozen=True)
class UpperBound:
    left: str
    right: str
    upper: int
    evidence: tuple[str, ...] = ()

    def __post_init__(self):
        if (not isinstance(self.left, str) or not self.left or not isinstance(self.right, str) or not self.right
                or type(self.upper) is not int or abs(self.upper) > MAX_CLOCK + 1
                or not isinstance(self.evidence, tuple) or len(self.evidence) > 32
                or any(not isinstance(ref, str) or not ref for ref in self.evidence)):
            raise ValueError("Provide a bounded integer constraint with explicit evidence references.")


@dataclass(frozen=True)
class TemporalDecision:
    state: str  # proven, refuted, undetermined, or conflict
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class IntegerProjection:
    state: str  # feasible or conflict
    minimum: int | None = None
    maximum: int | None = None
    evidence: tuple[str, ...] = ()


@dataclass
class _Ledger:
    remaining: int = MAX_STEPS

    def step(self):
        # Forks share this account as well as the enclosing native work budget.
        charge_nodes()
        self.remaining -= 1
        if self.remaining < 0:
            raise WorkBudgetExceeded("temporal relaxation")


class SharedPlacement:
    def __init__(self, points, constraints=(), *, _ledger=None):
        self._ledger = _ledger or _Ledger()
        names = set()
        for point in points:
            self._ledger.step()
            if not isinstance(point, str) or not point or point == ZERO:
                raise ValueError("Use distinct non-reserved point identities.")
            names.add(point)
            if len(names) > MAX_POINTS:
                raise TemporalProfileExceeded("temporal points")
        self.points = tuple(sorted(names))
        declared = []
        for constraint in constraints:
            self._ledger.step()
            if not isinstance(constraint, UpperBound):
                raise ValueError("Use typed temporal constraints.")
            if constraint.left not in names | {ZERO} or constraint.right not in names | {ZERO}:
                raise ValueError("Every constraint must reference a declared shared point.")
            declared.append(constraint)
            if len(declared) > MAX_CONSTRAINTS:
                raise TemporalProfileExceeded("temporal constraints")
        self.constraints = tuple(declared)
        self._nodes = (ZERO, *self.points)
        # The origin is fixed by translation. Every event uses the existing
        # integer world clock; zero is a valid placement, not a missing value.
        self._edges = self.constraints + tuple(edge for point in self.points for edge in (
            UpperBound(point, ZERO, MAX_CLOCK), UpperBound(ZERO, point, 0),
        ))
        self._feasible = None
        self._conflict = ()
        self._distances = {}

    def fork(self, constraints):
        # Materialize at most the bounded constructor inventory. Never permit
        # a branch to reset its parent's relaxation allowance.
        def joined():
            yield from self.constraints
            yield from constraints
        return SharedPlacement(self.points, joined(), _ledger=self._ledger)

    def _check_feasible(self):
        if self._feasible is not None:
            return self._feasible
        distances = dict.fromkeys(self._nodes, 0)
        predecessors = {}
        changed = None
        for _ in self._nodes:
            changed = None
            for edge in self._edges:
                self._ledger.step()
                candidate = distances[edge.right] + edge.upper
                if candidate < distances[edge.left]:
                    distances[edge.left] = candidate
                    predecessors[edge.left] = edge
                    changed = edge.left
            if changed is None:
                self._feasible = True
                return True
        # Follow predecessors into the actual negative cycle, preserving the
        # participating source references rather than returning vacuous truth.
        cursor = changed
        for _ in self._nodes:
            self._ledger.step()
            cursor = predecessors[cursor].right
        start, evidence = cursor, set()
        while True:
            self._ledger.step()
            edge = predecessors[cursor]
            evidence.update(edge.evidence)
            cursor = edge.right
            if cursor == start:
                break
        self._conflict = tuple(sorted(evidence))
        self._feasible = False
        return False

    def _shortest(self, source):
        if source in self._distances:
            return self._distances[source]
        distances = {source: 0}
        paths = {source: frozenset()}
        for _ in range(len(self._nodes) - 1):
            changed = False
            for edge in self._edges:
                self._ledger.step()
                if edge.right not in distances:
                    continue
                candidate = distances[edge.right] + edge.upper
                if edge.left not in distances or candidate < distances[edge.left]:
                    distances[edge.left] = candidate
                    paths[edge.left] = paths[edge.right] | frozenset(edge.evidence)
                    changed = True
            if not changed:
                break
        self._distances[source] = distances, paths
        return distances, paths

    def decide(self, condition):
        if not isinstance(condition, UpperBound):
            from .wiki_temporal_ordered import TemporalAlternatives
            if isinstance(condition, TemporalAlternatives):
                return self._decide_alternatives(condition)
            raise ValueError("Use a typed temporal predicate.")
        if condition.left not in self._nodes or condition.right not in self._nodes:
            raise ValueError("A predicate must use the shared event identities.")
        if not self._check_feasible():
            return TemporalDecision("conflict", self._conflict)
        upper, upper_paths = self._shortest(condition.right)
        if upper[condition.left] <= condition.upper:
            return TemporalDecision("proven", tuple(sorted(upper_paths[condition.left])))
        lower, lower_paths = self._shortest(condition.left)
        if -lower[condition.right] > condition.upper:
            return TemporalDecision("refuted", tuple(sorted(lower_paths[condition.right])))
        return TemporalDecision("undetermined")

    def _decide_alternatives(self, cases):
        from .wiki_temporal_ordered import negate
        if not self._check_feasible():
            return TemporalDecision("conflict", self._conflict)

        def possible(branches):
            evidence = set()
            for branch in branches:
                decision = self.conjunction(branch)
                evidence.update(decision.evidence)
                if decision.state != "refuted":
                    return True, evidence
            return False, evidence

        valid, evidence = possible(cases)
        if not valid:
            return TemporalDecision("refuted", tuple(sorted(evidence)))
        def counterexample(region, remaining):
            for index, branch in enumerate(remaining):
                charge_nodes()
                decision = region.conjunction(branch)
                evidence.update(decision.evidence)
                if decision.state == "refuted":
                    continue
                if decision.state == "proven":
                    return False
                # A false disjunction needs one false atom in every viable
                # branch. Eliminate fixed branches before exploring their
                # complement instead of constructing an exponential table.
                for term in branch:
                    opposite = negate(term)
                    decision = region.decide(opposite)
                    evidence.update(decision.evidence)
                    if decision.state != "refuted" and counterexample(
                            region.fork([opposite]), remaining[index + 1:]):
                        return True
                return False
            return True

        if counterexample(self, cases):
            return TemporalDecision("undetermined")
        return TemporalDecision("proven", tuple(sorted(evidence)))

    def conjunction(self, conditions):
        # Preserve correlations when the conjunction is impossible even though
        # none of its individual predicates is refuted in the base frame.
        items = []
        for condition in conditions:
            self._ledger.step()
            items.append(condition)
            if len(items) > MAX_CONSTRAINTS:
                raise TemporalProfileExceeded("temporal predicates")
        if any(not isinstance(item, UpperBound) for item in items):
            from .wiki_temporal_ordered import all_alternatives
            return self._decide_alternatives(all_alternatives(items))
        if not self._check_feasible():
            return TemporalDecision("conflict", self._conflict)
        decisions = [self.decide(condition) for condition in items]
        if any(item.state == "refuted" for item in decisions):
            return TemporalDecision("refuted", tuple(sorted({ref for item in decisions
                if item.state == "refuted" for ref in item.evidence})))
        if all(item.state == "proven" for item in decisions):
            return TemporalDecision("proven", tuple(sorted({ref for item in decisions for ref in item.evidence})))
        candidate = self.fork(items)
        if not candidate._check_feasible():
            return TemporalDecision("refuted", candidate._conflict)
        return TemporalDecision("undetermined")

    def project_integer(self, point):
        """Exact existential projection of this conjunctive graph onto a point.

        Difference constraints with integer bounds are integral. Every integer
        between these tight bounds extends to a feasible placement; the bounds
        describe query possibilities and never assign dates to other points.
        """
        if point not in self.points:
            raise ValueError("Project a declared non-origin point.")
        if not self._check_feasible():
            return IntegerProjection("conflict", evidence=self._conflict)
        upper, upper_paths = self._shortest(ZERO)
        lower, lower_paths = self._shortest(point)
        return IntegerProjection("feasible", -lower[ZERO], upper[point],
            tuple(sorted(upper_paths[point] | lower_paths[ZERO])))

    def snapshot(self):
        """Immutable input representation for a later source-authorized capture."""
        return {"solver": SOLVER_PROFILE, "clock": {"minimum": 0, "maximum": MAX_CLOCK},
                "points": list(self.points), "constraints": [
                    {"left": edge.left, "right": edge.right, "upper": edge.upper,
                     "evidence": list(edge.evidence)} for edge in self.constraints]}
