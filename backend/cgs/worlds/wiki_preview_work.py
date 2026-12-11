"""Durable read-authorized previews; no Wiki mutation receipt or settlement."""

import json
from datetime import timedelta
from uuid import UUID, uuid4, uuid5
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.utils import timezone
from cgs.api import CgsError, resource_unavailable
from .models import WikiRuleWork, WikiRuleWorkChunk, WikiWorld, World
from .services import digest_json
from .wiki import wiki_access
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
from .wiki_work_control import PREVIEW_KINDS, work_summaries
from .wiki_work_queue import _claim, process_profile
from .drafts import _scoped_read
from .wiki_preview_profiles import (legacy_rating_cursor_supported, legacy_response_cursor_supported,
    preview_providers, author_preview_provider, authority_preview_request, authority_cursor_supported, AUTHOR_AUTHORITY_PROFILE,
    AUTHOR_RESPONSE_PROFILE, LEGACY_AUTHOR_RESPONSE_PROFILE, PROPERTY_RESPONSE_PROFILE, AUTHOR_RETENTION_SOURCE_PROFILE, LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE, PREVIOUS_AUTHOR_RETENTION_SOURCE_PROFILE, RETAINED_AUTHOR_RETENTION_SOURCE_PROFILE_V3)


def _authority_scope(work):
    value = work.control_authority_scope if hasattr(work, "control_authority_scope") else work.payload.get("authority_scope")
    return work.kind == "preview_rule" and value is True


def _authority_cursor(work):
    return work.control_authority_cursor if hasattr(work, "control_authority_cursor") else authority_cursor_supported(work.cursor)


def _source_work(work):
    return work.kind == "preview_repair_ranges" and work.payload.get("request", {}).get("assessment_kind") == "retention" and work.payload.get("request", {}).get("repair_version") == 2


def _versioned_work(work):
    if _source_work(work):
        return True
    if _authority_scope(work):
        return True
    if work.kind == "preview_response":
        return True
    purpose = work.control_preview_purpose if hasattr(work, "control_preview_purpose") else work.payload.get("request", {}).get("purpose")
    return work.kind == "preview_rule" and purpose in ("acquisition", "retention", "use", "mechanism")


def _provider(work):
    return work.control_provider_profile if hasattr(work, "control_provider_profile") else work.payload.get("provider_profile")


def _work_providers(work):
    if _source_work(work):
        return AUTHOR_RETENTION_SOURCE_PROFILE, LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE, PREVIOUS_AUTHOR_RETENTION_SOURCE_PROFILE, RETAINED_AUTHOR_RETENTION_SOURCE_PROFILE_V3
    if _authority_scope(work):
        return AUTHOR_AUTHORITY_PROFILE, None
    if work.kind == "preview_response":
        return AUTHOR_RESPONSE_PROFILE, LEGACY_AUTHOR_RESPONSE_PROFILE, PROPERTY_RESPONSE_PROFILE
    purpose = work.control_preview_purpose if hasattr(work, "control_preview_purpose") else work.payload.get("request", {}).get("purpose")
    return preview_providers(purpose) if _versioned_work(work) else (None, None)


def _current_provider(work):
    if _source_work(work):
        return _provider(work) in _work_providers(work)
    if work.kind == "preview_response":
        return _provider(work) in (AUTHOR_RESPONSE_PROFILE, PROPERTY_RESPONSE_PROFILE)
    return not _versioned_work(work) or _provider(work) == _work_providers(work)[0]


def _provider_unavailable():
    return CgsError(409, "PREVIEW_PROVIDER_UNAVAILABLE",
        "This unfinished preview needs its compatible provider. Its progress is preserved; start a fresh preview for the current provider.")


