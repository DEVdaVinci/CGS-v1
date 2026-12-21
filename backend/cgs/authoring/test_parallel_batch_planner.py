from copy import deepcopy
import unittest

from .compact import _size, compact_reading_batch, plan_compact_batches
from .parallel_batch_planner import _sizing_rows, order_parallel_readings, plan_parallel_batches


SOURCES = [{"id": "second"}, {"id": "first"}]


def reading(key, source, start, end, *, support=None, region=0, stage="extract", links=(), description="A reading."):
    return {"key": key, "kind": "note", "title": key, "description": description, "commitment": "asserted",
            "holder": "", "basis": "expressed", "confidence": "strong", "qualifiers": [], "classifications": [],
            "attributes": [], "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None},
            "links": list(links), "alternatives": [], "reason": "", "source_region": region, "reading_stage": stage,
            "evidence": [{"id": "evidence-" + key, "source_id": source, "start": start, "end": end,
                          "quote": "exact fixture text", "relation": "supports", "support_id": support or key}]}


class ParallelBatchPlannerTests(unittest.TestCase):
    def test_extract_and_audit_overlap_pairs_stay_together_when_capacity_permits(self):
        rows = [reading(f"extract-{i}", "first", i * 20, i * 20 + 10, region=0, support=f"same-{i}") for i in range(3)]
        rows += [reading(f"audit-{i}", "first", i * 20 + 2, i * 20 + 8, region=1,
                         stage="audit", support=f"same-{i}") for i in range(3)]
        windows = [{"ordinal": ordinal, "source_id": "first", "start": 0, "end": 100} for ordinal in (0, 1)]
        before = deepcopy(rows)
        ordered, ranges = plan_parallel_batches(rows, SOURCES, source_windows=windows, max_readings=4)
        self.assertEqual([row["key"] for row in ordered], [f"{stage}-{i}" for i in range(3) for stage in ("extract", "audit")])
        self.assertEqual(ranges, [(0, 4), (4, 6)])
        self.assertEqual(rows, before)
        self.assertEqual(plan_parallel_batches(list(reversed(rows)), SOURCES, source_windows=list(reversed(windows)), max_readings=4),
                         (ordered, ranges))

    def test_manifest_order_keeps_disjoint_sources_and_window_population_together(self):
        rows = [reading("f-audit", "first", 1, 3, region=1, stage="audit"),
                reading("s-extract", "second", 1, 3, region=2),
                reading("f-extract", "first", 8, 10, region=0),
                reading("s-audit", "second", 8, 10, region=3, stage="audit")]
        windows = [{"ordinal": index, "source_id": source, "start": 0, "end": 20}
                   for index, source in enumerate(("first", "first", "second", "second"))]
        ordered, ranges = plan_parallel_batches(rows, SOURCES, source_windows=windows, max_readings=3)
        self.assertEqual([row["key"] for row in ordered], ["s-extract", "s-audit", "f-audit", "f-extract"])
        self.assertEqual(ranges, [(0, 2), (2, 4)])

    def test_actual_shared_support_can_pair_across_distinct_sources(self):
        rows = [reading("first-other", "first", 50, 60), reading("second-copy", "second", 0, 5, support="copy"),
                reading("first-copy", "first", 0, 5, support="copy")]
        ordered, ranges = plan_parallel_batches(rows, SOURCES, max_readings=2)
        self.assertEqual([row["key"] for row in ordered[:2]], ["second-copy", "first-copy"])
        self.assertEqual(ranges, [(0, 2), (2, 3)])

    def test_oversized_component_respects_hard_count_and_keeps_exact_cross_batch_links(self):
        link = {"relation": "related_to", "target": "r-39", "role": "", "qualifier": "Cross-batch relationship"}
        rows = [reading(f"r-{index}", "first", index, index + 2, support="common", links=[link] if index == 0 else [])
                for index in range(40)]
        ordered, ranges = plan_parallel_batches(rows, SOURCES)
        self.assertEqual(len(ranges), 2)
        self.assertTrue(all(0 < end - start <= 30 for start, end in ranges))
        self.assertEqual({row["key"] for row in ordered}, {row["key"] for row in rows})
        self.assertEqual(len(ordered), len(rows))
        self.assertIs(ordered[0], rows[0])
        self.assertEqual(ordered[0]["links"], [link])

    def test_small_affinity_tradeoff_avoids_a_tiny_batch_but_protects_shared_support(self):
        isolated = reading("isolated", "first", 0, 1)
        chain = [reading(f"chain-{i}", "first", 10 + 2 * i, 13 + 2 * i) for i in range(8)]
        _, ranges = plan_parallel_batches([isolated, *chain], SOURCES, max_readings=8)
        self.assertEqual(len(ranges), 2)
        self.assertTrue(all(end - start >= 2 for start, end in ranges))

        # Splitting one large exact-support group carries a much higher cost
        # than splitting one physical overlap. Keep its small independent row.
        common = [reading(f"shared-{i}", "first", 10 + 2 * i, 13 + 2 * i, support="same") for i in range(8)]
        _, ranges = plan_parallel_batches([isolated, *common], SOURCES, max_readings=8)
        self.assertEqual(ranges, [(0, 1), (1, 9)])

    def test_actual_compact_size_limit_and_no_additional_batches_for_chosen_order(self):
        rows = [reading(str(index), "first", index * 100, index * 100 + 5, description="Detail " * 150) for index in range(6)]
        ordered, ranges = plan_parallel_batches(rows, SOURCES, max_readings=4, max_chars=3000, packed=False)
        sizing = _sizing_rows(ordered)
        ordinary = plan_compact_batches(sizing, SOURCES, max_readings=4, max_chars=3000, packed=False)
        self.assertEqual(len(ranges), len(ordinary))
        self.assertEqual([index for start, end in ranges for index in range(start, end)], list(range(len(rows))))
        self.assertTrue(all(end - start == 1 or _size(compact_reading_batch(sizing[start:end], SOURCES)) <= 3000
                            for start, end in ranges))

    def test_empty_and_duplicate_key(self):
        self.assertEqual(plan_parallel_batches([], SOURCES), ([], []))
        row = reading("one", "first", 0, 1)
        with self.assertRaisesRegex(ValueError, "duplicate_parallel_reading_key"):
            order_parallel_readings([row, row], SOURCES)
