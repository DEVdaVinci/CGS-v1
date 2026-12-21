"""Recover one explicitly reviewed mapping checkpoint into a separate run."""
from copy import deepcopy
from hashlib import sha256
import re
from uuid import uuid4

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from cgs.api import CgsError, resource_unavailable
from .access import session_for
from .analysis import READ_STAGES, source_read_basis, expanded_source_read_basis, legacy_source_read_basis
from .context_followup import MAX_TARGETED_PASSES
from .contracts import (CONTEXT_REQUEST, ContractError, canonical, content_from, grounded_synthesis,
                        quote_anchors, region_spans, validate, validate_feedback_actions)
from .incremental import followup_scope, reading_basis
from .models import AuthoringConnection, AuthoringReceipt, AuthoringRegion, AuthoringRun
from .pause_control import PAUSED_BY_AUTHOR, PAUSE_FLAG
from .provider import PLAN_LIMIT_ERRORS
from .services import check_receipt, conflict, current_run_basis, invalid, uuid_value


RECEIPT_OPERATION = "checkpoint_recovery"
PACKED_RECOVERY_PINS = {"optimization_profile": "packed-v1", "synthesis_contract": 5,
    "synthesis_transport": "packed", "context_followup_policy": 2, "scoped_resynthesis_contract": 2,
    "mapping_index_first": True, "support_aware_batching": True, "endpoint_narrow_context": True,
    "support_augmentation_tuples": True, "materialize_feedback_questions": True}
PACKED_RECOVERY_LIMITS = {"partition": {"reservation": 150000, "output": 15000},
                          "reconcile": {"reservation": 100000, "output": 12288}}


def checkpoint_digest(value):
    """Fingerprint exact canonical JSON for a checkpoint or context request."""
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def _digest_list(values):
    if (not isinstance(values, (list, tuple)) or not values or
            any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in values) or
            len(set(values)) != len(values)):
        raise invalid("Select distinct exact context request fingerprints.")
    return sorted(values)


def _source_scope(source_run, ordinal, checkpoint):
    """Use only original, completed reading regions that existed at the checkpoint."""
    source_ids = source_run.source_ids
    if not source_ids or len(set(source_ids)) != len(source_ids):
        raise conflict("The checkpoint source selection is unavailable.")
    sources = list(source_run.session.sources.filter(pk__in=source_ids).select_related("parent").order_by("ordinal"))
    if [str(source.pk) for source in sources] != source_ids:
        raise conflict("The checkpoint source selection changed.")
    by_source = {str(source.pk): source for source in sources}
    for source in sources:
        if sha256(source.text.encode("utf-8")).hexdigest() != source.digest:
            raise conflict("A checkpoint source no longer matches its registered digest.")
        if source.original_bytes is not None:
            original = bytes(source.original_bytes)
            if sha256(original).hexdigest() != source.original_digest or original.decode("utf-8-sig") != source.text:
                raise conflict("A checkpoint source no longer matches its registered original.")
    original_parts = source_run.regions.filter(stage__in=READ_STAGES, ordinal__lte=ordinal)
    if original_parts.filter(completed_at__isnull=True).exists():
        raise conflict("A source operation preceding the selected checkpoint is incomplete.")
    parts = list(original_parts.order_by("ordinal"))
    expected_extents = {(str(source.pk), start, end) for source in sources for start, end in region_spans(source.text)}
    extract_extents = [(str(part.source_id), part.start, part.end) for part in parts if part.stage == "extract"]
    if set(extract_extents) != expected_extents or len(extract_extents) != len(expected_extents):
        raise conflict("The checkpoint does not contain every required extraction extent.")
    readings, reading_keys = [], set()
    for part in parts:
        source = by_source.get(str(part.source_id))
        if (source is None or not 0 <= part.start < part.end <= len(source.text) or
                (part.result or {}).get("coverage") not in ("checked", "partial")):
            raise conflict("A checkpoint reading region is unavailable or incomplete.")
        quotes = {}
        for reading in part.result["readings"]:
            if reading["key"] in reading_keys or not reading["evidence"]:
                raise conflict("A checkpoint reading identity or exact evidence is unavailable.")
            content_from(reading)
            reading_keys.add(reading["key"])
            for anchor in reading["evidence"]:
                if (anchor["source_id"] != str(source.pk) or not part.start <= anchor["start"] < anchor["end"] <= part.end or
                        source.text[anchor["start"]:anchor["end"]] != anchor["quote"]):
                    raise conflict("A checkpoint reading no longer has exact source evidence.")
                quote = (anchor["quote"], anchor["relation"])
                if quote not in quotes:
                    quotes[quote] = {item["id"]: item for item in quote_anchors(source, part.start, part.end, *quote)}
                verified = quotes[quote].get(anchor["id"])
                if not verified or any(anchor.get(field) != verified[field] for field in (
                        "source_id", "start", "end", "relation", "quote", "support_id")):
                    raise conflict("A checkpoint reading's evidence identity changed.")
            readings.append({**reading, "source_region": part.ordinal, "reading_stage": part.stage})
    if [reading["key"] for reading in readings] != checkpoint.get("reading_ids"):
        raise conflict("The checkpoint and exact completed reading inventory do not match.")
    return parts, readings