def _legacy_cursor(work):
    if _source_work(work):
        return (_provider(work) == LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE
            and isinstance(work.cursor, dict) and not set(work.cursor) - {"checks", "temporal"}
            and isinstance(work.cursor.get("temporal", {}), dict)
            and work.cursor.get("temporal", {}).get("version", 1) == 1)
    if work.kind == "preview_response":
        return work.control_legacy_response_cursor if hasattr(work, "control_legacy_response_cursor") else legacy_response_cursor_supported(work.cursor)
    return work.control_legacy_rating_cursor if hasattr(work, "control_legacy_rating_cursor") else legacy_rating_cursor_supported(work.cursor)


def _execution_provider(work, *, adopt=False):
    if not _versioned_work(work):
        return None
    provider = _provider(work)
    if _source_work(work):
        if provider not in _work_providers(work):
            raise _provider_unavailable()
        return provider
    if _authority_scope(work):
        if provider != AUTHOR_AUTHORITY_PROFILE or not _authority_cursor(work):
            raise _provider_unavailable()
        return provider
    if provider is None and adopt:
        # Older author previews had no captured temporal inventory or regional
        # cursor. Keep their exact numeric executor, ID and request identity.
        if not _legacy_cursor(work):
            raise _provider_unavailable()
        provider = _work_providers(work)[1]
        payload = {**work.payload, "provider_profile": provider, "legacy_provider_adoption": 1}
        changed = WikiRuleWork.objects.filter(pk=work.pk, state="running", lease_generation=work.lease_generation).update(payload=payload)
        if changed != 1:
            raise CgsError(409, "STALE_ANALYSIS_WORK", "The preview lease changed before its compatible executor was selected.")
        work.payload = payload
    if provider not in _work_providers(work):
        raise _provider_unavailable()
    if provider == _work_providers(work)[1] and not _legacy_cursor(work):
        raise _provider_unavailable()
    return provider


def _stale():
    return CgsError(409, "STALE_WIKI", "This Wiki changed. Reopen the preview with current inputs.")


def _ensure_active_repair_preview(work):
    if work.kind != "preview_repair_ranges":
        return
    expiry = (work.control_repair_expires_at if hasattr(work, "control_repair_expires_at")
        else work.payload.get("repair_expires_at"))
    if expiry is not None and timezone.now().timestamp() >= expiry:
        raise CgsError(410, "REPAIR_PREVIEW_EXPIRED", "This repair preview expired. Start a new preview to check the current facts.")


def _guard(work, wiki, generation, *, adopt_provider=False):
    wiki_access(work.wiki_id, work.principal_id)
    if (work.state != "running" or work.lease_generation != generation or not work.lease_until
            or work.lease_until <= timezone.now()):
        raise CgsError(409, "STALE_ANALYSIS_WORK", "This preview lease expired or was replaced.")
    if work.payload.get("actor_scope"):
        from .wiki_actor_preview import actor_scope
        actor_scope(work.wiki_id, work.principal_id, work.payload["actor_scope"])
    elif wiki.edit_counter != work.source_edit:
        raise _stale()
    _ensure_active_repair_preview(work)
    if digest_json(work.payload["request"]) != work.payload["preview_digest"]:
        raise CgsError(409, "PREVIEW_INPUT_CHANGED", "The captured preview input changed.")
    _execution_provider(work, adopt=adopt_provider)
    if _authority_scope(work):
        from .wiki_authority_runtime import require_authority_runtime
        require_authority_runtime(force=True)


def _owned(world_id, account_id, work_id):
    wiki_access(world_id, account_id)
    work = work_summaries().filter(pk=work_id, wiki_id=world_id, principal_id=account_id, kind__in=PREVIEW_KINDS).first()
    if work is None:
        raise resource_unavailable()
    if work.control_actor_scope:
        from .wiki_actor_preview import actor_scope, authorize_result
        if work.control_actor_authorization:
            authorize_result(world_id, account_id, work.control_actor_scope, work.control_actor_authorization)
        else:
            actor_scope(world_id, account_id, work.control_actor_scope)
    return work


