"""Source-fenced candidate validation, separate from author-visible canon."""

import json
from contextlib import closing
from datetime import timedelta
from itertools import islice
from django.conf import settings
from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone
from cgs.api import CgsError
from cgs.performance import record, stage
from .models import (MutationReceipt, WikiAnalysisContext, WikiAnalysisDependency,
    WikiDiscoveryRun, WikiGrantEvaluation, WikiGrantTemporalProof, WikiRetentionEvaluation,
    WikiResponseEvaluation, WikiResponseTemporalProof, WikiRuleCandidate, WikiRuleEvaluation, WikiRuleWork,
    WikiRuleWorkChunk, WikiFinding, WikiWorld, World)
from .services import digest_json
from .drafts import _scoped_read
from cgs.api import resource_unavailable
from .wiki import wiki_access
from .wiki_analysis_indexes import Impact, before_change
from .wiki_candidate_ids import candidate_ids
from .wiki_grant_evaluations import grant_recheck_scope, refresh_grant_evaluations
from .wiki_operational_rules import operational_recheck_scope, refresh_operational_checks
from .wiki_responses import response_recheck_scope, refresh_response_evidence
from .wiki_discovery import event_recheck_scope, refresh_event_discovery
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
from .wiki_retention_work import GrantContinuation, NestedWorkPending, continuing_grant, merge_outputs
from .wiki_work_budget import remaining_checks
from .wiki_discovery_work import EventContinuation, continuing_discovery, prepared_discovery
from .wiki_response_work import ResponseContinuation, continuing_response, prepared_responses
from .wiki_temporal_work import TemporalValidationContinuation, continuing_temporal, prepared_temporal
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_work import profile_error
from .wiki_publication import (capture_publication_header, ensure_publication_header,
    prepare_publication_batch, prepared_root_command, activate_generation_parents)
from .wiki_publication_scope import activating_generation
from .wiki_work_control import PREVIEW_KINDS, progress, work_summaries
from .wiki_write_authority import current_write_authority, verify_save_authority


PHASES = ("grant", "operational", "response", "event")
LEASE_SECONDS = 60


class NeedsValidation(Exception):
    pass


def batch_size():
    return min(256, max(1, getattr(settings, "WIKI_VALIDATION_BATCH", 256)))


def scopes(wiki, command, affected, record_id, impact):
    return ((grant_recheck_scope(wiki, command, affected, impact)[0], "pk"),
        (operational_recheck_scope(wiki, command, impact), "check_id"),
        (response_recheck_scope(wiki, command, impact), "check_id"),
        (event_recheck_scope(wiki, command, record_id, impact), "pk"))


def require_interactive_scope(wiki, command, affected, record_id, impact, direct):
    limit = remaining = batch_size()
    selected = scopes(wiki, command, affected, record_id, impact)
    for query, _ in selected:
        remaining -= query.count()
        record(contexts_found=limit - remaining, context_count_complete=False)
        if remaining < 0:
            raise NeedsValidation()
    direct = list(islice(direct, remaining + 1))
    record(contexts_found=limit - remaining + len(direct), context_count_complete=len(direct) <= remaining)
    if len(direct) > remaining:
        raise NeedsValidation()
    # Count a bounded prefix of known retention frames before evaluating them.
    # A large grant can reserve work promptly instead of calculating a tranche
    # that must immediately be rolled back to respect the parent quota.
    from .wiki_retention import retention_ticks
    from .models import WikiRuleRevision
    remaining = remaining_checks()
    for grant in selected[0][0][:batch_size() + 1]:
        remaining -= 1
        if remaining < 0:
            raise NeedsValidation()
        if WikiRuleRevision.objects.filter(family__entry=grant.ability, definition__purpose="retention").exists():
            with closing(retention_ticks(wiki, grant)) as points:
                remaining -= sum(1 for _ in islice(points, remaining + 1))
            if remaining < 0:
                raise NeedsValidation()
    for query, _ in selected[1:]:
        remaining -= query.count()
        if remaining < 0:
            raise NeedsValidation()
    if len(direct) > remaining:
        raise NeedsValidation()
    return direct


