"""Bounded experimental worker path for direct drafts, independent audit and global assembly.

Public admission requires explicit experimental consent and a cumulative budget.
Completed source operations remain provisional. Only ordinary grounded global
reconciliation can produce reviewable authoring proposals.
"""
from hashlib import sha256
from copy import deepcopy
import os

from django.db import transaction
from django.utils import timezone

from . import provider
from .claim_shadow import claim_basis_digest
from .contracts import ContractError, fold_partition_records, region_spans
from .direct_audit import audit_result_digest, decode_audit_comparison, prepare_audit_comparison
from .direct_window_transport import decode_direct_window, prepare_direct_window
from .inference_budget import (BUDGET_REVIEW_REQUIRED, budget_pause_required, preflight_initial_request,
                               valid_output_limit)
from .models import AuthoringRegion
from .pause_control import settle_pause_request


PLAN_KEY = "direct_draft_pipeline"
STAGES = ("direct_draft", "audit", "direct_alignment")
ASSEMBLY_STAGE = "direct_assembly"
GLOBAL_REVIEW_REQUIRED = "direct_global_review_required"
WINDOW_CHARS = 1024
WINDOW_OVERLAP = 128


def _require(condition, code):
    if not condition:
        raise ContractError(code)


def enabled():
    return os.environ.get("CGS_AUTHORING_DIRECT_DRAFT_ENABLED") == "1"


def compact_enabled():
    return enabled() and os.environ.get("CGS_AUTHORING_DIRECT_COMPACT_ENABLED") == "1"


def can_resume(run):
    plan = run.report.get(PLAN_KEY, {})
    if plan.get("admission") == "public":
        if not enabled() or (plan.get("protocol") == "compact" and not compact_enabled()):
            return False
    pending = run.regions.filter(completed_at__isnull=True)
    return (pending.exists() and not pending.filter(attempts__gt=0).exists()
            and not pending.exclude(result__isnull=True).exists()
            and not run.regions.filter(stage="audit", completed_at__isnull=False,
                                       result__has_key="quote_recovery").exists()
            and run.error_code != "direct_audit_review_required")


def config(run):
    plan = run.report.get(PLAN_KEY)
    _require(isinstance(plan, dict) and plan.get("version") == 1 and run.budget_id is not None,
             "direct_pipeline_not_admitted")
    caps = plan.get("output_caps")
    _require(isinstance(caps, dict) and set(caps) == set(STAGES)
             and all(valid_output_limit(value) for value in caps.values()), "direct_pipeline_invalid_caps")
    _require(plan.get("admission") in ("internal", "public"), "direct_pipeline_not_admitted")
    protocol = plan.get("protocol", "standard")
    _require(protocol in ("standard", "compact") and run.report.get("synthesis_transport", "standard") ==
             ("packed" if protocol == "compact" else "standard"), "direct_pipeline_invalid_transport")
    if protocol == "compact":
        audit_version = plan.get("audit_wire_version", 1)
        _require(type(audit_version) is int and audit_version in (1, 2), "direct_pipeline_invalid_audit_version")
    if plan["admission"] == "public":
        if not enabled() or (protocol == "compact" and not compact_enabled()):
            raise provider.ProviderError("direct_strategy_disabled")
    return plan


def plan_regions(run, sources, *, window_chars=WINDOW_CHARS, overlap=WINDOW_OVERLAP, output_caps=None, assemble_global=True,
                 public_enabled=False):
    """Create only the independent window operations, under the authorized run lock.

    The caller must have validated permissions and pinned the selected sources.
    """
    caps = output_caps if output_caps is not None else {"direct_draft": 3072, "audit": 4096, "direct_alignment": 3072}
    transport = run.report.get("synthesis_transport", "standard")
    sources = list(sources)
    _require(run.state == "queued" and run.budget_id is not None and run.report.get("synthesis_contract") == 5
             and not run.regions.exists() and type(assemble_global) is bool and type(public_enabled) is bool
             and (not public_enabled or enabled()) and isinstance(caps, dict) and set(caps) == set(STAGES)
             and transport in ("standard", "packed") and (not public_enabled or transport != "packed" or compact_enabled())
             and all(valid_output_limit(value) for value in caps.values())
             and type(window_chars) is int and type(overlap) is int and 0 <= overlap < window_chars <= 12000
             and len(sources) == len(run.source_ids) and {str(source.pk) for source in sources} == set(run.source_ids)
             and all(source.session_id == run.session_id for source in sources), "direct_pipeline_invalid_plan")
    run.report[PLAN_KEY] = {"version": 1, "phase": "windows", "assemble_global": assemble_global,
                           "admission": "public" if public_enabled else "internal",
                           "protocol": "compact" if transport == "packed" else "standard",
                           "window_chars": window_chars, "overlap": overlap,
                           "output_caps": dict(caps)}
    if transport == "packed":
        run.report[PLAN_KEY]["audit_wire_version"] = 2
    regions = []
    for source in sources:
        for start, end in region_spans(source.text, size=window_chars, overlap=overlap):
            for stage in STAGES:
                regions.append(AuthoringRegion(run=run, ordinal=len(regions), source=source,
                                                start=start, end=end, stage=stage))
    _require(bool(regions), "direct_pipeline_empty_plan")
    if assemble_global:
        regions.append(AuthoringRegion(run=run, ordinal=len(regions), stage=ASSEMBLY_STAGE))
    AuthoringRegion.objects.bulk_create(regions)
    run.save(update_fields=["report", "updated_at"])
    preflight_initial_request(run, output_limit_tokens=caps["direct_draft"])