def describe_preview(work):
    if work.control_actor_scope:
        state = {"pending": "queued", "running": "leased", "complete": "computed", "rejected": "failed", "stale": "stale"}.get(work.state, "failed")
        if state == "leased" and (not work.lease_until or work.lease_until <= timezone.now()):
            state = "expired"
        return {"kind": "actor_work", "version": 2, "id": str(work.pk), "state": state,
            "continuation_available": state in ("queued", "expired") and work.available_at <= timezone.now(),
            "outstanding": ["The captured knowledge preview is unfinished. No authored state has changed."] if state in ("queued", "leased", "expired") else []}
    current_source = work.source_edit == work.control_source_edit
    current = current_source and _current_provider(work)
    state = {"pending": "queued", "running": "leased", "complete": "computed", "rejected": "failed", "stale": "stale"}.get(work.state, "failed")
    if not current and (work.state == "complete" or not current_source):
        state = "historical" if work.state == "complete" else "stale"
    elif state == "leased" and (not work.lease_until or work.lease_until <= timezone.now()):
        state = "expired"
    outstanding = []
    if state in ("queued", "leased", "expired"):
        outstanding.append(f"Preview pending after {work.processed} completed checking steps. No authored state has changed.")
    if work.control_outstanding:
        outstanding.append(work.control_outstanding)
    if not _current_provider(work) and state in ("queued", "leased", "expired"):
        outstanding.append("This task retains its earlier provider; fresh previews use the current provider.")
    unavailable = (_authority_scope(work) and (_provider(work) != AUTHOR_AUTHORITY_PROFILE or not _authority_cursor(work))) or _versioned_work(work) and (_provider(work) not in (None, *_work_providers(work))
        or (_provider(work) in (None, _work_providers(work)[1]) and not _legacy_cursor(work)))
    if unavailable:
        outstanding.append("The unfinished provider cannot be established for this retained cursor; a compatible reader is required.")
    return {"kind": "work_status", "version": 1, "id": str(work.pk), "state": state,
        "source_edit": work.source_edit, "continuation_available": not unavailable and state in ("queued", "expired") and work.available_at <= timezone.now(),
        "outstanding": outstanding, "receipt": None}


def preview_status(world_id, account_id, work_id):
    return describe_preview(_owned(world_id, account_id, work_id))


def response_preview_by_key(world_id, account_id, request_key):
    """Recover an owned saved browser draft without computing or replay POST."""
    wiki_access(world_id, account_id)
    identity = WikiRuleWork.objects.filter(wiki_id=world_id, principal_id=account_id, kind="preview_response",
        payload__preview_key=str(request_key)).values_list("pk", flat=True).first()
    if identity is None:
        raise resource_unavailable()
    return preview_result(world_id, account_id, identity, historical=True)


def _repair_reader(work, version):
    if version is None or work.kind != "preview_repair_ranges":
        return
    request = work.payload.get("request", {})
    if request.get("assessment_kind") == "retention" and request.get("repair_version", 1) not in range(1, version + 1):
        raise CgsError(426, "RETENTION_REPAIR_READER_REQUIRED", "Retain this source-repair artifact and use its compatible reader.")


def preview_result(world_id, account_id, work_id, *, historical=False, replay_provider=False, repair_reader_version=None):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        work = _owned(world_id, account_id, work_id)
        _repair_reader(work, repair_reader_version)
        if not (historical and work.state == "complete"):
            _ensure_active_repair_preview(work)
        if not work.control_actor_scope and work.source_edit != work.control_source_edit and not (historical and work.state == "complete"):
            raise _stale()
        if not work.control_actor_scope and work.state == "complete" and not _current_provider(work) and not (historical or replay_provider):
            raise CgsError(409, "PREVIEW_PROVIDER_CHANGED", "This captured preview uses an earlier provider. Reopen it explicitly as historical or start a fresh preview.")
        if work.state == "rejected":
            data = WikiRuleWork.objects.values_list("result", flat=True).get(pk=work.pk)
            error = data["error"]
            raise CgsError(data["error_status"], error["code"], error["message"], error.get("field_errors", ()),
                conflict_revision=error.get("conflict_revision"))
        if work.state == "complete":
            field = "outputs__public" if work.control_actor_scope else "outputs"
            result = WikiRuleWorkChunk.objects.values_list(field, flat=True).get(work=work, position=0)
            if result.get("kind") == "canonical_slot_states" and any(
                    row["slot"]["query"].get("step_id") for row in result["slots"]):
                return {**result, "work_id": str(work.pk)}
            return result
        return describe_preview(work)


