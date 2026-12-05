"""Supervise queued native analysis without giving its process HTTP ownership."""

import os
from pathlib import Path
import signal
import subprocess
import sys
from datetime import timedelta
from time import monotonic, sleep
from django.db import connection, transaction
from django.utils import timezone
from cgs.api import CgsError
from cgs.performance import child_output, enabled, measure, record
from .models import MutationReceipt, WikiRuleWork, WikiWorkProcessAttempt
from .wiki import wiki_access
from .wiki_work_queue import SaveClaim, claim_save_receipt
from .wiki_work_slots import process_slot
from .wiki_work_control import attempt_progressed, JsonbFingerprint, work_summaries


def receipt_result(receipt_id):
    from .wiki_pending_saves import _error, pending_result
    with transaction.atomic():
        receipt = MutationReceipt.objects.get(pk=receipt_id)
        wiki_access(receipt.world_id, receipt.principal_id, writing=True)
        if receipt.response_status >= 400:
            _error(receipt)
        if receipt.response_status == 200:
            return {"receipt_id": str(receipt.pk), **receipt.result}
        return pending_result(work_summaries().get(pk=receipt.result["record_id"]), receipt)


def execute_claim(claim):
    with measure("worker_attempt", count_sql=False, work_id=str(claim.work_id),
                 generation=claim.generation), process_slot() as slot:
        return _execute_claim(claim, slot)


def _execute_claim(claim, slot):
    attempt = WikiWorkProcessAttempt.objects.get(pk=claim.attempt_id, work_id=claim.work_id, generation=claim.generation)
    started, peak, code, boundary = monotonic(), 0, None, None
    process = None
    try:
        if slot is None:
            boundary = "capacity"
            return
        if not sys.platform.startswith("linux") or not hasattr(os, "wait4"):
            raise CgsError(503, "WORK_PROCESS_UNAVAILABLE", "Isolated analysis requires the configured Linux worker.")
        fields = ["state", "lease_generation"]
        if enabled():
            fields.extend(("kind", "available_at", "created_at"))
        work = WikiRuleWork.objects.only(*fields).get(pk=claim.work_id)
        if enabled():
            record(work_kind=work.kind,
                   ready_wait_ms=max(0, (attempt.created_at - work.available_at).total_seconds() * 1000),
                   age_at_claim_ms=max(0, (attempt.created_at - work.created_at).total_seconds() * 1000))
        if work.state != "running" or work.lease_generation != claim.generation:
            boundary = "lost_lease"
            return
        env = os.environ.copy()
        # Use the actual selected database, including an isolated test clone.
        for name in ("NAME", "HOST", "PORT", "USER", "PASSWORD"):
            env["CGS_DB_" + name] = str(connection.settings_dict.get(name) or "")
        with child_output(env) as pass_fds:
            process = subprocess.Popen([sys.executable, "-m", "cgs.worlds.wiki_work_child", str(attempt.pk),
                str(attempt.profile["memory_bytes"]), str(attempt.profile["seconds"]), str(os.getpid())],
                cwd=Path(__file__).resolve().parents[2], env=env, start_new_session=True, pass_fds=pass_fds,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        WikiWorkProcessAttempt.objects.filter(pk=attempt.pk).update(pid=process.pid)
        while True:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                break
            if monotonic() - started >= attempt.profile["seconds"]:
                boundary = "timeout"
                os.killpg(process.pid, signal.SIGKILL)
                pid, status, usage = os.wait4(process.pid, 0)
                break
            sleep(0.025)
        code = process.returncode = os.waitstatus_to_exitcode(status)
        peak = usage.ru_maxrss * 1024
        if code == 2:
            boundary = "memory"
        elif code in (-signal.SIGALRM, -signal.SIGXCPU):
            boundary = "timeout"
        elif code and boundary is None:
            boundary = "process_error"
    finally:
        # A control-process exception must not leave a live analysis child.
        if process is not None and process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
                _, status, usage = os.wait4(process.pid, 0)
                code = process.returncode = os.waitstatus_to_exitcode(status)
                peak = usage.ru_maxrss * 1024
            except ProcessLookupError:
                pass
        with transaction.atomic():
            work = WikiRuleWork.objects.defer("cursor", "payload").annotate(
                control_fingerprint=JsonbFingerprint("cursor")).select_for_update().get(pk=claim.work_id)
            current = work.lease_generation == claim.generation
            progressed = attempt_progressed(work, attempt)
            if current and work.state in ("running", "pending"):
                work.state = "pending"; work.lease_until = None
                work.available_at = timezone.now() + timedelta(seconds=1 if boundary == "capacity" else 0 if progressed and boundary is None else 30)
                if boundary:
                    reason = {"memory": "memory limit", "timeout": "time limit"}.get(boundary, "process boundary")
                    work.result = {**work.result, "outstanding": "The analysis queue is busy; this scope remains unfinished." if boundary == "capacity"
                        else f"The isolated analysis {reason} was reached; this scope remains unfinished."}
                work.save(update_fields=["state", "lease_until", "available_at", "result"])
            outcome = ("lost_lease" if not current else work.state if work.state in ("complete", "stale", "rejected")
                else boundary or ("checkpointed" if progressed else "unfinished"))
            WikiWorkProcessAttempt.objects.filter(pk=attempt.pk).update(outcome=outcome, return_code=code,
                peak_memory_bytes=peak, elapsed_seconds=monotonic() - started, finished_at=timezone.now())
        record(outcome=outcome, contexts_processed=work.processed, peak_memory_bytes=peak)


def resume_isolated_save(receipt_id):
    claim = claim_save_receipt(receipt_id, isolated=True)
    if not isinstance(claim, SaveClaim):
        return claim
    execute_claim(claim)
    return receipt_result(receipt_id)


def resume_isolated_index(claim):
    execute_claim(claim)
    return receipt_result(claim.receipt_id)


def resume_isolated_preview(claim):
    from .wiki_preview_work import preview_result
    execute_claim(claim)
    work = WikiRuleWork.objects.only("wiki_id", "principal_id").get(pk=claim.work_id)
    return preview_result(work.wiki_id, work.principal_id, work.pk, replay_provider=True)
