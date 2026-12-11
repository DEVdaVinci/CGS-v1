"""Leased private index generations; receipts acknowledge completed batches."""

from datetime import timedelta
from uuid import uuid5
from django.db import transaction
from django.utils import timezone
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import (MutationReceipt, WikiAnalysisContext, WikiAnalysisDependency, WikiEvent, WikiLearnedAbility,
    WikiResponseEvaluation, WikiRuleEvaluation, WikiRuleWork, WikiWorld, World)
from .services import digest_json
from .wiki_analysis_indexes import INDEX_VERSION, context_snapshot
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
from .wiki_work_queue import _claim, process_profile
from .wiki_write_authority import current_write_authority, verify_save_authority


PHASES = ("acquisition", "retention", "operational", "response", "event")
WORK_BATCH = 256
TERMINAL_ERRORS = frozenset(("STALE_ANALYSIS_WORK", "PUBLICATION_AUTHORIZATION_CHANGED",
                            "PUBLICATION_AUTHORIZATION_UNVERIFIED"))


def _stale(message="The source changed. Start a new index rebuild."):
    return CgsError(409, "STALE_ANALYSIS_WORK", message)


def _guard(work, wiki, generation, *, lock_authority=False):
    if (work.lease_generation != generation or work.state != "running" or not work.lease_until
            or work.lease_until <= timezone.now()):
        raise _stale("This work lease expired or was replaced. Reload its current progress.")
    if wiki.edit_counter != work.source_edit:
        raise _stale()
    if work.payload.get("index_version", INDEX_VERSION) != INDEX_VERSION:
        raise _stale("The index profile changed. Start a new index rebuild.")
    verify_save_authority(work, lock=lock_authority)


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


def collect_rebuild_batch(work_id, generation, probe=False):
    """One context at a time: never materialize 256 historical JSON records."""
    with transaction.atomic():
        _scoped_read()
        work = WikiRuleWork.objects.select_related("wiki").get(pk=work_id)
        _guard(work, work.wiki, generation)
        phase, after = work.cursor.get("phase", 0), work.cursor.get("after")
        while phase < len(PHASES):
            query, key = _records(work.wiki, PHASES[phase], after)
            row = query.values("pk", key).first()
            if row is not None:
                if probe:
                    return [], dict(work.cursor), False
                record = query.get(pk=row["pk"])
                snapshot = context_snapshot(work.wiki, PHASES[phase], record)
                return [snapshot], {"phase": phase, "after": str(row[key])}, False
            phase += 1
            after = None
        return [], {"phase": len(PHASES), "after": None}, True


def _stop_rebuild(work, receipt_id, error):
    work.state = "stale"; work.lease_until = None
    work.result = {"error": error.envelope}
    work.save(update_fields=["state", "lease_until", "result"])
    MutationReceipt.objects.filter(
        pk__in=(work.original_receipt_id, work.payload.get("active_receipt"), receipt_id),
        world_id=work.wiki_id, principal_id=work.principal_id, operation="wiki_change",
        scope_key=f"wiki:{work.wiki_id}", response_status=202, result__record_id=str(work.pk),
    ).update(response_status=error.status_code, result=work.result)


def _fail_index(work_id, generation, receipt_id, error):
    with transaction.atomic():
        initial = WikiRuleWork.objects.only("wiki_id").get(pk=work_id)
        World.objects.select_for_update().get(pk=initial.wiki_id)
        work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
        if (work.lease_generation != generation or work.state != "running" or not work.lease_until
                or work.lease_until <= timezone.now()):
            return
        _stop_rebuild(work, receipt_id, error)