def _preview_identity(world_id, account_id, kind, digest, provider, request_key):
    generated = f"{account_id}:{kind}:{digest}" + (":" + provider if provider is not None else "")
    return str(request_key or uuid5(UUID(str(world_id)), generated))


def _repair_reservation_allowed(world_id, account_id, request):
    from .models import WikiGrantEvaluation, WikiRetentionEvaluation

    model = WikiRetentionEvaluation if request.get("assessment_kind") == "retention" else WikiGrantEvaluation
    if not model.objects.filter(pk=request["evaluation_id"], grant__character__wiki_id=world_id).exists():
        raise resource_unavailable()
    # The account row serializes this meter even when a user works across worlds.
    if not get_user_model().objects.select_for_update().filter(pk=account_id, is_active=True).exists():
        raise resource_unavailable()
    recent = WikiRuleWork.objects.filter(principal_id=account_id, kind="preview_repair_ranges",
        created_at__gte=timezone.now() - timedelta(minutes=1))
    limit = max(1, getattr(settings, "WIKI_REPAIR_PREVIEWS_PER_MINUTE", 60))
    if recent.count() >= limit:
        raise CgsError(429, "REPAIR_PREVIEW_RATE_LIMIT", "Wait a minute before starting another repair preview. You can still reopen a saved preview.")


def read_repair_preview_by_request(world_id, account_id, request, request_key):
    """Replay the old read shape only when its exact work already exists."""
    kind = "preview_repair_ranges"
    request = json.loads(json.dumps(request, cls=DjangoJSONEncoder))
    digest = digest_json(request)
    provider = author_preview_provider(kind, request)
    key = _preview_identity(world_id, account_id, kind, digest, provider, request_key)
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        work = WikiRuleWork.objects.filter(wiki_id=world_id, principal_id=account_id,
            kind=kind, payload__preview_key=key).values("pk", "payload__preview_digest").first()
        if work is None:
            raise resource_unavailable()
        if work["payload__preview_digest"] != digest:
            raise CgsError(409, "KEY_REUSED", "This preview key was used for different inputs.")
        return preview_result(world_id, account_id, work["pk"], replay_provider=True)


def cancel_repair_preview(world_id, account_id, work_id):
    with transaction.atomic():
        if World.objects.select_for_update().filter(pk=world_id).first() is None:
            raise resource_unavailable()
        wiki_access(world_id, account_id)
        work = WikiRuleWork.objects.select_for_update().filter(wiki_id=world_id, principal_id=account_id,
            pk=work_id, kind="preview_repair_ranges").first()
        if work is None:
            raise resource_unavailable()
        if work.state not in ("pending", "running"):
            return
        error = CgsError(409, "REPAIR_PREVIEW_CANCELLED", "This repair preview was cancelled.")
        work.state, work.lease_until = "rejected", None
        work.result = {"error": error.envelope, "error_status": error.status_code}
        work.save(update_fields=("state", "lease_until", "result"))