def output_cap(run, region):
    plan = config(run)
    _require(region.stage in STAGES and str(region.run_id) == str(run.pk)
             and str(region.source_id) in run.source_ids, "direct_pipeline_wrong_region")
    return plan["output_caps"][region.stage]


def _predecessors(run, region):
    prior = list(run.regions.filter(source_id=region.source_id, start=region.start, end=region.end,
                                   stage__in=("direct_draft", "audit"), completed_at__isnull=False,
                                   ordinal__lt=region.ordinal).order_by("ordinal"))
    _require(len(prior) == 2 and [row.stage for row in prior] == ["direct_draft", "audit"],
             "direct_pipeline_missing_basis")
    for row in prior:
        _require(isinstance(row.result, dict) and isinstance(row.result.get("direct_raw_response"), str)
                 and sha256(row.result["direct_raw_response"].encode("utf-8")).hexdigest()
                     == row.result.get("direct_receipt", {}).get("response_digest"),
                 "direct_pipeline_changed_receipt")
    return prior


def _grounded_audit(region):
    return {key: value for key, value in region.result.items() if key not in ("direct_receipt", "direct_raw_response")}


def request_for_stage(run, region):
    limit = output_cap(run, region)
    plan = config(run)
    compact = plan.get("protocol") == "compact"
    if region.stage == "direct_draft":
        return prepare_direct_window(region.source, region.start, region.end, permitted_source_ids=run.source_ids,
                                     model=run.model, output_cap=limit)
    if region.stage == "audit" and compact:
        from .direct_audit_transport import prepare_independent_audit
        return prepare_independent_audit(region, permitted_source_ids=run.source_ids, model=run.model, output_cap=limit,
                                         wire_version=plan.get("audit_wire_version", 1))
    _require(region.stage == "direct_alignment", "direct_pipeline_wrong_stage")
    draft, audit = _predecessors(run, region)
    _require(isinstance(draft.result, dict) and isinstance(audit.result, dict)
             and "direct_packet" in draft.result and "direct_receipt" in audit.result, "direct_pipeline_missing_receipt")
    packet = draft.result["direct_packet"]
    grounded = _grounded_audit(audit)
    _require("quote_recovery" not in grounded, "direct_audit_review_required")
    prepare = prepare_audit_comparison
    if compact:
        from .direct_audit_transport import decode_independent_audit, prepare_independent_audit
        from .direct_alignment_transport import prepare_alignment_transport
        audit_cap = output_cap(run, audit)
        audit_request = prepare_independent_audit(audit, permitted_source_ids=run.source_ids,
                                                 model=run.model, output_cap=audit_cap,
                                                 wire_version=plan.get("audit_wire_version", 1))
        receipt = audit.result["direct_receipt"]
        _require(receipt.get("request_key") == audit_request["key"], "direct_pipeline_changed_audit_request")
        checked = decode_independent_audit(audit_request, audit, audit.result["direct_raw_response"],
            permitted_source_ids=run.source_ids, model=run.model, output_cap=audit_cap,
            status=receipt["status"], output_tokens=receipt["output_tokens"], read_basis=run.report.get("read_basis"))
        _require(checked == grounded, "direct_pipeline_changed_audit")
        prepare = prepare_alignment_transport
    return prepare(packet, region.source, audit, grounded,
        expected_packet_digest=packet["packet_digest"], expected_audit_digest=audit_result_digest(grounded),
        permitted_source_ids=run.source_ids, audit_receipt=audit.result["direct_receipt"],
        model=run.model, output_cap=limit)


