"""Read-only author review projection for retained direct interpretation findings."""
from collections import defaultdict
from hashlib import sha256
from uuid import uuid5

from cgs.api import resource_unavailable
from .access import session_for
from .contracts import ContractError
from .direct_pipeline import assembly_result
from .models import AuthoringRun
from .services import conflict


REASONS = {
    "order_questions": "An open source question may qualify this proposed ordering.",
    "order_domains": "The time domain of this proposed ordering remains unknown.",
    "uncovered_ranges": "This original source range is not covered by exact first-pass citations.",
    "audit_notices": "The independent source audit reported these limitations.",
}


def issue_meaning(issue):
    """Keep semantic reasons and typed distinctions explicit without exposing raw handles."""
    category = issue["category"]
    observation, risk = issue.get("observation"), issue.get("risk")
    observation = observation if isinstance(observation, dict) else {}
    risk = risk if isinstance(risk, dict) else {}
    reason = issue.get("reason") or risk.get("reason") or observation.get("reason") or REASONS.get(category, "Review this retained interpretation finding.")
    return {"category": category, "reason": reason, "subtype": risk.get("category") or observation.get("category"),
            "relation": (issue.get("link") or {}).get("relation") or observation.get("relation"),
            "qualifier": (issue.get("link") or {}).get("qualifier"),
            "limits": issue.get("limits", []), "unresolved": issue.get("unresolved", [])}


def direct_review(owner, session_id, run_id):
    session = session_for(owner, session_id, capability={"read_source"})
    run = session.runs.filter(pk=run_id).first()
    if not run or "direct_draft_pipeline" not in run.report:
        raise resource_unavailable()
    held_responses = []
    for region in run.regions.filter(completed_at__isnull=True, result__status="held_for_repair").order_by("ordinal"):
        if str(region.source_id) not in run.source_ids:
            raise conflict("A held response no longer matches its permitted source.")
        raw = region.result.get("raw_response")
        if not isinstance(raw, str) or sha256(raw.encode("utf-8")).hexdigest() != region.result.get("response_digest"):
            raise conflict("A held response no longer matches its recorded version.")
        held_responses.append({"ordinal": region.ordinal, "stage": region.stage, "reason": region.result["reason"],
                               "raw_response": raw, "response_digest": region.result["response_digest"],
                               "source_id": str(region.source_id), "source_session_id": str(session.pk),
                               "start": region.start, "end": region.end, "output_tokens": region.result["output_tokens"]})
    if "direct_inventory" not in run.report:
        return {"issue_count": 0, "issues": [], "inventory_digest": None, "held_responses": held_responses}
    try:
        inventory = assembly_result(run)
    except ContractError:
        raise conflict("The retained interpretation inventory no longer matches its recorded version.") from None
    readings = {row["key"]: row for row in inventory["readings"]}
    anchors = {anchor["id"]: anchor for row in readings.values() for anchor in row["evidence"]
               if anchor["source_id"] in run.source_ids}
    for region in run.regions.filter(stage="recheck", completed_at__isnull=False):
        for reading in region.result["readings"]:
            anchors.update({anchor["id"]: anchor for anchor in reading["evidence"] if anchor["source_id"] in run.source_ids})
    # Associate findings by actual final candidate identity or exact final
    # reading provenance, including when a former provisional key was merged.
    current = {str(row["record_id"]): {"id": str(row["id"]), "title": row["payload__title"], "kind": row["kind"]}
               for row in run.proposals.values("id", "record_id", "payload__title", "kind")}
    final = run.regions.filter(stage__in=("synthesize", "reconcile"), completed_at__isnull=False).order_by("-ordinal").first()
    checkpoint = (final.result or {}).get("candidate_checkpoint", {}) if final else {}
    candidates, by_reading = {}, defaultdict(list)
    for record in checkpoint.get("records", []):
        identity = record["target"] if record["operation"] == "update" else str(uuid5(run.id, "record:" + record["key"]))
        if identity in current:
            candidates[record["key"]] = current[identity]
            for key in record["reading_ids"]:
                by_reading[key].append(current[identity])
    result = []
    issues = list(inventory["issues"])
    for held in run.report.get("direct_merge_held", []):
        support = [anchors[key] for key in held.get("evidence_ids", []) if key in anchors]
        # Global feedback can refer to newly reread evidence outside the original
        # inventory. The held operation remains visible even if its exact
        # supporting passage is supplied by that later review.
        if support:
            first = support[0]
            issues.append({**held, "source_id": first["source_id"], "window": [first["start"], first["end"]],
                           "evidence_ids": [anchor["id"] for anchor in support],
                           "reason": "A proposed global identity operation was held for individual review.",
                           "limits": held.get("reasons", [])})
        else:
            issues.append({**held, "source_id": None, "window": [None, None], "evidence_ids": [],
                           "reason": "A proposed global operation remains held; no exact original inventory anchor could be resolved.",
                           "limits": held.get("reasons", [])})
    for issue in issues:
        source = issue.get("source_id")
        if (source not in run.source_ids and not (source is None and issue["category"] == "global_merge_hold")
                or any(key not in anchors for key in issue.get("evidence_ids", []))):
            raise conflict("A retained review finding does not match its permitted source evidence.")
        related = {}
        for key in issue.get("candidate_ids", []):
            if key in candidates:
                proposal = candidates[key]
                related[proposal["id"]] = proposal
        for key in issue.get("reading_ids", []):
            for proposal in by_reading.get(key, []):
                related[proposal["id"]] = proposal
        span = issue["observation"] if issue["category"] == "uncovered_ranges" else issue["window"]
        result.append({**issue_meaning(issue), "source_id": source, "source_session_id": str(session.pk),
                       "start": span[0], "end": span[1],
                       "evidence": [anchors[key] for key in issue.get("evidence_ids", [])],
                       "proposals": list(related.values())})
    return {"issue_count": len(result), "issues": result, "inventory_digest": run.report["direct_inventory"]["digest"],
            "held_responses": held_responses}
