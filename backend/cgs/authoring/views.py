from uuid import uuid4
from hashlib import sha256

from django.db import transaction
from django.http import HttpResponse
from django.conf import settings
from django.views.decorators.http import require_GET
from django.utils import timezone
from django.utils.http import content_disposition_header
from rest_framework.response import Response

from cgs.api import CgsView, parse_id, resource_unavailable
from .access import authority, session_for, workspace_for
from .connections import require_object
from .models import AuthoringInstallation, AuthoringRun, AuthoringWorkspace
from .publication import preview_publication, publish
from .publication_queue import cancel_publication, pending_publications, publication_status
from .pause_control import PAUSE_FLAG, request_pause
from .provenance import authoring_origins
from .receipts import recovered_receipt
from .services import (
    add_source, analysis_preflight, context_options, create_session, current_run_basis, record_public, review, run_public,
    save_selection, session_public, source_public, start_run, uuid_value, workspace_public, invalid,
    edit_saved, revision_public, propose_reversal,
    assign_session,
    bulk_review,
    create_manual_record,
    reuse_personal_records, experimental_optimizations_enabled,
)


def key(request):
    return uuid_value(request.headers.get("Idempotency-Key"))


@require_GET
def installation_check(request):
    if "http://" + request.get_host() != settings.AUTHORING_LOOPBACK_ORIGIN:
        return HttpResponse(status=404)
    identity = AuthoringInstallation.objects.filter(pk=1).values_list("host_id", flat=True).first()
    if not identity:
        return HttpResponse(status=503)
    response = HttpResponse(sha256(("CGS installation " + str(identity)).encode()).hexdigest(), content_type="text/plain")
    response["Cache-Control"] = "no-store"
    return response


class SessionsView(CgsView):
    def get(self, request):
        workspaces = []
        sessions = []
        for workspace in AuthoringWorkspace.objects.filter(owner=request.user).select_related("world"):
            try:
                authority(request.user.pk, workspace.world_id, capability={"read_source"})
            except Exception as error:
                from cgs.api import CgsError
                if isinstance(error, CgsError):
                    continue
                raise
            workspaces.append(workspace_public(workspace))
            sessions.extend(session_public(s) for s in workspace.sessions.order_by("-updated_at"))
        return Response({"workspaces": workspaces, "sessions": sessions})

    def post(self, request):
        data = require_object(request.data, {"title", "world_id", "focus"})
        return Response(create_session(request.user, key(request), data.get("title"), data.get("world_id"), data.get("focus")), status=201)


class OriginsView(CgsView):
    def get(self, request):
        params = request.query_params
        if (set(params) != {"world", "kind", "id"} or any(len(params.getlist(field)) != 1 for field in params)
                or params["kind"] not in ("entry", "event")):
            raise invalid("Choose an exact Wiki entry or event in a world.")
        return Response(authoring_origins(request.user, parse_id(params["world"], "world"), params["kind"],
                                          parse_id(params["id"], "id")))


class ReceiptRecoveryView(CgsView):
    def get(self, request, request_key):
        if request.query_params:
            raise invalid()
        return Response(recovered_receipt(request.user, request_key))


class SessionDetailView(CgsView):
    def get(self, request, session_id):
        session = session_for(request.user, session_id, capability={"read_source"})
        workspace = session.workspace
        from .direct_pipeline import compact_enabled, enabled
        return Response({"session": session_public(session), "workspace": workspace_public(workspace),
                         "direct_draft_enabled": enabled(),
                         "direct_compact_enabled": compact_enabled(),
                         "experimental_optimizations_enabled": experimental_optimizations_enabled(),
                         "sources": [source_public(s) for s in session.sources.all()],
                         "runs": [run_public(r) for r in session.runs.order_by("-created_at")],
                         "records": [record_public(r) for r in workspace.records.filter(active=True).order_by("kind", "id")]})

    def post(self, request, session_id):
        data = require_object(request.data, {"world_id"})
        return Response(assign_session(request.user, session_id, key(request), data.get("world_id")))


class SourcesView(CgsView):
    def post(self, request, session_id):
        data = require_object(request.data, {"label", "text", "kind", "parent_id", "start_ms", "end_ms", "lineage_kind", "original_base64"})
        return Response(add_source(request.user, session_id, key(request), data), status=201)