def _historical_scope(source_run, ordinal):
    plans = list(source_run.regions.filter(stage="plan_synthesis", ordinal__lt=ordinal,
                                           completed_at__isnull=False).order_by("ordinal"))
    history = source_run.report.get("scope_history", [])[:len(plans)]
    final_count = source_run.regions.filter(stage__in=("synthesize", "reconcile"), ordinal__lte=ordinal,
                                            completed_at__isnull=False).count()
    if (not plans or len(history) != len(plans) or final_count != len(plans) or
            history[-1].get("mode") != "incremental" or history[-1].get("reason") != "targeted_existing_context" or
            sum(item.get("mode") == "incremental" and item.get("reason") == "targeted_existing_context"
                for item in history) != MAX_TARGETED_PASSES - 1):
        raise conflict("The chosen checkpoint does not establish exactly one prior targeted context pass.")
    return history, plans[-1].ordinal


def _selected_requests(source_run, ordinal, plan_floor, pending_digests, selected_digests, readings,
                       *, exact_latest=None):
    history = source_run.report.get("context_requests", [])
    by_digest = {checkpoint_digest(item): item for item in history}
    if not set(selected_digests) <= set(pending_digests) <= by_digest.keys():
        raise conflict("The reviewed context request fingerprints no longer match the source analysis.")
    partitions = list(source_run.regions.filter(stage="partition", ordinal__gt=plan_floor,
                                                ordinal__lt=ordinal).order_by("ordinal"))
    if any(part.completed_at is None or not isinstance(part.result, dict) for part in partitions):
        raise conflict("A completed partition in the chosen checkpoint pass is unavailable.")
    latest_requests = {checkpoint_digest(item) for part in partitions for item in part.result.get("context_requests", [])}
    # Earlier contract versions did not persist every reconciliation request
    # separately. With no recoverable latest partition requests, conservatively
    # keep the whole exact source history in the reviewed pending inventory.
    required_pending = set(exact_latest) if exact_latest is not None else latest_requests or set(by_digest)
    if not required_pending <= set(pending_digests):
        raise conflict("Include every recoverable request from the latest checkpoint pass in the reviewed pending inventory.")
    known = {reading["key"] for reading in readings}
    permitted = {row["id"] for section in ("records", "wiki_catalog", "rejected")
                 for row in source_run.context.get(section, [])}
    for digest in pending_digests:
        request = by_digest[digest]
        validate(CONTEXT_REQUEST, request)
        origins, targets, workspace = (set(request.get("origin_reading_ids", [])), set(request["reading_ids"]),
                                       set(request.get("workspace_ids", [])))
        if not origins or not (targets or workspace) or not (origins | targets) <= known or not workspace <= permitted:
            raise conflict("A reviewed context request has an unavailable exact origin or target.")
    selected = [item for digest, item in by_digest.items() if digest in selected_digests]
    held = [{"status": "recovery_unselected", "request": item} for digest, item in by_digest.items()
            if digest in pending_digests and digest not in selected_digests]
    historical = [{"status": "historical_review_required", "request_digest": digest, "request": item}
                  for digest, item in by_digest.items() if digest not in pending_digests]
    return history, selected, held, historical, sorted(latest_requests)