class BatchImpact:
    def __init__(self, selected):
        self.selected = selected

    def identities(self, *consumers):
        return self.selected.get(consumers[0], [])

    def grants(self, query):
        return query.filter(pk__in=self.selected.get("grant", []))

    def events(self, query):
        return query.filter(pk__in=self.selected.get("event", []))


def output_queries(wiki):
    source = wiki.edit_counter + 1
    return (WikiGrantTemporalProof.objects.filter(grant__character__wiki=wiki, source_edit=source),
        WikiGrantEvaluation.objects.filter(grant__character__wiki=wiki, source_edit=source),
        WikiRetentionEvaluation.objects.filter(grant__character__wiki=wiki, source_edit=source),
        WikiRuleEvaluation.objects.filter(subject__wiki=wiki, source_edit=source),
        WikiResponseEvaluation.objects.filter(emission__family__entry__wiki=wiki, source_edit=source),
        WikiResponseTemporalProof.objects.filter(evaluation__emission__family__entry__wiki=wiki, source_edit=source),
        WikiDiscoveryRun.objects.filter(event__wiki=wiki, source_edit=source),
        WikiRuleCandidate.objects.filter(run__event__wiki=wiki, run__source_edit=source))


def capture_outputs(wiki, baseline):
    records = []
    for query, existing in zip(output_queries(wiki), baseline):
        records.extend(query.exclude(pk__in=existing).order_by("pk"))
    contexts = []
    for context in WikiAnalysisContext.objects.filter(wiki=wiki, source_edit=wiki.edit_counter + 1):
        contexts.append({"consumer": context.consumer, "identity": str(context.identity),
            "evaluation_id": str(context.evaluation_id) if context.evaluation_id else None,
            "fallback_reason": context.fallback_reason,
            "dependencies": list(context.dependencies.values("key", "subject_id", "from_tick", "until_tick"))})
    return json.loads(json.dumps({"records": serializers.serialize("python", records), "contexts": contexts}, cls=DjangoJSONEncoder))


