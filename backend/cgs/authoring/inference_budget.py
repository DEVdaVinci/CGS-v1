"""Conservative admission and durable cumulative accounting for capped runs."""

from hashlib import sha256

from django.db import transaction
from django.utils import timezone

from .models import AuthoringBudget, AuthoringBudgetAttempt
from .contracts import canonical


BUDGET_REVIEW_REQUIRED = "token_budget_review_required"
MAX_BUDGET_TOKENS = 2**53 - 1  # exact in both browser and database counters
OUTPUT_LIMIT_TOKENS = 32768
PROVIDER_ENVELOPE_ALLOWANCE = 7000


def valid_limit(value):
    return type(value) is int and 0 < value <= MAX_BUDGET_TOKENS


def valid_output_limit(value):
    return type(value) is int and 0 < value <= OUTPUT_LIMIT_TOKENS


def request_reservation(model, instructions, data, *, output_limit_tokens=OUTPUT_LIMIT_TOKENS):
    if not valid_output_limit(output_limit_tokens):
        raise ValueError("invalid_inference_output_limit")
    text_bytes = sum(len(value.encode("utf-8")) for value in (model, instructions, data))
    # The provider parses JSON before tokenization. Counting outer transport
    # escaping twice would overstate the input. Raw UTF-8 bytes and a fixed
    # allowance are deliberately conservative, but not a provider guarantee.
    return text_bytes + PROVIDER_ENVELOPE_ALLOWANCE + output_limit_tokens


def preflight_initial_request(run, *, output_limit_tokens=OUTPUT_LIMIT_TOKENS):
    """Expose first known request's reserve before any initial provider call."""
    if not run.budget_id:
        return
    region = run.regions.filter(completed_at__isnull=True).order_by("ordinal").first()
    if region is None or region.stage in ("plan_audit", "plan_synthesis"):
        return
    from .analysis import region_request

    instructions, data = region_request(region, run)
    reservation = request_reservation(run.model, instructions, data, output_limit_tokens=output_limit_tokens)
    budget = _locked_budget(run)
    budget.next_reservation_tokens = reservation
    budget.save(update_fields=["next_reservation_tokens"])
    if reservation > budget.limit_tokens:
        run.state, run.error_code = "paused", BUDGET_REVIEW_REQUIRED
        run.save(update_fields=["state", "error_code", "updated_at"])


def _locked_budget(run):
    return AuthoringBudget.objects.select_for_update().get(pk=run.budget_id)


def _stale_reservations(budget):
    """A dead/superseded generation must never release unreported consumption."""
    stale = []
    for attempt in budget.attempts.filter(state="reserved").select_related("region__run"):
        run = attempt.region.run
        if (run.state != "running" or run.generation != attempt.generation or
                run.lease_until is None or run.lease_until <= timezone.now()):
            stale.append(attempt)
    return stale


def _reconcile_stale(budget):
    for attempt in _stale_reservations(budget):
        attempt.state, attempt.charged_tokens = "unknown", attempt.reservation_tokens
        attempt.save(update_fields=["state", "charged_tokens"])
        budget.review_required = True
    budget.save(update_fields=["review_required"])


def _counts(budget):
    charged = reserved = unknown = 0
    for state, reservation, actual in budget.attempts.values_list("state", "reservation_tokens", "charged_tokens"):
        if state == "reserved":
            reserved += reservation
        else:
            charged += actual
            unknown += state == "unknown"
    return charged, reserved, unknown


def _other_active_run(run):
    return run.budget.authoringrun_set.exclude(pk=run.pk).filter(state__in=("queued", "running")).exists()


def budget_public(run):
    if not run.budget_id:
        return None
    # A single budget-row lock keeps the counters and author approval in one
    # coherent snapshot, including concurrent source-wave reservations.
    with transaction.atomic():
        budget = _locked_budget(run)
        charged, reserved, unknown = _counts(budget)
        stale = _stale_reservations(budget)
        stale_tokens = sum(attempt.reservation_tokens for attempt in stale)
        charged += stale_tokens
        reserved -= stale_tokens
        unknown += len(stale)
        remaining = max(0, budget.limit_tokens - charged - reserved)
        lineage_active = _other_active_run(run)
        needs_review = budget.review_required or bool(stale)
        enough_capacity = remaining > 0 and remaining >= budget.next_reservation_tokens
        status = {"limit_tokens": budget.limit_tokens, "charged_tokens": charged, "reserved_tokens": reserved,
                "remaining_tokens": remaining, "unknown_attempts": unknown,
                "next_reservation_tokens": budget.next_reservation_tokens, "lineage_active": lineage_active,
                "can_acknowledge": not lineage_active and needs_review and enough_capacity,
                "can_resume": not lineage_active and not needs_review and enough_capacity}
        status["review_token"] = sha256(canonical({"run_id": str(run.pk), "budget_id": budget.pk,
            "needs_review": needs_review, "approval_count": len(budget.approvals), "status": status}).encode("utf-8")).hexdigest()
        return status


def budget_pause_required(run):
    status = budget_public(run)
    return status is not None and not status["can_resume"]


def reserve_attempt(run, region, generation, reservation, *, output_limit_tokens=OUTPUT_LIMIT_TOKENS):
    """Called inside the existing current-run/authority transaction before I/O."""
    if not valid_output_limit(output_limit_tokens) or not valid_limit(reservation) or reservation < output_limit_tokens:
        raise ValueError("invalid_inference_reservation")
    budget = _locked_budget(run)
    _reconcile_stale(budget)
    charged, reserved, _ = _counts(budget)
    if (budget.review_required or charged + reserved + reservation > budget.limit_tokens or
            budget.attempts.filter(region=region, generation=generation).exists()):
        budget.next_reservation_tokens = max(budget.next_reservation_tokens, reservation)
        budget.save(update_fields=["next_reservation_tokens"])
        return None
    attempt = AuthoringBudgetAttempt.objects.create(budget=budget, region=region, generation=generation,
        reservation_tokens=reservation, output_limit_tokens=output_limit_tokens)
    # Keep a pending denied sibling's required reservation until it is admitted.
    if budget.next_reservation_tokens and reservation >= budget.next_reservation_tokens:
        budget.next_reservation_tokens = 0
        budget.save(update_fields=["next_reservation_tokens"])
    return attempt