def publish_rebuild_batch(work_id, generation, snapshots, cursor, complete, receipt_id):
    """Checkpoint one private context; activation changes no authored records."""
    try:
        with transaction.atomic():
            initial = WikiRuleWork.objects.only("wiki_id").get(pk=work_id)
            World.objects.select_for_update().get(pk=initial.wiki_id)
            wiki = WikiWorld.objects.get(pk=initial.wiki_id)
            work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
            _guard(work, wiki, generation, lock_authority=complete)
            if len(snapshots) > 1:
                raise ValueError("An index checkpoint contains at most one context.")
            for snapshot in snapshots:
                consumer, identity, evaluation, deps = (snapshot[key] for key in ("consumer", "identity", "evaluation", "dependencies"))
                context, _ = WikiAnalysisContext.all_objects.update_or_create(
                    pk=uuid5(work.pk, consumer + ":" + str(identity)),
                    defaults={"wiki": wiki, "consumer": consumer, "identity": identity, "source_edit": work.source_edit,
                        "index_generation": work.payload["index_generation"], "publication": work,
                        "evaluation_id": evaluation, "fallback_reason": deps.fallback_reason})
                WikiAnalysisDependency.all_objects.filter(context=context).delete()
                WikiAnalysisDependency.all_objects.bulk_create([WikiAnalysisDependency(context=context, wiki=wiki,
                    key=key, subject_id=subject, from_tick=start, until_tick=end) for key, subject, start, end in deps.rows])
            _guard(work, wiki, generation)
            work.cursor = cursor
            work.processed += len(snapshots)
            work.fallback_count += sum(bool(snapshot["dependencies"].fallback_reason) for snapshot in snapshots)
            if complete:
                work.state = "complete"; work.lease_until = None
                work.result = {key: value for key, value in work.result.items() if key != "outstanding"}
                wiki.analysis_index_version = INDEX_VERSION
                wiki.save(update_fields=["analysis_index_version"])
                _settle_receipt(work, receipt_id)
            work.save(update_fields=["cursor", "processed", "fallback_count", "state", "lease_until", "result"])
    except CgsError as error:
        if error.envelope["code"] in TERMINAL_ERRORS:
            _fail_index(work_id, generation, receipt_id, error)
        raise


def _settle_receipt(work, receipt_id):
    # An autonomous continuation must never rewrite an already-settled batch.
    MutationReceipt.objects.filter(pk=receipt_id, world_id=work.wiki_id, principal_id=work.principal_id,
        response_status=202).update(response_status=200, result={"edit_counter": work.source_edit, "record_id": str(work.pk)})


def _finish_step(claim, budget, before, outstanding):
    with transaction.atomic():
        initial = WikiRuleWork.objects.only("wiki_id").get(pk=claim.work_id)
        World.objects.select_for_update().get(pk=initial.wiki_id)
        work = WikiRuleWork.objects.select_for_update().get(pk=claim.work_id)
        _guard(work, WikiWorld.objects.get(pk=work.wiki_id), claim.generation, lock_authority=True)
        changed = digest_json(work.cursor) != before
        if changed:
            _settle_receipt(work, claim.receipt_id)
        work.state = "pending"; work.lease_until = None
        work.available_at = timezone.now() + timedelta(seconds=1 if changed else 30)
        work.result = {"budget": budget.evidence(), "outstanding": outstanding}
        work.save(update_fields=["state", "lease_until", "available_at", "result"])


def run_claimed_rebuild(claim):
    from .wiki_work_process import receipt_result
    work = WikiRuleWork.objects.get(pk=claim.work_id)
    budget = WorkBudget(work.payload["profile"])
    before, consumed, complete, outstanding = digest_json(work.cursor), 0, False, None
    try:
        try:
            with work_budget(budget):
                while True:
                    snapshots, cursor, finished = collect_rebuild_batch(work.pk, claim.generation,
                        consumed >= min(WORK_BATCH, budget.limits["checks"]))
                    if not snapshots and not finished:
                        break
                    for snapshot in snapshots:
                        deps = snapshot["dependencies"]
                        budget.charge("checks")
                        budget.charge("nodes", 1 + len(deps.rows))
                        budget.retain({"consumer": snapshot["consumer"], "identity": str(snapshot["identity"]),
                            "evaluation": str(snapshot["evaluation"]), "fallback": deps.fallback_reason, "rows": list(deps.rows)})
                    publish_rebuild_batch(work.pk, claim.generation, snapshots, cursor, finished, claim.receipt_id)
                    complete = finished
                    consumed += len(snapshots)
                    budget.completed_checks += len(snapshots)
                    if complete:
                        break
        except WorkBudgetExceeded as error:
            outstanding = str(error)
        if not complete:
            _finish_step(claim, budget, before, outstanding)
        return receipt_result(claim.receipt_id)
    except CgsError as error:
        if error.envelope["code"] in TERMINAL_ERRORS:
            _fail_index(work.pk, claim.generation, claim.receipt_id, error)
        raise
    finally:
        WikiRuleWork.objects.filter(pk=work.pk, lease_generation=claim.generation, state="running").update(
            state="pending", lease_until=None, available_at=timezone.now() + timedelta(seconds=1))


def _pin(work, wiki):
    if "index_generation" not in work.payload:
        wiki.analysis_generation += 1
        wiki.save(update_fields=["analysis_generation"])
        work.payload.update(index_generation=wiki.analysis_generation, index_version=INDEX_VERSION)
        work.payload.setdefault("profile", profile(worker=True))
        work.payload.setdefault("process_profile", process_profile())


def _continuation_failure(work, wiki):
    if work.state == "stale":
        error = work.result.get("error")
        return CgsError(409, error["code"], error["message"], error.get("field_errors", ())) if error else _stale()
    if work.source_edit != wiki.edit_counter:
        return _stale()
    if work.state != "complete":
        try:
            verify_save_authority(work)
        except CgsError as error:
            return error
    return None


