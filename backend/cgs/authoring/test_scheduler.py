from threading import Barrier, Event, Lock, get_ident
from types import SimpleNamespace
from unittest import TestCase

from .scheduler import DEFAULT_WORKERS, MAX_WORKERS, ready_regions, run_wave


def region(ordinal, stage, *, complete=False, run_id="run"):
    return SimpleNamespace(pk=f"region-{ordinal}", run_id=run_id, ordinal=ordinal, stage=stage,
                           completed_at="previously completed" if complete else None)


class AuthoringSchedulerTests(TestCase):
    def test_default_picks_next_unfinished_region_and_runs_inline(self):
        regions = [region(2, "audit"), region(0, "extract", complete=True), region(1, "extract")]
        thread = get_ident()
        calls = []

        def process(region_id):
            calls.append((region_id, get_ident()))
            return "retained reading"

        self.assertEqual(DEFAULT_WORKERS, 1)
        self.assertEqual([r.pk for r in ready_regions(regions)], ["region-1"])
        outcomes = run_wave(regions, process)
        self.assertEqual(calls, [("region-1", thread)])
        self.assertEqual([(o.region_id, o.status, o.result) for o in outcomes],
                         [("region-1", "completed", "retained reading")])

    def test_only_leading_extract_and_audit_are_parallel_ready(self):
        reads = [region(0, "extract"), region(1, "audit"), region(2, "extract", complete=True)]
        for stage in ("recheck", "interpret", "plan_synthesis", "partition", "reconcile", "synthesize", "future_stage"):
            with self.subTest(barrier=stage):
                barrier = region(3, stage)
                later_read = region(4, "extract")
                snapshot = [later_read, barrier, *reads]
                self.assertEqual([r.ordinal for r in ready_regions(snapshot, MAX_WORKERS)], [0, 1])
                after_reads = [later_read, barrier, *[region(r.ordinal, r.stage, complete=True) for r in reads]]
                self.assertEqual([r.ordinal for r in ready_regions(after_reads, MAX_WORKERS)], [3])

    def test_completed_or_empty_snapshot_never_dispatches(self):
        def unexpected(region_id):
            self.fail(f"Unexpected operation: {region_id}")

        self.assertEqual(run_wave([], unexpected), [])
        self.assertEqual(run_wave([region(0, "extract", complete=True)], unexpected), [])

    def test_invalid_snapshot_and_worker_count_are_rejected(self):
        duplicate = region(0, "extract")
        for snapshot in ([duplicate, duplicate], [duplicate, region(0, "audit")],
                         [duplicate, region(1, "audit", run_id="other")]):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                ready_regions(snapshot, MAX_WORKERS)
        for value in (0, -1, True, MAX_WORKERS + 1, "2", 2.0):
            with self.subTest(worker_count=value), self.assertRaises(ValueError):
                ready_regions([duplicate], value)

    def test_operations_overlap_without_duplicating_or_crossing_the_bound(self):
        first_pair = Barrier(2, timeout=5)
        second_finished = Event()
        lock = Lock()
        calls = []
        regions = [region(0, "extract"), region(1, "audit"), region(2, "extract")]

        def process(region_id):
            with lock:
                calls.append(region_id)
            first_pair.wait()
            if region_id == "region-0":
                self.assertTrue(second_finished.wait(5))
            else:
                second_finished.set()
            return f"reading for {region_id}"

        outcomes = run_wave(regions, process, max_workers=2)
        self.assertCountEqual(calls, ["region-0", "region-1"])
        self.assertEqual([(o.region_id, o.status, o.result) for o in outcomes], [
            ("region-0", "completed", "reading for region-0"),
            ("region-1", "completed", "reading for region-1"),
        ])

    def test_failed_operation_does_not_discard_inflight_sibling_or_retry(self):
        started = Barrier(2, timeout=5)
        error = RuntimeError("synthetic provider failure")
        lock = Lock()
        calls = []

        def process(region_id):
            with lock:
                calls.append(region_id)
            started.wait()
            if region_id == "region-0":
                raise error
            return "successful audit"

        regions = [region(0, "extract"), region(1, "audit"), region(2, "extract"), region(3, "plan_synthesis")]
        failed, successful = run_wave(regions, process, max_workers=2)
        self.assertCountEqual(calls, ["region-0", "region-1"])
        self.assertEqual((failed.region_id, failed.status, failed.error), ("region-0", "failed", error))
        self.assertEqual((successful.region_id, successful.status, successful.result),
                         ("region-1", "completed", "successful audit"))

    def test_bounded_queue_refills_a_slot_without_crossing_mapping_barrier(self):
        first_pair = Barrier(2, timeout=5)
        third_started = Event()
        lock = Lock()
        active, peak = 0, 0
        calls = []
        regions = [region(0, "extract"), region(1, "audit"), region(2, "extract"),
                   region(3, "plan_synthesis"), region(4, "extract")]

        def process(region_id):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                calls.append(region_id)
            if region_id in ("region-0", "region-1"):
                first_pair.wait()
            if region_id == "region-0":
                self.assertTrue(third_started.wait(5))
            if region_id == "region-2":
                third_started.set()
            with lock:
                active -= 1
            return region_id

        outcomes = run_wave(regions, process, max_workers=2, queue_limit=6)
        self.assertEqual(peak, 2)
        self.assertCountEqual(calls, ["region-0", "region-1", "region-2"])
        self.assertEqual([row.status for row in outcomes], ["completed"] * 3)

    def test_queued_remaining_operations_do_not_start_after_failure(self):
        started = Barrier(2, timeout=5)
        failed = Event()
        calls = []

        def process(region_id):
            calls.append(region_id)
            started.wait()
            if region_id == "region-0":
                failed.set()
                raise RuntimeError("synthetic failure")
            self.assertTrue(failed.wait(5))

        # Keep both claimed operations in flight until the failure gate has
        # been observed by the scheduler; the buffered regions stay untouched.
        outcomes = run_wave([region(index, "extract") for index in range(4)], process,
                            max_workers=2, queue_limit=6, cancelled=failed.is_set)
        self.assertCountEqual(calls, ["region-0", "region-1"])
        self.assertEqual([row.status for row in outcomes], ["failed", "completed", "skipped", "skipped"])

    def test_external_cancellation_prevents_all_dispatch(self):
        calls = []
        outcomes = run_wave([region(0, "extract"), region(1, "audit")], calls.append,
                            max_workers=2, cancelled=lambda: True)
        self.assertEqual(calls, [])
        self.assertEqual([(o.region_id, o.status) for o in outcomes], [("region-0", "skipped"), ("region-1", "skipped")])
