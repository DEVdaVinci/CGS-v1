"""Exact one-variable regions for explicitly recorded feasibility predicates."""
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, Inexact, ROUND_CEILING, localcontext
from django.db.models import Subquery
from .models import WikiRuleEvaluation
from .wiki_expressions import COMPARISONS, InvalidExpression, compare, signature
from .wiki_work_budget import charge_nodes
from .wiki import EXACT_DECIMAL


RATING_QUANTUM = Decimal("0.000000001")
RATING_MAXIMUM = Decimal("999999999999999.999999999")


def rating_text(number):
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Interval:
    lower: Decimal | None = None
    upper: Decimal | None = None
    lower_closed: bool = False
    upper_closed: bool = False

    def contains(self, number):
        return (self.lower is None or number > self.lower or self.lower_closed and number == self.lower) and (
            self.upper is None or number < self.upper or self.upper_closed and number == self.upper)


def intersection(left, right):
    rows = []
    for a in left:
        for b in right:
            charge_nodes()
            lower = b.lower if a.lower is None else a.lower if b.lower is None else max(a.lower, b.lower)
            upper = b.upper if a.upper is None else a.upper if b.upper is None else min(a.upper, b.upper)
            lc = (a.lower != lower or a.lower_closed) and (b.lower != lower or b.lower_closed)
            uc = (a.upper != upper or a.upper_closed) and (b.upper != upper or b.upper_closed)
            if lower is None or upper is None or lower < upper or lower == upper and lc and uc:
                rows.append(Interval(lower, upper, lc, uc))
    return normalize(rows)


def normalize(rows):
    output = []
    for row in sorted(rows, key=lambda item: (item.lower is not None, item.lower or Decimal(0), not item.lower_closed)):
        charge_nodes()
        if output and (output[-1].upper is None or row.lower is None or output[-1].upper > row.lower
                or output[-1].upper == row.lower and (output[-1].upper_closed or row.lower_closed)):
            prior = output.pop()
            upper = None if prior.upper is None or row.upper is None else max(prior.upper, row.upper)
            uc = (prior.upper == upper and prior.upper_closed) or (row.upper == upper and row.upper_closed)
            output.append(Interval(prior.lower, upper, prior.lower_closed, uc))
        else:
            output.append(row)
        if len(output) > 64:
            raise InvalidExpression("The admissible region exceeds the bounded interval profile.")
    return output


def complement(rows):
    rows, output, start, closed = normalize(rows), [], None, False
    for row in rows:
        if row.lower is not None:
            output.append(Interval(start, row.lower, closed, not row.lower_closed))
        if row.upper is None:
            return output
        start, closed = row.upper, not row.upper_closed
    output.append(Interval(start, None, closed, False))
    return output


def comparison_region(relation, value):
    return {"GE": [Interval(value, None, True)], "GT": [Interval(value)],
        "LE": [Interval(None, value, False, True)], "LT": [Interval(None, value)],
        "EQ": [Interval(value, value, True, True)],
        "NE": [Interval(None, value), Interval(value)]}[relation]


def rating_read(node, holder):
    if node.get("kind") != "call" or node.get("operator") != "O02" or node.get("args"):
        return None
    bindings = node["bindings"]
    subject = bindings.get("subject")
    if subject != {"kind": "role", "name": "subject"} and not (
            subject and subject.get("kind") == "const" and subject["value"].get("kind") == "ref"
            and subject["value"]["ref"]["id"] == holder):
        return None
    if bindings.get("field") != {"kind": "const", "value": {"kind": "text", "value": "actual_rating"}}:
        return None
    qualifier = bindings.get("qualifier", {}).get("value", {}).get("ref", {})
    return qualifier.get("id") if qualifier.get("kind") == "trait" else None


def read_traits(node, holder):
    found, pending = set(), [node]
    while pending:
        node = pending.pop()
        charge_nodes()
        identity = rating_read(node, holder)
        if identity:
            found.add(identity)
        if node["kind"] == "call":
            pending.extend(node["args"])
            pending.extend(node["bindings"].values())
    return found


def project_region(node, trait, holder, ratings):
    """Return an exact region conditional on the other supplied ratings, or None.

    Retaining None is essential: a general predicate is not a proven interval.
    The concrete overlay still has to pass the original typed evaluator.
    """
    charge_nodes()
    if node["kind"] == "const" and node["value"]["kind"] == "boolean":
        return [Interval()] if node["value"]["value"] else []
    if node["kind"] != "call":
        return None
    op, args = node["operator"], node["args"]
    if op in ("O04", "O05", "O06"):
        parts = [project_region(item, trait, holder, ratings) for item in args]
        if any(part is None for part in parts):
            return None
        if op == "O06":
            return complement(parts[0])
        result = [Interval()] if op == "O04" else []
        for part in parts:
            result = intersection(result, part) if op == "O04" else normalize(result + part)
        return result
    if not op.startswith("O03.") or op[4:] not in COMPARISONS:
        return None

    def operand(item):
        identity = rating_read(item, holder)
        if identity:
            return "variable" if identity == trait else ratings.get(identity)
        if item["kind"] == "const" and signature(item["value"]) == ("quantity", "rating_level"):
            return Decimal(item["value"]["decimal"])
        return None

    left, right = map(operand, args)
    if left is None or right is None:
        return None
    relation = op[4:]
    if left == right == "variable":
        return [Interval()] if relation in ("EQ", "LE", "GE") else []
    if left == "variable":
        return comparison_region(relation, right)
    if right == "variable":
        return comparison_region({"GE": "LE", "GT": "LT", "LE": "GE", "LT": "GT", "EQ": "EQ", "NE": "NE"}[relation], left)
    return [Interval()] if compare(relation, left, right) else []


