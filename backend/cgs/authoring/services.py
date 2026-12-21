"""Session intake, review and versioned project changes."""
from hashlib import sha256
from base64 import b64decode
from binascii import Error as Base64Error
import os
from uuid import UUID, uuid4

from django.db import transaction
from django.db.models import F, Max, Prefetch

from cgs.api import CgsError, resource_unavailable
from cgs.worlds.models import WikiEntry, WikiEvent
from cgs.worlds.services import digest_json
from .access import authority, session_for, wiki_revision, workspace_for
from .contracts import KINDS, ContractError, ambiguous_attribute_polarity, validate_content, validate_graph, region_spans
from .review_context import reviewed_field_changes
from .models import (
    AuthoringConnection, AuthoringDecision, AuthoringProposal, AuthoringReceipt, AuthoringRecord, AuthoringRegion,
    AuthoringRevision, AuthoringRun, AuthoringSession, AuthoringSource, AuthoringWorkspace,
)


MAX_SOURCE_CHARS = 500_000
MAX_SESSION_CHARS = 1_000_000


def invalid(message="Check the submitted values."):
    return CgsError(400, "INVALID_AUTHORING_INPUT", message)


def conflict(message="The authoring state changed. Reopen the current revision."):
    return CgsError(409, "AUTHORING_CHANGED", message)


def uuid_value(value):
    try:
        result = UUID(value)
        if str(result) != value:
            raise ValueError
        return result
    except (ValueError, TypeError, AttributeError):
        raise invalid("Provide a valid record identity.") from None


def text_value(value, limit, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()) or "\x00" in value:
        raise invalid()
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise invalid() from None
    return value


def check_receipt(workspace, key, operation, payload):
    digest = digest_json(payload)
    old = AuthoringReceipt.objects.filter(workspace=workspace, key=key).first()
    if old:
        if old.operation != operation or old.digest != digest:
            raise CgsError(409, "KEY_REUSED", "The request key was already used for a different action.")
        return old, digest
    return None, digest


def source_public(source, *, include_text=True):
    result = {"id": str(source.id), "kind": source.kind, "label": source.label, "digest": source.digest,
              "ordinal": source.ordinal, "parent_id": str(source.parent_id) if source.parent_id else None,
              "lineage_kind": source.lineage_kind, "original_digest": source.original_digest,
              "start_ms": source.start_ms, "end_ms": source.end_ms, "characters": len(source.text)}
    if include_text:
        result["text"] = source.text
    return result


def workspace_public(workspace):
    return {"id": str(workspace.id), "world_id": str(workspace.world_id) if workspace.world_id else None,
            "world_name": workspace.world.title if workspace.world_id else "Personal inbox", "revision": workspace.revision}


def session_public(session):
    return {"id": str(session.id), "title": session.title, "workspace_id": str(session.workspace_id),
            "revision": session.revision, "updated_at": session.updated_at, "focus": session.focus}


def record_public(record):
    return {"id": str(record.id), "kind": record.kind, "revision": record.revision, "payload": record.payload,
            "active": record.active, "evidence": record.evidence,
            "canonical_id": str(record.canonical_id) if record.canonical_id else None, "canonical_kind": record.canonical_kind}


def proposal_public(proposal):
    return {"id": str(proposal.id), "record_id": str(proposal.record_id), "kind": proposal.kind,
            "operation": proposal.operation, "payload": proposal.payload, "original": proposal.original,
            "before": proposal.before,
            "canonical_id": str(proposal.canonical_id) if proposal.canonical_id else None,
            "evidence": proposal.evidence, "dependencies": proposal.dependencies, "explicit_dependencies": proposal.explicit_dependencies, "group": proposal.group,
            "decision": proposal.decision, "review_revision": proposal.review_revision,
            "routine_eligible": routine_eligible(proposal),
            "polarity_review_required": ambiguous_attribute_polarity(proposal.payload),
            "expected_revision": proposal.expected_revision,
            "decision_history": [{"revision": d.revision, "decision": d.decision, "reason": d.reason,
                                  "dependencies": d.dependencies, "explicit_dependencies": d.explicit_dependencies,
                                  "group": d.group, "created_at": d.created_at} for d in proposal.decisions.all()]}


def run_public(run, include_proposals=False):
    from .inference_budget import budget_public
    regions = list(run.regions.values("ordinal", "source_id", "start", "end", "stage", "completed_at", "usage", "attempts"))
    usage_keys = {"input_tokens", "output_tokens", "total_tokens"} | {key for region in regions for key in region["usage"]}
    usage = {key: sum(r["usage"].get(key, 0) for r in regions) for key in sorted(usage_keys)}
    result = {"id": str(run.id), "state": run.state, "model": run.model, "method": run.method,
              "error_code": run.error_code, "report": run.report, "usage": usage, "budget": budget_public(run),
              "source_ids": run.source_ids,
              "source_revision": run.source_revision, "workspace_revision": run.workspace_revision,
              "review_workspace_revision": run.review_workspace_revision,
              "wiki_revision": run.wiki_revision, "regions": regions, "created_at": run.created_at}
    if run.state == "paused" and "direct_draft_pipeline" in run.report:
        from .direct_pipeline import can_resume
        result["direct_resume_available"] = can_resume(run)
    if include_proposals:
        if run.state == "paused":
            from .checkpoint_review import checkpoint_review_info
            result["checkpoint_review_available"] = checkpoint_review_info(run)
        from .semantic_review import proposal_order_questions
        proposals = list(run.proposals.order_by("created_at", "id").prefetch_related("decisions"))
        individual_review = {finding["owner"] for finding in proposal_order_questions(proposals, set(run.source_ids))}
        result["proposals"] = [proposal_public(p) for p in proposals]
        for row in result["proposals"]:
            if row["record_id"] in individual_review or "direct_draft_pipeline" in run.report:
                row["routine_eligible"] = False
    return result


def create_session(owner, key, title, world_id=None, focus=None):
    title = text_value(title, 150)
    if world_id:
        world_id = uuid_value(world_id)
    focus = focus or {}
    if not isinstance(focus, dict) or set(focus) - {"entry", "event"} or len(focus) > 1:
        raise invalid("Choose one current Wiki record as context.")
    with transaction.atomic():
        authority(owner.pk, world_id, capability={"read_source"}, lock=True)
        workspace, _ = AuthoringWorkspace.objects.get_or_create(owner=owner, world_id=world_id)
        workspace = AuthoringWorkspace.objects.select_for_update().get(pk=workspace.pk)
        old, digest = check_receipt(workspace, key, "create_session", {"title": title, "focus": focus})
        if old:
            return old.result
        if focus:
            kind, rid = next(iter(focus.items()))
            model = WikiEntry if kind == "entry" else WikiEvent
            field = "name"
            item = model.objects.filter(pk=uuid_value(rid), wiki_id=world_id).values(field).first()
            if not world_id or not item:
                raise resource_unavailable()
            focus = {"kind": kind, "id": rid, "label": item[field]}
        session = AuthoringSession.objects.create(workspace=workspace, title=title, focus=focus)
        result = session_public(session)
        # Receipt JSON must contain only replayable primitives.
        result["updated_at"] = session.updated_at.isoformat()
        AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="create_session", digest=digest, result=result)
        return result


