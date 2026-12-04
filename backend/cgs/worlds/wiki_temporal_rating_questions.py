"""Pure joint rating questions, shared by captured grants and author previews."""
from dataclasses import asdict
from decimal import Decimal
import json

from .wiki_rule_eligibility import QuestEvidence, RatingEvidence, check_ratings, compile_rating_requirements
from .wiki_rule_revisions import _rule_bounds
from .wiki_schema import MAX_CLOCK
from .wiki_temporal import ZERO, SharedPlacement, UpperBound
from .wiki_temporal_inventory import prepare_captured_temporal_slot
from .wiki_temporal_reads import QUERY, _term
from .wiki_temporal_regions import RegionalValue


def _status(values):
    return next((state for state in ("failed", "unresolved", "passed") if state in values), "outside")


def prepare_rating_question(world, source_edit, query, reads, questions, awards, *, lifetime=None, slot_reader=None):
    if query["kind"] not in ("tick", "range"):
        raise ValueError("Choose the captured exact or complete free-query scope.")
    plans = [(row, compile_rating_requirements(row["expression"])) for row in questions]
    expected = {item.trait_id for _, plan in plans for item in plan.conditions}
    if len(reads) != len(expected) or {row["trait"] for row in reads} != expected:
        raise ValueError("A captured grant input prefix is not a complete eligibility proof.")
    points, constraints, readers, evidence = {QUERY}, {}, {}, {}
    for read in reads:
        captured = read["snapshot"]
        if (captured["world"], captured["source_edit"], captured["query"]) != (
                world, source_edit, query):
            raise ValueError("A grant proof must retain one source and query across all fields.")
        graph, reader = (slot_reader or prepare_captured_temporal_slot)(captured)
        points.update(graph.points)
        for term in graph.constraints:
            constraints.setdefault((term.left, term.right, term.upper), set()).update(term.evidence)
        readers[read["trait"]] = reader
        for inventory in captured["captures"]:
            evidence.update((row["id"], row) for row in inventory.get("declarations", []))
    if query["kind"] == "tick":
        constraints.setdefault((QUERY, ZERO, query["tick"]), set())
        constraints.setdefault((ZERO, QUERY, -query["tick"]), set())
    graph = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(constraints.items())])

    def within(frame, start, end):
        return frame.test(UpperBound(ZERO, QUERY, -start)) and (end is None or frame.test(UpperBound(QUERY, ZERO, end - 1)))

    def evaluate(frame):
        if lifetime is not None and not within(frame, *lifetime):
            return RegionalValue.known({"status": "outside", "rules": []})
        rules, chosen, values, captured_evidence, conflicts = [], set(), {}, {}, []
        for revision, requirements in plans:
            if revision["family"] in chosen:
                continue
            lower, upper = _rule_bounds(revision["effective"]["terms"]) if revision["effective"] is not None else (0, MAX_CLOCK)
            if not within(frame, lower, None if upper == MAX_CLOCK else upper + 1):
                continue
            chosen.add(revision["family"])
            for condition in requirements.conditions:
                trait = condition.trait_id
                if trait in values:
                    continue
                result = readers[trait](frame)
                values[trait] = Decimal(json.loads(result.value_json)["value"]) if result.state == "value" else None
                if result.state == "conflict":
                    conflicts.append(trait)
                captured_evidence[trait] = tuple(RatingEvidence(row["id"], row["entry_id"], row["value"],
                    row["from_tick"], row["until_tick"], row["source"], row["citation_id"])
                    for identity in result.evidence if (row := evidence.get(identity)) is not None)
            award = None
            for row in awards:
                if requirements.quest_issuer != (row["issuer_id"], row["issuer__kind"]) or not within(frame, row["from_tick"], row["until_tick"]):
                    continue
                award = QuestEvidence(row["id"], row["issuer_id"], row["source_id"], row["from_tick"], row["until_tick"])
                break
            checked = check_ratings(requirements, values.get, award, evidence=captured_evidence)
            rules.append({"revision_id": revision["id"], "status": checked.status, "rating_status": checked.rating_status,
                "quest_award": asdict(award) if award else None, "mode": requirements.mode, "clause": requirements.clause,
                "checks": [{"clause": check.requirement.clause, "trait_id": check.requirement.trait_id,
                    "minimum": format(check.requirement.minimum, "f"), "actual": format(check.actual, "f") if check.actual is not None else None,
                    "status": check.status, "evidence": [asdict(item) for item in check.evidence]} for check in checked.checks]})
        refs = {item["id"] for rule in rules for check in rule["checks"] for item in check["evidence"]}
        refs.update(rule["quest_award"]["award_id"] for rule in rules if rule["quest_award"])
        return RegionalValue("value", json.dumps({"status": _status({rule["status"] for rule in rules}), "rules": rules},
            sort_keys=True, separators=(",", ":")), tuple(sorted(refs)), {"conflicting_traits": sorted(conflicts)})

    return graph, evaluate