def start_preview(world_id, account_id, kind, request, source_edit, request_key=None):
    if kind not in PREVIEW_KINDS:
        raise ValueError("Unknown preview kind.")
    request = json.loads(json.dumps(request, cls=DjangoJSONEncoder))
    digest = digest_json(request)
    with transaction.atomic():
        world = World.objects.select_for_update().filter(pk=world_id).first()
        if world is None:
            raise resource_unavailable()
        wiki_access(world_id, account_id)
        if kind == "preview_repair_ranges":
            wiki = WikiWorld.objects.filter(world=world).first()
            if wiki is None:
                raise resource_unavailable()
        else:
            wiki, _ = WikiWorld.objects.get_or_create(world=world)
        authority = authority_preview_request(world_id, account_id, kind, request, source_edit)
        if authority:
            from .wiki_authority_runtime import require_authority_runtime
            require_authority_runtime(force=True)
        provider = author_preview_provider(kind, request, authority=authority)
        if kind == "preview_response" and wiki.edit_counter == source_edit:
            from .models import WikiRuleRevision
            from .wiki_responses import response_uses_property_policies
            emission = WikiRuleRevision.objects.select_related("family__entry__wiki").filter(
                pk=request["emission_revision"], family__entry__wiki=wiki, definition__purpose="emission").first()
            if emission is not None and response_uses_property_policies(world_id, emission, request["tick"]):
                provider = PROPERTY_RESPONSE_PROFILE
        key = _preview_identity(world_id, account_id, kind, digest, provider, request_key)
        work = work_summaries(claim=True).select_for_update(of=("self",)).filter(
            wiki=wiki, principal_id=account_id, kind=kind, payload__preview_key=key).first()
        if work and work.control_preview_digest != digest:
            raise CgsError(409, "KEY_REUSED", "This preview key was used for different inputs.")
        if wiki.edit_counter != source_edit:
            raise _stale()
        if work is None:
            if kind == "preview_repair_ranges":
                _repair_reservation_allowed(world_id, account_id, request)
            payload = {"request": request, "preview_key": key, "preview_digest": digest,
                "profile": profile(worker=True), "process_profile": process_profile()}
            if kind == "preview_repair_ranges":
                lifetime = max(1, getattr(settings, "WIKI_REPAIR_PREVIEW_LIFETIME_SECONDS", 1800))
                payload["repair_expires_at"] = int(timezone.now().timestamp()) + lifetime
            if provider is not None:
                payload["provider_profile"] = provider
            if authority:
                payload["authority_scope"] = True
            work = WikiRuleWork.objects.create(wiki=wiki, principal_id=account_id, kind=kind,
                source_edit=source_edit, expected_edit=source_edit, payload=payload)
    return resume_preview(world_id, account_id, work.pk)


def actor_reason_page(world_id, account_id, request_key, page):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        identity = WikiRuleWork.objects.filter(
            wiki_id=world_id, principal_id=account_id, state="complete",
            kind__in=("preview_actor", "preview_actor_use", "preview_actor_response"),
            payload__preview_key=str(request_key)).values_list("pk", flat=True).first()
        if identity is None:
            raise resource_unavailable()
        work = _owned(world_id, account_id, identity)
        if not work.control_actor_scope or not work.control_actor_authorization:
            raise resource_unavailable()
        reasons, following, version = WikiRuleWorkChunk.objects.values_list(
            f"outputs__reason_pages__{page - 2}", f"outputs__reason_pages__{page - 1}__0__id",
            "outputs__public__context__evidence_version").get(work=work, position=0)
        if not reasons:
            raise resource_unavailable()
        return {"kind": "actor_reason_page", "version": 1, "page": page, "evidence_version": version,
                "reasons": reasons, "more": following is not None}