def add_source(owner, session_id, key, data):
    label = text_value(data.get("label"), 150)
    text = text_value(data.get("text"), MAX_SOURCE_CHARS)
    if data.get("kind") not in AuthoringSource.Kind.values:
        raise invalid("Choose the source type.")
    for name in ("start_ms", "end_ms"):
        if data.get(name) is not None and (type(data[name]) is not int or not 0 <= data[name] <= 2**63 - 1):
            raise invalid("Check source timing.")
    if data.get("start_ms") is not None and data.get("end_ms") is not None and data["end_ms"] < data["start_ms"]:
        raise invalid("Check source timing.")
    with transaction.atomic():
        session = session_for(owner, session_id, capability={"read_source"}, lock=True)
        workspace = session.workspace
        old, digest = check_receipt(workspace, key, "add_source", {**data, "session_id": str(session.id)})
        if old:
            return old.result
        parent = None
        if data.get("parent_id"):
            parent = session.sources.filter(id=uuid_value(data["parent_id"])).first()
            if not parent:
                raise resource_unavailable()
        lineage = data.get("lineage_kind", "independent")
        if lineage not in ("independent", "revision", "rendition") or bool(parent) != (lineage != "independent"):
            raise invalid("Choose the earlier source and the type of its relationship together.")
        original_bytes = None
        if data.get("original_base64") is not None:
            encoded = text_value(data["original_base64"], 3_000_000)
            try:
                original_bytes = b64decode(encoded, validate=True)
                if original_bytes.decode("utf-8-sig") != text:
                    raise ValueError
            except (Base64Error, UnicodeError, ValueError):
                raise invalid("The original file and submitted UTF-8 text differ.") from None
        prior = list(session.sources.values_list("text", flat=True))
        if sum(map(len, prior)) + len(text) > MAX_SESSION_CHARS:
            raise invalid("This session exceeds the supported source size. Keep the original in another session.")
        ordinal = (session.sources.aggregate(n=Max("ordinal"))["n"] or 0) + 1
        source = AuthoringSource.objects.create(
            session=session, kind=data["kind"], label=label, text=text,
            digest=sha256(text.encode("utf-8")).hexdigest(), ordinal=ordinal, parent=parent,
            lineage_kind=lineage, original_bytes=original_bytes,
            original_digest=sha256(original_bytes).hexdigest() if original_bytes is not None else "",
            start_ms=data.get("start_ms"), end_ms=data.get("end_ms"))
        session.revision += 1
        session.save(update_fields=["revision", "updated_at"])
        result = source_public(source, include_text=False)
        AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="add_source", digest=digest, result=result)
        return result


def assign_session(owner, session_id, key, world_id):
    """Attach a personal session to an owned/editable world before draft application."""
    world_id = uuid_value(world_id)
    with transaction.atomic():
        session = AuthoringSession.objects.filter(pk=session_id, workspace__owner=owner).first()
        if not session:
            raise resource_unavailable()
        authority(owner.pk, world_id, capability={"read_source"}, lock=True)
        destination, _ = AuthoringWorkspace.objects.get_or_create(owner=owner, world_id=world_id)
        destination = AuthoringWorkspace.objects.select_for_update().get(pk=destination.pk)
        old, digest = check_receipt(destination, key, "assign_session", {"session_id": str(session_id), "world_id": str(world_id)})
        if old:
            return old.result
        origin = AuthoringWorkspace.objects.select_for_update().get(pk=session.workspace_id)
        session = AuthoringSession.objects.select_for_update().get(pk=session.pk)
        if origin.world_id is not None or session.workspace_id != origin.pk:
            raise conflict("Only a personal inbox session can be assigned by this action.")
        if AuthoringRevision.objects.filter(proposal__run__session=session).exists():
            raise conflict("This session has saved personal draft records. Reuse selected material with its origin instead.")
        # The session identity survives assignment. Its intake and analysis
        # receipts must move too so a client retry cannot duplicate either.
        source_ids = [str(item) for item in session.sources.values_list("pk", flat=True)]
        run_ids = [str(item) for item in session.runs.values_list("pk", flat=True)]
        from django.db.models import Q
        receipts = origin.receipts.filter(Q(operation="add_source", result__id__in=source_ids) |
                                          Q(operation="start_run", result__run_id__in=run_ids))
        if destination.receipts.filter(key__in=receipts.values_list("key", flat=True)).exists() or receipts.filter(key=key).exists():
            raise conflict("A request identity in the destination conflicts with this session's receipt history.")
        receipts.update(workspace=destination)
        session.runs.exclude(state="cancelled").update(state="superseded", generation=uuid4(), lease_until=None,
                                                        error_code="session_scope_changed")
        session.workspace = destination
        session.revision += 1
        session.save(update_fields=["workspace", "revision", "updated_at"])
        result = {"session_id": str(session.pk), "workspace_id": str(destination.pk), "revision": session.revision}
        AuthoringReceipt.objects.create(workspace=destination, key=key, operation="assign_session", digest=digest, result=result)
        return result


def rejection_targets(peers):
    targets = {}
    for peer in peers:
        if peer["operation"] == "create":
            anchors = sorted({e.get("support_id", e.get("id")) for e in peer["evidence"] if e.get("support_id") or e.get("id")})
            targets[str(peer["record_id"])] = {"kind": peer["kind"], "title": peer["payload"]["title"],
                                               "canonical": str(peer["canonical_id"]) if peer.get("canonical_id") else None,
                                               "source_support": anchors}
    return targets


def rejection_signature(proposal, targets):
    """Compare rejected material using stable evidence and target meaning."""
    payload = proposal["payload"]
    links = [{**link, "target": targets.get(link["target"], link["target"])} for link in payload["links"]]
    evidence = sorted({e.get("support_id", e.get("id")) for e in proposal["evidence"] if e.get("support_id") or e.get("id")})
    return digest_json({"kind": proposal["kind"], "operation": proposal["operation"], "payload": {**payload, "attributes": payload.get("attributes", []), "links": links},
                        "source_support": evidence})


def context_signature(context):
    comparable = {key: value for key, value in context.items() if key != "rejected"}
    # Review metadata is derived from the current record's immutable revision;
    # retain rejection compatibility with earlier contexts for that same revision.
    if "records" in comparable:
        comparable["records"] = [{key: value for key, value in record.items() if key != "reviewed_changes"}
                                 for record in comparable["records"]]
    return digest_json(comparable)


def explicit_context_scope(value, include_wiki, include_workspace):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"workspace_ids", "wiki_ids", "read_only_ids"}:
        raise invalid("Choose exact context records and any read-only references.")
    scope = {}
    for field, identifiers in value.items():
        if not isinstance(identifiers, list) or len(identifiers) > 2500:
            raise invalid("Choose a valid context record selection.")
        selected = {str(uuid_value(item)) for item in identifiers}
        if len(selected) != len(identifiers):
            raise invalid("A context record was selected more than once.")
        scope[field] = sorted(selected)
    workspace_ids, wiki_ids = set(scope["workspace_ids"]), set(scope["wiki_ids"])
    if (workspace_ids and not include_workspace or wiki_ids and not include_wiki or
            not set(scope["read_only_ids"]) <= workspace_ids | wiki_ids):
        raise invalid("Reserve only selected current context records.")
    return scope


def context_options(workspace):
    records = [{"id": str(record.pk), "kind": record.kind, "title": record.payload["title"],
                "linked_ids": sorted({link["target"] for link in record.payload["links"]})}
               for record in workspace.records.filter(active=True).order_by("kind", "id")]
    wiki = []
    if workspace.world_id:
        wiki.extend({"id": str(row.pk), "kind": row.kind, "title": row.name}
                    for row in WikiEntry.objects.filter(wiki_id=workspace.world_id, author_only=False).order_by("kind", "id"))
        wiki.extend({"id": str(row.pk), "kind": "event", "title": row.name}
                    for row in WikiEvent.objects.filter(wiki_id=workspace.world_id, node_kind="occurrence").order_by("id"))
    return {"workspace": records, "wiki": wiki}