def _actual_usage(usage):
    counts = [usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens")]
    if (all(type(value) is int and value >= 0 for value in counts) and
            counts[2] == counts[0] + counts[1] and counts[2] > 0):
        return counts[2]
    return None


def settle_attempt(attempt, usage):
    """Charge receipts even for discarded results or a cancelled run generation."""
    with transaction.atomic():
        budget = AuthoringBudget.objects.select_for_update().get(pk=attempt.budget_id)
        receipt = budget.attempts.select_for_update().get(pk=attempt.pk)
        if receipt.state == "settled":
            return
        actual = _actual_usage(usage)
        reported = {key: usage[key] for key in ("input_tokens", "output_tokens", "total_tokens",
            "cached_input_tokens", "reasoning_tokens") if type(usage.get(key)) is int and usage[key] >= 0}
        if actual is None:
            previous = receipt.usage
            reported = {key: max(previous.get(key, 0), reported.get(key, 0))
                        for key in previous.keys() | reported.keys()}
            lower_bound = max(reported.get("total_tokens", 0),
                              reported.get("input_tokens", 0) + reported.get("output_tokens", 0))
            charged = max(receipt.reservation_tokens, receipt.charged_tokens or 0, lower_bound)
            new_overrun = reported.get("output_tokens", 0) > receipt.output_limit_tokens >= previous.get("output_tokens", 0)
            if receipt.state == "unknown" and charged == receipt.charged_tokens and not new_overrun:
                # A stale generation may report the same missing receipt after
                # the author acknowledged its conservative charge. Preserve
                # that approval and any unrelated review flag.
                if receipt.usage != reported:
                    receipt.usage = reported
                    receipt.save(update_fields=["usage"])
                return
            receipt.state, receipt.charged_tokens = "unknown", charged
            budget.review_required = True
        else:
            receipt.state, receipt.charged_tokens = "settled", actual
            if actual > receipt.reservation_tokens or usage["output_tokens"] > receipt.output_limit_tokens:
                budget.review_required = True
        receipt.usage = reported
        receipt.save(update_fields=["state", "charged_tokens", "usage"])
        budget.save(update_fields=["review_required"])


def expand_budget(run, expected_limit, new_limit):
    """Only an explicit owner approval can acknowledge uncertain usage/raise a limit."""
    from .services import conflict, invalid

    if not run.budget_id or run.state != "paused" or not valid_limit(expected_limit) or not valid_limit(new_limit):
        raise invalid("Pause a capped analysis and choose a higher cumulative token budget.")
    budget = _locked_budget(run)
    if _other_active_run(run):
        raise conflict("Pause the active checkpoint recovery before changing its shared budget.")
    if expected_limit != budget.limit_tokens:
        raise conflict("The token budget changed. Reopen its current approval.")
    if new_limit <= expected_limit:
        raise invalid("Choose a strictly higher cumulative token budget.")
    _reconcile_stale(budget)
    charged, reserved, _ = _counts(budget)
    if new_limit < charged + reserved + max(1, budget.next_reservation_tokens):
        raise invalid("The new limit must cover accounted use and the pending reservation.")
    budget.limit_tokens, budget.review_required = new_limit, False
    budget.approvals = [*budget.approvals, {"previous_limit_tokens": expected_limit, "limit_tokens": new_limit,
        "approved_at": timezone.now().isoformat(), "run_id": str(run.pk), "owner_id": str(run.session.workspace.owner_id),
        "accounted_tokens": charged + reserved}]
    budget.save(update_fields=["limit_tokens", "review_required", "approvals"])


def acknowledge_budget(run, expected_limit, expected_review_token):
    """Review an estimated or unexpectedly high receipt within the approved ceiling."""
    from .services import conflict, invalid

    if (not run.budget_id or run.state != "paused" or not valid_limit(expected_limit) or
            not isinstance(expected_review_token, str) or len(expected_review_token) != 64):
        raise invalid("Pause a capped analysis before reviewing its accounted usage.")
    budget = _locked_budget(run)
    if _other_active_run(run):
        raise conflict("Pause the active checkpoint recovery before reviewing its shared budget.")
    if budget.limit_tokens != expected_limit:
        raise conflict("The token budget changed. Reopen its current approval.")
    _reconcile_stale(budget)
    status = budget_public(run)
    if status["review_token"] != expected_review_token:
        raise conflict("The accounted usage changed. Reopen and review the current budget.")
    charged, reserved = status["charged_tokens"], status["reserved_tokens"]
    if not budget.review_required or charged + reserved + max(1, budget.next_reservation_tokens) > budget.limit_tokens:
        raise invalid("The current limit must cover the accounted use and pending reservation before acknowledgment.")
    budget.review_required = False
    budget.approvals = [*budget.approvals, {"operation": "acknowledge_usage", "previous_limit_tokens": expected_limit,
        "limit_tokens": expected_limit, "approved_at": timezone.now().isoformat(), "run_id": str(run.pk),
        "owner_id": str(run.session.workspace.owner_id), "accounted_tokens": charged + reserved,
        "review_token": expected_review_token}]
    budget.save(update_fields=["review_required", "approvals"])