class SourceDownloadView(CgsView):
    def get(self, request, session_id, source_id):
        session = session_for(request.user, session_id, capability={"read_source"})
        source = session.sources.filter(pk=source_id).first()
        if not source:
            raise resource_unavailable()
        response = HttpResponse(bytes(source.original_bytes) if source.original_bytes is not None else source.text.encode("utf-8"),
                                content_type="application/octet-stream")
        response["Content-Disposition"] = content_disposition_header(True, source.label + ".txt")
        return response


ANALYSIS_OPTIONS = {"model", "method", "source_ids", "include_workspace", "include_wiki",
                    "reuse_completed_reads", "context_scope", "synthesis_transport", "experimental_optimizations",
                    "compact_source_responses", "compact_feedback_responses", "compact_incremental_global_context",
                    "seeded_parallel_mapping", "parallel_workers", "source_affinity_mapping"}


class AnalysisPreflightView(CgsView):
    def post(self, request, session_id):
        data = require_object(request.data, ANALYSIS_OPTIONS)
        response = Response(analysis_preflight(request.user, session_id, data))
        response["Cache-Control"] = "private, no-store"
        return response


class RunsView(CgsView):
    def post(self, request, session_id):
        data = require_object(request.data, ANALYSIS_OPTIONS | {"connection_id", "allow_provider", "token_budget", "preflight_token",
                                                                "approve_direct_draft", "approve_direct_compact"})
        return Response(start_run(request.user, session_id, key(request), data), status=202)


class CheckpointRecoveryView(CgsView):
    def post(self, request, session_id):
        from .checkpoint_recovery import recover_mapping_checkpoint
        data = require_object(request.data, {"source_run_id", "ordinal", "expected_checkpoint_digest",
            "pending_request_digests", "selected_request_digests", "cancelled_generation", "allow_provider",
            "structural_request_digests"})
        if data.get("allow_provider") is not True:
            raise invalid("Confirm the exact recovered context may be processed by the connected model.")
        return Response(recover_mapping_checkpoint(request.user, session_id, key(request),
            source_run_id=data.get("source_run_id"), ordinal=data.get("ordinal"),
            expected_checkpoint_digest=data.get("expected_checkpoint_digest"),
            pending_request_digests=data.get("pending_request_digests"),
            selected_request_digests=data.get("selected_request_digests"),
            cancelled_generation=data.get("cancelled_generation"),
            structural_request_digests=data.get("structural_request_digests")), status=202)


class ContextOptionsView(CgsView):
    def get(self, request, session_id):
        if request.query_params:
            raise invalid()
        session = session_for(request.user, session_id, capability={"read_source", "delegate_draft"})
        return Response(context_options(session.workspace))