def start_actor_preview(world_id, account_id, request, request_key=None):
    from django.db.models.functions import Now
    from .wiki_actor_preview import ACTOR_PROFILE, actor_scope, belief_capture_signature, validate_request
    validate_request(request)
    digest = digest_json(request)
    key = str(request_key or uuid4())
    with transaction.atomic():
        world = World.objects.select_for_update().filter(pk=world_id).first()
        if world is None:
            raise resource_unavailable()
        wiki_access(world_id, account_id)
        wiki, _ = WikiWorld.objects.get_or_create(world=world)
        work = work_summaries().select_for_update(of=("self",)).filter(
            wiki=wiki, principal_id=account_id, kind__in=("preview_actor", "preview_actor_use", "preview_actor_response"), payload__preview_key=key).first()
        if work and work.control_actor_digest != digest:
            raise CgsError(409, "KEY_REUSED", "This preview key was used for different inputs.")
        actor, lessons, selected = actor_scope(world_id, account_id, work.control_actor_scope if work else request)
        if work is None:
            captured = WikiWorld.objects.filter(pk=world_id).annotate(captured=Now()).values_list("captured", flat=True).get().isoformat()
            from .wiki_actor_mechanisms import CONDITIONAL_VALUE_PROFILE, MECHANISM_PROFILE
            from .wiki_grant_knowledge import USE_PROFILE
            from .wiki_actor_responses import EFFECTIVE_PROPERTY_RESPONSE_PROFILE, MODEL_RESPONSE_PROFILE, RESPONSE_PROFILE
            from django.conf import settings
            from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1
            from .wiki_temporal_knowledge import ACTOR_TEMPORAL_PROFILE
            from .wiki_authority_knowledge import ACTOR_AUTHORITY_PROFILE, ACTOR_WORLD_LAW_PROFILE, AUTHORITY_LESSON_PROFILE
            purpose, registry, lesson_format, lesson_profile, definition_format = lessons.filter(pk=selected.pk).values_list(
                "snapshot__definition__purpose", "snapshot__definition__registry", "format_version", "snapshot__profile",
                "snapshot__definition__format_version").get()
            authority_lesson = lesson_format == 5 and lesson_profile == AUTHORITY_LESSON_PROFILE
            authority_profile = ACTOR_WORLD_LAW_PROFILE if definition_format == 6 else ACTOR_AUTHORITY_PROFILE
            if request.get("query_mode") and purpose != "response":
                raise CgsError(422, "INVALID_ACTOR_QUERY_MODE", "Choose a taught response for this conditional response query.")
            response_profile = MODEL_RESPONSE_PROFILE if definition_format == 7 else (
                EFFECTIVE_PROPERTY_RESPONSE_PROFILE if settings.WIKI_PROPERTY_POLICY_WRITES else RESPONSE_PROFILE)
            request = {**request, "_captured_at": captured,
                "_actor_profile": authority_profile if authority_lesson else ACTOR_TEMPORAL_PROFILE if registry == TEMPORAL_REGISTRY_V1
                    else response_profile if purpose == "response" and request.get("query_mode") == "response"
                    else MECHANISM_PROFILE if purpose == "mechanism" else USE_PROFILE if purpose == "use" else ACTOR_PROFILE,
                "_belief_capture_version": 2}
            if request["_actor_profile"] in (MECHANISM_PROFILE, USE_PROFILE) and definition_format == 2:
                request["_conditional_value_profile"] = CONDITIONAL_VALUE_PROFILE
            if authority_lesson:
                request["_authority_source_edit"] = wiki.edit_counter
            try:
                with work_budget(WorkBudget(profile())):
                    request["_belief_capture"] = belief_capture_signature(actor, request)
            except WorkBudgetExceeded as error:
                raise CgsError(422, "ACTOR_CAPTURE_UNFINISHED", "The permitted belief capture exceeded its bounded profile; no preview was created.") from error
            scope = {key: request[key] for key in ("actor", "definition_observation", "learned_by", "tick", "_captured_at")}
            work = WikiRuleWork.objects.create(wiki=wiki, principal_id=account_id,
                kind="preview_actor_response" if request["_actor_profile"] == response_profile
                    else "preview_actor_use" if request["_actor_profile"] == USE_PROFILE else "preview_actor",
                source_edit=wiki.edit_counter, expected_edit=wiki.edit_counter, payload={"request": request, "preview_key": key,
                    "preview_digest": digest_json(request), "actor_digest": digest, "actor_scope": scope,
                    "profile": profile(worker=True), "process_profile": process_profile()})
    return resume_preview(world_id, account_id, work.pk)


