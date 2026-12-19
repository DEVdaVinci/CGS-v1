"""Source-pinned author expression questions; no learned grant is fabricated."""
from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import json
from uuid import NAMESPACE_URL, uuid5

from cgs.api import CgsError
from .models import WikiWorld
from .wiki_preview_profiles import AUTHOR_RATING_PROFILE, LEGACY_AUTHOR_RATING_PROFILE
from .wiki_rule_eligibility import (QuestEvidence, RatingEvidence, RatingRequirement, RatingRequirements,
    compile_rating_requirements)
from .wiki_temporal_inventory import read_author_inherited_temporal_slot
from .wiki_temporal_rating_questions import prepare_rating_question
from .wiki_temporal_regions import evaluate_regions
from .wiki_temporal_reads import _term
from .wiki_temporal_source import temporal_visible_source
from .wiki_temporal_work import bounded_temporal_profile, temporal_continuation
from .wiki_work_budget import candidate_check, retain_output


@dataclass(frozen=True)
class CapturedRatingCheck:
    requirement: RatingRequirement
    actual: Decimal | None
    evidence: tuple[RatingEvidence, ...]
    status: str


@dataclass(frozen=True)
class CapturedRatingEligibility:
    requirements: RatingRequirements
    checks: tuple[CapturedRatingCheck, ...]
    award: QuestEvidence | None
    status: str
    rating_status: str
    capture_id: str
    temporal_state: str


def _identity(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@candidate_check
def capture_rating_question(holder, account_id, source_edit, tick, expression, award, *, definition=None, revision_id=None, cache=None):
    world = holder.wiki_id
    visible = temporal_visible_source(world, source_edit, nested=True)
    question = {"kind": "canonical_rating_expression_question", "version": 1, "profile": AUTHOR_RATING_PROFILE,
        "world": str(world), "source_edit": visible, "subject": {"id": str(holder.pk), "kind": "character"},
        "query": {"kind": "tick", "tick": tick}, "expression": expression,
        "definition": definition, "revision_id": revision_id,
        "award": asdict(award) if award is not None else None, "reads": []}
    if cache is not None:
        cache.bind({"principal": str(account_id), "question": question})
        captured = cache.inventory()
        if captured is not None:
            return captured
        prefix = cache.state.get("question_inputs")
        if prefix is not None:
            if _identity({**prefix, "reads": []}) != _identity(question):
                raise ValueError("A rating question prefix cannot cross its principal, source or selected expression.")
            question = json.loads(json.dumps(prefix))
    traits = sorted({item.trait_id for item in compile_rating_requirements(expression).conditions})
    if [row["trait"] for row in question["reads"]] != traits[:len(question["reads"])]:
        raise ValueError("Retain the exact completed rating-question input prefix.")
    for trait in traits[len(question["reads"]):]:
        _, captured = read_author_inherited_temporal_slot(world, account_id, holder.pk, "actual_rating",
            source_edit=source_edit, qualifier_id=trait, tick=tick)
        question["reads"].append({"trait": trait, "snapshot": captured})
        if cache is not None:
            cache.store("question_inputs", question)
    retain_output(question)
    if WikiWorld.objects.get(pk=world).edit_counter != source_edit:
        raise CgsError(409, "STALE_WIKI", "Reopen the current author qualification question.")
    if cache is not None:
        cache.capture_inventory(question)
    return question


def prepare_rating_expression(snapshot):
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "canonical_rating_expression_question", 1, AUTHOR_RATING_PROFILE):
        raise ValueError("Retain the compatible captured author-rating question reader.")
    if snapshot["query"]["kind"] != "tick":
        raise ValueError("The author rating expression needs its captured exact query.")
    # Applicability belongs to the selected definition's preview. This question
    # evaluates only the explicitly supplied expression at that position.
    questions = [{"id": snapshot["revision_id"], "family": "selected-expression",
        "expression": snapshot["expression"], "effective": None}]
    award = snapshot["award"]
    issuer = compile_rating_requirements(snapshot["expression"]).quest_issuer
    awards = [] if award is None else [{"id": award["award_id"], "issuer_id": award["issuer_id"],
        "issuer__kind": issuer[1], "source_id": award["source_id"], "from_tick": award["from_tick"], "until_tick": award["until_tick"]}]
    return prepare_rating_question(snapshot["world"], snapshot["source_edit"], snapshot["query"],
        snapshot["reads"], questions, awards)


def replay_rating_expression(snapshot, *, progress=None):
    graph, evaluate = prepare_rating_expression(snapshot)
    resolution = evaluate_regions(graph, evaluate, progress=progress)
    base = {key: value for key, value in snapshot.items() if key not in ("id", "graph", "regions")}
    capture = {**base, "graph": graph.snapshot(), "regions": [
        {"conditions": [_term(term) for term in row.conditions], "state": row.value.state,
         "value_json": row.value.value_json, "evidence": list(row.value.evidence), "details": row.value.details}
        for row in resolution.alternatives]}
    capture["id"] = str(uuid5(NAMESPACE_URL, json.dumps(capture, sort_keys=True, separators=(",", ":"))))
    requirements = compile_rating_requirements(snapshot["expression"])
    packets = [json.loads(row.value.value_json)["rules"][0] for row in resolution.alternatives
        if row.value.state == "value"]
    complete = bool(packets) and len(packets) == len(resolution.alternatives)
    def shared(values):
        return next(iter(values)) if complete and len(values) == 1 else "unresolved"
    checks = []
    for condition in requirements.conditions:
        rows = [next(check for check in packet["checks"] if check["clause"] == condition.clause) for packet in packets]
        actuals = {check["actual"] for check in rows}
        facts = {fact["id"]: RatingEvidence(**fact) for check in rows for fact in check["evidence"]}
        actual = next(iter(actuals)) if complete and len(actuals) == 1 else None
        checks.append(CapturedRatingCheck(condition, Decimal(actual) if actual is not None else None,
            tuple(facts[key] for key in sorted(facts)), shared({check["status"] for check in rows})))
    awards = {json.dumps(packet["quest_award"], sort_keys=True) for packet in packets}
    award = packets[0]["quest_award"] if complete and len(awards) == 1 else None
    result = CapturedRatingEligibility(requirements, tuple(checks), QuestEvidence(**award) if award is not None else None,
        shared({packet["status"] for packet in packets}), shared({packet["rating_status"] for packet in packets}),
        capture["id"], resolution.state)
    return result, capture


@bounded_temporal_profile
def evaluate_temporal_rating_requirements(holder, account_id, source_edit, tick, expression, award, *, definition=None, revision_id=None):
    cache = temporal_continuation()
    snapshot = capture_rating_question(holder, account_id, source_edit, tick, expression, award,
        definition=definition, revision_id=revision_id, cache=cache)
    result, captured = replay_rating_expression(snapshot, progress=cache.progress() if cache is not None else None)
    retain_output(captured)
    if cache is not None:
        cache.store("capture", captured)
    return result