def collect_validation_batch(work_id, generation):
    from .wiki_direct_discovery import direct_contexts, evaluate_direct
    from .wiki_temporal_source import proposed_temporal_source
    from .wiki_writes import apply_candidate
    # All candidate writes below are rolled back. Other transactions continue to
    # read canon; no candidate fact or provisional evaluation can escape.
    with transaction.atomic():
        work = WikiRuleWork.objects.select_related("wiki").get(pk=work_id)
        verify_save_authority(work)
        if work.state != "running" or work.lease_generation != generation:
            raise CgsError(409, "VALIDATION_LEASE_CHANGED", "This validation lease was replaced.")
        if work.wiki.edit_counter != work.source_edit:
            raise CgsError(409, "STALE_VALIDATION_WORK", "The validation source changed.")
        wiki, command = work.wiki, work.payload["request"]["command"]
        phase, after = work.cursor.get("phase", 0), work.cursor.get("after")
        consumed, outputs, checks = 0, {"records": [], "contexts": []}, 0
        inner = work.cursor.get("inner")
        budget = WorkBudget(work.payload.get("profile", profile(worker=True)))
        outstanding = None
        direct_after = work.cursor.get("direct_after")
        direct_complete = False
        try:
            with work_budget(budget), prepared_discovery(), prepared_responses("candidate"), prepared_temporal("candidate"), proposed_temporal_source(wiki.pk, wiki.edit_counter):
                before = before_change(wiki, command)
                with candidate_ids(work.payload["seed"]):
                    record_id, affected = apply_candidate(wiki, command, work.principal_id)
                if "publication_header" not in work.payload:
                    header = capture_publication_header(wiki, command, record_id)
                    budget.retain(header)
                    outputs["header"] = header
                impact = Impact(wiki, command, affected, record_id, before)
                baseline = [set(query.values_list("pk", flat=True)) for query in output_queries(wiki)]
                queries = scopes(wiki, command, affected, record_id, impact)
                while phase < len(PHASES) and consumed < batch_size():
                    query, key = queries[phase]
                    if after:
                        query = query.filter(**{key + "__gt": after})
                    if key == "pk":
                        query = query.order_by("pk")
                    remaining = batch_size() - consumed
                    identities = list(query.values_list(key, flat=True)[:remaining + 1])
                    for identity in identities[:remaining]:
                        batch = BatchImpact({PHASES[phase]: [identity]})
                        continuation = GrantContinuation(identity, work.payload["seed"], inner["state"] if inner else None, baseline, budget) if PHASES[phase] == "grant" else None
                        if PHASES[phase] == "event":
                            continuation = EventContinuation(identity, work.payload["seed"], inner["state"] if inner else None, budget)
                        elif PHASES[phase] == "response":
                            continuation = ResponseContinuation(identity, work.payload["seed"], inner["state"] if inner else None, budget)
                        elif PHASES[phase] == "operational":
                            continuation = TemporalValidationContinuation(identity, inner["state"] if inner else None, baseline, budget)
                        if inner and (str(identity) != inner["identity"] or continuation is None):
                            raise ValueError("The nested validation cursor does not match its source context.")
                        before_checks = budget.completed_checks
                        try:
                            with transaction.atomic(), continuing_grant(continuation if PHASES[phase] == "grant" else None), continuing_discovery(continuation if PHASES[phase] == "event" else None), continuing_response(continuation if PHASES[phase] == "response" else None), continuing_temporal(continuation if PHASES[phase] == "operational" else None):
                                if PHASES[phase] == "grant":
                                    refresh_grant_evaluations(wiki, command, affected, batch, account_id=work.principal_id)
                                elif PHASES[phase] == "operational":
                                    refresh_operational_checks(wiki, command, work.principal_id, batch)
                                    continuation.capture(wiki)
                                elif PHASES[phase] == "response":
                                    refresh_response_evidence(wiki, command, work.principal_id, batch)
                                else:
                                    refresh_event_discovery(wiki, command, record_id, work.principal_id, batch)
                                piece = continuation.outputs if continuation else capture_outputs(wiki, baseline)
                                if continuation is None:
                                    budget.retain(piece)
                                transaction.set_rollback(True)
                        except TemporalProfileExceeded as error:
                            raise profile_error(error) from error
                        except (NestedWorkPending, WorkBudgetExceeded) as error:
                            if continuation is None:
                                raise
                            merge_outputs(outputs, continuation.outputs)
                            checks += continuation.completed
                            inner = {"identity": str(identity), "state": continuation.state}
                            raise NestedWorkPending(str(error)) from error
                        merge_outputs(outputs, piece)
                        checks += continuation.completed if continuation else budget.completed_checks - before_checks
                        inner = None
                        consumed += 1; after = str(identity)
                    if len(identities) > remaining:
                        break
                    phase += 1; after = None
                if phase == len(PHASES):
                    for context in direct_contexts(wiki, command, affected, before, after=direct_after, record_id=record_id):
                        if consumed == batch_size():
                            break
                        before_checks = budget.completed_checks
                        with transaction.atomic():
                            evaluate_direct(wiki, command, context, work.principal_id)
                            piece = capture_outputs(wiki, baseline)
                            budget.retain(piece)
                            transaction.set_rollback(True)
                        merge_outputs(outputs, piece)
                        checks += budget.completed_checks - before_checks
                        consumed += 1
                        direct_after = context.key
                    else:
                        direct_complete = True
        except TemporalProfileExceeded as error:
            raise profile_error(error) from error
        except (WorkBudgetExceeded, NestedWorkPending) as error:
            outstanding = str(error)
        outputs.update(budget=budget.evidence(), outstanding=outstanding, checked=checks)
        cursor = {"phase": phase, "after": after}
        if phase == len(PHASES) and not direct_complete:
            cursor.update(direct_pending=True, direct_after=direct_after)
        if inner:
            cursor["inner"] = inner
        if checks or work.cursor.get("checks"):
            cursor["checks"] = work.cursor.get("checks", 0) + checks
        transaction.set_rollback(True)
    return outputs, cursor, consumed, phase == len(PHASES) and direct_complete