def resume_preview(world_id, account_id, work_id, *, repair_reader_version=None):
    from .wiki_work_process import resume_isolated_preview
    with transaction.atomic():
        if World.objects.select_for_update().filter(pk=world_id).first() is None:
            raise resource_unavailable()
        wiki_access(world_id, account_id)
        work = work_summaries(claim=True).select_for_update(of=("self",)).filter(
            pk=work_id, wiki_id=world_id, principal_id=account_id, kind__in=PREVIEW_KINDS).first()
        if work is None:
            raise resource_unavailable()
        if work.control_actor_scope:
            from .wiki_actor_preview import actor_scope
            actor_scope(world_id, account_id, work.control_actor_scope)
        elif work.source_edit != work.control_source_edit:
            raise _stale()
        _repair_reader(work, repair_reader_version)
        _ensure_active_repair_preview(work)
        if _versioned_work(work) and work.state != "complete":
            if _authority_scope(work) and (_provider(work) != AUTHOR_AUTHORITY_PROFILE or not _authority_cursor(work)):
                raise _provider_unavailable()
            if _provider(work) not in (None, *_work_providers(work)):
                raise _provider_unavailable()
            if _provider(work) in (None, _work_providers(work)[1]) and not _legacy_cursor(work):
                raise _provider_unavailable()
        live = work.state == "running" and work.lease_until and work.lease_until > timezone.now()
        if work.state in ("complete", "rejected", "stale") or live:
            claim = None
        else:
            claim = _claim(work, None, True)
    return preview_result(world_id, account_id, work_id, replay_provider=True) if claim is None else resume_isolated_preview(claim)


def _failed(claim, error):
    with transaction.atomic():
        initial = WikiRuleWork.objects.only("wiki_id").get(pk=claim.work_id)
        World.objects.select_for_update().get(pk=initial.wiki_id)
        work = WikiRuleWork.objects.select_for_update().get(pk=claim.work_id)
        if (work.state != "running" or work.lease_generation != claim.generation or not work.lease_until
                or work.lease_until <= timezone.now()):
            return
        work.state = "stale" if error.envelope["code"] in ("STALE_WIKI", "STALE_ANALYSIS_WORK") else "rejected"
        work.lease_until = None
        work.result = {"error": error.envelope, "error_status": error.status_code}
        work.save(update_fields=["state", "lease_until", "result"])