def decode_alignment(run, request, raw, actual, *, packet_digest, audit_digest):
    compact = config(run).get("protocol") == "compact"
    decode = decode_audit_comparison
    if compact:
        from .direct_alignment_transport import decode_alignment_transport
        decode = decode_alignment_transport
    aligned = decode(request, raw, status="completed", output_tokens=actual,
                     expected_packet_digest=packet_digest, expected_audit_digest=audit_digest,
                     expected_request_key=request["key"])
    if compact:
        # The ordinary inventory validator uses the normalized legacy contract.
        # Pin both identities so the validation copy cannot masquerade as the
        # actual provider receipt; assembly repeats the compact decoder first.
        transport = aligned["transport"]
        transport["request_key"] = aligned["request_key"]
        transport["response_digest"] = aligned["response_digest"]
        aligned["request_key"] = transport["legacy_request_key"]
        aligned["response_digest"] = transport["legacy_response_digest"]
    return aligned


def decode_stage(run, region, raw, usage, request, ground_source):
    limit = output_cap(run, region)
    plan = config(run)
    compact = plan.get("protocol") == "compact"
    actual = usage.get("output_tokens")
    _require(type(actual) is int and 0 < actual <= limit, "direct_pipeline_incomplete_receipt")
    receipt = {"status": "completed", "output_tokens": actual, "output_cap": limit,
               "response_digest": sha256(raw.encode("utf-8")).hexdigest()}
    if region.stage == "direct_draft":
        packet = decode_direct_window(request, region.source, raw, permitted_source_ids=run.source_ids,
                                      status="completed", output_tokens=actual)
        return {"direct_packet": packet, "direct_receipt": receipt, "direct_raw_response": raw}
    if region.stage == "audit":
        if compact:
            from .direct_audit_transport import decode_independent_audit
            _require(request["basis"].get("wire_version", 1) == plan.get("audit_wire_version", 1),
                     "direct_pipeline_changed_audit_request")
            grounded = decode_independent_audit(request, region, raw, permitted_source_ids=run.source_ids,
                         model=run.model, output_cap=limit, status="completed", output_tokens=actual,
                         read_basis=run.report.get("read_basis"))
            receipt["request_key"] = request["key"]
        else:
            grounded = ground_source(run, region, raw)
        return {**grounded, "direct_receipt": receipt, "direct_raw_response": raw}
    draft, audit = _predecessors(run, region)
    aligned = decode_alignment(run, request, raw, actual,
        packet_digest=draft.result["direct_packet"]["packet_digest"],
        audit_digest=audit_result_digest(_grounded_audit(audit)))
    # Both immutable inventories already live in their own completed regions.
    # Keep the exact digests and ordinals rather than storing copies for every comparison.
    aligned.pop("packet")
    aligned.pop("audit")
    aligned["draft_ordinal"], aligned["audit_ordinal"] = draft.ordinal, audit.ordinal
    return {"direct_alignment": aligned, "direct_receipt": receipt, "direct_raw_response": raw}


def hold_response(run_id, generation, region, raw, usage, code, lock_current):
    """Keep rejected complete responses available for bounded repair, with no redispatch."""
    with transaction.atomic():
        run = lock_current(run_id, generation)
        current = run.regions.select_for_update().get(pk=region.pk)
        if current.completed_at is not None or current.result is not None:
            raise provider.ProviderError("attempt_superseded")
        current.result = {"status": "held_for_repair", "reason": code, "raw_response": raw,
                          "response_digest": sha256(raw.encode("utf-8")).hexdigest(),
                          "output_tokens": usage.get("output_tokens"), "output_cap": output_cap(run, current)}
        current.save(update_fields=["result"])


def save_result(run_id, generation, region, result, usage, lock_current):
    with transaction.atomic():
        run = lock_current(run_id, generation)
        current = run.regions.select_for_update().get(pk=region.pk)
        if current.completed_at is not None:
            raise provider.ProviderError("attempt_superseded")
        current.result, current.completed_at = result, timezone.now()
        usage = {**usage, "completed_provider_attempts": 1}
        current.usage = {key: current.usage.get(key, 0) + usage.get(key, 0) for key in set(current.usage) | set(usage)}
        current.save(update_fields=["result", "completed_at", "usage"])
        progress = {stage: run.regions.filter(stage=stage, completed_at__isnull=False).count() for stage in STAGES}
        run.report["direct_stage_progress"] = progress
        run.state, run.error_code, run.lease_until = "queued", "", None
        if region.stage == "audit" and result.get("quote_recovery"):
            run.state, run.error_code = "paused", "direct_audit_review_required"
        elif not run.regions.filter(completed_at__isnull=True).exists():
            run.state, run.error_code = "paused", GLOBAL_REVIEW_REQUIRED
        elif budget_pause_required(run):
            run.state, run.error_code = "paused", BUDGET_REVIEW_REQUIRED
        settle_pause_request(run)
        run.save(update_fields=["state", "error_code", "lease_until", "report", "updated_at"])


