"""Explicit author hypotheses, separate from immutable canonical grant proofs."""
from copy import deepcopy
from dataclasses import replace
import json
import re

from .wiki_temporal_grants import GRANT_PROOF_PROFILE
from .wiki_temporal_inheritance import prepare_inherited_inventory
from .wiki_temporal_inventory import _Coverage, _reconstruct, prepare_captured_temporal_slot
from .wiki_temporal_intervals import project_region_intervals
from .wiki_temporal_rating_questions import prepare_rating_question
from .wiki_temporal_reads import QUERY
from .wiki_temporal_regions import evaluate_regions
from .wiki_temporal_slots import StandingRecord
from .wiki_schema import MAX_CLOCK


PROFILE = "cgs.retention-source-hypothesis.v1"


def source_hypothesis(snapshot, overrides):
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile"),
        snapshot.get("purpose"), snapshot.get("query")) != (
            "canonical_grant_phase_proof", 1, GRANT_PROOF_PROFILE, "retention", {"kind": "range"}):
        raise ValueError("Use a complete captured rating retention question for this source hypothesis.")
    if not isinstance(overrides, dict) or not 1 <= len(overrides) <= 128:
        raise ValueError("Review one to 128 explicit existing source values.")
    declarations = {row["id"]: row for read in snapshot["reads"]
        for capture in read["snapshot"]["captures"] for row in capture.get("declarations", [])}
    for identity, value in overrides.items():
        if (identity not in declarations or declarations[identity]["field"] != "actual_rating"
            or not isinstance(value, str) or re.fullmatch(r"-?[0-9]{1,15}(\.[0-9]{1,9})?", value) is None):
            raise ValueError("Propose a bounded numeric value for a captured actual-rating record.")
    return {"kind": "retention_source_hypothesis", "version": 1, "profile": PROFILE,
        "base": deepcopy(snapshot), "overrides": dict(overrides)}


def _source_slot(snapshot, overrides):
    # Validate the original compatible capture before deriving another question.
    # Neither this capture nor its graph is rewritten or returned as new canon.
    original_graph, unused = prepare_captured_temporal_slot(snapshot)
    graph, kinds, catalog, captures, declarations, anchors, boundaries, facts = _reconstruct(snapshot)
    for identity in facts.keys() & overrides.keys():
        fact = facts[identity]
        if fact.field != "actual_rating":
            raise ValueError("A source hypothesis cannot change inheritance or membership.")
        facts[identity] = replace(fact, record=StandingRecord.capture(identity, overrides[identity],
            fact.record.validity, fact.record.evidence))
    coverage = _Coverage(snapshot, kinds, catalog, captures, declarations, anchors, boundaries, facts)
    slot = snapshot["slot"]
    evaluate = prepare_inherited_inventory(slot["entry_id"], slot["field"], facts.values(), kinds, coverage,
        qualifier_id=slot["qualifier_id"], member_value=slot["member_value"], field_catalog=catalog,
        actor_kinds=tuple(snapshot["actor_kinds"]), definition_kinds=tuple(snapshot["definition_kinds"]))
    return original_graph, evaluate


def source_hypothesis_intervals(question, *, progress=None, projection_progress=None):
    if (question.get("kind"), question.get("version"), question.get("profile")) != (
            "retention_source_hypothesis", 1, PROFILE):
        raise ValueError("Retain the compatible explicit source-hypothesis reader.")
    # Revalidate after persistence/JSON round trips, without canonical queries.
    checked = source_hypothesis(question["base"], question["overrides"])
    snapshot, overrides = checked["base"], checked["overrides"]
    revisions = [{"id": row["id"], "family": row["family"], "expression": row["definition"]["expression"],
        "effective": row["definition"]["effective"]} for row in snapshot["revisions"]]
    grant = snapshot["grant"]
    graph, evaluate = prepare_rating_question(snapshot["world"], snapshot["source_edit"], snapshot["query"],
        snapshot["reads"], revisions, snapshot["awards"], lifetime=(grant["learned_at"], grant["ended_at"]),
        slot_reader=lambda captured: _source_slot(captured, overrides))
    resolution = evaluate_regions(graph, evaluate, progress=progress)
    return project_region_intervals(graph, resolution, QUERY,
        lambda row: json.loads(row.value_json)["status"] if row.state == "value" else "unresolved",
        minimum=0, maximum=MAX_CLOCK, progress=projection_progress)
