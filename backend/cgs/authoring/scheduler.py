"""Bounded operation scheduling for a single claimed authoring run.

Source extraction and independent audit consume the original source only.
All other stages can depend on earlier results, so they remain serial.
The caller owns durable claims, authorization, token refresh, and commits.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event


DEFAULT_WORKERS = 1
MAX_WORKERS = 4
INDEPENDENT_STAGES = frozenset({"extract", "audit"})


def validate_worker_count(max_workers):
    if type(max_workers) is not int or not 1 <= max_workers <= MAX_WORKERS:
        raise ValueError(f"Authoring workers must be an integer between 1 and {MAX_WORKERS}.")
    return max_workers


def ready_regions(regions, max_workers=DEFAULT_WORKERS, *, independent_stages=INDEPENDENT_STAGES,
                  queue_limit=None):
    """Select one bounded wave from the persisted, single-run region snapshot.

    Completed regions are never selected. A pending non-source stage is an
    ordering barrier, even if independent regions appear later in the snapshot.
    Extraction and audit of the same source span are distinct operations.
    """
    workers = validate_worker_count(max_workers)
    limit = workers if queue_limit is None else queue_limit
    if type(limit) is not int or not workers <= limit <= workers * 3:
        raise ValueError("Invalid bounded authoring operation queue.")
    ordered = sorted(regions, key=lambda region: region.ordinal)
    if len({region.pk for region in ordered}) != len(ordered) or len({region.ordinal for region in ordered}) != len(ordered):
        raise ValueError("Duplicate authoring regions or ordinals in the scheduling snapshot.")
    if len({region.run_id for region in ordered}) > 1:
        raise ValueError("Authoring regions must belong to one claimed run.")

    wave = []
    for region in ordered:
        if region.completed_at is not None:
            continue
        if region.stage not in independent_stages:
            return wave or [region]
        wave.append(region)
        if len(wave) == limit:
            break
    return wave


@dataclass(frozen=True)
class RegionOutcome:
    region_id: object
    status: str
    result: object = None
    error: Exception | None = None


def run_wave(regions, process, *, max_workers=DEFAULT_WORKERS, cancelled=None, independent_stages=INDEPENDENT_STAGES,
             queue_limit=None):
    """Call ``process(region_id)`` at most once for every region in a ready wave.

    A failed or cancelled start prevents further starts in the wave. Operations
    already in progress can finish independently, and their outcomes remain
    associated with their original region IDs. This function waits for those
    operations before returning outcomes in ordinal order. It does not retry,
    schedule another wave, or authorize any provider or storage operation.

    The optional ``cancelled()`` callback is checked before each operation;
    ``process`` must still recheck its durable generation, lease, authorization,
    and cancellation before dispatch and storage. It receives an ID rather than
    a Django object, so a parallel process can use its own database connection.
    With the default of one worker it runs inline, using the caller's context.
    """
    ready = ready_regions(regions, max_workers, independent_stages=independent_stages, queue_limit=queue_limit)
    if not ready:
        return []
    stopped = Event()

    def execute(region_id):
        if stopped.is_set():
            return RegionOutcome(region_id, "skipped")
        try:
            if cancelled is not None and cancelled():
                stopped.set()
                return RegionOutcome(region_id, "skipped")
            if stopped.is_set():
                return RegionOutcome(region_id, "skipped")
            return RegionOutcome(region_id, "completed", result=process(region_id))
        except Exception as error:
            stopped.set()
            return RegionOutcome(region_id, "failed", error=error)

    if max_workers == 1 or len(ready) == 1:
        return [execute(region.pk) for region in ready]
    with ThreadPoolExecutor(max_workers=min(max_workers, len(ready)), thread_name_prefix="authoring-source") as executor:
        futures = [executor.submit(execute, region.pk) for region in ready]
        return [future.result() for future in futures]