def _packed_requests(source_run, ordinal, checkpoint, readings, pending_digests, selected_digests,
                     structural_digests):
    """Verify the exact paused final checkpoint and independently derived structural roots."""
    from .structural_reconciliation import structural_review_requests
    if (source_run.state != "paused" or not source_run.budget_id or
            source_run.report.get("context_followup_rounds") != MAX_TARGETED_PASSES or
            source_run.regions.filter(completed_at__isnull=False, ordinal__gt=ordinal).exists() or
            checkpoint.get("reading_basis") != reading_basis(readings)):
        raise conflict("Packed recovery requires the latest author-paused, budgeted checkpoint and exact reading basis.")
    trace = source_run.report.get("context_followup_trace", [])
    upcoming = source_run.report.get("upcoming_context_requests", [])
    if (not trace or trace[-1].get("ordinal") != ordinal or trace[-1].get("decision") != "targeted" or
            trace[-1].get("scheduled") != upcoming or not upcoming):
        raise conflict("The final reconciliation context request is unavailable or changed.")
    exact_latest = sorted(checkpoint_digest(item) for item in upcoming)
    if pending_digests != exact_latest or selected_digests != exact_latest:
        raise conflict("Review every exact final reconciliation request before Packed recovery.")
    roots, findings, issue = structural_review_requests(source_run, checkpoint["records"], readings,
                                                       other_requests=upcoming)
    if (issue or not roots or len(findings) != len(roots) or
            sorted(checkpoint_digest(item) for item in roots) != structural_digests):
        raise conflict("The reviewed structural root fingerprints are unavailable, changed, or require a broader review.")
    return exact_latest, roots


def verify_packed_recovery_basis(run, checkpoint, readings, *, lock_source=False):
    """Reject stale or altered source pins and checkpoint before planning or inference."""
    recovery = run.report["checkpoint_recovery"]
    source_query = AuthoringRun.objects.filter(pk=recovery["source_run_id"], session_id=run.session_id)
    source = (source_query.select_for_update() if lock_source else source_query).first()
    approved_requests = sorted([*recovery["selected_request_digests"],
                                *recovery["packed_recovery"]["structural_request_digests"]])
    if (not source or source.state != "paused" or source.error_code != PAUSED_BY_AUTHOR or
            str(source.generation) != recovery["source_generation"] or source.budget_id != run.budget_id or
            source.source_ids != run.source_ids or source.context != run.context or
            source.model != run.model or source.method != run.method or
            source.report.get("read_basis") != run.report.get("read_basis") or
            sorted(checkpoint_digest(item) for item in source.report.get("upcoming_context_requests", [])) !=
                recovery["selected_request_digests"] or
            sorted(checkpoint_digest(item) for item in run.report.get("active_context_requests", [])) != approved_requests or
            any(source.report.get(field) != value or run.report.get(field) != value
                for field, value in PACKED_RECOVERY_PINS.items()) or
            not run.report.get("structural_reconciliation_precheck") or
            not checkpoint or checkpoint_digest(checkpoint) != recovery["checkpoint_digest"] or
            checkpoint.get("reading_basis") != reading_basis(readings)):
        from .provider import ProviderError
        raise ProviderError("packed_recovery_basis_changed")


def packed_recovery_admission(run, region, instructions, data):
    """Return the exact output cap and admission predicate for one of two calls."""
    from .analysis import candidate_base, run_readings
    from .inference_budget import request_reservation
    from .models import AuthoringBudgetAttempt
    from .provider import ProviderError
    recovery = run.report["checkpoint_recovery"]
    policy = recovery["packed_recovery"]
    caps = PACKED_RECOVERY_LIMITS.get(region.stage)
    if (not caps or policy.get("limits") != PACKED_RECOVERY_LIMITS or
            policy.get("maximum_calls") != 2 or policy.get("cumulative_reservation") != 250000 or
            region.attempts or not run.budget_id):
        raise ProviderError("packed_recovery_dispatch_not_permitted")
    verify_packed_recovery_basis(run, candidate_base(run), run_readings(run))
    reservation = request_reservation(run.model, instructions, data, output_limit_tokens=caps["output"])

    def admit(locked):
        # Recheck the original under its row lock at the actual admission boundary.
        verify_packed_recovery_basis(locked, candidate_base(locked), run_readings(locked), lock_source=True)
        receipts = list(AuthoringBudgetAttempt.objects.filter(region__run=locked).select_related("region"))
        expected_prior = [] if region.stage == "partition" else ["partition"]
        return (locked.report.get("checkpoint_recovery") == recovery and
                locked.budget_id == run.budget_id and reservation <= caps["reservation"] and
                [attempt.region.stage for attempt in receipts] == expected_prior and
                all(attempt.state == "settled" and attempt.region.completed_at is not None and
                    attempt.charged_tokens <= attempt.reservation_tokens for attempt in receipts) and
                sum(attempt.reservation_tokens for attempt in receipts) + reservation <= 250000)

    return caps["output"], admit


