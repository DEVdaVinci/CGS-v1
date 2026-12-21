from copy import deepcopy

from django.test import SimpleTestCase

from .contracts import ContractError
from .grouped_mapping import combine, digest, verify_coverage


class GroupedCoverageTests(SimpleTestCase):
    def test_multiple_compatible_readings_can_support_one_draft(self):
        part = {"records": [{"key": "one", "reading_ids": ["a", "b"]}]}
        self.assertEqual(verify_coverage(part, [{"reading_id": "c", "reason": "Unresolved timing."}], ["a", "b", "c"]), 2)

    def test_missing_conflicting_duplicate_and_unknown_dispositions_fail(self):
        part = {"records": [{"key": "one", "reading_ids": ["a"]}]}
        for opened in ([], [{"reading_id": "a", "reason": "Open."}],
                       [{"reading_id": "b", "reason": " "}],
                       [{"reading_id": "c", "reason": "Open."}],
                       [{"reading_id": "b", "reason": "Open."}, {"reading_id": "b", "reason": "Repeated."}]):
            with self.subTest(opened=opened), self.assertRaises(ContractError):
                verify_coverage(part, opened, ["a", "b"])

    def test_combination_preserves_open_meaning_and_checks_receipt_identity(self):
        empty = {field: [] for field in ("records", "feedback", "unresolved", "limitations", "confirmations",
                                        "augmentations", "revisions", "context_requests")}
        part = {**empty, "records": [{"key": "one", "reading_ids": ["a", "b"]}]}
        first = {"part": part, "reading_ids": ["a", "b"], "open_readings": [], "covered": 2}
        second = {"part": empty, "reading_ids": ["c"], "open_readings": [{"reading_id": "c", "reason": "Timing unresolved."}], "covered": 0}
        receipts = [{**row, "receipt_digest": digest(row)} for row in (first, second)]
        combined, holds, covered = combine(receipts, [["a", "b"], ["c"]])
        self.assertEqual((combined["records"], covered), (part["records"], 2))
        self.assertEqual(holds[0]["reading_ids"], ["c"])
        self.assertEqual(holds[0]["issue"]["reason"], "Timing unresolved.")
        tampered = deepcopy(receipts)
        tampered[0]["covered"] = 1
        with self.assertRaises(ContractError):
            combine(tampered, [["a", "b"], ["c"]])
