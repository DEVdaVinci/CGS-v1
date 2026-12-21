from copy import deepcopy
import unittest

from .compact import _size, compact_reading_batch, plan_compact_batches
from .compact_transport import pack_partition_context
from .test_compact import SOURCES, anchor, reading


def inventory(support_ids, *, same_title=False, description=None):
    rows = []
    for index, support in enumerate(support_ids):
        row = reading(f"R{index}", "Same title" if same_title else f"Observation {index}",
                      [anchor(f"E{index}", "original", support, start=index * 100)],
                      description=description)
        row["attributes"] = []
        row["time"] = {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None}
        rows.append(row)
    return rows


class SupportAwareBatchingTests(unittest.TestCase):
    def assert_complete_ordered(self, rows, ranges):
        self.assertEqual([row["key"] for start, end in ranges for row in rows[start:end]],
                         [row["key"] for row in rows])
        self.assertTrue(all(start < end for start, end in ranges))

    def test_new_support_and_same_title_do_not_expand_ordinary_batch(self):
        for same_title in (False, True):
            rows = inventory([f"S{i}" for i in range(100)], same_title=same_title)
            with self.subTest(same_title=same_title):
                ordinary = plan_compact_batches(rows, SOURCES)
                aware = plan_compact_batches(rows, SOURCES, support_aware=True)
                self.assertEqual(ordinary, [(0, 30), (30, 60), (60, 90), (90, 100)])
                self.assertEqual(aware, ordinary)
                self.assert_complete_ordered(rows, aware)

    def test_prior_exact_support_expands_but_first_batch_and_rows_remain_intact(self):
        rows = inventory(["shared"] * 100)
        before = deepcopy(rows)
        ordinary = plan_compact_batches(rows, SOURCES)
        aware = plan_compact_batches(rows, SOURCES, support_aware=True)
        self.assertEqual(ordinary, [(0, 30), (30, 60), (60, 90), (90, 100)])
        self.assertEqual(aware, [(0, 30), (30, 70), (70, 100)])
        self.assert_complete_ordered(rows, aware)
        self.assertEqual(rows, before)

    def test_mixed_prior_support_honors_exact_three_quarter_threshold(self):
        first = [f"prior{i}" for i in range(30)]
        for repeated in (29, 30):
            rows = inventory(first + ["prior0"] * repeated +
                             [f"fresh{i}" for i in range(40 - repeated)])
            with self.subTest(repeated=repeated):
                aware = plan_compact_batches(rows, SOURCES, support_aware=True)
                self.assertEqual(aware[0], (0, 30))
                self.assertEqual(aware[1], (30, 70 if repeated == 30 else 60))
                self.assert_complete_ordered(rows, aware)

    def test_repetition_inside_new_batch_does_not_count_as_prior_support(self):
        rows = inventory(["initial"] * 30 + ["later"] * 40)
        aware = plan_compact_batches(rows, SOURCES, support_aware=True)
        self.assertEqual(aware, [(0, 30), (30, 60), (60, 70)])
        self.assert_complete_ordered(rows, aware)

    def test_full_serialized_char_limits_remain_exact_for_standard_and_packed(self):
        description = 'Exact repeated "quotation" with newline\n and café. ' * 26
        rows = inventory(["shared"] * 100, description=description)
        for packed in (False, True):
            with self.subTest(packed=packed):
                ranges = plan_compact_batches(rows, SOURCES, support_aware=True, packed=packed)
                self.assert_complete_ordered(rows, ranges)
                self.assertGreater(len(rows), ranges[0][1])
                for ordinal, (start, end) in enumerate(ranges):
                    batch = compact_reading_batch(rows[start:end], SOURCES)
                    encoded = pack_partition_context(batch) if packed else batch
                    self.assertLessEqual(end - start, 30 if ordinal == 0 else 40)
                    self.assertLessEqual(_size(encoded), 60000 if ordinal == 0 else 85000)
                self.assertTrue(any(end - start > 30 for start, end in ranges[1:]))

    def test_expansion_does_not_hide_oversized_reading(self):
        rows = inventory(["shared"] * 2, description="A" * 2000)
        ranges = plan_compact_batches(rows, SOURCES, max_chars=100, support_aware=True)
        self.assertEqual(ranges, [(0, 1), (1, 2)])
        self.assert_complete_ordered(rows, ranges)