def recover_mapping_checkpoint(owner, session_id, key, *, source_run_id, ordinal, expected_checkpoint_digest,
                               pending_request_digests, selected_request_digests, cancelled_generation=None,
                               structural_request_digests=None):
    """Create a bounded queued recovery with zero copied provider work charges.

    The source run, its candidate checkpoint, and all its history remain intact.
    Admission requires the exact previously reviewed source, authority, candidate
    and request identities. A cancelled run additionally requires its explicit
    terminal generation. Only ordinary subsequent worker processing may create
    proposals, and the new run has no automatic global or source-reread allowance.
    """
    source_id = uuid_value(str(source_run_id))
    if type(ordinal) is not int or ordinal < 0 or not isinstance(expected_checkpoint_digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", expected_checkpoint_digest):
        raise invalid("Provide the exact completed mapping checkpoint and digest.")
    pending_digests = _digest_list(pending_request_digests)
    selected_digests = _digest_list(selected_request_digests)
    structural_digests = _digest_list(structural_request_digests) if structural_request_digests is not None else None
    key = uuid_value(str(key))
    cancelled_basis = uuid_value(str(cancelled_generation)) if cancelled_generation is not None else None

    with transaction.atomic():
        session = session_for(owner, session_id, capability={"delegate_draft", "read_source"}, lock=True)
        workspace = session.workspace
        payload = {"session_id": str(session.pk), "source_run_id": str(source_id), "ordinal": ordinal,
                   "checkpoint_digest": expected_checkpoint_digest, "pending_request_digests": pending_digests,
                   "selected_request_digests": selected_digests,
                   "cancelled_generation": str(cancelled_basis) if cancelled_basis else None}
        if structural_digests is not None:
            payload["structural_request_digests"] = structural_digests
        old, digest = check_receipt(workspace, key, RECEIPT_OPERATION, payload)
        if old:
            return old.result
        source_run = session.runs.select_for_update(of=("self",)).filter(pk=source_id).first()
        if not source_run:
            raise resource_unavailable()
        paused = source_run.state == "paused" and source_run.error_code == PAUSED_BY_AUTHOR and cancelled_basis is None
        cancelled = (source_run.state == "cancelled" and cancelled_basis is not None and
                     source_run.generation == cancelled_basis)
        if (not (paused or cancelled) or source_run.lease_until is not None or source_run.report.get(PAUSE_FLAG) or
                source_run.review_workspace_revision is not None or source_run.proposals.exists()):
            raise conflict("Provide an author-paused original analysis or confirm its exact terminal cancellation generation.")
        packed = structural_digests is not None
        compatible = (all(source_run.report.get(field) == value for field, value in PACKED_RECOVERY_PINS.items())
                      if packed else source_run.report.get("synthesis_transport", "standard") == "standard")
        if (source_run.report.get("synthesis_contract") != 5 or not compatible or
                source_run.report.get("read_basis") not in (source_read_basis(), expanded_source_read_basis(), legacy_source_read_basis())):
            raise conflict("The chosen analysis does not use the supported checkpoint recovery contract.")
        connection = AuthoringConnection.objects.select_for_update().filter(pk=source_run.connection_id, owner=owner).first()
        if not connection or source_run.model not in {item["id"] for item in connection.catalog}:
            raise conflict("The original connected account or selected model is unavailable.")
        source_run.connection = connection
        current_run_basis(source_run, require_connection=True)
        if AuthoringRun.objects.filter(connection=connection, state="paused", error_code__in=PLAN_LIMIT_ERRORS).exists():
            raise CgsError(409, "PLAN_USAGE_LIMIT", "Resolve the connected account's plan limit before recovering an analysis.")
        if AuthoringRun.objects.filter(state__in=("queued", "running")).filter(
                Q(session__workspace_id=workspace.pk) | Q(connection_id=connection.pk)).exists():
            raise conflict("Wait for active analysis jobs to reach a safe boundary before recovering a checkpoint.")
        if session.runs.filter(report__checkpoint_recovery__source_run_id=str(source_id),
                               report__checkpoint_recovery__ordinal=ordinal,
                               report__checkpoint_recovery__checkpoint_digest=expected_checkpoint_digest).exists():
            raise conflict("A separate recovery already exists for this exact checkpoint. Reopen its analysis.")

        region = source_run.regions.filter(ordinal=ordinal, stage__in=("synthesize", "reconcile"),
                                           completed_at__isnull=False).first()
        checkpoint = (region.result or {}).get("candidate_checkpoint") if region else None
        if not checkpoint or checkpoint_digest(checkpoint) != expected_checkpoint_digest:
            raise conflict("The exact completed candidate checkpoint is unavailable or changed.")
        try:
            scope_history, plan_floor = _historical_scope(source_run, ordinal)
            parts, readings = _source_scope(source_run, ordinal, checkpoint)
            proposed = {field: checkpoint[field] for field in ("records", "feedback", "unresolved", "limitations")}
            validate_feedback_actions(proposed["feedback"], checkpoint["reading_ids"])
            _, verified_report = grounded_synthesis(source_run, canonical(proposed), readings, source_run.context["records"],
                                source_run.context["wiki_catalog"], confirmations=checkpoint.get("confirmations", []))
            if (region.result.get("unmapped_readings") is not None and
                    region.result["unmapped_readings"] != verified_report["unmapped_readings"]):
                raise conflict("The checkpoint's grounded coverage no longer matches its candidate mapping.")
            exact_latest, roots = _packed_requests(source_run, ordinal, checkpoint, readings, pending_digests,
                selected_digests, structural_digests) if packed else (None, [])
            history, selected, held, historical, latest_request_digests = _selected_requests(
                source_run, ordinal, plan_floor, pending_digests, selected_digests, readings, exact_latest=exact_latest)
            selected = [*selected, *roots]
            requested_ids = {value for item in selected for value in [*item["reading_ids"], *item["origin_reading_ids"]]}
            scope = followup_scope(readings, checkpoint, challenged_ids=requested_ids, context_only=True)
        except (KeyError, TypeError, ValueError, ContractError) as error:
            raise conflict("The original checkpoint could not be verified against its exact source and candidate contracts.") from error
        if scope["mode"] != "incremental" or scope["reason"] != "targeted_existing_context" or not scope["reading_ids"]:
            raise conflict("The reviewed request scope is too broad or uncertain for this bounded recovery.")

        reference = {"run_id": str(source_run.pk), "ordinal": ordinal}
        exact_scope = {"reading_ids": scope["reading_ids"], "affected_targets": scope["affected_targets"]}
        later_regions = list(source_run.regions.filter(ordinal__gt=ordinal).order_by("ordinal"))
        provenance = {"source_run_id": str(source_run.pk), "ordinal": ordinal, "checkpoint_digest": expected_checkpoint_digest,
            "source_state": source_run.state, "source_generation": str(source_run.generation),
            "later_completed_regions": [{"ordinal": part.ordinal, "stage": part.stage, "result_digest": checkpoint_digest(part.result),
                                         "attempts": part.attempts, "usage": deepcopy(part.usage),
                                         "completed_at": part.completed_at.isoformat()}
                                        for part in later_regions if part.completed_at is not None],
            "later_incomplete_region_usage": [{"ordinal": part.ordinal, "stage": part.stage, "attempts": part.attempts,
                                                "usage": deepcopy(part.usage)} for part in later_regions
                                               if part.completed_at is None and (part.attempts or part.usage)],
            "source_scope_history": scope_history, "source_targeted_pass_count": MAX_TARGETED_PASSES - 1,
            "source_plan_ordinal": plan_floor, "latest_partition_request_digests": latest_request_digests,
            "pending_request_digests": pending_digests, "selected_request_digests": selected_digests,
            "held_requests": held, "historical_context_requests": historical,
            "selected_reading_count": len(scope["reading_ids"]), "total_readings": len(readings),
            "selected_reading_ids": exact_scope["reading_ids"], "affected_targets": exact_scope["affected_targets"],
            "scope_digest": checkpoint_digest(exact_scope),
            "bounded_context_only": True, "additional_global_mapping_allowed": False, "additional_source_reread_allowed": False,
            "reading_regions": [{"id": str(part.pk), "ordinal": part.ordinal, "stage": part.stage,
                "source_id": str(part.source_id), "start": part.start, "end": part.end,
                "reading_ids": [reading["key"] for reading in part.result["readings"]],
                "result_digest": checkpoint_digest(part.result), "completed_at": part.completed_at.isoformat()}
                for part in parts]}
        if packed:
            provenance["packed_recovery"] = {"source_pins": deepcopy(PACKED_RECOVERY_PINS),
                "structural_request_digests": structural_digests, "structural_requests": roots,
                "limits": deepcopy(PACKED_RECOVERY_LIMITS), "maximum_calls": 2,
                "cumulative_reservation": 250000}
        metrics = {"context_followup_eligible": len(selected), "context_followup_held": len(held),
                   "context_followup_already_supplied": 0, "context_followup_repeated_request": 0,
                   "context_followup_budget_exhausted": 0, "context_followup_full_mapping_exhausted": 0,
                   "context_followup_duplicate_requests": 0, "context_followup_recovery_unselected": len(held)}
        recovered_id = uuid4()
        recovered = AuthoringRun.objects.create(id=recovered_id, session=session, connection=connection,
            **({"state": "paused", "error_code": PAUSED_BY_AUTHOR} if packed else {}),
            budget_id=source_run.budget_id,
            connection_generation=source_run.connection_generation, model=source_run.model, method=source_run.method,
            source_revision=source_run.source_revision, workspace_revision=source_run.workspace_revision,
            wiki_revision=source_run.wiki_revision, authority=deepcopy(source_run.authority),
            source_ids=deepcopy(source_run.source_ids), context=deepcopy(source_run.context), report={
                "read_basis": source_run.report["read_basis"], "reuse_requested": True, "synthesis_contract": 5,
                "synthesis_transport": "standard", "context_followup_policy": 2,
                **({**PACKED_RECOVERY_PINS, "structural_reconciliation_precheck": True} if packed else {}),
                "incremental_base": reference, "previous_candidate_basis": reference.copy(),
                "checkpoint_recovery": provenance, "context_requests": [*history, *roots],
                "context_pending": True, "upcoming_context_requests": selected, "routed_context_requests": selected,
                "broaden_context": True, "context_followup_rounds": MAX_TARGETED_PASSES, "context_global_exhausted": True,
                "context_followup_trace": [{"run_id": str(recovered_id), "ordinal": ordinal + 1,
                    "decision": "recovery_selected", "scheduled": selected, "held": held, "metrics": metrics}],
                "rechecks": {str(part.ordinal): source_run.report.get("rechecks", {}).get(str(part.ordinal), [])
                             for part in parts if part.stage == "recheck"},
                "reread_rounds": source_run.report.get("reread_rounds", 0)})
        now = timezone.now()
        copies = [AuthoringRegion(run=recovered, ordinal=part.ordinal, source_id=part.source_id,
            start=part.start, end=part.end, stage=part.stage, result={**deepcopy(part.result),
                "reused_from": part.result.get("reused_from") or {"run_id": str(source_run.pk), "ordinal": part.ordinal},
                "read_basis": part.result.get("read_basis", source_run.report["read_basis"])}, completed_at=now)
            for part in parts]
        copies.append(AuthoringRegion(run=recovered, ordinal=ordinal + 1, stage="plan_synthesis"))
        AuthoringRegion.objects.bulk_create(copies)
        result = {"run_id": str(recovered.pk), "session_id": str(session.pk), "source_run_id": str(source_run.pk), "ordinal": ordinal,
                  "checkpoint_digest": expected_checkpoint_digest, "selected_request_digests": selected_digests,
                  "pending_request_digests": pending_digests, "selected_reading_count": len(scope["reading_ids"]),
                  "total_readings": len(readings)}
        if packed:
            result.update(state="paused", structural_request_digests=structural_digests,
                          limits=deepcopy(PACKED_RECOVERY_LIMITS))
        AuthoringReceipt.objects.create(workspace=workspace, key=key, operation=RECEIPT_OPERATION, digest=digest, result=result)
        return result
