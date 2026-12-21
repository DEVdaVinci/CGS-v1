"""Open a separate review of a paused, reconciled mapping without inference."""
from copy import deepcopy
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from .access import session_for
from .checkpoint_recovery import _source_scope, checkpoint_digest
from .contracts import ContractError, canonical, grounded_synthesis, validate_feedback_actions, validate_graph
from .incremental import reading_basis
from .models import AuthoringProposal, AuthoringRegion, AuthoringReceipt, AuthoringRun
from .pause_control import PAUSED_BY_AUTHOR, PAUSE_FLAG
from .services import (check_receipt, conflict, context_signature, current_run_basis, invalid,
                       rejection_signature, rejection_targets)


def latest_reviewable_region(run):
    if (run.state != "paused" or run.error_code != PAUSED_BY_AUTHOR or run.lease_until is not None
            or run.report.get(PAUSE_FLAG) or run.report.get("synthesis_contract") != 5
            or run.report.get("direct_draft_pipeline") or run.proposals.exists()):
        return None
    # Never omit a later completed source or mapping operation.
    region = run.regions.filter(completed_at__isnull=False).order_by("-ordinal").first()
    if not region or region.stage != "reconcile" or not (region.result or {}).get("candidate_checkpoint"):
        return None
    return region


def checkpoint_review_info(run):
    region = latest_reviewable_region(run)
    if not region:
        return None
    return {"ordinal": region.ordinal, "digest": checkpoint_digest(region.result["candidate_checkpoint"])}


def open_checkpoint_review(owner, session_id, run_id, key, ordinal, expected_digest):
    if type(ordinal) is not int or not isinstance(expected_digest, str) or len(expected_digest) != 64:
        raise invalid("Select an exact reconciled checkpoint.")
    with transaction.atomic():
        session = session_for(owner, session_id, capability={"delegate_draft", "read_source"}, lock=True)
        payload = {"session_id": str(session.pk), "source_run_id": str(run_id),
                   "ordinal": ordinal, "digest": expected_digest}
        old, digest = check_receipt(session.workspace, key, "checkpoint_review", payload)
        if old:
            return old.result
        original = session.runs.select_for_update().filter(pk=run_id).first()
        if not original:
            raise conflict("The original analysis is unavailable.")
        region = latest_reviewable_region(original)
        if (not region or region.ordinal != ordinal or
                checkpoint_digest(region.result["candidate_checkpoint"]) != expected_digest):
            raise conflict("The latest reconciled checkpoint changed. Refresh the analysis.")
        existing = session.runs.filter(report__provisional_checkpoint_review=payload).first()
        if existing:
            result = {"run_id": str(existing.pk), "session_id": str(session.pk)}
        else:
            current_run_basis(original)
            checkpoint = region.result["candidate_checkpoint"]
            copy = AuthoringRun(id=uuid4(), session=session, connection_id=original.connection_id,
                connection_generation=original.connection_generation, model=original.model, method=original.method,
                source_revision=original.source_revision, source_ids=deepcopy(original.source_ids),
                workspace_revision=original.workspace_revision, wiki_revision=original.wiki_revision,
                authority=deepcopy(original.authority), context=deepcopy(original.context), state="complete")
            try:
                parts, readings = _source_scope(original, ordinal, checkpoint)
                if "reading_basis" in checkpoint and checkpoint["reading_basis"] != reading_basis(readings):
                    raise ContractError("checkpoint_reading_basis_changed")
                value = {field: checkpoint[field] for field in ("records", "feedback", "unresolved", "limitations")}
                validate_feedback_actions(value["feedback"], checkpoint["reading_ids"])
                proposals, report = grounded_synthesis(copy, canonical(value), readings, copy.context["records"],
                    copy.context["wiki_catalog"], confirmations=checkpoint.get("confirmations", []))
                if region.result.get("unmapped_readings") != report["unmapped_readings"]:
                    raise ContractError("checkpoint_coverage_changed")
                graph = {row["id"]: (row["kind"], row["payload"]) for row in copy.context["records"]}
                graph.update({row["record_id"]: (row["kind"], row["payload"]) for row in proposals})
                validate_graph(graph)
            except (KeyError, TypeError, ValueError, ContractError) as error:
                raise conflict("The checkpoint cannot be opened with verified evidence and graph structure.") from error
            rejections = copy.context.get("rejected", [])
            if rejections:
                targets = rejection_targets(proposals)
                basis = context_signature(copy.context)
                for proposal in proposals:
                    signature = rejection_signature(proposal, targets)
                    prior = next((row for row in rejections if row.get("meaning_signature") == signature and
                        row.get("context_signature") == basis and set(row["source_ids"]) == set(copy.source_ids)), None)
                    if prior:
                        proposal["decision"] = "reject"
                        proposal["evidence"] = [*proposal["evidence"], {"relation": "retained_rejection", "proposal_id": prior["id"]}]
            # Keep unresolved source, mapping and feedback information visible. The clone is not an
            # eligible completed analysis for mapping reuse and carries no provider charges or jobs.
            source_coverage = "partial" if any(part.result["coverage"] == "partial" for part in parts) else "reported_checked"
            copy.report = {**deepcopy(original.report), **deepcopy(report),
                "provisional_checkpoint_review": payload, "coverage_status": source_coverage,
                "mapping_coverage_status": "requires_review"}
            requests = [*checkpoint.get("remaining_context_requests", []),
                        *original.report.get("remaining_context_requests", []),
                        *original.report.get("upcoming_context_requests", []),
                        *region.result.get("context_requests", [])]
            copy.report["remaining_context_requests"] = list({canonical(row): row for row in requests}.values())
            copy.report["unresolved"] = list(dict.fromkeys([*report["unresolved"], *original.report.get("unresolved", [])]))
            copy.report["limitations"] = list(dict.fromkeys([*report["limitations"], *original.report.get("limitations", []),
                "This is a partial review of a paused reconciled checkpoint. Outstanding interpretation work is unresolved."]))
            copy.report["regions"] = [{"source_id": str(part.source_id), "start": part.start, "end": part.end,
                "stage": part.stage, "coverage": part.result["coverage"], "limits": part.result["limits"],
                "unresolved": part.result["unresolved"], "reading_count": len(part.result["readings"])} for part in parts]
            copy.save(force_insert=True)
            AuthoringRegion.objects.bulk_create([AuthoringRegion(run=copy, ordinal=part.ordinal, stage=part.stage,
                source_id=part.source_id, start=part.start, end=part.end, completed_at=timezone.now(),
                result={**deepcopy(part.result), "reused_from": {"run_id": str(original.pk), "ordinal": part.ordinal}})
                for part in parts])
            AuthoringProposal.objects.bulk_create([AuthoringProposal(run=copy, **proposal) for proposal in proposals])
            result = {"run_id": str(copy.pk), "session_id": str(session.pk)}
        AuthoringReceipt.objects.create(workspace=session.workspace, key=key, operation="checkpoint_review", digest=digest, result=result)
        return result