def rebuild_analysis_indexes(world_id, account_id, request_key, payload):
    from .wiki_pending_saves import _error
    from .wiki_work_process import resume_isolated_index
    digest = digest_json(payload)
    scope = {"principal_id": account_id, "operation": "wiki_change", "scope_key": f"wiki:{world_id}", "request_key": request_key}
    failure, replay, claim = None, None, None
    with transaction.atomic():
        world = World.objects.select_for_update().filter(pk=world_id).first()
        if world is None:
            raise resource_unavailable()
        authority = current_write_authority(world_id, account_id, lock=True)
        wiki, _ = WikiWorld.objects.get_or_create(world=world)
        receipt = MutationReceipt.objects.filter(**scope).first()
        if receipt and receipt.input_digest != digest:
            raise CgsError(409, "KEY_REUSED", "This idempotency key was used for a different request.")
        if receipt and receipt.response_status >= 400:
            _error(receipt)
        if receipt and receipt.response_status == 200:
            replay = {"receipt_id": str(receipt.pk), **receipt.result}
        else:
            if payload["expected_edit"] != wiki.edit_counter:
                raise CgsError(409, "STALE_WIKI", "Reload the current Wiki before rebuilding its indexes.", conflict_revision=wiki.edit_counter)
            command = payload["command"]
            work_id = receipt.result["record_id"] if receipt else command.get("work_id")
            work = WikiRuleWork.objects.select_for_update().filter(pk=work_id, wiki=wiki,
                principal_id=account_id, kind="index_rebuild").first() if work_id else None
            if work_id and work is None:
                raise resource_unavailable()
            if work is None:
                work = WikiRuleWork.objects.create(wiki=wiki, principal_id=account_id, kind="index_rebuild",
                    source_edit=wiki.edit_counter, expected_edit=wiki.edit_counter,
                    payload={"publication_authority": authority})
            live = work.state == "running" and work.lease_until and work.lease_until > timezone.now()
            failure = _continuation_failure(work, wiki)
            if failure:
                _stop_rebuild(work, receipt.pk if receipt else None, failure)
                if receipt is None:
                    MutationReceipt.objects.create(**scope, input_digest=digest, world=world,
                        response_status=failure.status_code, result=work.result)
            elif work.state == "complete" or (receipt and not live and work.cursor != receipt.result.get("cursor", work.cursor)):
                receipt = receipt or MutationReceipt.objects.create(**scope, input_digest=digest, response_status=200, world=world,
                    result={"edit_counter": wiki.edit_counter, "record_id": str(work.pk)})
                _settle_receipt(work, receipt.pk)
                receipt.refresh_from_db()
                replay = {"receipt_id": str(receipt.pk), **receipt.result}
            elif live:
                raise CgsError(503, "ANALYSIS_WORK_BUSY", "This batch is still running. Retry the same request to recover its receipt.")
            elif not receipt and command.get("lease_generation") != work.lease_generation and command.get("work_id"):
                raise _stale("This lease generation changed. Reload current index progress.")
            else:
                _pin(work, wiki)
                wiki.analysis_index_version = 0
                wiki.save(update_fields=["analysis_index_version"])
                receipt = receipt or MutationReceipt.objects.create(**scope, input_digest=digest, response_status=202, world=world,
                    result={"edit_counter": wiki.edit_counter, "record_id": str(work.pk), "cursor": dict(work.cursor)})
                if work.original_receipt_id is None:
                    work.original_receipt = receipt
                    work.payload.update(request=payload, request_key=str(request_key))
                work.payload["active_receipt"] = str(receipt.pk)
                work.payload["active_request"] = payload
                claim = _claim(work, receipt, True)
    if failure:
        raise failure
    return replay if replay is not None else resume_isolated_index(claim)


def describe_analysis_indexes(wiki):
    work = wiki.rule_work.filter(kind="index_rebuild").order_by("-created_at", "id").first()
    return {"ready": wiki.analysis_index_version == INDEX_VERSION,
        "contexts": wiki.analysis_contexts.count(), "fallbacks": wiki.analysis_contexts.exclude(fallback_reason="").count(),
        "work": {"id": str(work.pk), "source_edit": work.source_edit, "state": "stale" if work.source_edit != wiki.edit_counter else work.state,
            "lease_generation": work.lease_generation, "processed": work.processed,
            "phase": PHASES[work.cursor.get("phase", 0)] if work.cursor.get("phase", 0) < len(PHASES) else "complete",
            "fallback_count": work.fallback_count} if work else None}