def run_claimed_preview(claim):
    from .wiki_temporal_work import TemporalContinuation, continuing_temporal
    from .wiki_response_work import ResponseContinuation, continuing_response
    from .wiki_responses import preview_shared_response
    from .wiki_rule_preview import preview_rating_candidate
    from .wiki_repairs import explore_grant_repairs
    work = WikiRuleWork.objects.select_related("wiki").get(pk=claim.work_id)
    budget = WorkBudget(work.payload["profile"])
    cache = ResponseContinuation(work.pk, work.pk, work.cursor.get("cache"), budget) if work.kind == "preview_response" else None
    temporal = TemporalContinuation(work.cursor.get("temporal"), budget) if _source_work(work) or work.kind in ("preview_rule", "preview_response") and not work.payload.get("actor_scope") and not _authority_scope(work) else None
    result, outstanding = None, None
    before = digest_json(work.cursor)
    try:
        try:
            with work_budget(budget), continuing_temporal(temporal):
                _guard(work, work.wiki, claim.generation, adopt_provider=True)
                pinned_provider = _execution_provider(work)
                if _authority_scope(work):
                    temporal = TemporalContinuation(work.cursor.get("temporal"), budget)
                request = work.payload["request"]
                if cache is not None:
                    with continuing_response(cache):
                        result = preview_shared_response(work.wiki_id, work.principal_id,
                            **{"emission_id" if key == "emission_revision" else key: value for key, value in request.items()}, provider_profile=pinned_provider)
                elif work.kind in ("preview_rule", "preview_actor", "preview_actor_use", "preview_actor_response"):
                    if work.payload.get("actor_scope"):
                        from .wiki_actor_preview import evaluate_actor
                        result = evaluate_actor(work.wiki_id, work.principal_id, request)
                    else:
                        if request.get("kind") == "state_assessment":
                            from .wiki_temporal_state import preview_requested_states
                            result = preview_requested_states(work.wiki_id, work.principal_id, request)
                        else:
                            # The continuation must be selected after its pinned
                            # provider is authorized, before evaluating inputs.
                            with continuing_temporal(temporal):
                                result = preview_rating_candidate(work.wiki_id, work.principal_id, request,
                                    author_rating_profile=pinned_provider, authority_work_scope=_authority_scope(work))
                elif work.kind in ("preview_repairs", "preview_repair_ranges"):
                    if request.get("assessment_kind") == "retention":
                        from .wiki_retention_repairs import explore_retention_repairs
                        result = explore_retention_repairs(work.wiki_id, work.principal_id,
                            **{key: value for key, value in request.items() if key != "assessment_kind"},
                            source_provider=pinned_provider,
                            fixed_constraints=work.kind == "preview_repair_ranges")
                    else:
                        result = explore_grant_repairs(work.wiki_id, work.principal_id, **request, fixed_constraints=work.kind == "preview_repair_ranges")
                else:
                    raise ValueError("Unknown preview kind.")
                budget.retain(result)
        except WorkBudgetExceeded as error:
            result, outstanding = None, str(error)
        except ValueError as error:
            raise CgsError(422, "UNSUPPORTED_RESPONSE_PROFILE", str(error)) from error
        with transaction.atomic():
            World.objects.select_for_update().get(pk=work.wiki_id)
            wiki = WikiWorld.objects.get(pk=work.wiki_id)
            current = WikiRuleWork.objects.select_for_update().get(pk=work.pk)
            _guard(current, wiki, claim.generation)
            if _execution_provider(current) != pinned_provider:
                raise CgsError(409, "PREVIEW_PROVIDER_CHANGED", "The preview provider changed before finalization.")
            if result is not None and work.payload.get("actor_scope"):
                from .wiki_actor_preview import authorize_result
                authorize_result(work.wiki_id, work.principal_id, work.payload["actor_scope"], result["authorization"])
            checks = current.processed + budget.completed_checks
            cursor = {"checks": checks}
            if temporal is not None and temporal.state.get("input"):
                cursor["temporal"] = temporal.state
            if result is None and cache is not None:
                cursor["cache"] = cache.state
            if result is not None:
                WikiRuleWorkChunk.objects.create(work=current, position=0, outputs=result)
            changed = digest_json(cursor) != before
            current.cursor, current.processed = cursor, checks
            current.state = "complete" if result is not None else "pending"
            current.lease_until = None
            current.available_at = timezone.now() + timedelta(seconds=1 if changed else 30)
            current.result = {"budget": budget.evidence(), "outstanding": outstanding}
            if result is not None and work.payload.get("actor_scope"):
                current.result["actor_authorization"] = result["authorization"]
            current.save(update_fields=["cursor", "processed", "state", "lease_until", "available_at", "result"])
    except CgsError as error:
        _failed(claim, error)
        raise
    finally:
        WikiRuleWork.objects.filter(pk=work.pk, lease_generation=claim.generation, state="running").update(
            state="pending", lease_until=None, available_at=timezone.now() + timedelta(seconds=30))
    return preview_result(work.wiki_id, work.principal_id, work.pk, replay_provider=True)