def assemble(run, region):
    """Build ordinary global reconciliation input from completed, audited windows.

    Each direct stage remains separately durable and can be read back locally.
    This local operation uses the ordinary subsequent global reconciliation
    worker; it must never create an accepted/saved record itself.
    """
    from .direct_inventory import build_direct_inventory

    plan = config(run)
    _require(plan["phase"] == "windows" and plan["assemble_global"] and region.stage == ASSEMBLY_STAGE
             and region.completed_at is None and not run.regions.filter(ordinal__lt=region.ordinal, completed_at__isnull=True).exists(),
             "direct_pipeline_assembly_not_ready")
    rows, records, issues, windows, unresolved, limitations = [], [], [], [], [], []
    alignments = run.regions.filter(stage="direct_alignment", completed_at__isnull=False).order_by("ordinal")
    for comparison in alignments:
        draft, audit = _predecessors(run, comparison)
        result = comparison.result
        _require(isinstance(result, dict) and isinstance(result.get("direct_raw_response"), str)
                 and sha256(result["direct_raw_response"].encode("utf-8")).hexdigest()
                     == result.get("direct_receipt", {}).get("response_digest"),
                 "direct_pipeline_changed_alignment")
        packet, grounded = draft.result["direct_packet"], _grounded_audit(audit)
        request = request_for_stage(run, comparison)
        alignment = decode_alignment(run, request, result["direct_raw_response"], result["direct_receipt"]["output_tokens"],
                                     packet_digest=packet["packet_digest"], audit_digest=audit_result_digest(grounded))
        checked = {**alignment, "draft_ordinal": draft.ordinal, "audit_ordinal": audit.ordinal}
        checked.pop("packet")
        checked.pop("audit")
        _require(checked == result["direct_alignment"], "direct_pipeline_changed_alignment")
        inventory = build_direct_inventory(packet, grounded, alignment,
            expected_packet_digest=packet["packet_digest"], expected_audit_digest=audit_result_digest(grounded),
            expected_request_key=alignment["request_key"], draft_region=draft.ordinal, audit_region=audit.ordinal)
        rows.extend(inventory["readings"])
        records.extend(inventory["part"]["records"])
        for issue in inventory["issues"]:
            if issue["category"] == "audit_notices" and issue.get("coverage") == "checked" and not (
                    issue.get("limits") or issue.get("unresolved")):
                # A completed, unqualified audit stays in its exact receipt; it
                # does not add another item for the author to review.
                continue
            issues.append({**issue, "source_id": str(comparison.source_id),
                           "window": [comparison.start, comparison.end], "alignment_ordinal": comparison.ordinal})
        unresolved.extend(inventory["part"]["unresolved"])
        limitations.extend(inventory["part"]["limitations"])
        windows.append({"draft_ordinal": draft.ordinal, "audit_ordinal": audit.ordinal, "alignment_ordinal": comparison.ordinal,
                        "basis": inventory["basis"], "dispositions": inventory["dispositions"]})
    _require(bool(windows) and len({r["key"] for r in rows}) == len(rows)
             and len({r["key"] for r in records}) == len(records), "direct_pipeline_duplicate_inventory")
    unresolved, limitations = list(dict.fromkeys(unresolved)), list(dict.fromkeys(limitations))
    part = {"records": records, "feedback": [], "unresolved": unresolved, "limitations": limitations,
            "augmentations": [], "revisions": [], "confirmations": []}
    # The public contracts bound the size of unresolved/limitation lists. Keep
    # all issues durable and summarize their count for the regular global step.
    if len(unresolved) > 150 or len(limitations) > 80:
        part["unresolved"] = [f"{len(unresolved)} source review issues require global review; complete issues are retained in the direct inventory."]
        part["limitations"] = [f"{len(limitations)} source limitations remain available in the direct inventory."]
    region.result = {"status": "provisional", "readings": rows, "part": part,
                     "issues": issues, "windows": windows, "all_unresolved": unresolved, "all_limitations": limitations}
    inventory_digest = claim_basis_digest(region.result)
    region.completed_at = timezone.now()
    region.save(update_fields=["result", "completed_at"])
    run.report[PLAN_KEY] = {**plan, "phase": "global"}
    run.report["partition_floor"] = region.ordinal
    run.report["direct_inventory"] = {"assembly_ordinal": region.ordinal, "windows": len(windows),
        "reading_count": len(rows), "candidate_count": len(records), "issue_count": len(issues),
        "digest": inventory_digest}
    AuthoringRegion.objects.create(run=run, ordinal=region.ordinal + 1, stage="reconcile")
    run.state, run.error_code, run.lease_until = "queued", "", None
    run.save(update_fields=["state", "error_code", "lease_until", "report", "updated_at"])
    preflight_initial_request(run)
    settle_pause_request(run)
    run.save(update_fields=["state", "error_code", "report", "updated_at"])