def _scope(world_id, account_id, request_key):
    return {"principal_id": account_id, "operation": "wiki_change", "scope_key": f"wiki:{world_id}", "request_key": request_key}


def _error(receipt):
    error = receipt.result["error"]
    raise CgsError(receipt.response_status, error["code"], error["message"], error.get("field_errors", ()))


def direct_pending(work):
    return work.control_direct_pending if hasattr(work, "control_direct_pending") else work.cursor.get("direct_pending")


def pending_result(work, receipt):
    phase, checks, publication, outstanding = progress(work)
    return {"receipt_id": str(receipt.pk), "edit_counter": work.source_edit, "record_id": str(work.pk),
        "pending": {"id": str(work.pk), "state": work.state, "processed": work.processed,
            "checks": checks, "lease_generation": work.lease_generation,
            "validation_complete": work.kind == "save_validation" and phase == len(PHASES) and not direct_pending(work),
            "publication": publication, "outstanding": outstanding}}


def check_save_receipt_digest(receipt, digest):
    if receipt.input_digest != digest:
        raise CgsError(409, "KEY_REUSED", "This idempotency key was used for a different request.")


def save_receipt_response(receipt):
    if receipt.response_status >= 400:
        _error(receipt)
    if receipt.response_status == 202:
        work = work_summaries().get(pk=receipt.result["record_id"], wiki_id=receipt.world_id,
            principal_id=receipt.principal_id, kind="save_validation")
        return pending_result(work, receipt)
    return {"receipt_id": str(receipt.pk), **receipt.result}


def reserve_pending_save(world_id, account_id, request_key, payload, seed):
    from .wiki_work_queue import process_profile
    with transaction.atomic():
        world = World.objects.select_for_update().get(pk=world_id)
        authority = current_write_authority(world_id, account_id, lock=True)
        wiki, _ = WikiWorld.objects.get_or_create(world=world)
        receipt = MutationReceipt.objects.filter(**_scope(world_id, account_id, request_key)).first()
        if receipt is not None:
            check_save_receipt_digest(receipt, digest_json(payload))
            return save_receipt_response(receipt)
        if wiki.edit_counter != payload["expected_edit"]:
            raise CgsError(409, "STALE_WIKI", "The Wiki changed before validation could be reserved.", conflict_revision=wiki.edit_counter)
        work = WikiRuleWork.objects.create(wiki=wiki, principal_id=account_id, kind="save_validation",
            source_edit=wiki.edit_counter, expected_edit=wiki.edit_counter,
            payload={"request": payload, "request_key": str(request_key), "seed": str(seed), "profile": profile(worker=True),
                "process_profile": process_profile(), "publication_authority": authority})
        receipt = MutationReceipt.objects.create(**_scope(world_id, account_id, request_key), input_digest=digest_json(payload),
            response_status=202, world=world, result={"edit_counter": wiki.edit_counter, "record_id": str(work.pk)})
        work.original_receipt = receipt
        work.save(update_fields=["original_receipt"])
        return pending_result(work, receipt)


def existing_pending_save(world_id, account_id, request_key, payload):
    with transaction.atomic():
        wiki_access(world_id, account_id, writing=True)
        receipt = MutationReceipt.objects.filter(**_scope(world_id, account_id, request_key)).first()
        if receipt is None:
            return None
        check_save_receipt_digest(receipt, digest_json(payload))
        if receipt.response_status != 202:
            return save_receipt_response(receipt)
    from .wiki_work_process import resume_isolated_save
    return resume_isolated_save(receipt.pk)


def stale_save_source():
    return CgsError(409, "STALE_VALIDATION_WORK", "The source changed. Review the current Wiki and submit a new save.")