def permitted_context(workspace, include_wiki, include_workspace, scope=None, selected_source_ids=()):
    records = []
    if include_workspace:
        histories = AuthoringRevision.objects.select_related("proposal", "receipt").order_by("revision")
        selected = workspace.records.filter(active=True).order_by("id").prefetch_related(Prefetch("history", queryset=histories))
        if scope is not None:
            selected = selected.filter(pk__in=scope["workspace_ids"])
        for record in selected:
            item = {"id": str(record.pk), "kind": record.kind, "payload": record.payload, "revision": record.revision,
                    "canonical_id": str(record.canonical_id) if record.canonical_id else None, "canonical_kind": record.canonical_kind}
            changes = reviewed_field_changes(record.history.all())
            if changes:
                item["reviewed_changes"] = changes
            records.append(item)
    # No author-only Wiki content, private sources, user details or unrelated records
    # are retrieved. Only the explicitly selected world catalog is included.
    wiki = []
    if include_wiki and workspace.world_id:
        entries = WikiEntry.objects.filter(wiki_id=workspace.world_id, author_only=False).order_by("id")
        events = WikiEvent.objects.filter(wiki_id=workspace.world_id, node_kind="occurrence").order_by("id")
        if scope is not None:
            entries = entries.filter(pk__in=scope["wiki_ids"])
            events = events.filter(pk__in=scope["wiki_ids"])
        for entry in entries:
            wiki.append({"id": str(entry.id), "kind": entry.kind, "title": entry.name, "record_type": "entry",
                         "overview": entry.overview})
        for event in events:
            wiki.append({"id": str(event.id), "kind": "event", "title": event.name, "record_type": "event",
                         "description": event.description, "summary": event.summary,
                         "date_precision": event.date_precision, "tick": event.tick,
                         "start_tick": event.start_tick, "end_tick": event.end_tick})
    rejections = []
    if include_workspace and scope is None:
        by_run = {}
        selected_sources = set(selected_source_ids)
        for proposal in AuthoringProposal.objects.filter(run__session__workspace=workspace, decision="reject").select_related("run"):
            # A rejected, unsaved proposal may contain facts from prior private
            # input. Current source consent must cover its complete origin.
            if not set(proposal.run.source_ids) <= selected_sources:
                continue
            if proposal.run_id not in by_run:
                peers = list(proposal.run.proposals.values("record_id", "kind", "operation", "payload", "evidence", "canonical_id"))
                by_run[proposal.run_id] = ({row["record_id"]: row for row in peers}, rejection_targets(peers))
            peers, targets = by_run[proposal.run_id]
            prior = peers[proposal.record_id]
            rejections.append({"id": str(proposal.id), "kind": proposal.kind, "payload": proposal.payload,
                               "source_ids": proposal.run.source_ids, "meaning_signature": rejection_signature(prior, targets),
                               "context_signature": context_signature(proposal.run.context)})
    result = {"records": records, "wiki_catalog": wiki, "rejected": rejections}
    if scope is not None:
        selected_ids = {record["id"] for record in records}
        wiki_ids = {record["id"] for record in wiki}
        if selected_ids != set(scope["workspace_ids"]) or wiki_ids != set(scope["wiki_ids"]):
            raise resource_unavailable()
        reserved = set(scope["read_only_ids"])
        # A retained draft and its exact canonical identity share the same fence.
        for record in records:
            if record["id"] in reserved and record["canonical_id"]:
                reserved.add(record["canonical_id"])
        for record in records:
            if record["id"] in reserved or record["canonical_id"] in reserved:
                record["write_reserved"] = True
                reserved.add(record["id"])
            excluded_links = [link for link in record["payload"]["links"] if link["target"] not in selected_ids]
            if excluded_links and not record.get("write_reserved"):
                raise invalid("Select the linked records needed to preserve editable values, or reserve the record for reference.")
            if excluded_links:
                record["payload"] = {**record["payload"], "links": [link for link in record["payload"]["links"]
                                      if link["target"] in selected_ids]}
        for record in wiki:
            if record["id"] in reserved:
                record["write_reserved"] = True
        result["context_scope"] = {**scope, "read_only_ids": sorted(reserved & (selected_ids | wiki_ids)),
            "instruction": "Read-only identities are available for reference or confirmation. Never propose an update or canonical change to them. Excluded records and historical rejected proposals are outside this selected task context."}
    return result


def analysis_inputs(data):
    method = data.get("method", "selective")
    if method not in ("direct", "staged", "selective", "direct_draft"):
        raise invalid("Choose an interpretation method.")
    reuse = data.get("reuse_completed_reads", False)
    if type(reuse) is not bool:
        raise invalid("Choose whether to reuse previous completed source readings.")
    source_ids = data.get("source_ids")
    if not isinstance(source_ids, list) or len(source_ids) != len(set(map(str, source_ids))) or not source_ids:
        raise invalid("Select the source material.")
    return method, reuse, source_ids


def analysis_sources(session, source_ids, *, with_text=True):
    fields = ("id", "text") if with_text else ("id",)
    sources = list(session.sources.filter(id__in=[uuid_value(i) for i in source_ids]).only(*fields).order_by("ordinal"))
    if len(sources) != len(source_ids):
        raise resource_unavailable()
    return sources


def experimental_optimizations_enabled():
    return os.environ.get("CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED") == "1"


