"""Leased, source-fenced index maintenance without authored-world mutations."""

from datetime import timedelta
from django.db import transaction
from django.utils import timezone
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import (MutationReceipt, WikiEvent, WikiLearnedAbility, WikiResponseEvaluation,
    WikiRuleEvaluation, WikiRuleWork, WikiWorld, World)
from .services import digest_json
from .wiki import wiki_access
from .wiki_analysis_indexes import INDEX_VERSION, context_snapshot, publish_snapshot


PHASES = ("acquisition", "retention", "operational", "response", "event")
WORK_BATCH = 256
LEASE_SECONDS = 60


def _stale(message="The source changed. Start a new index rebuild."):
    return CgsError(409, "STALE_ANALYSIS_WORK", message)


def _records(wiki, consumer, after):
    if consumer in ("acquisition", "retention"):
        query = WikiLearnedAbility.objects.filter(character__wiki=wiki).select_related("character", "ability")
        key = "pk"
    elif consumer == "operational":
        query = WikiRuleEvaluation.objects.filter(subject__wiki=wiki).select_related("revision__family", "subject").order_by("check_id", "-source_edit").distinct("check_id")
        key = "check_id"
    elif consumer == "response":
        query = WikiResponseEvaluation.objects.filter(emission__family__entry__wiki=wiki).select_related("emission__family").order_by("check_id", "-source_edit").distinct("check_id")
        key = "check_id"
    else:
        query = WikiEvent.objects.filter(wiki=wiki).exclude(node_kind="group")
        key = "pk"
    if after:
        query = query.filter(**{key + "__gt": after})
    return (query.order_by(key) if key == "pk" else query), key


def collect_rebuild_batch(work_id, generation):
    with transaction.atomic():
        _scoped_read()
        work = WikiRuleWork.objects.select_related("wiki").get(pk=work_id)
        wiki_access(work.wiki_id, work.principal_id, writing=True)
        if work.lease_generation != generation or work.wiki.edit_counter != work.source_edit:
            raise _stale()
        cursor, snapshots = dict(work.cursor), []
        phase = cursor.get("phase", 0)
        after = cursor.get("after")
        while phase < len(PHASES) and len(snapshots) < WORK_BATCH:
            consumer = PHASES[phase]
            query, key = _records(work.wiki, consumer, after)
            remaining = WORK_BATCH - len(snapshots)
            records = list(query[:remaining + 1])
            for record in records[:remaining]:
                snapshots.append(context_snapshot(work.wiki, consumer, record))
                after = str(record.check_id if key == "check_id" else record.pk)
            if len(records) <= remaining:
                phase += 1; after = None
            else:
                break
        return snapshots, {"phase": phase, "after": after}, phase == len(PHASES)


def publish_rebuild_batch(work_id, generation, snapshots, cursor, complete, receipt_id):
    failure = None
    with transaction.atomic():
        initial = WikiRuleWork.objects.get(pk=work_id)
        world = World.objects.select_for_update().get(pk=initial.wiki_id)
        wiki_access(world.pk, initial.principal_id, writing=True)
        wiki = WikiWorld.objects.get(pk=world.pk)
        work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
        if work.lease_generation != generation or work.state != "running" or not work.lease_until or work.lease_until <= timezone.now():
            raise _stale("This work lease expired or was replaced. Reload its current progress.")
        if wiki.edit_counter != work.source_edit:
            work.state = "stale"; work.lease_until = None
            work.save(update_fields=["state", "lease_until"])
            failure = _stale()
        else:
            for snapshot in snapshots:
                publish_snapshot(wiki, snapshot, work.source_edit)
            work.cursor = cursor
            work.processed += len(snapshots)
            work.fallback_count += sum(bool(snapshot["dependencies"].fallback_reason) for snapshot in snapshots)
            work.state = "complete" if complete else "pending"
            work.lease_until = None
            work.save(update_fields=["cursor", "processed", "fallback_count", "state", "lease_until"])
            if complete:
                wiki.analysis_index_version = INDEX_VERSION
                wiki.save(update_fields=["analysis_index_version"])
            receipt = MutationReceipt.objects.select_for_update().get(pk=receipt_id, principal_id=work.principal_id, world=world)
            receipt.response_status = 200
            receipt.result = {"edit_counter": wiki.edit_counter, "record_id": str(work.pk)}
            receipt.save(update_fields=["response_status", "result"])
    if failure:
        raise failure