def stop_pending_save(work, receipt_id, error):
    work.state = "stale" if error.status_code == 409 else "rejected"
    work.lease_until = None; work.result = {"error": error.envelope}
    work.save(update_fields=["state", "lease_until", "result"])
    MutationReceipt.objects.filter(pk=receipt_id, world_id=work.wiki_id, principal_id=work.principal_id,
        response_status=202, result__record_id=str(work.pk)).update(response_status=error.status_code, result=work.result)
    if "authoring_publication" in work.payload:
        from cgs.authoring.publication_queue import fail_authoring_publication
        fail_authoring_publication(work, error)


def _fail(work_id, generation, receipt_id, error):
    with transaction.atomic():
        initial = WikiRuleWork.objects.only("wiki_id").get(pk=work_id)
        World.objects.select_for_update().get(pk=initial.wiki_id)
        work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
        if (work.lease_generation != generation or work.state != "running"
                or work.lease_until is None or work.lease_until <= timezone.now()):
            return
        stop_pending_save(work, receipt_id, error)


def _guard(work, wiki, generation, *, lock_authority=False):
    if work.lease_generation != generation or work.state != "running" or not work.lease_until or work.lease_until <= timezone.now():
        raise CgsError(409, "VALIDATION_LEASE_CHANGED", "This validation lease expired or was replaced.")
    if wiki.edit_counter != work.source_edit:
        raise stale_save_source()
    verify_save_authority(work, lock=lock_authority)


def store_validation_batch(work_id, generation, receipt_id, outputs, cursor, consumed, hold_lease=False):
    with transaction.atomic():
        initial = WikiRuleWork.objects.get(pk=work_id)
        World.objects.select_for_update().get(pk=initial.wiki_id)
        wiki = WikiWorld.objects.get(pk=initial.wiki_id)
        work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
        _guard(work, wiki, generation)
        header = outputs.pop("header", None)
        if header is not None:
            work.payload.update(publication_header=header, publication_header_digest=digest_json(header))
        position = work.chunks.count()
        outputs.pop("_checksum", None)
        checksum = digest_json(outputs)
        if "validation_digest" not in work.payload:
            work.payload["validation_digest_start"] = position
        work.payload.update(validation_chunks=position + 1,
            validation_digest=digest_json([work.payload.get("validation_digest", ""), checksum]))
        WikiRuleWorkChunk.objects.create(work=work, position=position, outputs={**outputs, "_checksum": checksum})
        work.cursor = cursor; work.processed += consumed
        work.result = {"budget": outputs.get("budget"), "outstanding": outputs.get("outstanding")}
        if not hold_lease:
            work.state = "pending"; work.lease_until = None
            work.available_at = timezone.now() + timedelta(seconds=1)
        work.save(update_fields=["cursor", "processed", "payload", "state", "lease_until", "available_at", "result"])