class RunView(CgsView):
    def get(self, request, session_id, run_id):
        session = session_for(request.user, session_id, capability={"read_source"})
        from .review_refresh import completed_run_token
        run = session.runs.only("id", "state", "budget_id").filter(pk=run_id).first()
        if not run:
            raise resource_unavailable()
        token = completed_run_token(run)
        if token and token == request.headers.get("X-CGS-Run-Refresh"):
            response = Response({"unchanged": True, "refresh_token": token})
        else:
            # Do not load the large report/payloads until a full response is needed.
            run = session.runs.defer("context", "authority").filter(pk=run_id).first()
            if not run:
                raise resource_unavailable()
            result = run_public(run, include_proposals=True)
            # Never attach a cache hint to a response assembled across a detected write.
            if token and token == completed_run_token(run):
                result["refresh_token"] = token
            response = Response(result)
        response["Cache-Control"] = "private, no-store"
        return response

    def post(self, request, session_id, run_id):
        data = require_object(request.data, {"operation", "expected_limit_tokens", "limit_tokens", "expected_review_token",
                                             "ordinal", "expected_checkpoint_digest"})
        operation = data.get("operation")
        if operation == "review_checkpoint":
            from .checkpoint_review import open_checkpoint_review
            if set(data) != {"operation", "ordinal", "expected_checkpoint_digest"}:
                raise invalid()
            return Response(open_checkpoint_review(request.user, session_id, run_id, key(request),
                data["ordinal"], data["expected_checkpoint_digest"]), status=201)
        capability = {"read_source", "delegate_draft"} if operation in ("expand_budget", "acknowledge_budget") else {"read_source"}
        with transaction.atomic():
            session = session_for(request.user, session_id, capability=capability, lock=True)
            run = session.runs.select_for_update().filter(pk=run_id).first()
            if not run:
                raise resource_unavailable()
            from .inference_budget import acknowledge_budget, budget_public, expand_budget
            if operation == "expand_budget":
                if set(data) != {"operation", "expected_limit_tokens", "limit_tokens"}:
                    raise invalid()
                expand_budget(run, data.get("expected_limit_tokens"), data.get("limit_tokens"))
                return Response(run_public(run))
            if operation == "acknowledge_budget":
                if set(data) != {"operation", "expected_limit_tokens", "expected_review_token"}:
                    raise invalid()
                acknowledge_budget(run, data.get("expected_limit_tokens"), data.get("expected_review_token"))
                return Response(run_public(run))
            if set(data) != {"operation"}:
                raise invalid()
            if operation == "pause":
                changed = request_pause(run)
                if changed:
                    run.save(update_fields=sorted(changed | {"updated_at"}))
                return Response(run_public(run))
            if operation == "cancel" and run.state in ("queued", "running", "paused"):
                run.state = "cancelled"
            elif operation == "resume" and run.state == "paused":
                current_run_basis(run)
                if "direct_draft_pipeline" in run.report:
                    from .direct_pipeline import can_resume
                    if not can_resume(run):
                        raise invalid("The provisional direct analysis requires review before further processing.")
                budget = budget_public(run)
                if budget is not None and budget["lineage_active"]:
                    from .services import conflict
                    raise conflict("Another analysis in this checkpoint recovery chain is active.")
                if budget is not None and not budget["can_resume"]:
                    raise invalid("Review the cumulative token budget and approve a sufficient increase before resuming.")
                from .models import AuthoringConnection
                connection = AuthoringConnection.objects.select_for_update().get(pk=run.connection_id)
                if not connection.enabled or not connection.plan_enabled or not connection.spending_confirmed or (
                        run.model not in {item["id"] for item in connection.catalog}):
                    raise invalid("Reconnect the same account, confirm its usage settings and refresh its model list before resuming.")
                if connection.generation != run.connection_generation:
                    run.report["connection_renewals"] = [*run.report.get("connection_renewals", []),
                                                         str(run.connection_generation)]
                    run.connection_generation = connection.generation
                hold = run.report.get("broader_mapping_hold")
                if isinstance(hold, dict) and hold.get("status") == "pending":
                    run.report["broader_mapping_hold"] = {**hold, "status": "released", "released_at": timezone.now().isoformat()}
                run.state = "queued"
            else:
                raise invalid("This action is unavailable for the current analysis state.")
            run.generation = uuid4()
            run.lease_until = None
            run.error_code = ""
            run.report.pop(PAUSE_FLAG, None)
            run.save(update_fields=["state", "generation", "lease_until", "error_code", "updated_at",
                                    "report", "connection_generation"])
            return Response(run_public(run))


class ProposalView(CgsView):
    def post(self, request, session_id, run_id, proposal_id):
        data = require_object(request.data, {"decision", "payload", "expected_revision", "explicit_dependencies", "group", "confirm_polarity", "clarification"})
        return Response(review(request.user, session_id, run_id, proposal_id, data))


class GraphRepairView(CgsView):
    def get(self, request, session_id, run_id):
        from .repair_review import graph_review
        if request.query_params:
            raise invalid()
        return Response(graph_review(request.user, session_id, run_id))


class DirectReviewView(CgsView):
    def get(self, request, session_id, run_id):
        from .direct_review import direct_review
        if request.query_params:
            raise invalid()
        response = Response(direct_review(request.user, session_id, run_id))
        response["Cache-Control"] = "private, no-store"
        return response


class FeedbackQuestionPreviewView(CgsView):
    def get(self, request, session_id, run_id, feedback_index):
        from .feedback_review import feedback_question_preview
        if request.query_params:
            raise invalid()
        response = Response(feedback_question_preview(request.user, session_id, run_id, feedback_index))
        response["Cache-Control"] = "private, no-store"
        return response


class RepairProposalView(CgsView):
    def post(self, request, session_id, run_id):
        from .repair_proposal import create_repair_proposal
        data = require_object(request.data, {"snapshot_token", "kind", "payload", "support", "feedback_origin"})
        return Response(create_repair_proposal(request.user, session_id, run_id, key(request), data), status=201)


class SaveView(CgsView):
    def post(self, request, session_id, run_id):
        data = require_object(request.data, {"selection"})
        return Response(save_selection(request.user, session_id, run_id, key(request), data))


