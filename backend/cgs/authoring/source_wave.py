"""Opt-in concurrent source-only reads under a single durable run claim."""
import os
from threading import Event, Lock
from time import monotonic
from uuid import uuid4

from django.db import close_old_connections, connections, transaction
from django.db.models import F
from django.utils import timezone

from cgs.api import CgsError
from . import provider
from .attempt_history import record_failure
from .contracts import ContractError
from .metrics import elapsed_ms
from .models import AuthoringConnection, AuthoringRun
from .pause_control import settle_pause_request
from .scheduler import DEFAULT_WORKERS, INDEPENDENT_STAGES, ready_regions, run_wave, validate_worker_count


CLAIM_KEY = "source_wave_generation"
SUPERSEDED_CODES = {"AUTHORING_CHANGED", "AUTHORING_PERMISSION_REQUIRED", "RESOURCE_UNAVAILABLE", "SIGN_IN_REQUIRED"}
CONNECTION_FAILURES = {"connection_expired", "plan_permission_missing"}


def configured_source_workers(run_id=None):
    """Respect the run's explicit profile before the legacy deployment setting."""
    if run_id is not None:
        pinned = AuthoringRun.objects.filter(pk=run_id).values_list("report__source_worker_limit", flat=True).first()
        if pinned is not None:
            try:
                return validate_worker_count(pinned)
            except ValueError:
                return DEFAULT_WORKERS
    try:
        return validate_worker_count(int(os.environ.get("CGS_AUTHORING_SOURCE_WORKERS", str(DEFAULT_WORKERS))))
    except ValueError:
        return DEFAULT_WORKERS


def add_usage(existing, attempt):
    return {key: existing.get(key, 0) + attempt.get(key, 0) for key in set(existing) | set(attempt)}


def error_code(error):
    if isinstance(error, provider.ProviderError):
        return error.code
    if isinstance(error, ContractError):
        return str(error)
    if isinstance(error, CgsError):
        return error.envelope["code"]
    return "analysis_worker_failed"


def pause_queued_on_plan_limit(connection_id):
    AuthoringRun.objects.filter(connection_id=connection_id, state="queued").update(
        state="paused", error_code="account_usage_limit", generation=uuid4(), lease_until=None)


def finish_wave(run_id, generation, claim, state, code, connection_id, connection_generation, failures, metrics,
                *, metric_key="source_wave_metrics"):
    active = AuthoringRun.objects.select_for_update().filter(pk=run_id, generation=generation, state="running").first()
    if active and active.report.get(CLAIM_KEY) == claim:
        active.report.pop(CLAIM_KEY)
        previous = active.report.get(metric_key, {})
        peak = "peak_active_inference_callbacks"
        combined = {key: previous.get(key, 0) + value for key, value in metrics.items() if key != peak}
        combined[peak] = max(previous.get(peak, 0), metrics[peak])
        active.report[metric_key] = combined
        for region_id, error in failures:
            region = active.regions.filter(pk=region_id).first()
            record_failure(active, region, error_code(error), state, getattr(error, "usage", None))
        if code and not failures:
            record_failure(active, None, code, state)
        if state == "queued":
            from .inference_budget import BUDGET_REVIEW_REQUIRED, budget_pause_required
            if budget_pause_required(active):
                state, code = "paused", BUDGET_REVIEW_REQUIRED
        active.state, active.error_code, active.lease_until = state, code, None
        settle_pause_request(active)
        active.save(update_fields=["report", "state", "error_code", "lease_until", "updated_at"])
    if code in provider.PLAN_LIMIT_ERRORS:
        AuthoringConnection.objects.select_for_update().get(pk=connection_id)
        pause_queued_on_plan_limit(connection_id)
    if any(error_code(error) in CONNECTION_FAILURES for _, error in failures):
        AuthoringConnection.objects.filter(pk=connection_id, generation=connection_generation).update(
            enabled=False, plan_enabled=False, spending_confirmed=False, catalog=[], generation=uuid4())


def affordable_source_regions(run, ordered_regions, *, output_limit=None):
    """Predict the longest ordinal prefix that fits the current budget."""
    from .analysis import prepare_region_inference_request
    from .inference_budget import budget_public, request_reservation
    status = budget_public(run)
    if not status["can_resume"]:
        return []
    available = status["remaining_tokens"]
    admissible = []
    for region in ordered_regions:
        instructions, data = prepare_region_inference_request(run, region)
        reservation = request_reservation(run.model, instructions, data,
            **({"output_limit_tokens": output_limit(run, region)} if output_limit else {}))
        if reservation > available:
            break
        admissible.append(region)
        available -= reservation
    return admissible