def publish_pending_save(work_id, generation, receipt_id):
    from .wiki_writes import apply_candidate, blocking_findings, finish_candidate
    with transaction.atomic(), activating_generation(work_id):
        initial = WikiRuleWork.objects.get(pk=work_id)
        world = World.objects.select_for_update().get(pk=initial.wiki_id)
        wiki = WikiWorld.objects.get(pk=world.pk)
        work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
        _guard(work, wiki, generation, lock_authority=True)
        if (work.cursor.get("phase", 0) != len(PHASES) or work.cursor.get("inner")
                or work.cursor.get("direct_pending") or not work.cursor.get("publication", {}).get("complete")):
            raise ValueError("Candidate validation is unfinished.")
        authoring = None
        if "authoring_publication" in work.payload:
            from cgs.authoring.publication_queue import lock_authoring_publication
            authoring = lock_authoring_publication(work)
        from .wiki_temporal_responses import require_current_response_generation
        require_current_response_generation(work)
        command = work.payload["request"]["command"]
        prior = set(blocking_findings(wiki).values_list("pk", flat=True))
        from .wiki_temporal_source import proposed_temporal_source
        with proposed_temporal_source(wiki.pk, wiki.edit_counter):
            with candidate_ids(work.payload["seed"]), prepared_discovery(), prepared_responses("publish"):
                prepared = prepared_root_command(wiki, command, work)
                record_id, affected = prepared if prepared is not None else apply_candidate(wiki, command, work.principal_id)
            if str(record_id) != work.payload["publication_header"]["record_id"]:
                raise ValueError("The validated command identity changed.")
            update = work.payload.get("publication_run_update")
            if update and WikiDiscoveryRun.objects.filter(pk=update["pk"], event__wiki=wiki).update(**update["fields"]) != 1:
                raise ValueError("The continued discovery identity is unavailable.")
            if command["op"] == "record_response_evidence":
                saved = WikiResponseEvaluation.objects.filter(pk=record_id, emission_id=command["emission_revision"],
                    emission__family__entry__wiki=wiki, invocation_id=command["invocation_id"],
                    source_edit=wiki.edit_counter + 1, tick=command["tick"], targets=command["targets"]).first()
                if saved is None or not saved.result:
                    raise ValueError("The validated response evidence is unavailable for publication.")
            finish_candidate(wiki, command, record_id, affected, prior)
            activate_generation_parents(work)
        receipt = MutationReceipt.objects.select_for_update().get(pk=receipt_id, principal_id=work.principal_id, world=world)
        receipt.response_status = 200
        receipt.result = {"edit_counter": wiki.edit_counter, "record_id": str(record_id)}
        receipt.save(update_fields=["response_status", "result"])
        if command["op"] in ("apply_repair", "apply_retention_repair", "apply_operational_repair"):
            from .wiki_repair_writes import attach_repair_receipt
            attach_repair_receipt(command["op"], record_id, receipt)
        elif command["op"] == "review_rule_candidate":
            from .models import WikiRuleAssociationReview
            WikiRuleAssociationReview.objects.filter(pk=record_id).update(receipt=receipt)
        work.state = "complete"; work.lease_until = None; work.result = receipt.result
        work.save(update_fields=["state", "lease_until", "result"])
        if authoring is not None:
            from cgs.authoring.publication_queue import complete_authoring_publication
            complete_authoring_publication(work, authoring, record_id, wiki.edit_counter, receipt)
        return {"receipt_id": str(receipt.pk), **receipt.result}


def resume_pending_save(receipt_id):
    """Shared inline library runner; production callers use the process adapter."""
    from .wiki_work_queue import SaveClaim, claim_save_receipt
    claim = claim_save_receipt(receipt_id)
    return run_claimed_save(claim) if isinstance(claim, SaveClaim) else claim


def run_claimed_save(claim):
    work = WikiRuleWork.objects.get(pk=claim.work_id)
    receipt = MutationReceipt.objects.get(pk=claim.receipt_id, world_id=work.wiki_id, principal_id=work.principal_id)
    generation = claim.generation
    record(operation=work.payload["request"]["command"]["op"])
    try:
        _guard(work, work.wiki, generation)
        if work.cursor.get("phase", 0) != len(PHASES) or work.cursor.get("direct_pending"):
            with stage("validate_batch"):
                outputs, cursor, consumed, complete = collect_validation_batch(work.pk, generation)
            record(contexts_in_batch=consumed, checks_in_batch=outputs["checked"])
            with stage("checkpoint_validation"):
                store_validation_batch(work.pk, generation, receipt.pk, outputs, cursor, consumed, complete)
            work.refresh_from_db()
            if not complete:
                return pending_result(work, receipt)
            # Retain this process's exact lease across the final chain. The
            # completed validation slice is durable before preparation begins.
        if "publication_header" not in work.payload:
            with stage("prepare_publication_header"):
                ensure_publication_header(work.pk, generation)
            work.refresh_from_db()
        if not work.cursor.get("publication", {}).get("complete"):
            with stage("prepare_publication"):
                complete = prepare_publication_batch(work.pk, generation, True)
            work.refresh_from_db()
            if not complete:
                return pending_result(work, receipt)
        with stage("publish"):
            return publish_pending_save(work.pk, generation, receipt.pk)
    except WorkBudgetExceeded as error:
        WikiRuleWork.objects.filter(pk=work.pk, lease_generation=generation, state="running").update(
            result={"outstanding": str(error)}, state="pending", lease_until=None)
        work.refresh_from_db()
        return pending_result(work, receipt)
    except CgsError as error:
        if error.status_code == 422 or error.envelope["code"] in (
            "STALE_VALIDATION_WORK", "PUBLICATION_AUTHORIZATION_CHANGED", "PUBLICATION_AUTHORIZATION_UNVERIFIED",
            "AUTHORING_PUBLICATION_CHANGED",
        ):
            _fail(work.pk, generation, receipt.pk, error)
        raise
    finally:
        WikiRuleWork.objects.filter(pk=work.pk, lease_generation=generation, state="running").update(
            state="pending", lease_until=None, available_at=timezone.now() + timedelta(seconds=1))


