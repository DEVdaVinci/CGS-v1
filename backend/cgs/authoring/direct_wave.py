"""Opt-in concurrent draft and independent audit of one untouched source window."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from time import monotonic

from django.db import close_old_connections, connections, transaction
from django.db.models import F
from django.utils import timezone

from cgs.api import CgsError
from . import provider
from .contracts import ContractError
from .direct_pipeline import PLAN_KEY, STAGES, config, decode_stage, hold_response, output_cap
from .metrics import elapsed_ms
from .models import AuthoringConnection, AuthoringRun
from .pause_control import settle_pause_request
from .source_wave import (CLAIM_KEY, CONNECTION_FAILURES, SUPERSEDED_CODES, add_usage,
                          error_code, finish_wave)


ADMISSION_STOPPED = "direct_wave_admission_stopped"


def enabled():
    return os.environ.get("CGS_AUTHORING_DIRECT_DRAFT_CONCURRENT") == "1"


def ready_pair(regions):
    """Only the first untouched draft and its exact independently planned audit."""
    if len(regions) != 2:
        return False
    draft, audit = regions
    return (draft.stage == "direct_draft" and audit.stage == "audit" and
            draft.ordinal + 1 == audit.ordinal and
            (draft.source_id, draft.start, draft.end) == (audit.source_id, audit.start, audit.end) and
            draft.source_id is not None and draft.start < draft.end and
            all(row.completed_at is None and row.result is None and row.attempts == 0 for row in regions))


def process_direct_wave(run_id, generation, *, lock_current, perform_region_inference, ground_source):
    if not enabled():
        return False
    claim = str(generation)
    with transaction.atomic():
        run = lock_current(run_id, generation)
        if run.report.get(PLAN_KEY, {}).get("phase") != "windows":
            return False
        config(run)
        # Share the existing independently admitted source-wave claim and
        # coordinator finalizer; the ordinary source scheduler excludes Direct.
        if run.report.get(CLAIM_KEY) == claim:
            return True
        if run.report.get("pause_requested"):
            run.state, run.lease_until = "queued", None
            settle_pause_request(run)
            run.save(update_fields=["report", "state", "error_code", "lease_until", "updated_at"])
            return True
        selected = list(run.regions.filter(completed_at__isnull=True).order_by("ordinal")[:2])
        if not ready_pair(selected):
            return False
        run.report[CLAIM_KEY] = claim
        run.save(update_fields=["report"])
        connection_id, connection_generation = run.connection_id, run.connection_generation

    stopped, needs_review = Event(), Event()
    metrics_lock = Lock()
    metrics = {"waves": 1, "scheduled_regions": 2, "started_inference_callbacks": 0,
               "peak_active_inference_callbacks": 0}
    active_callbacks = 0
    started = monotonic()

    def admission_guard(current):
        # Rechecked under the budget admission transaction, after request
        # preparation. Already admitted siblings can finish and settle.
        return current.report.get(CLAIM_KEY) == claim and not stopped.is_set() and not current.report.get("pause_requested")

    def process(region_id):
        nonlocal active_callbacks
        close_old_connections()
        usage = {}
        attempted = False
        inferred = False
        try:
            with transaction.atomic():
                current = lock_current(run_id, generation)
                if not admission_guard(current):
                    return
                region = current.regions.select_for_update().get(pk=region_id)
                if region.attempts or region.result is not None or region.completed_at is not None:
                    raise provider.ProviderError("attempt_superseded")
                limit = output_cap(current, region)
                connection = AuthoringConnection.objects.select_for_update().get(pk=current.connection_id)
                token = provider.access_token(connection)
                if not admission_guard(current):
                    return
                # Preserve the untouched region object for request construction;
                # the actual budget-denial CAS can restore this count to zero.
                current.regions.filter(pk=region_id).update(attempts=F("attempts") + 1)
                attempted = True

            delivery = {}
            with metrics_lock:
                active_callbacks += 1
                metrics["started_inference_callbacks"] += 1
                metrics["peak_active_inference_callbacks"] = max(metrics["peak_active_inference_callbacks"], active_callbacks)
            try:
                raw, usage = perform_region_inference(current, region, generation, token, context_delivery=delivery,
                    output_limit_tokens=limit, admission_guard=admission_guard)
                inferred = True
            finally:
                with metrics_lock:
                    active_callbacks -= 1
            try:
                result = decode_stage(current, region, raw, usage, delivery.get("direct_request"), ground_source)
            except ContractError as error:
                # Keep the original response at the original ordinal for
                # review. It is never automatically retried or regenerated.
                stopped.set()
                hold_response(run_id, generation, region, raw, usage, str(error), lock_current)
                usage = {**usage, "retained_raw_output_tokens": usage.get("output_tokens", 0)}
                raise

            with transaction.atomic():
                current = lock_current(run_id, generation)
                stored = current.regions.select_for_update().get(pk=region_id)
                if (current.report.get(CLAIM_KEY) != claim or stored.attempts != 1 or
                        stored.completed_at is not None or stored.result is not None):
                    raise provider.ProviderError("attempt_superseded")
                stored.result, stored.completed_at = result, timezone.now()
                stored.usage = add_usage(stored.usage, {**usage, "completed_provider_attempts": 1})
                stored.save(update_fields=["result", "usage", "completed_at"])
                if stored.stage == "audit" and result.get("quote_recovery"):
                    needs_review.set()
                    stopped.set()
        except Exception as error:
            if isinstance(error, provider.ProviderError) and error.code == ADMISSION_STOPPED:
                # Admission did not run and has restored the attempted count.
                return
            stopped.set()
            usage = usage or getattr(error, "usage", {})
            if inferred and isinstance(error, ContractError):
                usage = {**usage, "contract_failure_attempts": 1}
                if "retained_raw_output_tokens" not in usage and type(usage.get("output_tokens")) is int:
                    usage["output_discarded_tokens"] = usage["output_tokens"]
            if inferred and not isinstance(error, (ContractError, provider.ProviderError, CgsError)):
                usage = {**usage, "worker_failure_attempts": 1}
                if type(usage.get("output_tokens")) is int:
                    usage["output_discarded_tokens"] = usage["output_tokens"]
            if usage:
                error.usage = usage
            if attempted and usage:
                with transaction.atomic():
                    active = AuthoringRun.objects.select_for_update().filter(pk=run_id, generation=generation, state="running").first()
                    if active and active.report.get(CLAIM_KEY) == claim:
                        stored = active.regions.select_for_update().filter(pk=region_id, completed_at__isnull=True, attempts=1).first()
                        if stored:
                            stored.usage = add_usage(stored.usage, usage)
                            stored.save(update_fields=["usage"])
            return error
        finally:
            connections.close_all()

    # The generic source scheduler treats direct_draft as a barrier. These
    # two verified same-window stages alone are independent; alignment and
    # every later window remain ordered behind this coordinator boundary.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="authoring-direct") as executor:
        futures = [(region.pk, executor.submit(process, region.pk)) for region in selected]
        failures = [(region_id, error) for region_id, future in futures if (error := future.result()) is not None]
    metrics["elapsed_ms"] = elapsed_ms(started)
    state, code = "queued", ""
    if failures:
        codes = [error_code(error) for _, error in failures]
        code = next((value for value in codes if value in SUPERSEDED_CODES), None)
        if code is None:
            code = next((value for value in codes if value in CONNECTION_FAILURES or value == "usage_limit" or
                         value.startswith("subscription_sharing_")), codes[0])
        state = "superseded" if code in SUPERSEDED_CODES else "paused"
    elif needs_review.is_set():
        state, code = "paused", "direct_audit_review_required"

    def complete(state, code):
        active = AuthoringRun.objects.select_for_update().filter(pk=run_id, generation=generation, state="running").first()
        if active and active.report.get(CLAIM_KEY) == claim:
            active.report["direct_stage_progress"] = {stage: active.regions.filter(stage=stage, completed_at__isnull=False).count()
                                                       for stage in STAGES}
            active.save(update_fields=["report"])
        finish_wave(run_id, generation, claim, state, code, connection_id, connection_generation, failures, metrics)

    try:
        with transaction.atomic():
            lock_current(run_id, generation)
            complete(state, code)
    except (provider.ProviderError, CgsError) as error:
        if state == "queued" or error_code(error) in SUPERSEDED_CODES:
            code = error_code(error)
            state = "superseded" if code in SUPERSEDED_CODES else "paused"
        with transaction.atomic():
            complete(state, code)
    return True
