"""Evaluate the rating prerequisite expressions used by the first W2 authoring flow."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal


RATING_REGISTRY_V1 = "00000000-0000-4000-8000-000000000019"


class UnsupportedEligibilityExpression(ValueError):
    """The expression is outside the rating prerequisite vocabulary."""


@dataclass(frozen=True)
class RatingRequirement:
    clause: str
    trait_id: str
    minimum: Decimal


@dataclass(frozen=True)
class RatingCheck:
    requirement: RatingRequirement
    actual: Decimal | None

    @property
    def status(self) -> Literal["passed", "failed", "unresolved"]:
        if self.actual is None:
            return "unresolved"
        return "passed" if self.actual >= self.requirement.minimum else "failed"


@dataclass(frozen=True)
class RatingEligibility:
    checks: tuple[RatingCheck, ...]

    @property
    def status(self) -> Literal["passed", "failed", "unresolved"]:
        statuses = {check.status for check in self.checks}
        if "failed" in statuses:
            return "failed"
        return "unresolved" if "unresolved" in statuses else "passed"


def _rating_requirement(comparison):
    try:
        read, threshold = comparison["args"]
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
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise UnsupportedEligibilityExpression("Expected a typed actual-rating comparison.") from error
    raise UnsupportedEligibilityExpression("Expected a typed actual-rating comparison.")


def compile_rating_requirements(expression: Mapping) -> tuple[RatingRequirement, ...]:
    """Compile the supported portion of a shape-validated eligibility expression."""
    if expression.get("kind") != "call":
        raise UnsupportedEligibilityExpression("Expected a rating comparison or conjunction.")
    if expression.get("operator") == "O04":
        comparisons = expression.get("args")
        if not isinstance(comparisons, list) or not comparisons or len(comparisons) > 512:
            raise UnsupportedEligibilityExpression("Expected a bounded nonempty conjunction.")
    else:
        comparisons = [expression]
    return tuple(_rating_requirement(comparison) for comparison in comparisons)


def check_ratings(
    requirements: tuple[RatingRequirement, ...],
    read_rating: Callable[[str], Decimal | None],
) -> RatingEligibility:
    return RatingEligibility(tuple(
        RatingCheck(requirement, read_rating(requirement.trait_id)) for requirement in requirements
    ))


def evaluate_rating_requirements(
    expression: Mapping,
    read_rating: Callable[[str], Decimal | None],
) -> RatingEligibility:
    """Evaluate a shape-validated expression with a caller-provided scoped rating reader."""
    return check_ratings(compile_rating_requirements(expression), read_rating)