def analysis_plan(session, sources, data, method, model, reuse, *, preview=False):
    from .analysis import compact_source_read_basis, source_read_basis
    from .analysis_preflight import completed_candidates, preflight_summary, select_base, select_readings

    compare = preview or "preflight_token" in data
    explicit_profile = data.get("experimental_optimizations")
    compact_source = data.get("compact_source_responses", False)
    if type(compact_source) is not bool or (compact_source and explicit_profile is not True):
        raise invalid("Compact source responses require the explicit experimental optimization profile.")
    compact_feedback = data.get("compact_feedback_responses", False)
    if type(compact_feedback) is not bool or (compact_feedback and (explicit_profile is not True or
            data.get("synthesis_transport") != "packed" or method == "direct_draft" or data.get("seeded_parallel_mapping") is True)):
        raise invalid("Compact feedback responses require an explicit ordinary Packed optimization profile.")
    compact_incremental_global = data.get("compact_incremental_global_context", False)
    if type(compact_incremental_global) is not bool or (compact_incremental_global and (explicit_profile is not True or
            data.get("synthesis_transport") != "packed" or method == "direct_draft" or data.get("seeded_parallel_mapping") is True or not reuse)):
        raise invalid("Compact incremental global context requires explicit ordinary Packed optimization and reading reuse.")
    seeded_mapping = data.get("seeded_parallel_mapping", False)
    if type(seeded_mapping) is not bool or (seeded_mapping and explicit_profile is not True):
        raise invalid("Seeded parallel mapping requires the explicit experimental optimization profile.")
    affinity_mapping = data.get("source_affinity_mapping", False)
    if type(affinity_mapping) is not bool or (affinity_mapping and (explicit_profile is not True or seeded_mapping)):
        raise invalid("Source-affinity ordinary mapping requires the experimental profile without independent mapping.")
    if "experimental_optimizations" in data and type(explicit_profile) is not bool:
        raise invalid("Choose whether to enable experimental optimizations.")
    parallel_workers = data.get("parallel_workers", 2)
    if type(parallel_workers) is not int or parallel_workers not in (2, 3) or ("parallel_workers" in data and explicit_profile is not True):
        raise invalid("Choose two or three concurrent requests under the explicit experimental optimization profile.")
    if explicit_profile:
        if not experimental_optimizations_enabled():
            raise CgsError(409, "AUTHORING_OPTIMIZATIONS_DISABLED", "Experimental optimizations are currently disabled.")
        if method == "direct_draft" or data.get("synthesis_transport") != "packed":
            raise invalid("The experimental optimization profile requires the Packed interpretation transport.")
    if method == "direct_draft":
        from .direct_pipeline import compact_enabled, enabled
        if not enabled():
            raise CgsError(409, "DIRECT_STRATEGY_DISABLED", "Experimental direct drafting is currently disabled.")
        if reuse:
            raise invalid("Experimental direct drafting must start with a fresh independent reading.")
        if data.get("synthesis_transport", "standard") not in ("standard", "packed"):
            raise invalid("Choose an enabled direct drafting protocol.")
        if data.get("synthesis_transport") == "packed" and not compact_enabled():
            raise CgsError(409, "DIRECT_COMPACT_DISABLED", "The compact direct drafting protocol is currently disabled.")
    candidates = completed_candidates(session, {str(source.pk) for source in sources},
                                      compare_context=bool(model)) if reuse or compare else []
    if not model:
        # Reopen a completed review without a connected account or any project comparison.
        return None, None, {}, preflight_summary(session, sources, "", method, None, {}, candidates, None, {}, 0)
    workspace = session.workspace
    include_wiki, include_workspace = data.get("include_wiki") is True, data.get("include_workspace") is True
    scope = explicit_context_scope(data.get("context_scope"), include_wiki, include_workspace)
    context = permitted_context(workspace, include_wiki, include_workspace, scope,
                                selected_source_ids=[str(source.pk) for source in sources])
    if seeded_mapping and (workspace.world_id is not None or
                           any(context.get(key) for key in ("records", "wiki_catalog", "rejected", "browsing_context"))):
        raise invalid("Seeded parallel mapping currently requires unassigned authoring without selected saved context.")
    if data.get("include_wiki") is True and session.focus:
        candidate = next((item for item in context["wiki_catalog"] if item["id"] == session.focus.get("id")), None)
        if candidate:
            context["browsing_context"] = {**candidate, "meaning": "Selected record is context only, not a new fact or asserted date."}
    read_basis = compact_source_read_basis(2) if compact_source else source_read_basis()
    report = {"read_basis": read_basis, "reuse_requested": reuse, "synthesis_contract": 5,
              "context_followup_policy": 2}
    transport = data.get("synthesis_transport", "standard" if method == "direct_draft" else os.environ.get("CGS_AUTHORING_SYNTHESIS_TRANSPORT", "standard"))
    if transport not in ("standard", "schema", "packed"):
        if "synthesis_transport" in data:
            raise invalid("Choose a supported interpretation transport.")
        raise CgsError(503, "AUTHORING_TRANSPORT_UNAVAILABLE", "The local analysis transport configuration is invalid.")
    if transport != "standard":
        report["synthesis_transport"] = transport
    if explicit_profile:
        report["optimization_profile"] = "packed-v1"
        report["structural_reconciliation_precheck"] = True
        report["source_worker_limit"] = parallel_workers
        report["source_schedule"] = "work-conserving-v1"
        if compact_source:
            report["compact_source_responses"] = True
            report["compact_source_protocol"] = 2
        if compact_feedback:
            report["compact_feedback_responses"] = True
        if compact_incremental_global:
            # This changes only the follow-up request's representation. The
            # existing semantic checkpoint remains eligible for exact reuse.
            report["compact_incremental_global_context"] = True
        if seeded_mapping:
            report["seeded_parallel_mapping"] = True
            report["seeded_mapping_protocol"] = 2
        if affinity_mapping:
            report["source_affinity_mapping"] = True

    def enabled_flag(name):
        # Explicit browser choices take precedence over legacy deployment flags.
        return explicit_profile if explicit_profile is not None else os.environ.get(name) == "1"

    if transport == "packed" and method != "direct_draft":
        report["mapping_index_first"] = True
        if enabled_flag("CGS_AUTHORING_SUPPORT_TUPLES_ENABLED"):
            report["support_augmentation_tuples"] = True
    if method != "direct_draft" and enabled_flag("CGS_AUTHORING_SCOPED_RESYNTHESIS_ENABLED"):
        report["scoped_resynthesis_contract"] = 2
        if enabled_flag("CGS_AUTHORING_ENDPOINT_NARROW_CONTEXT_ENABLED"):
            report["endpoint_narrow_context"] = True
    if method != "direct_draft" and enabled_flag("CGS_AUTHORING_SUPPORT_AWARE_BATCHING_ENABLED"):
        report["support_aware_batching"] = True
    if method != "direct_draft" and enabled_flag("CGS_AUTHORING_MATERIALIZE_FEEDBACK_QUESTIONS_ENABLED"):
        report["materialize_feedback_questions"] = True
    reusable, summary = {}, None
    if reuse or compare:
        if method == "direct_draft":
            from .direct_pipeline import WINDOW_CHARS, WINDOW_OVERLAP
            readings, base = {}, None
            windows = sum(len(list(region_spans(source.text, size=WINDOW_CHARS, overlap=WINDOW_OVERLAP))) for source in sources)
        else:
            base = None if seeded_mapping else select_base(candidates, model, method, context, report)
            readings, windows = select_readings(session, sources, model, method, context, read_basis, base)
        if compact_incremental_global and not base and not preview:
            raise conflict("Compact incremental global context needs a compatible completed interpretation checkpoint.")
        if compare:
            summary = preflight_summary(session, sources, model, method, context, report, candidates, base, readings, windows)
        if reuse and not preview:
            if base:
                report.update(incremental_base=base, previous_candidate_basis=base.copy())
            # Only a real, opted-in run needs the selected payloads.
            by_id = AuthoringRegion.objects.annotate(basis=F("run__report__read_basis")).only(
                "ordinal", "result", "run_id").in_bulk([pk for group in readings.values() for pk in group])
            reusable = {span: [by_id[pk] for pk in group] for span, group in readings.items()}
    return context, report, reusable, summary


def analysis_preflight(owner, session_id, data):
    method, reuse, source_ids = analysis_inputs(data)
    model = text_value(data.get("model", ""), 150, empty=True)
    capability = {"read_source", "delegate_draft"} if model else {"read_source"}
    session = session_for(owner, session_id, capability=capability)
    sources = analysis_sources(session, source_ids, with_text=bool(model))
    return analysis_plan(session, sources, data, method, model, reuse, preview=True)[3]