def process_source_wave(run_id, generation, *, max_workers, lock_current, perform_region_inference, ground_source,
                        independent_stages=INDEPENDENT_STAGES, output_limit=None, metric_key="source_wave_metrics",
                        retry_contract_failure=True, capture_delivery=False):
    """Process a ready source wave, returning false for the serial path.

    The generation marker admits only one coordinator for a run claim. Each
    thread reserves its exact region under the same run/authority/connection
    locks, obtains its token, and releases the locks before inference. Sibling
    results commit separately and only the coordinator transitions the run.
    """
    if validate_worker_count(max_workers) == DEFAULT_WORKERS:
        return False
    claim = str(generation)
    with transaction.atomic():
        run = lock_current(run_id, generation)
        if run.report.get("synthesis_contract") != 5 or "direct_draft_pipeline" in run.report:
            return False
        if run.report.get(CLAIM_KEY) == claim:
            return True
        if run.report.get("pause_requested"):
            run.state, run.lease_until = "queued", None
            settle_pause_request(run)
            run.save(update_fields=["report", "state", "error_code", "lease_until", "updated_at"])
            return True
        # New explicitly selected optimized source runs may keep the existing
        # worker slots occupied across a bounded queue of independent reads.
        # Seeded mapping and historical/legacy runs retain their wave boundary.
        continuous = (run.report.get("source_schedule") == "work-conserving-v1" and
                      independent_stages == INDEPENDENT_STAGES)
        queue_limit = max_workers * 3 if continuous else max_workers
        pending = list(run.regions.filter(completed_at__isnull=True).order_by("ordinal")[:queue_limit])
        selected = ready_regions(pending, max_workers, independent_stages=independent_stages,
                                 queue_limit=queue_limit)
        if len(selected) < 2 or any(region.stage not in independent_stages for region in selected):
            return False
        if not retry_contract_failure and any(region.attempts for region in selected):
            return False
        if run.budget_id:
            selected = affordable_source_regions(run, selected,
                **({"output_limit": output_limit} if output_limit else {}))
            # Two requests that fit individually may not fit simultaneously.
            # Let the ordinary serial path settle the earliest one before
            # reserving another; every actual dispatch still uses admission.
            if len(selected) < 2:
                return False
        run.report[CLAIM_KEY] = claim
        run.save(update_fields=["report"])
        connection_id, connection_generation = run.connection_id, run.connection_generation

    expected_attempts = {region.pk: region.attempts for region in selected}
    stopped = Event()
    metrics_lock = Lock()
    metrics = {"waves": 1, "scheduled_regions": len(selected), "started_inference_callbacks": 0,
               "peak_active_inference_callbacks": 0}
    active_callbacks = 0
    wave_started = monotonic()

    def process(region_id):
        nonlocal active_callbacks
        close_old_connections()
        usage = {}
        reserved = False
        inferred = False
        try:
            with transaction.atomic():
                current = lock_current(run_id, generation)
                if stopped.is_set() or current.report.get("pause_requested"):
                    return
                if current.report.get(CLAIM_KEY) != claim:
                    raise provider.ProviderError("attempt_superseded")
                region = current.regions.select_for_update(of=("self",)).get(pk=region_id)
                if (region.completed_at is not None or region.attempts != expected_attempts[region_id] or
                        region.stage not in independent_stages):
                    raise provider.ProviderError("attempt_superseded")
                connection = AuthoringConnection.objects.select_for_update().get(pk=current.connection_id)
                token = provider.access_token(connection)
                if stopped.is_set():
                    return
                # Keep the pre-increment attempt count on this region object;
                # the request builder uses it to distinguish first attempts.
                current.regions.filter(pk=region_id).update(attempts=F("attempts") + 1)
            reserved = True
            if stopped.is_set():
                # No request was sent. Restore the count if this generation
                # still owns the region reservation.
                with transaction.atomic():
                    active = AuthoringRun.objects.select_for_update().filter(pk=run_id, generation=generation, state="running").first()
                    if active and active.report.get(CLAIM_KEY) == claim:
                        active.regions.filter(pk=region_id, completed_at__isnull=True,
                                              attempts=expected_attempts[region_id] + 1).update(attempts=F("attempts") - 1)
                return
            with metrics_lock:
                active_callbacks += 1
                metrics["started_inference_callbacks"] += 1
                metrics["peak_active_inference_callbacks"] = max(metrics["peak_active_inference_callbacks"], active_callbacks)
            try:
                delivery = {} if capture_delivery else None
                output, usage = perform_region_inference(current, region, generation, token,
                    **({"output_limit_tokens": output_limit(current, region)} if output_limit else {}),
                    **({"context_delivery": delivery} if capture_delivery else {}))
                inferred = True
            finally:
                with metrics_lock:
                    active_callbacks -= 1
            result = ground_source(current, region, output, **({"context_delivery": delivery} if capture_delivery else {}))
            with transaction.atomic():
                current = lock_current(run_id, generation)
                region = current.regions.select_for_update(of=("self",)).get(pk=region_id)
                if (current.report.get(CLAIM_KEY) != claim or region.completed_at is not None or
                        region.attempts != expected_attempts[region_id] + 1):
                    raise provider.ProviderError("attempt_superseded")
                region.result = result
                region.usage = add_usage(region.usage, {**usage, "completed_provider_attempts": 1})
                region.completed_at = timezone.now()
                region.save(update_fields=["result", "usage", "completed_at"])
        except Exception as error:
            # Stop new source requests, but let any admitted sibling complete.
            stopped.set()
            usage = usage or getattr(error, "usage", {})
            if inferred and isinstance(error, ContractError):
                usage = {**usage, "contract_failure_attempts": 1}
                output_tokens = usage.get("output_tokens")
                if type(output_tokens) is int and output_tokens >= 0:
                    usage["output_discarded_tokens"] = output_tokens
            if inferred and not isinstance(error, (ContractError, provider.ProviderError, CgsError)):
                usage = {**usage, "worker_failure_attempts": 1}
                if type(usage.get("output_tokens")) is int:
                    usage["output_discarded_tokens"] = usage["output_tokens"]
            if usage:
                error.usage = usage
            if reserved and usage:
                with transaction.atomic():
                    active = AuthoringRun.objects.select_for_update().filter(pk=run_id, generation=generation, state="running").first()
                    if active and active.report.get(CLAIM_KEY) == claim:
                        stored = active.regions.select_for_update().filter(pk=region_id, completed_at__isnull=True,
                                                                         attempts=expected_attempts[region_id] + 1).first()
                        if stored:
                            stored.usage = add_usage(stored.usage, usage)
                            stored.save(update_fields=["usage"])
            raise
        finally:
            # Thread-local database connections must not outlive the wave.
            connections.close_all()

    outcomes = run_wave(selected, process, max_workers=max_workers, cancelled=stopped.is_set,
                        independent_stages=independent_stages, queue_limit=queue_limit)
    metrics["elapsed_ms"] = elapsed_ms(wave_started)
    failures = [(outcome.region_id, outcome.error) for outcome in outcomes if outcome.status == "failed"]
    state, code = "queued", ""
    if failures:
        # A terminal failure takes priority over a sibling's repairable output.
        # Preserve the original first-attempt contract repair policy only when
        # every error is a first-attempt ContractError.
        terminal = [(region_id, error) for region_id, error in failures
                    if not retry_contract_failure or not isinstance(error, ContractError) or expected_attempts[region_id] > 0]
        errors = terminal or failures
        codes = [error_code(error) for _, error in errors]
        # Permission changes take precedence; surface connection or quota
        # failures over incidental sibling errors as the actionable pause.
        code = next((code for code in codes if code in SUPERSEDED_CODES), None)
        if code is None:
            code = next((code for code in codes if code in CONNECTION_FAILURES or code == "usage_limit" or
                         code.startswith("subscription_sharing_")), codes[0])
        state = "superseded" if code in SUPERSEDED_CODES else "paused" if terminal else "queued"
    elif stopped.is_set():
        state, code = "paused", "attempt_interrupted"

    try:
        # Successful results had individual fences. Check the run again before
        # releasing its shared lease and admitting another wave.
        with transaction.atomic():
            lock_current(run_id, generation)
            finish_wave(run_id, generation, claim, state, code, connection_id, connection_generation, failures, metrics,
                        metric_key=metric_key)
    except (provider.ProviderError, CgsError) as error:
        if state == "queued" or error_code(error) in SUPERSEDED_CODES:
            code = error_code(error)
            state = "superseded" if code in SUPERSEDED_CODES else "paused"
        with transaction.atomic():
            finish_wave(run_id, generation, claim, state, code, connection_id, connection_generation, failures, metrics,
                        metric_key=metric_key)
    return True