def example(region, preferred):
    if EXACT_DECIMAL.fullmatch(rating_text(preferred)) and any(row.contains(preferred) for row in region):
        return preferred
    with localcontext() as context:
        context.prec, context.traps[Inexact] = 256, False
        for row in region:
            lower = max(row.lower, -RATING_MAXIMUM) if row.lower is not None else -RATING_MAXIMUM
            number = lower.quantize(RATING_QUANTUM, rounding=ROUND_CEILING)
            if number == row.lower and not row.lower_closed:
                number += RATING_QUANTUM
            if EXACT_DECIMAL.fullmatch(rating_text(number)) and row.contains(number):
                return number
    return None


def region_label(region):
    return " ∪ ".join(("[" if row.lower_closed else "(") + (format(row.lower, "f") if row.lower is not None else "−∞")
        + ", " + (format(row.upper, "f") if row.upper is not None else "+∞") + ("]" if row.upper_closed else ")") for row in region) or "empty"


class FixedRatingConstraints:
    def __init__(self, evaluation, traits, base_edit, operational_goals=()):
        self.holder = str(evaluation.grant.character_id)
        query = WikiRuleEvaluation.objects.filter(subject_id=self.holder, tick=evaluation.learned_at,
            source_edit__lte=base_edit, revision__family__entry__wiki_id=evaluation.grant.character.wiki_id)
        latest = query.order_by("check_id", "-source_edit", "id").distinct("check_id").values("pk")
        candidates = query.filter(pk__in=Subquery(latest), revision__definition__purpose__in=("feasibility", "compliance"),
            result__applicability="applies", dependencies__contains=[{"subject": {"id": self.holder}, "field": "actual_rating"}])
        rows = list(candidates.select_related("revision__family__entry").order_by("id")[:65])
        self.complete = len(rows) <= 64
        self.dependents = [(row, read_traits(row.revision.definition["expression"], self.holder)) for row in rows[:64]]
        self.dependents = [(row, reads) for row, reads in self.dependents if reads & traits]
        self.selected = set(operational_goals)
        self.available = {str(row.pk): row for row, _ in self.dependents if row.revision.definition["purpose"] == "compliance"}
        if not self.selected <= self.available.keys():
            from cgs.api import resource_unavailable
            raise resource_unavailable()
        self.rows = [(row, reads) for row, reads in self.dependents
                     if row.revision.definition["purpose"] == "feasibility" or str(row.pk) in self.selected]

    def requirements(self, traits=None):
        result = []
        for row, reads in self.rows:
            if traits is not None and not reads & set(traits):
                continue
            expression = deepcopy(row.revision.definition["expression"])
            pending = [expression]
            while pending:
                node = pending.pop()
                charge_nodes()
                if node == {"kind": "role", "name": "subject"}:
                    node.clear(); node.update(kind="const", value={"kind": "ref", "ref": {"id": self.holder, "kind": "character"}})
                elif node["kind"] == "call":
                    pending.extend(node["args"]); pending.extend(node["bindings"].values())
            result.append({"clause": row.revision.definition["expression"]["clause"],
                "subject": {"id": self.holder, "kind": "character"}, "condition": expression,
                "evidence": [{"id": str(row.pk), "kind": "operational_evaluation"},
                    {"id": str(row.revision_id), "kind": "definition_revision"}, *row.revision.definition["source"]]})
        return result

    def constrain(self, changes, ratings, proposed_ratings=None):
        proposed, labels, exact = dict(changes), {}, True
        for trait, threshold in changes.items():
            region = intersection(comparison_region("GE", threshold), [Interval(-RATING_MAXIMUM, RATING_MAXIMUM, True, True)])
            relevant = [(row, reads) for row, reads in self.rows if trait in reads]
            for row, reads in relevant:
                bound = None if reads & (changes.keys() - {trait}) else project_region(
                    row.revision.definition["expression"], trait, self.holder, ratings | proposed)
                if bound is None:
                    exact = False
                else:
                    region = intersection(region, bound)
            if relevant:
                labels[trait] = region_label(region)
            if not region:
                return {}, labels, exact, "empty"
            requested = proposed_ratings.get(trait) if proposed_ratings else None
            if requested is not None and not any(row.contains(requested) for row in region):
                return {}, labels, exact, "outside"
            value = requested if requested is not None else example(region, threshold)
            if value is None:
                return {}, labels, exact, "empty"
            proposed[trait] = value
        return proposed, labels, exact, None