class ReviewDependencyPreviewView(CgsView):
    def post(self, request, session_id, run_id):
        from .services import review_dependency_preview
        data = require_object(request.data, {"proposal_ids"})
        response = Response(review_dependency_preview(request.user, session_id, run_id, data.get("proposal_ids")))
        response["Cache-Control"] = "private, no-store"
        return response


class BulkReviewView(CgsView):
    def post(self, request, session_id, run_id):
        data = require_object(request.data, {"selection"})
        return Response(bulk_review(request.user, session_id, run_id, data.get("selection")))


class WorkspaceView(CgsView):
    def get(self, request, workspace_id):
        workspace = workspace_for(request.user, workspace_id, capability={"read_source"})
        return Response({"workspace": workspace_public(workspace),
                         "sessions": [session_public(s) for s in workspace.sessions.order_by("-updated_at")],
                         "records": [record_public(r) for r in workspace.records.filter(active=True).order_by("kind", "id")]})


class SavedRecordView(CgsView):
    def get(self, request, workspace_id, record_id):
        workspace = workspace_for(request.user, workspace_id, capability={"read_source"})
        record = workspace.records.filter(pk=record_id).first()
        if not record:
            raise resource_unavailable()
        result = {"record": record_public(record), "history": [revision_public(r) for r in
                   record.history.select_related("proposal__run")]}
        target = request.query_params.get("reverse")
        if target is not None:
            if not target.isdigit() or len(target) > 18:
                raise invalid()
            result["reversal"] = propose_reversal(record, int(target))
        return Response(result)

    def post(self, request, workspace_id, record_id):
        data = require_object(request.data, {"operation", "expected_revision", "payload", "target_revision"})
        return Response(edit_saved(request.user, workspace_id, record_id, key(request), data))


class NotePromotionView(CgsView):
    def post(self, request, workspace_id, record_id):
        from .development import promote_note
        data = require_object(request.data, {"expected_revision", "expected_workspace_revision", "kind", "payload"})
        return Response(promote_note(request.user, workspace_id, record_id, key(request), data), status=201)


class ReuseComparisonView(CgsView):
    def get(self, request, workspace_id, record_id):
        from .development import compare_reuse
        if request.query_params:
            raise invalid()
        return Response(compare_reuse(request.user, workspace_id, record_id))


class ManualRecordView(CgsView):
    def post(self, request, workspace_id):
        data = require_object(request.data, {"kind", "payload", "expected_revision"})
        return Response(create_manual_record(request.user, workspace_id, key(request), data), status=201)


class ReusePersonalView(CgsView):
    def post(self, request, workspace_id):
        data = require_object(request.data, {"world_id", "selection"})
        return Response(reuse_personal_records(request.user, workspace_id, key(request), data), status=201)


class LegacyImportView(CgsView):
    def get(self, request, workspace_id):
        from .legacy_import import preview_legacy_import
        if request.query_params:
            raise invalid()
        return Response(preview_legacy_import(request.user, workspace_id))

    def post(self, request, workspace_id):
        from .legacy_import import confirm_legacy_import
        data = require_object(request.data, {"operation", "reviewed_digest", "groups"})
        return Response(confirm_legacy_import(request.user, workspace_id, key(request), data), status=201)


class PublicationView(CgsView):
    def get(self, request, workspace_id):
        params = request.query_params
        if not params:
            return Response({"publications": pending_publications(request.user, workspace_id)})
        if set(params) != {"receipt"} or len(params.getlist("receipt")) != 1:
            raise invalid("Choose an exact publication receipt.")
        result = publication_status(request.user, workspace_id, parse_id(params["receipt"], "receipt"))
        return Response(result)

    def post(self, request, workspace_id):
        data = require_object(request.data, {"operation", "selection", "reviewed_digest", "receipt_id"})
        if data.get("operation") == "cancel":
            if set(data) != {"operation", "receipt_id"}:
                raise invalid("Choose an exact publication receipt to cancel.")
            return Response(cancel_publication(request.user, workspace_id, parse_id(data["receipt_id"], "receipt_id")))
        if "receipt_id" in data:
            raise invalid()
        if data.get("operation") == "preview":
            workspace = workspace_for(request.user, workspace_id, capability={"publish_world", "read_source"})
            return Response(preview_publication(workspace, data.get("selection")))
        if data.get("operation") == "publish":
            result = publish(request.user, workspace_id, key(request), data)
            return Response(result, status=202 if result.get("state") == "queued" else 200)
        raise invalid()