def start_run(owner, session_id, key, data):
    from .inference_budget import valid_limit, preflight_initial_request
    from .models import AuthoringBudget

    limit = data.get("token_budget")
    if "token_budget" in data and not valid_limit(limit):
        raise invalid("Choose a positive whole-number cumulative token budget.")
    if data.get("allow_provider") is not True:
        raise invalid("Confirm the selected material may be processed by the connected model.")
    if data.get("experimental_optimizations") is True and (limit is None or "preflight_token" not in data):
        raise invalid("Check the analysis preview and set a cumulative token budget for experimental optimizations.")
    method, reuse, source_ids = analysis_inputs(data)
    with transaction.atomic():
        session = session_for(owner, session_id, capability={"delegate_draft", "read_source"}, lock=True)
        workspace = session.workspace
        old, digest = check_receipt(workspace, key, "start_run", {**data, "session_id": str(session.id)})
        if old:
            return old.result
        if method == "direct_draft":
            if data.get("approve_direct_draft") is not True or limit is None or "preflight_token" not in data:
                raise invalid("Check the analysis preview, confirm the experimental direct strategy and set a cumulative token budget.")
            if data.get("synthesis_transport") == "packed" and data.get("approve_direct_compact") is not True:
                raise invalid("Confirm the experimental compact direct drafting protocol.")
        sources = analysis_sources(session, source_ids)
        connection = AuthoringConnection.objects.select_for_update().filter(
            id=uuid_value(data.get("connection_id")), owner=owner, enabled=True, plan_enabled=True, spending_confirmed=True).first()
        if not connection:
            raise CgsError(409, "PLAN_NOT_READY", "Connect your plan and confirm credit use settings first.")
        from .provider import PLAN_LIMIT_ERRORS
        if AuthoringRun.objects.filter(connection=connection, state="paused", error_code__in=PLAN_LIMIT_ERRORS).exists():
            raise CgsError(409, "PLAN_USAGE_LIMIT", "An analysis reached the plan limit. Check usage settings and resume or cancel that analysis before starting a new one.")
        model = text_value(data.get("model"), 150)
        if model not in {m["id"] for m in connection.catalog}:
            raise invalid("Select a model from your connected account.")
        context, report, reusable, summary = analysis_plan(session, sources, data, method, model, reuse)
        if "preflight_token" in data and data["preflight_token"] != summary["token"]:
            raise CgsError(409, "ANALYSIS_PREFLIGHT_CHANGED", "Analysis options changed. Check the updated preview before starting.")
        # Pin context, sources, and authority to the submitted run.
        budget = None
        if limit is not None:
            from django.utils import timezone
            budget = AuthoringBudget.objects.create(limit_tokens=limit, approvals=[{
                "previous_limit_tokens": None, "limit_tokens": limit, "owner_id": str(owner.pk),
                "approved_at": timezone.now().isoformat(), "session_id": str(session.pk),
            }])
        run = AuthoringRun.objects.create(
            budget=budget,
            session=session, connection=connection, connection_generation=connection.generation, model=model,
            method=method, source_revision=session.revision, workspace_revision=workspace.revision,
            wiki_revision=wiki_revision(workspace.world_id),
            authority=authority(owner.pk, workspace.world_id, capability={"delegate_draft", "read_source"}),
            source_ids=[str(s.id) for s in sources], context=context, report=report)
        if method == "direct_draft":
            from .direct_pipeline import plan_regions
            plan_regions(run, sources, public_enabled=True)
        else:
            ordinal = 0
            regions = []
            for stage in ("extract", "audit", "recheck"):
                for source in sources:
                    for start, end in region_spans(source.text):
                        priors = reusable.get((source.pk, start, end, stage), [])
                        if not priors and (stage == "recheck" or (stage == "audit" and method == "selective")):
                            continue
                        for prior in priors or [None]:
                            reused = {}
                            if prior:
                                from django.utils import timezone
                                origin = prior.result.get("reused_from") or {"run_id": str(prior.run_id), "ordinal": prior.ordinal}
                                reused = {"result": {**prior.result, "reused_from": origin,
                                                     "read_basis": prior.result.get("read_basis", prior.basis)},
                                          "completed_at": timezone.now()}
                            regions.append(AuthoringRegion(run=run, ordinal=ordinal, source=source, start=start, end=end, stage=stage, **reused))
                            ordinal += 1
            if method == "selective":
                regions.append(AuthoringRegion(run=run, ordinal=ordinal, stage="plan_audit"))
            else:
                if method == "staged":
                    regions.append(AuthoringRegion(run=run, ordinal=ordinal, stage="interpret"))
                    ordinal += 1
                regions.append(AuthoringRegion(run=run, ordinal=ordinal, stage="plan_synthesis"))
            AuthoringRegion.objects.bulk_create(regions)
            preflight_initial_request(run)
        result = {"run_id": str(run.id)}
        AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="start_run", digest=digest, result=result)
        return result


def current_run_basis(run, *, require_connection=False):
    session = run.session
    workspace = session.workspace
    expected = authority(workspace.owner_id, workspace.world_id, capability={"delegate_draft", "read_source"})
    review_revision = run.review_workspace_revision if run.review_workspace_revision is not None else run.workspace_revision
    if (run.authority != expected or run.source_revision != session.revision or review_revision != workspace.revision or
            run.wiki_revision != wiki_revision(workspace.world_id)):
        raise conflict("The source, project or authoring permission changed. Review a fresh analysis.")
    if require_connection and (not run.connection.enabled or not run.connection.plan_enabled or not run.connection.spending_confirmed or
                               run.connection_generation != run.connection.generation):
        raise conflict("The connection changed. Reconnect and start a fresh analysis.")


def review(owner, session_id, run_id, proposal_id, data):
    with transaction.atomic():
        session = session_for(owner, session_id, lock=True)
        run = session.runs.select_for_update().filter(pk=run_id, state=AuthoringRun.State.COMPLETE).first()
        if not run:
            raise resource_unavailable()
        current_run_basis(run)
        proposal = run.proposals.select_for_update().filter(pk=proposal_id).first()
        if not proposal:
            raise resource_unavailable()
        if proposal.decision == "saved" or type(data.get("expected_revision")) is not int or proposal.review_revision != data["expected_revision"]:
            raise conflict()
        decision = data.get("decision")
        if decision not in ("pending", "accept", "reject", "defer", "open"):
            raise invalid()
        payload = data.get("payload", proposal.payload)
        try:
            validate_content(payload)
        except ContractError:
            raise invalid("Check the proposed fields.") from None
        polarity_confirmation = data.get("confirm_polarity", False)
        if type(polarity_confirmation) is not bool:
            raise invalid("Confirm the meaning of the affected attributes.")
        polarity_review = decision in ("accept", "open") and ambiguous_attribute_polarity(payload)
        if polarity_review and not polarity_confirmation:
            raise invalid("Review the original evidence and confirm the property value and denial before deciding.")
        old_group = proposal.group
        group = text_value(data["group"], 100, empty=True).strip() if "group" in data else old_group
        explicit = data.get("explicit_dependencies", proposal.explicit_dependencies)
        if not isinstance(explicit, list) or len(explicit) > 100:
            raise invalid("Choose valid explicit prerequisites.")
        explicit = sorted({str(uuid_value(value)) for value in explicit})
        structure_changed = group != old_group or explicit != sorted(proposal.explicit_dependencies)
        # A custom answer is author evidence. Preserve the model's original.
        edited = payload != proposal.payload or structure_changed
        if edited and decision != "pending":
            raise invalid("Review your revised proposal before deciding.")
        clarification = data.get("clarification")
        if "clarification" in data and (not isinstance(clarification, str) or not clarification.strip()
                                        or len(clarification) > 2000 or not edited or decision != "pending"):
            raise invalid("Attach a nonempty author clarification to a pending correction.")
        if decision == "open":
            payload = {**payload, "commitment": "open"}
        changed = payload != proposal.payload or structure_changed
        if proposal.review_revision == 0 and not proposal.decisions.exists():
            record_decision(proposal, "initial_proposal")
        if changed:
            existing = {str(r.pk) for r in session.workspace.records.filter(active=True)}
            possible = {str(r) for r in run.proposals.values_list("record_id", flat=True)}
            references = {link["target"] for link in payload["links"]}
            if references - (existing | possible):
                raise invalid("Choose valid linked project records.")
            if set(explicit) - (possible - {str(proposal.record_id)}):
                raise invalid("Choose explicit prerequisites from other proposals in this analysis.")
            dependencies = set(explicit) | (references & possible)
            dependencies.discard(str(proposal.record_id))
            proposal.dependencies = sorted(dependencies)
            proposal.explicit_dependencies = explicit
            proposal.group = group
        proposal.payload = payload
        proposal.decision = decision
        proposal.review_revision += 1
        if changed:
            marker = {"relation": "author_review_structure" if structure_changed else "author_revision",
                      "author_id": str(owner.pk), "review_revision": proposal.review_revision}
            if clarification is not None:
                marker.update(purpose="author_clarification", quote=clarification)
            proposal.evidence = [*proposal.evidence, marker]
        proposal.save()
        record_decision(proposal, "author_review_polarity_confirmed" if polarity_review else "author_review")
        if changed:
            invalidate_dependents(run, {str(proposal.record_id)}, {old_group, proposal.group} - {""}, {proposal.id})
        result = proposal_public(proposal)
        if "direct_draft_pipeline" in run.report:
            result["routine_eligible"] = False
        return result


