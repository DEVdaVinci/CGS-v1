"""Internal same-image child. Only an existing server-owned claim is accepted."""

import math
import os
import signal
import sys


def rss_high_water_bytes(pid="self"):
    """Read Linux RSS high-water in bytes, preserving an unavailable reading."""
    try:
        with open(f"/proc/{pid}/status", "rb") as status:
            for line in status:
                if line.startswith(b"VmHWM:"):
                    _, amount, unit = line.split()
                    if unit == b"kB":
                        return (int(amount) * 1024) or None
                    break
    except (OSError, ValueError, MemoryError):
        pass
    return None


def _report_peak(fd):
    try:
        if (peak := rss_high_water_bytes()) is not None:
            os.write(int(fd), peak.to_bytes(8, "big"))
    except (OSError, ValueError, MemoryError):
        # Diagnostics must survive a closed pipe or an exhausted worker.
        pass


def main():
    try:
        # Bound startup too, before importing Django or loading the work payload.
        import resource
        import ctypes
        memory, seconds, parent = int(sys.argv[2]), float(sys.argv[3]), int(sys.argv[4])
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        cpu = max(1, math.ceil(seconds))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        signal.alarm(cpu)
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
            return 1
        if os.getppid() != parent:
            return 4
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "cgs.settings")
        import django
        django.setup()
        from cgs.worlds.models import WikiWorkProcessAttempt
        from cgs.worlds.wiki_work_queue import SaveClaim
        from cgs.worlds.wiki_pending_saves import run_claimed_save
        attempt = WikiWorkProcessAttempt.objects.select_related("work").get(pk=sys.argv[1])
        if (attempt.outcome != "claimed" or attempt.profile["memory_bytes"] != memory or attempt.profile["seconds"] != seconds
                or attempt.work.payload.get("process_profile") != attempt.profile):
            return 4
        claim = SaveClaim(attempt.work_id, attempt.generation, attempt.receipt_id or attempt.work.original_receipt_id, attempt.pk)
        if attempt.work.kind == "index_rebuild":
            from cgs.worlds.wiki_rule_work import run_claimed_rebuild
            run_claimed_rebuild(claim)
        elif attempt.work.kind == "save_validation":
            from cgs.performance import measure
            with measure("save_worker", work_id=str(claim.work_id), generation=claim.generation):
                run_claimed_save(claim)
        elif attempt.work.kind.startswith("preview_"):
            from cgs.worlds.wiki_preview_work import run_claimed_preview
            run_claimed_preview(claim)
        else:
            return 4
        return 0
    except MemoryError:
        return 2
    except Exception as error:
        # No private payload or traceback crosses the process boundary.
        os.write(2, (type(error).__name__ + "\n").encode("ascii", "replace")[:128])
        return 3 if type(error).__name__ == "CgsError" else 1


if __name__ == "__main__":
    result = main()
    if len(sys.argv) > 5:
        _report_peak(sys.argv[5])
    os._exit(result)
