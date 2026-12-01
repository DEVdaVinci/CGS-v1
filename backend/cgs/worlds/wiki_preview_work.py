"""Durable read-authorized previews; no Wiki mutation receipt or settlement."""

import json
from datetime import timedelta
from uuid import UUID, uuid5
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone
from cgs.api import CgsError, resource_unavailable
from .models import WikiRuleWork, WikiRuleWorkChunk, WikiWorld, World
from .services import digest_json
from .wiki import wiki_access
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
from .wiki_work_control import PREVIEW_KINDS, work_summaries
from .wiki_work_queue import _claim, process_profile
from .drafts import _scoped_read


def _stale():
    return CgsError(409, "STALE_WIKI", "This Wiki changed. Reopen the preview with current inputs.")


def _guard(work, wiki, generation):
    wiki_access(work.wiki_id, work.principal_id)
    if (work.state != "running" or work.lease_generation != generation or not work.lease_until
            or work.lease_until <= timezone.now()):
        raise CgsError(409, "STALE_ANALYSIS_WORK", "This preview lease expired or was replaced.")
    if wiki.edit_counter != work.source_edit:
        raise _stale()
    if digest_json(work.payload["request"]) != work.payload["preview_digest"]:
        raise CgsError(409, "PREVIEW_INPUT_CHANGED", "The captured preview input changed.")


def _owned(world_id, account_id, work_id):
    wiki_access(world_id, account_id)
    work = work_summaries().filter(pk=work_id, wiki_id=world_id, principal_id=account_id, kind__in=PREVIEW_KINDS).first()
    if work is None:
        raise resource_unavailable()
    return work


def describe_preview(work):
    current = work.source_edit == work.control_source_edit
    state = {"pending": "queued", "running": "leased", "complete": "computed", "rejected": "failed", "stale": "stale"}.get(work.state, "failed")
    if not current:
        state = "historical" if work.state == "complete" else "stale"
    elif state == "leased" and (not work.lease_until or work.lease_until <= timezone.now()):
        state = "expired"
    outstanding = []
    if state in ("queued", "leased", "expired"):
        outstanding.append(f"Preview pending after {work.processed} completed checking steps. No authored state has changed.")
    if work.control_outstanding:
        outstanding.append(work.control_outstanding)
    return {"kind": "work_status", "version": 1, "id": str(work.pk), "state": state,
        "source_edit": work.source_edit, "continuation_available": state in ("queued", "expired") and work.available_at <= timezone.now(),
        "outstanding": outstanding, "receipt": None}


def preview_status(world_id, account_id, work_id):
    return describe_preview(_owned(world_id, account_id, work_id))


def preview_result(world_id, account_id, work_id, *, historical=False):
    with transaction.atomic():
        _scoped_read()
        work = _owned(world_id, account_id, work_id)
        if work.source_edit != work.control_source_edit and not (historical and work.state == "complete"):
            raise _stale()
        if work.state == "rejected":
            data = WikiRuleWork.objects.values_list("result", flat=True).get(pk=work.pk)
            error = data["error"]
            raise CgsError(data["error_status"], error["code"], error["message"], error.get("field_errors", ()),
                conflict_revision=error.get("conflict_revision"))
        if work.state == "complete":
            return WikiRuleWorkChunk.objects.get(work=work, position=0).outputs
        return describe_preview(work)


def start_preview(world_id, account_id, kind, request, source_edit, request_key=None):
    if kind not in PREVIEW_KINDS:
        raise ValueError("Unknown preview kind.")
    request = json.loads(json.dumps(request, cls=DjangoJSONEncoder))
    digest = digest_json(request)
    key = str(request_key or uuid5(UUID(str(world_id)), f"{account_id}:{kind}:{digest}"))
    with transaction.atomic():
        world = World.objects.select_for_update().filter(pk=world_id).first()
        if world is None:
            raise resource_unavailable()
        wiki_access(world_id, account_id)
        wiki, _ = WikiWorld.objects.get_or_create(world=world)
        work = work_summaries(claim=True).select_for_update(of=("self",)).filter(
            wiki=wiki, principal_id=account_id, kind=kind, payload__preview_key=key).first()
        if work and work.control_preview_digest != digest:
            raise CgsError(409, "KEY_REUSED", "This preview key was used for different inputs.")
        if wiki.edit_counter != source_edit:
            raise _stale()
        if work is None:
            work = WikiRuleWork.objects.create(wiki=wiki, principal_id=account_id, kind=kind,
                source_edit=source_edit, expected_edit=source_edit, payload={"request": request, "preview_key": key,
                    "preview_digest": digest, "profile": profile(worker=True), "process_profile": process_profile()})
    return resume_preview(world_id, account_id, work.pk)


def resume_preview(world_id, account_id, work_id):
    from .wiki_work_process import resume_isolated_preview
    with transaction.atomic():
        if World.objects.select_for_update().filter(pk=world_id).first() is None:
            raise resource_unavailable()
        wiki_access(world_id, account_id)
        work = work_summaries(claim=True).select_for_update(of=("self",)).filter(
            pk=work_id, wiki_id=world_id, principal_id=account_id, kind__in=PREVIEW_KINDS).first()
        if work is None:
            raise resource_unavailable()
        if work.source_edit != work.control_source_edit:
            raise _stale()
        live = work.state == "running" and work.lease_until and work.lease_until > timezone.now()
        if work.state in ("complete", "rejected", "stale") or live:
            claim = None
        else:
            claim = _claim(work, None, True)
    return preview_result(world_id, account_id, work_id) if claim is None else resume_isolated_preview(claim)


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
    from .wiki_response_work import ResponseContinuation, continuing_response
    from .wiki_responses import preview_shared_response
    from .wiki_rule_preview import preview_rating_candidate
    from .wiki_repairs import explore_grant_repairs
    work = WikiRuleWork.objects.select_related("wiki").get(pk=claim.work_id)
    budget = WorkBudget(work.payload["profile"])
    cache = ResponseContinuation(work.pk, work.pk, work.cursor.get("cache"), budget) if work.kind == "preview_response" else None
    result, outstanding = None, None
    before = digest_json(work.cursor)
    try:
        try:
            with work_budget(budget):
                _guard(work, work.wiki, claim.generation)
                request = work.payload["request"]
                if cache is not None:
                    with continuing_response(cache):
                        result = preview_shared_response(work.wiki_id, work.principal_id,
                            **{"emission_id" if key == "emission_revision" else key: value for key, value in request.items()})
                elif work.kind == "preview_rule":
                    result = preview_rating_candidate(work.wiki_id, work.principal_id, request)
                elif work.kind == "preview_repairs":
                    result = explore_grant_repairs(work.wiki_id, work.principal_id, **request)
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
            checks = current.processed + budget.completed_checks
            cursor = {"checks": checks}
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
            current.save(update_fields=["cursor", "processed", "state", "lease_until", "available_at", "result"])
    except CgsError as error:
        _failed(claim, error)
        raise
    finally:
        WikiRuleWork.objects.filter(pk=work.pk, lease_generation=claim.generation, state="running").update(
            state="pending", lease_until=None, available_at=timezone.now() + timedelta(seconds=30))
    return preview_result(work.wiki_id, work.principal_id, work.pk)
