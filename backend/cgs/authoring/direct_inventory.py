"""Build a provisional, source-grounded candidate directory for global review."""
from copy import deepcopy
from hashlib import sha256

from .contracts import (
    ContractError, PARTITION_SYNTHESIS_V5, SYNTH_RECORD, canonical, content_from, record_evidence_ids,
    validate, validate_graph,
)
from .direct_audit import INSTRUCTIONS, VERSION, audit_result_digest
from .direct_staging import verify_staged_window
from .graph_repair_queue import build_graph_repair_queue


def _require(condition, code="direct_inventory_invalid_alignment"):
    if not condition:
        raise ContractError(code)


def _digest(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def _indexed(rows, id_field, identities):
    _require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows))
    result = {row.get(id_field): row for row in rows}
    _require(len(result) == len(rows) and result.keys() == identities)
    return result


def _validate_alignment(packet, audit, alignment, *, expected_packet_digest,
                        expected_audit_digest, expected_request_key, draft_region, audit_region):
    _require(verify_staged_window(packet) == expected_packet_digest
             and audit_result_digest(audit) == expected_audit_digest,
             "direct_inventory_stale_basis")
    basis = alignment.get("basis", {})
    _require(alignment.get("schema") == VERSION and alignment.get("status") == "held"
             and alignment.get("requires_author_review") is True
             and alignment.get("requires_semantic_verification") is True
             and expected_request_key == alignment.get("request_key") == _digest([VERSION, INSTRUCTIONS, basis])
             and basis.get("packet_digest") == expected_packet_digest
             and basis.get("audit_digest") == expected_audit_digest
             and alignment.get("packet", packet) == packet and alignment.get("audit", audit) == audit,
             "direct_inventory_stale_basis")
    source_basis = packet["basis"]
    region = basis.get("region", {})
    _require(type(draft_region) is int and type(audit_region) is int
             and 0 <= draft_region < audit_region
             and alignment.get("draft_ordinal", draft_region) == draft_region
             and alignment.get("audit_ordinal", audit_region) == audit_region
             and region.get("ordinal") == audit_region and region.get("stage") == "audit"
             and all(region.get(field) == source_basis[field]
                     for field in ("source_id", "source_digest", "window")),
             "direct_inventory_stale_region")
    receipt = alignment.get("receipt", {})
    _require(receipt.get("status") == "completed" and type(receipt.get("output_tokens")) is int
             and type(receipt.get("output_cap")) is int
             and 0 < receipt["output_tokens"] <= receipt["output_cap"] == basis.get("output_cap"))
    drafts, audits = packet["drafts"], {row["key"]: row for row in audit["readings"]}
    _require(basis.get("draft_ids") == list(drafts) and basis.get("audit_ids") == list(audits)
             and len(audits) == len(audit["readings"]))
    dd = _indexed(alignment.get("draft_decisions"), "draft_id", drafts.keys())
    ad = _indexed(alignment.get("audit_decisions"), "audit_id", audits.keys())
    evidence = {identity: set(row["evidence_ids"]) for identity, row in drafts.items()}
    audit_evidence = {identity: {anchor["id"] for anchor in row["evidence"]} for identity, row in audits.items()}
    _require(set(basis.get("citation_ids", [])) == set().union(*evidence.values(), *audit_evidence.values(),
             *(set(row["evidence_ids"]) for field in ("open", "residual", "holds") for row in packet[field])))

    def grounded(left, right, refs):
        supports = [evidence[key] for key in left] + [audit_evidence[key] for key in right]
        return bool(supports and refs) and refs <= set.union(*supports) and all(refs & keys for keys in supports)

    def refs(row, key, allowed):
        values = row.get(key)
        _require(isinstance(values, list) and all(isinstance(value, str) for value in values)
                 and len(set(values)) == len(values) and set(values) <= allowed)
        return set(values)

    relations, needed = [], set()
    for own, other, is_audit in ((dd, ad, False), (ad, dd, True)):
        pairs = set()
        for identity, row in own.items():
            other_ids = refs(row, "draft_ids" if is_audit else "audit_ids", other.keys())
            anchors = refs(row, "evidence_ids", set(basis["citation_ids"]))
            action = row.get("action")
            _require(action in ("matched", "qualified", "conflict", "open", "add")
                     and (action != "add" or is_audit and not other_ids)
                     and (action in ("open", "add") or bool(other_ids))
                     and isinstance(row.get("reason"), str) and bool(row["reason"].strip()))
            left, right = (other_ids, {identity}) if is_audit else ({identity}, other_ids)
            _require(grounded(left, right, anchors))
            pairs.update((d, a, action) for d in left for a in right)
            if action != "matched":
                needed.update((d, a) for d in left or {None} for a in right or {None})
        relations.append(pairs)
    _require(relations[0] == relations[1])
    covered = set()
    risks = alignment.get("risks")
    _require(isinstance(risks, list))
    for risk in risks:
        left = refs(risk, "draft_ids", dd.keys())
        right = refs(risk, "audit_ids", ad.keys())
        anchors = refs(risk, "evidence_ids", set(basis["citation_ids"]))
        _require(risk.get("category") in ("identity", "conflict", "order", "omission", "scope", "polarity", "holder", "qualification")
                 and isinstance(risk.get("reason"), str) and bool(risk["reason"].strip())
                 and grounded(left, right, anchors))
        covered.update((d, a) for d in left or {None} for a in right or {None})
    _require(needed <= covered)
    return drafts, audits, dd, ad