def routine_eligible(proposal):
    payload = proposal.payload
    attributes = payload.get("attributes", [])
    return (proposal.decision == "pending" and proposal.operation == "create" and
            proposal.canonical_id is None and payload["commitment"] == "asserted" and not payload["alternatives"] and
            payload.get("basis") == "expressed" and payload.get("confidence") == "strong" and
            not ambiguous_attribute_polarity(payload) and
            all(a["commitment"] == "asserted" and a["polarity"] != "unknown" and a["value_kind"] != "unknown" for a in attributes) and
            len({a["field"].casefold() for a in attributes}) == len(attributes) and
            proposal.kind not in {"question", "alternative", "note", "claim", "relationship", "belief",
                                  "motive", "state", "rule"} and
            not any(e.get("relation") in ("opposes", "supersedes", "changed_prerequisite", "author_revision", "author_review_structure") for e in proposal.evidence))


def bulk_review(owner, session_id, run_id, selection):
    if not isinstance(selection, list) or not selection or len(selection) > 1000:
        raise invalid("Select the exact routine proposals to accept.")
    with transaction.atomic():
        session = session_for(owner, session_id, capability={"read_source"}, lock=True)
        run = session.runs.select_for_update().filter(pk=run_id, state=AuthoringRun.State.COMPLETE).first()
        if not run:
            raise resource_unavailable()
        current_run_basis(run)
        if "direct_draft_pipeline" in run.report:
            raise conflict("Review experimental direct-draft proposals individually.")
        revisions = {}
        for item in selection:
            if not isinstance(item, dict) or set(item) != {"id", "revision"} or type(item["revision"]) is not int:
                raise invalid()
            rid = uuid_value(item["id"])
            if rid in revisions:
                raise invalid()
            revisions[rid] = item["revision"]
        chosen = list(run.proposals.select_for_update().filter(pk__in=revisions))
        if len(chosen) != len(revisions) or any(not routine_eligible(p) or p.review_revision != revisions[p.id] for p in chosen):
            raise conflict("A selected proposal requires individual review or has changed.")
        from .semantic_review import ORDER_RELATIONS, proposal_order_questions
        ordering = {str(p.record_id) for p in chosen if any(link["relation"] in ORDER_RELATIONS for link in p.payload["links"])}
        if ordering and any(finding["owner"] in ordering
                            for finding in proposal_order_questions(run.proposals.all(), set(run.source_ids))):
            raise conflict("A selected ordering has an open source-backed question. Review it individually.")
        for proposal in chosen:
            if proposal.review_revision == 0 and not proposal.decisions.exists():
                record_decision(proposal, "initial_proposal")
            proposal.decision = "accept"
            proposal.review_revision += 1
            proposal.save(update_fields=["decision", "review_revision"])
            record_decision(proposal, "bulk_author_review")
        return {"accepted": [str(p.id) for p in chosen]}


def record_decision(proposal, reason):
    AuthoringDecision.objects.create(proposal=proposal, revision=proposal.review_revision,
                                     decision=proposal.decision, payload=proposal.payload,
                                     evidence=proposal.evidence, dependencies=proposal.dependencies,
                                     explicit_dependencies=proposal.explicit_dependencies, group=proposal.group, reason=reason)


def invalidate_dependents(run, targets, groups, excluded_ids):
    from .semantic_review import affected_proposals

    pending = list(run.proposals.select_for_update().exclude(pk__in=excluded_ids).exclude(decision="saved"))
    for proposal in affected_proposals(pending, targets, groups):
        if proposal.decision not in ("accept", "open"):
            continue
        proposal.decision = "pending"
        proposal.review_revision += 1
        proposal.evidence = [*proposal.evidence, {"relation": "changed_prerequisite"}]
        proposal.save(update_fields=["decision", "review_revision", "evidence"])
        record_decision(proposal, "linked_review_changed")


def review_dependency_preview(owner, session_id, run_id, proposal_ids):
    """Explain the current additional prerequisite set without approving or saving it."""
    from .review_dependencies import preview_save_dependencies

    if not isinstance(proposal_ids, list) or not proposal_ids or len(proposal_ids) > 1000:
        raise invalid("Select exact proposals to inspect their save requirements.")
    selected = [str(uuid_value(value)) for value in proposal_ids]
    if len(set(selected)) != len(selected):
        raise invalid("Select each proposal once.")
    with transaction.atomic():
        session = session_for(owner, session_id, capability={"read_source"}, lock=True)
        run = session.runs.select_for_update().filter(pk=run_id, state=AuthoringRun.State.COMPLETE).first()
        if not run:
            raise resource_unavailable()
        current_run_basis(run)
        proposals = list(run.proposals.only("id", "record_id", "decision", "review_revision", "group", "dependencies", "payload"))
        if set(selected) - {str(proposal.id) for proposal in proposals}:
            raise resource_unavailable()
        active = list(session.workspace.records.filter(active=True).values_list("id", flat=True))
        try:
            return preview_save_dependencies(proposals, active, selected)
        except ContractError:
            raise conflict("The current dependency inventory could not be read consistently.") from None