def assembly_result(run):
    info = run.report.get("direct_inventory")
    _require(isinstance(info, dict) and type(info.get("assembly_ordinal")) is int, "direct_pipeline_missing_inventory")
    region = run.regions.filter(stage=ASSEMBLY_STAGE, ordinal=info["assembly_ordinal"],
                                completed_at__isnull=False).first()
    _require(region is not None and region.result.get("status") == "provisional", "direct_pipeline_missing_inventory")
    _require(info.get("digest") == claim_basis_digest(region.result), "direct_pipeline_changed_inventory")
    return region.result


def filter_direct_merges(parts, resolution, evidence_support, direct_facets):
    """Hold identity operations that cannot be supported without conflating versions.

    The global model may propose a merge, but shared names alone or a contradiction
    in structured facets is insufficient. Preserve every rejected operation for
    review, including dependent new links or groups based on the uncertain identity.
    """
    records = {row["key"]: row for row in fold_partition_records(parts)}
    filtered = deepcopy(resolution)
    filtered["identity_merges"] = []
    held, uncertain = [], set()
    facets = ("kind", "title", "description", "commitment", "holder", "basis", "time", "attributes", "alternatives",
              "qualifiers", "classifications")

    def hold(operation, item, ids, reasons):
        known = [records[key] for key in ids if key in records]
        held.append({"operation": operation, "request": deepcopy(item), "candidate_ids": ids,
                     "reasons": reasons, "titles": [row["title"] for row in known],
                     "reading_ids": list(dict.fromkeys(key for row in known for key in row["reading_ids"])),
                     "evidence_ids": list(dict.fromkeys(key for row in known for key in row["evidence_ids"])),
                     "category": "global_merge_hold"})

    # Propagate uncertainty across the proposed merge chain before accepting
    # any of its edges; the ordinary reconciliation validator still owns malformed IDs.
    checks = []
    for merge in resolution["identity_merges"]:
        left, right = records.get(merge["from"]), records.get(merge["to"])
        _require(left is not None and right is not None and left["key"] != right["key"], "invalid_identity_merge")
        reasons = []
        if left and right and left["operation"] == right["operation"] == "create":
            support_left = {evidence_support.get(key, key) for key in left["evidence_ids"]}
            support_right = {evidence_support.get(key, key) for key in right["evidence_ids"]}
            if not support_left & support_right:
                reasons.append("no_shared_verified_support")
            for field in facets:
                if left.get(field) != right.get(field):
                    reasons.append(f"different_{field}")
            if left["key"] in direct_facets and right["key"] in direct_facets and direct_facets[left["key"]] != direct_facets[right["key"]]:
                reasons.append("different_polarity_or_frame")
        ids = [merge["from"], merge["to"]]
        if reasons:
            uncertain.update(ids)
        checks.append((merge, ids, reasons))
    changed = True
    while changed:
        previous = len(uncertain)
        for _, ids, _ in checks:
            if uncertain.intersection(ids):
                uncertain.update(ids)
        changed = len(uncertain) != previous
    for merge, ids, reasons in checks:
        if uncertain.intersection(ids):
            hold("identity_merge", merge, ids, reasons or ["connected_to_unresolved_identity"])
        else:
            filtered["identity_merges"].append(merge)
    for field, operation, endpoints in (
        ("additional_links", "additional_link", lambda row: [row["from"], row["link"]["target"]]),
        ("joint_groups", "joint_group", lambda row: row["members"]),
    ):
        if field not in resolution:
            continue
        filtered[field] = []
        for item in resolution[field]:
            ids = endpoints(item)
            if uncertain.intersection(ids):
                hold(operation, item, ids, ["dependent_on_unresolved_identity"])
            else:
                filtered[field].append(item)
    return filtered, held


def guard_global_merges(run, parts, resolution, evidence_support):
    assembled = assembly_result(run)
    direct_facets = {row["candidate_id"]: (row["polarity"], row["frame"])
                     for window in assembled["windows"] for row in window["dispositions"]
                     if "polarity" in row and "frame" in row}
    return filter_direct_merges(parts, resolution, evidence_support, direct_facets)
