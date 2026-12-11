"""Short durable claims; computation never holds a queue claim transaction."""

from dataclasses import dataclass
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from .models import MutationReceipt, WikiRuleWork, WikiWorkProcessAttempt, World
from .services import digest_json
from .wiki import wiki_access
from .wiki_work_control import PREVIEW_KINDS, claim_profile, fingerprint, work_summaries


@dataclass(frozen=True)
class SaveClaim:
    work_id: object
    generation: int
    receipt_id: object
    attempt_id: object = None


def process_profile():
    seconds = max(0.01, float(getattr(settings, "WIKI_RULE_WORK_PROCESS_SECONDS", 45)))
    return {"version": 1, "memory_bytes": max(1024 * 1024, int(getattr(settings, "WIKI_RULE_WORK_MEMORY_BYTES", 512 * 1024 * 1024))),
        "seconds": seconds, "lease_seconds": max(seconds + 5, float(getattr(settings, "WIKI_RULE_WORK_LEASE_SECONDS", 60)))}


def _claim(work, receipt, isolated):
    profile, save_payload = claim_profile(work, process_profile())
    if work.original_receipt_id is None:
        work.original_receipt = receipt
    work.lease_generation += 1
    work.lease_until = timezone.now() + timedelta(seconds=profile["lease_seconds"] if isolated else 60)
    work.state = "running"
    work.save(update_fields=["original_receipt", "lease_generation", "lease_until", "state"] + (["payload"] if save_payload else []))
    if isolated:
        WikiWorkProcessAttempt.objects.filter(work=work, generation__lt=work.lease_generation, finished_at__isnull=True).update(
            outcome="superseded", finished_at=timezone.now())
    attempt = WikiWorkProcessAttempt.objects.create(work=work, receipt=receipt, generation=work.lease_generation,
        source_edit=work.source_edit, profile=profile, cursor_digest=fingerprint(work), cursor_digest_version=2) if isolated else None
    return SaveClaim(work.pk, work.lease_generation, receipt.pk if receipt else None, attempt.pk if attempt else None)


def claim_save_receipt(receipt_id, *, isolated=False):
    from .wiki_pending_saves import _error, pending_result, stale_save_source, stop_pending_save
    with transaction.atomic():
        initial = MutationReceipt.objects.get(pk=receipt_id)
        World.objects.select_for_update().get(pk=initial.world_id)
        wiki_access(initial.world_id, initial.principal_id, writing=True)
        receipt = MutationReceipt.objects.select_for_update().get(pk=receipt_id)
        if receipt.response_status >= 400:
            _error(receipt)
        if receipt.response_status == 200:
            return {"receipt_id": str(receipt.pk), **receipt.result}
        work = work_summaries(claim=True).select_for_update(of=("self",)).get(pk=receipt.result["record_id"], principal_id=receipt.principal_id,
            wiki_id=receipt.world_id, kind="save_validation")
        if work.source_edit != work.control_source_edit:
            failure = stale_save_source()
            stop_pending_save(work, receipt.pk, failure)
        elif work.lease_until and work.lease_until > timezone.now():
            return pending_result(work, receipt)
        else:
            return _claim(work, receipt, isolated)
    raise failure


def claim_next_save(work_id=None, manual=False):
    """Lock only a ready job. Never wait for a world while holding this lock."""
    with transaction.atomic():
        now = timezone.now()
        ready = WikiRuleWork.objects.filter(kind__in=["save_validation", "index_rebuild", *PREVIEW_KINDS], state__in=["pending", "running"]).filter(
            Q(original_receipt__isnull=False) | Q(kind__in=PREVIEW_KINDS)).filter(Q(lease_until__isnull=True) | Q(lease_until__lte=now))
        if not manual or work_id is None:
            ready = ready.filter(available_at__lte=now)
        if work_id is not None:
            ready = ready.filter(pk=work_id)
        work = work_summaries(ready, claim=True).order_by("available_at", "created_at", "pk").select_for_update(skip_locked=True, of=("self",)).first()
        if work is None:
            return None
        if work.kind in PREVIEW_KINDS:
            if work.control_preview_digest != digest_json(work.control_request):
                work.available_at = now + timedelta(seconds=60)
                work.save(update_fields=["available_at"])
                return None
            return _claim(work, None, True)
        receipt = MutationReceipt.objects.get(pk=work.original_receipt_id)
        if (receipt.world_id != work.wiki_id or receipt.principal_id != work.principal_id or (receipt.response_status != 202 and not (work.kind == "index_rebuild" and receipt.response_status == 200))
                or str(receipt.result.get("record_id")) != str(work.pk) or receipt.input_digest != digest_json(work.control_request)):
            work.available_at = now + timedelta(seconds=60)
            work.save(update_fields=["available_at"])
            return None
        if work.kind == "index_rebuild" and work.control_active_receipt:
            pending = MutationReceipt.objects.filter(pk=work.control_active_receipt, world_id=work.wiki_id,
                principal_id=work.principal_id, response_status=202, result__record_id=str(work.pk)).first()
            receipt = pending or receipt
        return _claim(work, receipt, True)