def save_selection(owner, session_id, run_id, key, data):
    with transaction.atomic():
        session = session_for(owner, session_id, lock=True)
        workspace = session.workspace
        old, digest = check_receipt(workspace, key, "save_selection", {**data, "run_id": str(run_id)})
        if old:
            return old.result
        run = session.runs.select_for_update().filter(pk=run_id, state=AuthoringRun.State.COMPLETE).first()
        if not run:
            raise resource_unavailable()
        current_run_basis(run)
        selections = data.get("selection")
        if not isinstance(selections, list) or not selections or len(selections) > 1000:
            raise invalid("Select reviewed proposals to save.")
        selected = {}
        for row in selections:
            if not isinstance(row, dict) or set(row) != {"id", "revision"} or type(row["revision"]) is not int:
                raise invalid()
            selection_id = uuid_value(row["id"])
            if selection_id in selected:
                raise invalid()
            selected[selection_id] = row["revision"]
        proposals = list(run.proposals.select_for_update().all())
        chosen = [p for p in proposals if p.id in selected]
        if len(chosen) != len(selected):
            raise resource_unavailable()
        if any(p.decision not in ("accept", "open") or p.review_revision != selected[p.id] for p in chosen):
            raise conflict("A selected proposal has not been approved at this revision.")
        current = {str(record.id): record for record in workspace.records.select_for_update().filter(active=True)}
        chosen_records = {str(p.record_id) for p in chosen}
        saved_proposals = {str(p.record_id) for p in proposals if p.decision == "saved"}
        canonical_targets = {r.canonical_id: r.id for r in workspace.records.exclude(canonical_id=None)}
        reserved = {identifier for section in ("records", "wiki_catalog") for row in run.context.get(section, [])
                    if row.get("write_reserved") for identifier in (row["id"], row.get("canonical_id")) if identifier}
        for p in chosen:
            if str(p.record_id) in reserved or (p.canonical_id and str(p.canonical_id) in reserved):
                raise conflict("A selected change would alter a read-only task reference.")
            if ambiguous_attribute_polarity(p.payload) and not p.decisions.filter(
                    revision=p.review_revision, reason="author_review_polarity_confirmed").exists():
                raise conflict("A selected proposal requires a current individual polarity review.")
            if p.group and any(other.group == p.group and other.id not in selected and other.decision != "saved" for other in proposals):
                raise conflict("A required group member is held. Save an independent group instead.")
            references = {link["target"] for link in p.payload["links"]}
            if (set(p.dependencies) | references) - (chosen_records | current.keys()):
                raise conflict("A required linked record is missing. Review the dependencies.")
            # Existing update targets must match their pinned revision.
            prior = current.get(str(p.record_id))
            if p.operation == "update" and (not prior or prior.revision != p.expected_revision or prior.kind != p.kind):
                raise conflict("A target record has changed.")
            if p.operation == "create" and prior:
                raise conflict("A record identity already exists.")
            if p.canonical_id:
                if p.canonical_id in canonical_targets and canonical_targets[p.canonical_id] != p.record_id:
                    raise conflict("A draft record already refers to this Wiki identity.")
                canonical_targets[p.canonical_id] = p.record_id
                table = WikiEntry if p.canonical_kind == "entry" else WikiEvent
                if not workspace.world_id or not table.objects.filter(pk=p.canonical_id, wiki_id=workspace.world_id).exists():
                    raise conflict("The selected Wiki identity is unavailable.")
            if set(p.dependencies) - (chosen_records | saved_proposals):
                raise conflict("A required proposal still needs review and save.")
        prospective = {i: (r.kind, r.payload) for i, r in current.items()}
        prospective.update({str(p.record_id): (p.kind, p.payload) for p in chosen})
        try:
            validate_graph(prospective)
        except ContractError as error:
            raise CgsError(422, "INVALID_DRAFT_GRAPH", "The selected changes create incompatible links or ordering.",
                           [{"code": str(error), "message": str(error).replace("_", " ")}]) from None
        workspace.revision += 1
        workspace.save(update_fields=["revision"])
        receipt = AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="save_selection", digest=digest, result={})
        effects = []
        for p in chosen:
            record = current.get(str(p.record_id))
            if record:
                record.revision += 1
                record.payload = p.payload
                # The approved update changes the current payload, but its
                # supporting locators do not replace earlier verified evidence.
                # Author/review events may repeat identical fields in different
                # revisions; preserve those distinct provenance entries.
                known_anchors = {digest_json(anchor) for anchor in record.evidence if anchor.get("source_id")}
                new_evidence = []
                for anchor in p.evidence:
                    if anchor.get("source_id"):
                        identity = digest_json(anchor)
                        if identity in known_anchors:
                            continue
                        known_anchors.add(identity)
                    new_evidence.append(anchor)
                record.evidence = [*record.evidence, *new_evidence]
                if p.canonical_id:
                    record.canonical_id, record.canonical_kind = p.canonical_id, p.canonical_kind
                record.save()
            else:
                record = AuthoringRecord.objects.create(id=p.record_id, workspace=workspace, kind=p.kind,
                                                       payload=p.payload, evidence=p.evidence, revision=1,
                                                       canonical_id=p.canonical_id, canonical_kind=p.canonical_kind)
            AuthoringRevision.objects.create(record=record, revision=record.revision, workspace_revision=workspace.revision,
                                            payload=record.payload, evidence=record.evidence, proposal=p, receipt=receipt)
            p.decision = "saved"
            p.review_revision += 1
            p.save(update_fields=["decision", "review_revision"])
            record_decision(p, "draft_saved")
            effects.append({"id": str(record.id), "revision": record.revision})
        # The analysis basis stays immutable. A continuation must disclose changes
        # to its dependencies and reopen those decisions before a later submission.
        revised = {str(p.record_id) for p in chosen if p.operation == "update"}
        if revised:
            invalidate_dependents(run, revised, set(), set(selected))
        run.review_workspace_revision = workspace.revision
        run.save(update_fields=["review_workspace_revision", "updated_at"])
        result = {"receipt_id": str(receipt.id), "workspace_revision": workspace.revision, "effects": effects}
        receipt.result = result
        receipt.save(update_fields=["result"])
        return result


def revision_public(revision):
    result = {"revision": revision.revision, "workspace_revision": revision.workspace_revision,
              "payload": revision.payload, "evidence": revision.evidence, "active": revision.active,
              "proposal_id": str(revision.proposal_id) if revision.proposal_id else None,
              "receipt_id": str(revision.receipt_id), "created_at": revision.created_at}
    if revision.proposal_id:
        run = revision.proposal.run
        result["proposal_run_id"] = str(run.pk)
        result["proposal_session_id"] = str(run.session_id)
    return result


def create_manual_record(owner, workspace_id, key, data):
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability={"read_source"}, lock=True)
        old, digest = check_receipt(workspace, key, "create_manual", data)
        if old:
            return old.result
        if type(data.get("expected_revision")) is not int or workspace.revision != data["expected_revision"]:
            raise conflict()
        kind, payload = data.get("kind"), data.get("payload")
        if kind not in KINDS:
            raise invalid("Choose a record kind.")
        record_id = uuid4()
        try:
            validate_content(payload)
            prospective = {str(r.pk): (r.kind, r.payload) for r in workspace.records.filter(active=True)}
            prospective[str(record_id)] = (kind, payload)
            validate_graph(prospective)
        except ContractError as error:
            raise CgsError(422, "INVALID_DRAFT_GRAPH", "Check the new record and its links.",
                           [{"code": str(error), "message": str(error).replace("_", " ")}]) from None
        workspace.revision += 1
        workspace.save(update_fields=["revision"])
        receipt = AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="create_manual", digest=digest, result={})
        evidence = [{"relation": "author_creation", "author_id": str(owner.pk)}]
        record = AuthoringRecord.objects.create(id=record_id, workspace=workspace, kind=kind, revision=1,
                                                payload=payload, evidence=evidence)
        AuthoringRevision.objects.create(record=record, revision=1, workspace_revision=workspace.revision,
                                         payload=payload, evidence=evidence, receipt=receipt)
        result = {"receipt_id": str(receipt.pk), "record": record_public(record), "workspace_revision": workspace.revision}
        receipt.result = result
        receipt.save(update_fields=["result"])
        return result