def rebuild_analysis_indexes(world_id, account_id, request_key, payload):
    digest = digest_json(payload)
    scope = {"principal_id": account_id, "operation": "wiki_change", "scope_key": f"wiki:{world_id}", "request_key": request_key}
    failure, replay = None, None
    with transaction.atomic():
        world = World.objects.select_for_update().filter(pk=world_id).first()
        if world is None:
            raise resource_unavailable()
        wiki_access(world_id, account_id, writing=True)
        wiki, _ = WikiWorld.objects.get_or_create(world=world)
        receipt = MutationReceipt.objects.filter(**scope).first()
        if receipt and receipt.input_digest != digest:
            raise CgsError(409, "KEY_REUSED", "This idempotency key was used for a different request.")
        if receipt and receipt.response_status == 200:
            replay = {"receipt_id": str(receipt.pk), **receipt.result}
        else:
            if payload["expected_edit"] != wiki.edit_counter:
                raise CgsError(409, "STALE_WIKI", "Reload the current Wiki before rebuilding its indexes.", conflict_revision=wiki.edit_counter)
            command = payload["command"]
            work_id = receipt.result["record_id"] if receipt else command.get("work_id")
            work = WikiRuleWork.objects.filter(pk=work_id, wiki=wiki, principal_id=account_id, kind="index_rebuild").first() if work_id else None
            if work_id and work is None:
                raise resource_unavailable()
            if work is None:
                work = WikiRuleWork.objects.create(wiki=wiki, principal_id=account_id, kind="index_rebuild",
                    source_edit=wiki.edit_counter, expected_edit=wiki.edit_counter)
            if work.source_edit != wiki.edit_counter or work.state == "stale":
                work.state = "stale"; work.lease_until = None
                work.save(update_fields=["state", "lease_until"])
                failure = _stale()
            elif work.state == "complete" or (receipt and work.cursor != receipt.result.get("cursor", work.cursor)):
                receipt = receipt or MutationReceipt.objects.create(**scope, input_digest=digest, response_status=200, world=world,
                    result={"edit_counter": wiki.edit_counter, "record_id": str(work.pk)})
                receipt.response_status = 200
                receipt.result = {"edit_counter": wiki.edit_counter, "record_id": str(work.pk)}
                receipt.save(update_fields=["response_status", "result"])
                replay = {"receipt_id": str(receipt.pk), **receipt.result}
            elif work.lease_until and work.lease_until > timezone.now():
                raise CgsError(503, "ANALYSIS_WORK_BUSY", "This batch is still running. Retry the same request to recover its receipt.")
            elif not receipt and command.get("lease_generation") != work.lease_generation and command.get("work_id"):
                raise _stale("This lease generation changed. Reload current index progress.")
            else:
                work.lease_generation += 1
                work.lease_until = timezone.now() + timedelta(seconds=LEASE_SECONDS)
                work.state = "running"
                work.save(update_fields=["lease_generation", "lease_until", "state"])
                wiki.analysis_index_version = 0
                wiki.save(update_fields=["analysis_index_version"])
                receipt = receipt or MutationReceipt.objects.create(**scope, input_digest=digest, response_status=202, world=world,
                    result={"edit_counter": wiki.edit_counter, "record_id": str(work.pk), "cursor": dict(work.cursor), "lease_generation": work.lease_generation})
    if failure:
        raise failure
    if replay:
        return replay
    try:
        snapshots, cursor, complete = collect_rebuild_batch(work.pk, work.lease_generation)
        publish_rebuild_batch(work.pk, work.lease_generation, snapshots, cursor, complete, receipt.pk)
    except Exception:
        # Never erase a replacement lease. A failed/crashed batch publishes no
        # partial reverse index; its durable cursor and pending receipt survive.
        WikiRuleWork.objects.filter(pk=work.pk, lease_generation=work.lease_generation, state="running").update(
            state="pending", lease_until=None)
        raise
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id, writing=True)
        receipt.refresh_from_db()
        return {"receipt_id": str(receipt.pk), **receipt.result}


def describe_analysis_indexes(wiki):
    work = wiki.rule_work.filter(kind="index_rebuild").order_by("-created_at", "id").first()
    return {"ready": wiki.analysis_index_version == INDEX_VERSION,
        "contexts": wiki.analysis_contexts.count(),
        "fallbacks": wiki.analysis_contexts.exclude(fallback_reason="").count(),
        "work": {"id": str(work.pk), "source_edit": work.source_edit, "state": "stale" if work.source_edit != wiki.edit_counter else work.state,
            "lease_generation": work.lease_generation, "processed": work.processed,
            "phase": PHASES[work.cursor.get("phase", 0)] if work.cursor.get("phase", 0) < len(PHASES) else "complete",
            "fallback_count": work.fallback_count} if work else None}
