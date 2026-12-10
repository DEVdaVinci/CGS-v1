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
from .wiki_work_child import rss_high_water_bytes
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


def _memory_report_pipe():
    try:
        return os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    except (AttributeError, OSError):
        return None, None


def _reported_peak(fd):
    try:
        report = os.read(fd, 9)
    except OSError:
        return None
    if len(report) != 8:
        return None
    peak = int.from_bytes(report, "big")
    return peak if 0 < peak <= (1 << 63) - 1 else None


def _kill_and_reap(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        # The child may have exited between a deadline check and the signal.
        pass
    return os.wait4(process.pid, 0)


def _execute_claim(claim, slot):
    attempt = WikiWorkProcessAttempt.objects.get(pk=claim.attempt_id, work_id=claim.work_id, generation=claim.generation)
    started, code, boundary = monotonic(), None, None
    process = report_reader = report_writer = usage = None
    supervisor_peak = sampled_peak = None
    tracing = enabled()
    try:
        if slot is None:
            boundary = "capacity"
            return
        if not sys.platform.startswith("linux") or not hasattr(os, "wait4"):
            raise CgsError(503, "WORK_PROCESS_UNAVAILABLE", "Isolated analysis requires the configured Linux worker.")
        fields = ["state", "lease_generation"]
        if tracing:
            fields.extend(("kind", "available_at", "created_at"))
        work = WikiRuleWork.objects.only(*fields).get(pk=claim.work_id)
        if tracing:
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
        report_reader, report_writer = _memory_report_pipe()
        args = [sys.executable, "-m", "cgs.worlds.wiki_work_child", str(attempt.pk),
            str(attempt.profile["memory_bytes"]), str(attempt.profile["seconds"]), str(os.getpid())]
        if report_writer is not None:
            args.append(str(report_writer))
        if tracing:
            supervisor_peak = rss_high_water_bytes()
        with child_output(env) as pass_fds:
            if report_writer is not None:
                pass_fds = (*pass_fds, report_writer)
            process = subprocess.Popen(args, cwd=Path(__file__).resolve().parents[2], env=env,
                start_new_session=True, pass_fds=pass_fds, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        next_sample = monotonic()
        WikiWorkProcessAttempt.objects.filter(pk=attempt.pk).update(pid=process.pid)
        while True:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                break
            now = monotonic()
            if now - started >= attempt.profile["seconds"]:
                boundary = "timeout"
                _, status, usage = _kill_and_reap(process)
                break
            if tracing and now >= next_sample:
                # Popen has returned from exec. If the child dies before it
                # reports a final peak, these observations only bound it below.
                if (sample := rss_high_water_bytes(process.pid)) is not None:
                    sampled_peak = max(sampled_peak or 0, sample)
                next_sample = now + 0.1
            sleep(0.025)
        code = process.returncode = os.waitstatus_to_exitcode(status)
        if code == 2:
            boundary = "memory"
        elif code in (-signal.SIGALRM, -signal.SIGXCPU):
            boundary = "timeout"
        elif code and boundary is None:
            boundary = "process_error"
    finally:
        try:
            # A control-process exception must not leave a live analysis child.
            if process is not None and process.returncode is None:
                _, status, usage = _kill_and_reap(process)
                code = process.returncode = os.waitstatus_to_exitcode(status)
        finally:
            peak = _reported_peak(report_reader) if report_reader is not None else None
            for fd in (report_reader, report_writer):
                if fd is not None:
                    os.close(fd)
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
            # The existing zero value represents an unavailable final worker peak.
            WikiWorkProcessAttempt.objects.filter(pk=attempt.pk).update(outcome=outcome, return_code=code,
                peak_memory_bytes=peak or 0, elapsed_seconds=monotonic() - started, finished_at=timezone.now())
        if tracing:
            if peak is not None:
                measurement = "measured"
            elif sampled_peak is not None:
                measurement = "sampled_lower_bound"
            else:
                measurement = "unavailable" if process is not None else "not_started"
            record(outcome=outcome, contexts_processed=work.processed, peak_memory_bytes=peak,
                worker_peak_rss_measurement=measurement, worker_peak_rss_scope="post_exec_process",
                worker_peak_rss_source="proc_self_status_vmhwm" if peak is not None else None,
                worker_rss_lower_bound_bytes=sampled_peak if peak is None else None,
                worker_rss_lower_bound_source="proc_pid_status_vmhwm" if measurement == "sampled_lower_bound" else None,
                supervisor_peak_rss_bytes=supervisor_peak,
                supervisor_peak_rss_source="proc_self_status_vmhwm" if supervisor_peak is not None else None,
                wait4_peak_rss_bytes=usage.ru_maxrss * 1024 if usage is not None else None,
                wait4_peak_rss_scope="includes_pre_exec" if usage is not None else None,
                memory_limit_bytes=attempt.profile["memory_bytes"], memory_limit_scope="process_virtual_address_space")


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
