"""Offline claim replay and prior-context selection for grounded authoring.

The shadow consumes already authorized, grounded readings. It does not infer
claims, decide semantic equivalence, change saved records or run a provider.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import math
import re

from .contracts import ContractError, canonical, record_evidence_ids


CLAIM_STATUSES = frozenset(("intended", "possible", "unknown", "rejected", "historical"))
DECISION_ACTIONS = frozenset(("unchanged", "corroborate", "historical", "conflict", "defer"))
_CLAIM_FIELDS = {"id", "statement", "status", "reading_ids"}
_DECISION_FIELDS = {"claim_id", "action", "reading_ids", "reason"}


def claim_basis_digest(value):
    """Fingerprint a JSON claim inventory, retaining its order and every field."""
    try:
        return sha256(canonical(value).encode("utf-8")).hexdigest()
    except (TypeError, ValueError, UnicodeError):
        raise ContractError("claim_shadow_invalid_json") from None


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 80 and bool(value.strip())


def _identifiers(values):
    return isinstance(values, list) and all(_identifier(value) for value in values) and len(set(values)) == len(values)


def _evidence_identifiers(values):
    return isinstance(values, list) and all(isinstance(value, str) and bool(value.strip()) for value in values) and len(set(values)) == len(values)


def _statement(value):
    return isinstance(value, str) and 0 < len(value) <= 10000 and bool(value.strip())


def _prior_inventory(prior):
    if not isinstance(prior, list):
        raise ContractError("claim_shadow_invalid_prior")
    claims = {}
    for row in prior:
        if (not isinstance(row, dict) or not (_CLAIM_FIELDS | {"evidence_ids"}) <= row.keys() or
                not _identifier(row["id"]) or not _statement(row["statement"]) or
                not isinstance(row["status"], str) or row["status"] not in CLAIM_STATUSES or
                not _identifiers(row["reading_ids"]) or not _evidence_identifiers(row["evidence_ids"]) or
                bool(row["reading_ids"]) != bool(row["evidence_ids"]) or
                not isinstance(row.get("provenance", []), list)):
            raise ContractError("claim_shadow_invalid_prior")
        if row["id"] in claims:
            raise ContractError("claim_shadow_duplicate_prior_identity")
        # An earlier author-created or historical claim can have no source
        # locators. Preserve that absence, and never treat it as fresh support.
        claims[row["id"]] = row
    return claims


def _reading_inventory(readings):
    if not isinstance(readings, list):
        raise ContractError("claim_shadow_invalid_readings")
    selected, anchors = {}, {}
    for row in readings:
        if (not isinstance(row, dict) or not _identifier(row.get("key")) or row["key"] in selected or
                not isinstance(row.get("evidence"), list) or not row["evidence"]):
            raise ContractError("claim_shadow_invalid_readings")
        ids = []
        for anchor in row["evidence"]:
            if (not isinstance(anchor, dict) or not isinstance(anchor.get("id"), str) or not anchor["id"].strip() or
                    (anchor.get("support_id") is not None and not isinstance(anchor["support_id"], str))):
                raise ContractError("claim_shadow_invalid_evidence_identity")
            identity = anchor["id"]
            if identity in anchors and canonical(anchors[identity]) != canonical(anchor):
                raise ContractError("claim_shadow_conflicting_evidence_identity")
            anchors[identity] = anchor
            ids.append(identity)
        if len(set(ids)) != len(ids):
            raise ContractError("claim_shadow_duplicate_reading_evidence")
        selected[row["key"]] = set(ids)
    return selected, anchors


def _normalize_grounding(row, reading_map):
    if not _identifiers(row["reading_ids"]) or not _evidence_identifiers(row.get("evidence_ids", [])):
        raise ContractError("claim_shadow_invalid_grounding")
    # Match the ordinary authoring contract: an omitted/empty evidence list
    # inherits each selected reading's exact anchors. An explicit subset must
    # support every claimed reading, and cannot contain another reading's quote.
    return {**row, "evidence_ids": record_evidence_ids(row, reading_map, "claim_shadow_invalid_grounding")}


def _decision_inventory(decisions, prior, reading_map):
    if not isinstance(decisions, list):
        raise ContractError("claim_shadow_invalid_decision_set")
    by_id = {}
    for row in decisions:
        if (not isinstance(row, dict) or not _DECISION_FIELDS <= row.keys() or row.keys() - (_DECISION_FIELDS | {"evidence_ids"}) or
                not _identifier(row["claim_id"]) or row["claim_id"] not in prior or
                not isinstance(row["action"], str) or row["action"] not in DECISION_ACTIONS or not isinstance(row["reason"], str) or
                len(row["reason"]) > 1200):
            raise ContractError("claim_shadow_invalid_decision")
        if row["claim_id"] in by_id:
            raise ContractError("claim_shadow_duplicate_decision")
        if row["action"] == "unchanged":
            if row["reading_ids"] != [] or row.get("evidence_ids", []) != []:
                raise ContractError("claim_shadow_unchanged_with_new_support")
            normalized = {**row, "evidence_ids": []}
        else:
            if not row["reason"].strip():
                raise ContractError("claim_shadow_decision_reason_required")
            normalized = _normalize_grounding(row, reading_map)
            if row["action"] == "historical" and prior[row["claim_id"]]["status"] == "rejected":
                raise ContractError("claim_shadow_invalid_status_transition")
        by_id[row["claim_id"]] = deepcopy(normalized)
    if by_id.keys() != prior.keys():
        raise ContractError("claim_shadow_incomplete_decision_set")
    return [by_id[claim_id] for claim_id in prior]


def _addition_inventory(additions, prior, reading_map):
    if not isinstance(additions, list):
        raise ContractError("claim_shadow_invalid_additions")
    known = set(prior)
    normalized = []
    for row in additions:
        if (not isinstance(row, dict) or not _CLAIM_FIELDS <= row.keys() or row.keys() - (_CLAIM_FIELDS | {"evidence_ids"}) or
                not _identifier(row["id"]) or not _statement(row["statement"]) or
                not isinstance(row["status"], str) or row["status"] not in CLAIM_STATUSES):
            raise ContractError("claim_shadow_invalid_addition")
        if row["id"] in known:
            raise ContractError("claim_shadow_duplicate_addition_identity")
        known.add(row["id"])
        normalized.append(deepcopy(_normalize_grounding(row, reading_map)))
    return normalized


def _provenance_event(action, row, *, prior_status=None, status=None):
    event = {"action": action, "reading_ids": list(row["reading_ids"]), "evidence_ids": list(row["evidence_ids"])}
    if "reason" in row:
        event["reason"] = row["reason"]
    if prior_status is not None:
        event.update(prior_status=prior_status, status=status)
    return event


def _append_provenance(claim, decision):
    status = "historical" if decision["action"] == "historical" else claim["status"]
    # Top-level IDs collect provenance for retrieval. The event distinguishes
    # a corroborating citation from one that changes a claim's current status.
    return {**claim, "status": status,
            "reading_ids": list(dict.fromkeys([*claim["reading_ids"], *decision["reading_ids"]])),
            "evidence_ids": list(dict.fromkeys([*claim["evidence_ids"], *decision["evidence_ids"]])),
            "provenance": [*claim.get("provenance", []), _provenance_event(decision["action"], decision,
                               prior_status=claim["status"], status=status)]}


def _support_origins(row, anchors):
    return {anchors[identity].get("support_id") for identity in row["evidence_ids"] if anchors[identity].get("support_id")}


def _disputed_addition(row, held, anchors):
    reads, evidence, origins = set(row["reading_ids"]), set(row["evidence_ids"]), _support_origins(row, anchors)
    return [decision["claim_id"] for decision in held if reads.intersection(decision["reading_ids"]) or
            evidence.intersection(decision["evidence_ids"]) or origins.intersection(_support_origins(decision, anchors))]


@dataclass(frozen=True)
class ClaimShadowResult:
    basis_digest: str
    prior_claims: list
    claims: list
    submitted_decisions: list
    submitted_additions: list
    decisions: list
    accepted_addition_ids: list
    held_decisions: list
    held_additions: list
    selected_support: list

    def snapshot(self):
        """Return an independent, JSON-safe audit and its integrity digest."""
        result = deepcopy({"schema_version": 1, "basis_digest": self.basis_digest, "prior_claims": self.prior_claims,
            "claims": self.claims, "submitted_decisions": self.submitted_decisions, "submitted_additions": self.submitted_additions,
            "decisions": self.decisions, "accepted_addition_ids": self.accepted_addition_ids,
            "held_decisions": self.held_decisions, "held_additions": self.held_additions,
            "selected_support": self.selected_support, "claims_digest": claim_basis_digest(self.claims)})
        return {**result, "snapshot_digest": claim_basis_digest(result)}


def restore_claim_basis(snapshot):
    """Reopen the exact earlier inventory after verifying the shadow snapshot."""
    fields = {"schema_version", "basis_digest", "prior_claims", "claims", "submitted_decisions", "submitted_additions",
              "decisions", "accepted_addition_ids", "held_decisions", "held_additions", "selected_support", "claims_digest", "snapshot_digest"}
    if not isinstance(snapshot, dict) or set(snapshot) != fields or snapshot.get("schema_version") != 1:
        raise ContractError("claim_shadow_invalid_snapshot")
    body = {key: value for key, value in snapshot.items() if key != "snapshot_digest"}
    if (snapshot.get("snapshot_digest") != claim_basis_digest(body) or
            snapshot.get("basis_digest") != claim_basis_digest(snapshot.get("prior_claims")) or
            snapshot.get("claims_digest") != claim_basis_digest(snapshot.get("claims"))):
        raise ContractError("claim_shadow_snapshot_changed")
    _prior_inventory(snapshot["prior_claims"])
    _prior_inventory(snapshot["claims"])
    return deepcopy(snapshot["prior_claims"])


def merge_claim_decisions(prior, decisions, additions, *, expected_basis_digest, selected_readings):
    """Apply a complete exact decision ledger in memory, with review holds.

    Every prior identity receives exactly one explicit decision. Corroboration
    and historical changes preserve original wording and earlier citations.
    Conflicts and deferrals preserve the full prior row and exact proposed
    basis. Related additions sharing a disputed reading, anchor or support
    origin are quarantined, including when other additions are independent.
    The entire selected reading set must be accounted for, including holds.
    """
    actual_digest = claim_basis_digest(prior)
    if actual_digest != expected_basis_digest:
        raise ContractError("claim_shadow_stale_basis")
    known = _prior_inventory(prior)
    reading_map, anchors = _reading_inventory(selected_readings)
    normalized = _decision_inventory(decisions, known, reading_map)
    new_rows = _addition_inventory(additions, known, reading_map)
    consumed = {key for row in [*normalized, *new_rows] for key in row["reading_ids"]}
    if consumed != reading_map.keys():
        raise ContractError("claim_shadow_unaccounted_readings")

    prior_copy = deepcopy(prior)
    held_decisions = [decision for decision in normalized if decision["action"] in ("conflict", "defer")]
    claims = [deepcopy(_append_provenance(known[decision["claim_id"]], decision))
              if decision["action"] in ("corroborate", "historical") else deepcopy(known[decision["claim_id"]])
              for decision in normalized]
    held_additions, accepted = [], []
    for row in new_rows:
        blocked_by = _disputed_addition(row, held_decisions, anchors)
        if blocked_by:
            held_additions.append({"addition": deepcopy(row), "blocked_by": blocked_by})
            continue
        claims.append({**deepcopy(row), "provenance": [_provenance_event("addition", row)]})
        accepted.append(row["id"])
    return ClaimShadowResult(actual_digest, prior_copy, claims, deepcopy(decisions), deepcopy(additions), deepcopy(normalized), accepted,
        deepcopy(held_decisions), held_additions,
        [{"reading_id": row["key"], "evidence": deepcopy(row["evidence"])} for row in selected_readings])


def _edges(row):
    links, requires = row.get("links", []), row.get("requires", [])
    if (not isinstance(links, list) or any(not isinstance(link, dict) or not _identifier(link.get("target")) for link in links) or
            not isinstance(requires, list) or any(not _identifier(key) for key in requires)):
        raise ContractError("claim_shadow_invalid_retrieval_edges")
    return {link["target"] for link in links} | set(requires)


def _terms(row):
    text = " ".join(str(row.get(field, "")) for field in ("title", "statement", "description"))
    return set(re.findall(r"[^\W\d_]{4,}", text.casefold()))


@dataclass(frozen=True)
class ClaimContextSelection:
    directory: list
    selected_ids: list
    details: list
    unavailable_prior_reading_ids: list


def select_claim_context(prior, readings, detailed_reading_ids, *, score_levels=10):
    """Select prior detail using exact reading/graph cues and lexical retrieval.

    The directory always exposes every prior identity, statement and status.
    Detail selection is a deterministic navigation aid, not proof of semantic
    completeness. Prior rows with unavailable historic readings remain visible.
    """
    known = _prior_inventory(prior)
    reading_map, _ = _reading_inventory(readings)
    if (not _identifiers(detailed_reading_ids) or set(detailed_reading_ids) - reading_map.keys() or
            type(score_levels) is not int or score_levels < 1):
        raise ContractError("claim_shadow_invalid_retrieval_scope")
    lookup = {row["key"]: row for row in readings}
    seeds = set(detailed_reading_ids)
    detailed = [lookup[key] for key in detailed_reading_ids]
    support = {anchor.get("support_id") for row in detailed for anchor in row["evidence"] if anchor.get("support_id")}
    near = seeds.union(*(_edges(row) for row in detailed))
    for row in readings:
        if _edges(row) & seeds or any(anchor.get("support_id") in support for anchor in row["evidence"]):
            near.add(row["key"])

    adjacency, postings = defaultdict(set), defaultdict(set)
    fixed, features, unavailable = set(), {}, set()
    titles = {str(row.get("title", "")).casefold() for row in detailed} - {""}
    for key, row in known.items():
        for target in _edges(row) & known.keys():
            adjacency[key].add(target)
            adjacency[target].add(key)
        if key in near or set(row["reading_ids"]) & near or str(row.get("title", row["statement"])).casefold() in titles:
            fixed.add(key)
        features[key] = _terms(row)
        for reading_id in row["reading_ids"]:
            if reading_id in lookup:
                features[key].update(_terms(lookup[reading_id]))
            else:
                unavailable.add(reading_id)
        for term in features[key]:
            postings[term].add(key)
    weights = {term: math.log((len(known) + 1) / (len(ids) + 1)) ** 2 for term, ids in postings.items()}
    norm = {key: max(.01, math.fsum(weights[term] for term in sorted(words)) ** .6) for key, words in features.items()}
    for row in detailed:
        words = _terms(row)
        pool = set().union(*(postings.get(term, set()) for term in words))
        scores = {key: math.fsum(weights[term] for term in sorted(words & features[key])) / norm[key] for key in pool}
        levels = sorted({score for score in scores.values() if score > 0}, reverse=True)[:score_levels]
        fixed.update(key for key, score in scores.items() if score in levels)
    selected = fixed.union(*(adjacency[key] for key in fixed))
    ids = [key for key in known if key in selected]
    directory = [{"id": row["id"], "statement": row["statement"], "status": row["status"],
                  "detail_selected": row["id"] in selected} for row in prior]
    return ClaimContextSelection(directory, ids, [deepcopy(known[key]) for key in ids], sorted(unavailable))