def read_rule_work(world_id, account_id, work_id):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        if WikiRuleWork.objects.filter(pk=work_id, wiki_id=world_id, principal_id=account_id, kind__in=PREVIEW_KINDS).exists():
            from .wiki_preview_work import preview_status
            return preview_status(world_id, account_id, work_id)
        wiki_access(world_id, account_id, writing=True)
        work = work_summaries().filter(pk=work_id, wiki_id=world_id, principal_id=account_id).first()
        if work is None:
            raise resource_unavailable()
        state = {"pending": "queued", "running": "leased", "complete": "published", "rejected": "failed", "stale": "stale"}.get(work.state, "failed")
        if work.state not in ("complete", "rejected") and work.source_edit != work.control_source_edit:
            state = "stale"
        elif state == "leased" and (work.lease_until is None or work.lease_until <= timezone.now()):
            state = "expired"
        key = work.control_request_key
        terminal = state in ("published", "failed", "stale")
        fields = ("pk", "response_status", "result") if terminal else ("pk",)
        receipt = MutationReceipt.objects.only(*fields).filter(
            **_scope(world_id, account_id, key), world_id=world_id,
        ).first() if key else None
        phase, checks, publication, detail = progress(work)
        outstanding = []
        if state in ("queued", "leased", "expired"):
            if work.kind == "index_rebuild":
                outstanding.append(f"Index setup remains unfinished after {work.processed} completed contexts.")
            elif phase == len(PHASES) and not direct_pending(work):
                prepared = (publication or {}).get("prepared", 0)
                outstanding.append(f"Validation is complete; saved-result publication remains unfinished after {prepared} prepared items.")
            else:
                outstanding.append(f"Candidate validation remains unfinished after {work.processed} contexts and {checks} checking steps.")
        if detail:
            outstanding.append(detail)
        status = {"kind": "work_status", "version": 1, "id": str(work.pk), "state": state, "source_edit": work.source_edit,
            "continuation_available": state in ("queued", "expired"), "outstanding": outstanding,
            "receipt": str(receipt.pk) if receipt else None}
        if terminal and receipt is not None and receipt.pk == work.original_receipt_id:
            if state == "published" and receipt.response_status == 200:
                result = receipt.result
                if "edit_counter" in result and "record_id" in result:
                    status["save_outcome"] = {"kind": "published", "status": 200,
                        "result": {"receipt_id": str(receipt.pk),
                            "edit_counter": result["edit_counter"], "record_id": result["record_id"]}}
            elif state in ("failed", "stale") and receipt.response_status >= 400 and "error" in receipt.result:
                status["save_outcome"] = {"kind": "rejected", "status": receipt.response_status, "error": receipt.result["error"]}
            elif state == "stale" and work.kind == "save_validation" and receipt.response_status == 202:
                status["receipt_pending"] = True
        return status
