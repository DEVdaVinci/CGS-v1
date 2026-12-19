"""Evaluate the rating prerequisite expressions used by the first W2 authoring flow."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Literal
from .wiki_expressions import compare
from .wiki_work_budget import charge_nodes


RATING_REGISTRY_V1 = "00000000-0000-4000-8000-000000000019"


class UnsupportedEligibilityExpression(ValueError):
    """The expression is outside the rating prerequisite vocabulary."""


@dataclass(frozen=True)
class RatingRequirement:
    clause: str
    trait_id: str
    minimum: Decimal


@dataclass(frozen=True)
class RatingEvidence:
    id: str
    entry_id: str
    value: str
    from_tick: int | None
    until_tick: int | None
    source: str
    citation_id: str | None


@dataclass(frozen=True)
class RatingCheck:
    requirement: RatingRequirement
    actual: Decimal | None
    evidence: tuple[RatingEvidence, ...] = ()

    @property
    def status(self) -> Literal["passed", "failed", "unresolved"]:
        if self.actual is None:
            return "unresolved"
        return "passed" if compare("GE", self.actual, self.requirement.minimum) else "failed"


@dataclass(frozen=True)
class RatingRequirements:
    mode: Literal["all", "any"]
    clause: str | None
    conditions: tuple[RatingRequirement, ...]
    quest_issuer: tuple[str, str] | None = None
    quest_clause: str | None = None


@dataclass(frozen=True)
class QuestEvidence:
    award_id: str
    issuer_id: str
    source_id: str
    from_tick: int
    until_tick: int | None


@dataclass(frozen=True)
class RatingEligibility:
    requirements: RatingRequirements
    checks: tuple[RatingCheck, ...]
    award: QuestEvidence | None = None

    @property
    def status(self) -> Literal["passed", "failed", "unresolved"]:
        return "passed" if self.award else self.rating_status

    @property
    def rating_status(self) -> Literal["passed", "failed", "unresolved"]:
        statuses = {check.status for check in self.checks}
        if self.requirements.mode == "any":
            if "passed" in statuses:
                return "passed"
            return "unresolved" if "unresolved" in statuses else "failed"
        if "failed" in statuses:
            return "failed"
        return "unresolved" if "unresolved" in statuses else "passed"


def _rating_requirement(comparison, *, require_closed_operands=False):
    charge_nodes(3)
    try:
        read, threshold = comparison["args"]
        if require_closed_operands and (
            comparison["bindings"] or set(read["bindings"]) != {"subject", "field", "qualifier"}
        ):
            raise UnsupportedEligibilityExpression("A rating comparison accepts only its declared operands.")
        subject = read["bindings"]["subject"]
        field = read["bindings"]["field"]["value"]
        qualifier = read["bindings"]["qualifier"]["value"]["ref"]
        quantity = threshold["value"]
        minimum = Decimal(quantity["decimal"])
        if (
            comparison["kind"] == "call"
            and comparison["operator"] == "O03.GE"
            and read["kind"] == "call"
            and read["operator"] == "O02"
            and not read["args"]
            and subject == {"kind": "role", "name": "holder"}
            and field == {"kind": "text", "value": "actual_rating"}
            and qualifier["kind"] == "trait"
            and threshold["kind"] == "const"
            and quantity["kind"] == "quantity"
            and quantity["unit"] == "rating_level"
            and minimum.is_finite()
        ):
            return RatingRequirement(comparison["clause"], qualifier["id"], minimum)
    except UnsupportedEligibilityExpression:
        raise
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise UnsupportedEligibilityExpression("Expected a typed actual-rating comparison.") from error
    raise UnsupportedEligibilityExpression("Expected a typed actual-rating comparison.")


def _compile_ratings(expression: Mapping, *, require_closed_operands=False) -> RatingRequirements:
    """Compile the supported portion of a shape-validated eligibility expression."""
    if expression.get("kind") != "call":
        raise UnsupportedEligibilityExpression("Expected a rating comparison or group.")
    operator = expression.get("operator")
    if operator in ("O04", "O05"):
        comparisons = expression.get("args")
        if (
            not isinstance(comparisons, list) or not comparisons
            or len(comparisons) >= 512 or expression.get("bindings")
        ):
            raise UnsupportedEligibilityExpression("Expected a bounded nonempty rating group.")
        mode = "any" if operator == "O05" else "all"
        conditions = tuple(_rating_requirement(row, require_closed_operands=require_closed_operands) for row in comparisons)
        return RatingRequirements(mode, expression["clause"], conditions)
    return RatingRequirements("all", None, (_rating_requirement(expression, require_closed_operands=require_closed_operands),))


def compile_rating_requirements(expression: Mapping, *, require_closed_operands=False) -> RatingRequirements:
    if expression.get("operator") != "O14":
        return _compile_ratings(expression, require_closed_operands=require_closed_operands)
    try:
        ratings, = expression["args"]
        issuer = expression["bindings"]["issuer"]["value"]["ref"]
        if (
            expression["kind"] == "call"
            and set(expression["bindings"]) == {"issuer"}
            and expression["bindings"]["issuer"]["kind"] == "const"
            and expression["bindings"]["issuer"]["value"]["kind"] == "ref"
            and issuer["kind"] in ("person", "organism", "group")
        ):
            return replace(
                _compile_ratings(ratings, require_closed_operands=require_closed_operands), quest_issuer=(issuer["id"], issuer["kind"]),
                quest_clause=expression["clause"],
            )
    except UnsupportedEligibilityExpression:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise UnsupportedEligibilityExpression("Choose a typed quest issuer and rating route.") from error
    raise UnsupportedEligibilityExpression("Choose a typed quest issuer and rating route.")


def check_ratings(
    requirements: RatingRequirements,
    read_rating: Callable[[str], Decimal | None],
    award: QuestEvidence | None = None,
    *, evidence: Mapping[str, tuple[RatingEvidence, ...]] | None = None,
) -> RatingEligibility:
    return RatingEligibility(requirements, tuple(
        RatingCheck(
            requirement, read_rating(requirement.trait_id),
            evidence.get(requirement.trait_id, ()) if evidence is not None else (),
        ) for requirement in requirements.conditions
    ), award)


def evaluate_rating_requirements(
    expression: Mapping,
    read_rating: Callable[[str], Decimal | None],
) -> RatingEligibility:
    """Evaluate a shape-validated expression with a caller-provided scoped rating reader."""
    return check_ratings(compile_rating_requirements(expression), read_rating)