def reuse_personal_records(owner, workspace_id, key, data):
    world_id = uuid_value(data.get("world_id"))
    selection = data.get("selection")
    if not isinstance(selection, list) or not selection or len(selection) > 1000:
        raise invalid("Choose the personal records to reuse.")
    revisions = {}
    for item in selection:
        if not isinstance(item, dict) or set(item) != {"id", "revision"} or type(item["revision"]) is not int:
            raise invalid()
        record_id = uuid_value(item["id"])
        if record_id in revisions:
            raise invalid()
        revisions[record_id] = item["revision"]
    with transaction.atomic():
        authority(owner.pk, world_id, capability={"read_source"}, lock=True)
        origin = AuthoringWorkspace.objects.select_for_update().filter(pk=workspace_id, owner=owner, world__isnull=True).first()
        if not origin:
            raise resource_unavailable()
        destination, _ = AuthoringWorkspace.objects.get_or_create(owner=owner, world_id=world_id)
        destination = AuthoringWorkspace.objects.select_for_update().get(pk=destination.pk)
        old, digest = check_receipt(destination, key, "reuse_personal", {**data, "origin": str(origin.pk)})
        if old:
            return old.result
        selected = list(origin.records.filter(pk__in=revisions, active=True))
        if len(selected) != len(revisions) or any(record.revision != revisions[record.pk] for record in selected):
            raise conflict("The personal material changed. Review the current records.")
        identities = {str(record.pk): str(uuid4()) for record in selected}
        if any(link["target"] not in identities for record in selected for link in record.payload["links"]):
            raise conflict("Include the linked personal records to preserve their relationships.")
        payloads = {str(record.pk): {**record.payload, "links": [
            {**link, "target": identities[link["target"]]} for link in record.payload["links"]]} for record in selected}
        prospective = {str(record.pk): (record.kind, record.payload) for record in destination.records.filter(active=True)}
        prospective.update({identities[str(record.pk)]: (record.kind, payloads[str(record.pk)]) for record in selected})
        try:
            validate_graph(prospective)
        except ContractError as error:
            raise invalid(str(error).replace("_", " ")) from None
        destination.revision += 1
        destination.save(update_fields=["revision"])
        receipt = AuthoringReceipt.objects.create(workspace=destination, key=key, operation="reuse_personal", digest=digest, result={})
        session = AuthoringSession.objects.create(workspace=destination, title="Reused personal material")
        effects = []
        for prior in selected:
            # The original private source stays in the personal inbox and is still
            # reachable under the originating account's source authorization.
            evidence = []
            for anchor in prior.evidence:
                source = AuthoringSource.objects.filter(pk=anchor["source_id"], session__workspace=origin).first() if anchor.get("source_id") else None
                evidence.append({**anchor, **({"source_session_id": str(source.session_id), "source_label": source.label} if source else {})})
            evidence.append({"relation": "author_reuse", "author_id": str(owner.pk), "origin_workspace_id": str(origin.pk),
                             "origin_record_id": str(prior.pk), "origin_revision": prior.revision})
            record = AuthoringRecord.objects.create(id=identities[str(prior.pk)], workspace=destination, kind=prior.kind,
                                                    payload=payloads[str(prior.pk)], evidence=evidence, revision=1)
            AuthoringRevision.objects.create(record=record, revision=1, workspace_revision=destination.revision,
                                             payload=record.payload, evidence=evidence, receipt=receipt)
            effects.append({"id": str(record.pk), "origin_id": str(prior.pk), "revision": 1})
        result = {"receipt_id": str(receipt.pk), "session_id": str(session.pk), "effects": effects,
                  "workspace_revision": destination.revision}
        receipt.result = result
        receipt.save(update_fields=["result"])
        return result


def propose_reversal(record, target_revision):
    target = record.history.filter(revision=target_revision).first()
    if not target:
        raise resource_unavailable()
    prior = record.history.filter(revision__lt=target_revision).order_by("-revision").first()
    if not prior:
        # Retiring a created identity is not safe if it has later edits or uses.
        if record.revision != target.revision:
            return {"payload": record.payload, "active": record.active, "conflicts": ["later revisions use this identity"]}
        return {"payload": record.payload, "active": False, "conflicts": []}
    result = dict(record.payload)
    conflicts = []
    later = list(record.history.filter(revision__gt=target_revision).order_by("revision"))
    previous_snapshot = target.payload
    changed_later = set()
    for successor in later:
        changed = {field for field in successor.payload if successor.payload.get(field) != previous_snapshot.get(field)}
        if successor.proposal_id or not changed:
            changed = set(successor.payload)
        changed_later.update(changed)
        previous_snapshot = successor.payload
    for field, value in target.payload.items():
        previous = prior.payload.get(field)
        if value == previous:
            continue
        if record.payload.get(field) == value:
            if field in changed_later:
                conflicts.append(field)
            else:
                result[field] = previous
        elif record.payload.get(field) != previous:
            conflicts.append(field)
    active = record.active
    if target.active != prior.active:
        if record.active == target.active:
            active = prior.active
        elif record.active != prior.active:
            conflicts.append("active")
    return {"payload": result, "active": active, "conflicts": conflicts}


def edit_saved(owner, workspace_id, record_id, key, data):
    """Apply an explicitly reviewed edit or reversal to a saved draft revision."""
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability={"read_source"}, lock=True)
        old, digest = check_receipt(workspace, key, "edit_record", {**data, "record_id": str(record_id)})
        if old:
            return old.result
        record = workspace.records.select_for_update().filter(pk=record_id).first()
        if not record:
            raise resource_unavailable()
        if type(data.get("expected_revision")) is not int or record.revision != data["expected_revision"]:
            raise conflict()
        operation = data.get("operation")
        if operation == "edit":
            payload = data.get("payload")
            active = record.active
        elif operation == "reverse":
            if type(data.get("target_revision")) is not int:
                raise invalid()
            reversal = propose_reversal(record, data["target_revision"])
            if reversal["conflicts"]:
                raise conflict("Later work conflicts with this reversal. Edit the current record to resolve it.")
            payload, active = reversal["payload"], reversal["active"]
        else:
            raise invalid()
        try:
            validate_content(payload)
            prospective = {str(r.pk): (r.kind, r.payload)
                           for r in workspace.records.filter(active=True).exclude(pk=record.pk)}
            if active:
                prospective[str(record.pk)] = (record.kind, payload)
            validate_graph(prospective)
        except ContractError as error:
            raise CgsError(422, "INVALID_DRAFT_GRAPH", "This correction conflicts with required linked material.",
                           [{"code": str(error), "message": str(error).replace("_", " ")}]) from None
        workspace.revision += 1
        workspace.save(update_fields=["revision"])
        receipt = AuthoringReceipt.objects.create(workspace=workspace, operation="edit_record",
                                                  key=key, digest=digest, result={})
        record.revision += 1
        record.payload, record.active = payload, active
        record.evidence = [*record.evidence, {"relation": "author_correction",
                           "author_id": str(owner.pk), "operation": operation,
                           "target_revision": data.get("target_revision")}]
        record.save()
        AuthoringRevision.objects.create(record=record, revision=record.revision, workspace_revision=workspace.revision,
                                        payload=record.payload, evidence=record.evidence, active=active, receipt=receipt)
        result = {"receipt_id": str(receipt.id), "record": record_public(record), "workspace_revision": workspace.revision}
        receipt.result = result
        receipt.save(update_fields=["result"])
        return result