def _compatible_match(draft, audit):
    """Prevent even a reciprocal match from joining incompatible typed meanings."""
    if draft["kind"] != audit["kind"]:
        return False
    payload, observed = draft["payload"], content_from(audit)
    facets = ("title", "description", "commitment", "holder", "basis", "qualifiers", "classifications",
              "attributes", "time", "alternatives")
    return all(payload[field] == observed[field] for field in facets)


def build_direct_inventory(packet, audit, alignment, *, expected_packet_digest, expected_audit_digest,
                           expected_request_key, draft_region, audit_region):
    """Retain both reader inventories, held decisions and a deterministic create projection.

    The caller must provide independently verified decoded receipts and enforce
    access and source-version checks. The result has no save or approval authority.
    """
    drafts, audits, dd, ad = _validate_alignment(
        packet, audit, alignment, expected_packet_digest=expected_packet_digest,
        expected_audit_digest=expected_audit_digest, expected_request_key=expected_request_key,
        draft_region=draft_region, audit_region=audit_region)
    source_basis = packet["basis"]
    direct_keys = {identity: _digest(["direct-reading", identity]) for identity in drafts}
    audit_keys = {identity: _digest(["audit-reading", source_basis["source_id"], source_basis["source_digest"],
                                    source_basis["window"], identity]) for identity in audits}
    candidate_keys = {identity: _digest(["direct-candidate", identity]) for identity in drafts}
    audit_candidates, exact_matches, ambiguous = {}, {}, set()
    issues, dispositions, readings = [], [], []
    for identity, row in audits.items():
        decision = ad[identity]
        matches = decision["draft_ids"]
        if (decision["action"] == "matched" and len(matches) == 1
                and dd[matches[0]]["audit_ids"] == [identity]
                and _compatible_match(drafts[matches[0]], row)):
            exact_matches[identity] = matches[0]
            audit_candidates[identity] = candidate_keys[matches[0]]
        else:
            audit_candidates[identity] = _digest(["audit-candidate", audit_keys[identity]])
            if decision["action"] == "matched":
                ambiguous.add(identity)
                issues.append({"category": "ambiguous_match", "audit_id": identity,
                               "decision": decision, "reading_ids": [audit_keys[identity], *[direct_keys[key] for key in matches]],
                               "candidate_ids": [audit_candidates[identity], *[candidate_keys[key] for key in matches]],
                               "evidence_ids": decision["evidence_ids"]})

    def grounded_reading(row, key, stage, region, anchors, directory):
        payload = content_from(row)
        payload["links"] = [{**link, "target": directory[link["target"]]} for link in payload["links"]]
        return {"key": key, "kind": row["kind"], **payload, "evidence": anchors,
                "reading_stage": stage, "source_region": region, "legacy_polarity": False,
                "prior_recheck": None}

    for identity, row in drafts.items():
        # Digest metadata stays in the exact packet. Normalize shared anchors to
        # the ordinary grounded schema, so either reader yields the same anchor.
        anchors = [{key: value for key, value in packet["evidence"][ref].items()
                    if key not in ("quote_digest", "source_digest")} for ref in row["evidence_ids"]]
        readings.append(grounded_reading({"kind": row["kind"], **row["payload"]}, direct_keys[identity],
                                         "direct_draft", audit_region, anchors, direct_keys))
        dispositions.append({"reading_id": direct_keys[identity], "candidate_id": candidate_keys[identity],
                             "source_id": identity, "decision": dd[identity], "action": "retained",
                             "draft_region": draft_region, "polarity": row["polarity"], "frame": row["frame"],
                             "field_evidence": row["field_evidence"]})
    for identity, row in audits.items():
        readings.append(grounded_reading(row, audit_keys[identity], "audit", audit_region, row["evidence"], audit_keys))
        dispositions.append({"reading_id": audit_keys[identity], "candidate_id": audit_candidates[identity],
                             "source_id": identity, "decision": ad[identity],
                             "action": "matched_support" if identity in exact_matches else "retained_separately"})

    reading_map = {row["key"]: {anchor["id"] for anchor in row["evidence"]} for row in readings}
    records, audit_link_origins = {}, {}

    def create(key, kind, payload, support, directory):
        payload = deepcopy(payload)
        payload["links"] = [{**link, "target": directory[link["target"]]} for link in payload["links"]]
        record = {"key": key, "kind": kind, **payload, "reading_ids": support,
                  "evidence_ids": [], "operation": "create", "target": "", "group": "",
                  "requires": [], "canonical_ref": ""}
        record["evidence_ids"] = record_evidence_ids(record, reading_map, "direct_inventory_missing_evidence")
        validate(SYNTH_RECORD, record)
        records[key] = record

    for identity, row in drafts.items():
        support = [direct_keys[identity]] + [audit_keys[key] for key, draft in exact_matches.items() if draft == identity]
        create(candidate_keys[identity], row["kind"], row["payload"], support, candidate_keys)

    def held_link(identity, index, link, reason):
        row = audits[identity]
        issues.append({"category": "unresolved_link", "reason": reason, "audit_id": identity,
                       "link_index": index, "link": link, "candidate_id": audit_candidates[identity],
                       "candidate_ids": list(dict.fromkeys([audit_candidates[identity], audit_candidates[link["target"]]])),
                       "reading_ids": list(dict.fromkeys([audit_keys[identity], audit_keys[link["target"]]])),
                       "evidence_ids": [anchor["id"] for anchor in row["evidence"]]})

    for identity, row in audits.items():
        owner = audit_candidates[identity]
        if identity not in exact_matches:
            create(owner, row["kind"], {**content_from(row), "links": []},
                   [audit_keys[identity]], audit_candidates)
        for index, link in enumerate(row["links"]):
            target = link["target"]
            mapped = {**link, "target": audit_candidates[target]}
            if identity in ambiguous or target in ambiguous:
                held_link(identity, index, link, "ambiguous_identity")
            elif identity in exact_matches:
                if mapped not in records[owner]["links"]:
                    held_link(identity, index, link, "unmatched_audit_relationship")
            else:
                audit_link_origins[(owner, len(records[owner]["links"]))] = (identity, index, link)
                records[owner]["links"].append(mapped)

    def graph():
        return {key: (row["kind"], content_from(row)) for key, row in records.items()}

    try:
        validate_graph(graph())
    except ContractError:
        queue = build_graph_repair_queue(list(records.values()), [])
        # Direct graph was validated independently. Only audit additions may be
        # withdrawn from the provisional projection, and each remains a hold.
        implicated = {(row["owner_id"], row["link_index"]) for row in queue["link_findings"]}
        if queue["issue"] or implicated - audit_link_origins.keys():
            implicated = set(audit_link_origins)
        for owner in records:
            for index in reversed(range(len(records[owner]["links"]))):
                if (owner, index) in implicated:
                    identity, original_index, link = audit_link_origins[(owner, index)]
                    held_link(identity, original_index, link, "graph_review_required")
                    del records[owner]["links"][index]
        validate_graph(graph())

    for record in records.values():
        validate(SYNTH_RECORD, record)
    for field in ("open", "residual", "holds"):
        for row in packet[field]:
            owner = row["owner"]
            reading_ids = [direct_keys[owner]] if owner else []
            candidates = [candidate_keys[owner]] if owner else []
            refs = set(row["evidence_ids"])
            already_question = (owner and drafts[owner]["kind"] == "question"
                                and drafts[owner]["payload"]["commitment"] == "open"
                                and refs <= reading_map[direct_keys[owner]])
            open_question = field == "open" and row["category"] in ("edge", "identity") and not already_question
            missing_evidence = refs - set().union(*reading_map.values())
            if open_question or missing_evidence:
                is_identity = row["category"] == "identity"
                kind = "question" if open_question else "note"
                reading_key = _digest(["direct-open-reading", row["id"]])
                candidate_key = _digest(["direct-open-candidate", row["id"]])
                title = ("Unresolved identity" if is_identity else "Unresolved relationship") if open_question else "Retained source observation"
                payload = {"title": title,
                           "description": row["reason"], "commitment": "open", "holder": "", "basis": "unknown",
                           "confidence": "unknown", "qualifiers": [], "classifications": [], "attributes": [],
                           "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None},
                           "links": [], "alternatives": [], "reason": ""}
                anchors = [{key: value for key, value in packet["evidence"][ref].items()
                            if key not in ("quote_digest", "source_digest")} for ref in row["evidence_ids"]]
                readings.append(grounded_reading({"kind": kind, **payload}, reading_key,
                                                 "direct_draft", audit_region, anchors, {}))
                reading_map[reading_key] = set(row["evidence_ids"])
                create(candidate_key, kind, payload, [reading_key], {})
                dispositions.append({"reading_id": reading_key, "candidate_id": candidate_key,
                                     "source_id": row["id"], "action": "retained_open_observation",
                                     "draft_region": draft_region, "decision": deepcopy(row)})
                reading_ids.append(reading_key)
                candidates.append(candidate_key)
            issues.append({"category": field, "observation": row, "reading_ids": reading_ids,
                           "candidate_ids": candidates, "evidence_ids": row["evidence_ids"]})
    issues.extend({"category": "uncovered_ranges", "observation": row} for row in packet["uncovered_ranges"])
    questions = {row["id"]: row for row in packet["open"]}
    for field in ("order_questions", "order_domains"):
        for row in packet[field]:
            draft = drafts[row["owner"]]
            refs = set(draft["field_evidence"][f'payload.links.{row["link_index"]}'])
            if row.get("question") in questions:
                refs.update(questions[row["question"]]["evidence_ids"])
            issues.append({"category": field, "observation": row,
                           "link": draft["payload"]["links"][row["link_index"]],
                           "reading_ids": [direct_keys[row["owner"]], direct_keys[row["target"]]],
                           "candidate_ids": [candidate_keys[row["owner"]], candidate_keys[row["target"]]],
                           "evidence_ids": sorted(refs)})
    for row in alignment["risks"]:
        issues.append({"category": "audit_risk", "risk": row,
                       "reading_ids": [direct_keys[key] for key in row["draft_ids"]] +
                                      [audit_keys[key] for key in row["audit_ids"]],
                       "candidate_ids": list(dict.fromkeys([candidate_keys[key] for key in row["draft_ids"]] +
                                                           [audit_candidates[key] for key in row["audit_ids"]])),
                       "evidence_ids": row["evidence_ids"]})
    if alignment.get("audit_graph_issue"):
        issues.append({"category": "audit_graph_issue", "reason": alignment["audit_graph_issue"]})
    issues.append({"category": "audit_notices", "coverage": audit["coverage"],
                   "limits": audit["limits"], "unresolved": audit["unresolved"]})
    # Keep bounded plain-text notices in the existing global interface and
    # full structured holds in the review receipt, without dropping any issue.
    part = {"records": list(records.values()), "feedback": [], "limitations": list(audit["limits"]),
            "unresolved": list(audit["unresolved"]) + [
                "Direct reader and independent audit remain provisional. Review the retained alignment, "
                "open observations, field evidence, and unresolved relationships before author decisions."],
            "confirmations": [], "augmentations": [], "revisions": [], "context_requests": []}
    validate(PARTITION_SYNTHESIS_V5, part)
    return deepcopy({"status": "provisional", "requires_global_reconciliation": True,
                     "readings": readings, "part": part, "issues": issues, "dispositions": dispositions,
                     "basis": alignment["basis"], "packet": packet, "audit": audit, "alignment": alignment})
