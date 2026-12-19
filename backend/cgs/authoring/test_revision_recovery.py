from copy import deepcopy
from unittest import TestCase

from .contracts import ContractError, fold_partition_records, partition_synthesis
from .revision_recovery import recover_partition_revisions
from .test_contracts import content


def record(key, reading, evidence, *, kind="person"):
    return {"key": key, **content(key, kind=kind), "reading_ids": [reading], "evidence_ids": [evidence],
            "operation": "create", "target": "", "group": "", "requires": []}


def partition(*revisions, records=(), augmentations=()):
    return {"records": list(records), "revisions": list(revisions), "augmentations": list(augmentations),
            "feedback": [], "unresolved": [], "limitations": []}


def revision(reading, changes, **fields):
    return {"target": "earlier", "kind": "person", "reading_ids": [reading], "reason": f"Reason for {reading}",
            "changes": changes, **fields}


class RevisionRecoveryTests(TestCase):
    def setUp(self):
        self.previous = [partition(records=[record("earlier", "old", "old-e"), record("unrelated", "old", "old-e")])]
        self.readings = [{"key": "r1", "evidence": [{"id": "e1"}, {"id": "e2"}]},
                         {"key": "r2", "evidence": [{"id": "e3"}, {"id": "e4"}]},
                         {"key": "r3", "evidence": [{"id": "e5"}]}]

    def recover(self, value):
        snapshot, previous = deepcopy(value), deepcopy(self.previous)
        result = recover_partition_revisions(value, readings=self.readings, previous=self.previous)
        self.assertEqual(value, snapshot)
        self.assertEqual(self.previous, previous)
        return result

    def fold(self, recovered):
        accepted = partition_synthesis(deepcopy(recovered.partition), "new", readings=self.readings,
            previous=self.previous, allow_augmentations=True, allow_revisions=True)
        return {row["key"]: row for row in fold_partition_records([*self.previous, accepted])}

    def test_disjoint_and_exact_equal_revision_fields_preserve_each_evidence_basis(self):
        original = partition(revision("r1", {"title": "Current", "confidence": "mixed"}),
                             revision("r2", {"description": "New explanation", "confidence": "mixed"}, evidence_ids=["e4"]))
        recovered = self.recover(original)
        merged, = recovered.partition["revisions"]
        self.assertEqual(merged["changes"], {"title": "Current", "description": "New explanation", "confidence": "mixed"})
        self.assertEqual(merged["reading_ids"], ["r1", "r2"])
        self.assertEqual(merged["evidence_ids"], ["e1", "e2", "e4"])
        self.assertEqual(merged["reason"], "Reason for r1\nReason for r2")
        self.assertEqual(recovered.diagnostics[0]["status"], "merged")
        self.assertEqual(recovered.metrics["revision_rows_merged"], 1)
        self.assertFalse(recovered.limitations)
        candidate = self.fold(recovered)["earlier"]
        self.assertEqual(candidate["title"], "Current")
        self.assertEqual(candidate["description"], "New explanation")
        self.assertEqual(set(candidate["evidence_ids"]), {"old-e", "e1", "e2", "e4"})

    def test_support_only_overlap_merges_without_changing_meaning(self):
        support = {"target": "earlier", "kind": "person", "reading_ids": ["r2"], "reason": "Additional support",
                   "attributes": []}
        recovered = self.recover(partition(revision("r1", {"title": "earlier"}, evidence_ids=["e2"]), augmentations=[support]))
        self.assertFalse(recovered.partition["augmentations"])
        self.assertEqual(recovered.metrics["revision_support_augmentations_merged"], 1)
        merged, = recovered.partition["revisions"]
        self.assertEqual(set(merged["evidence_ids"]), {"e2", "e3", "e4"})
        candidate = self.fold(recovered)["earlier"]
        self.assertEqual(candidate["description"], self.previous[0]["records"][0]["description"])
        self.assertEqual(candidate["title"], "earlier")

    def test_support_only_overlap_with_changed_meaning_is_held(self):
        support = {"target": "earlier", "kind": "person", "reading_ids": ["r2"],
                   "reason": "Confirms the earlier description"}
        recovered = self.recover(partition(revision("r1", {"description": "A different description"}), augmentations=[support]))
        self.assertEqual(recovered.diagnostics[0]["code"], "revision_changes_overlap_with_augmentation_support")
        self.assertFalse(recovered.partition["revisions"])
        self.assertFalse(recovered.partition["augmentations"])
        self.assertEqual(self.fold(recovered)["earlier"], self.previous[0]["records"][0])

    def test_conflicting_replacement_values_hold_whole_target_and_keep_other_work(self):
        original = partition(revision("r1", {"qualifiers": ["Quite likely"]}),
                             revision("r2", {"qualifiers": ["Only possible"]}),
                             revision("r3", {"title": "Independent"}, target="unrelated"),
                             records=[record("new-record", "r1", "e1")])
        recovered = self.recover(original)
        self.assertEqual(recovered.partition["revisions"], original["revisions"][2:])
        self.assertEqual(recovered.partition["records"], original["records"])
        diagnostic, = recovered.diagnostics
        self.assertEqual(diagnostic["status"], "held")
        self.assertEqual(diagnostic["code"], "conflicting_revision_changes")
        self.assertEqual(diagnostic["origin_reading_ids"], ["r1", "r2"])
        self.assertEqual(diagnostic["revisions"][1]["changes"], {"qualifiers": ["Only possible"]})
        self.assertTrue(recovered.limitations)
        candidates = self.fold(recovered)
        self.assertEqual(candidates["earlier"], self.previous[0]["records"][0])
        self.assertEqual(candidates["unrelated"]["title"], "Independent")
        self.assertIn("new:new-record", candidates)

    def test_substantive_augmentation_overlap_holds_both_actions(self):
        support = {"target": "earlier", "kind": "person", "reading_ids": ["r2"], "reason": "An added meaning",
                   "description": "Different new detail"}
        recovered = self.recover(partition(revision("r1", {"title": "Current"}), augmentations=[support]))
        self.assertFalse(recovered.partition["revisions"])
        self.assertFalse(recovered.partition["augmentations"])
        diagnostic, = recovered.diagnostics
        self.assertEqual(diagnostic["code"], "revision_and_substantive_augmentation_overlap")
        self.assertEqual(diagnostic["augmentations"][0]["description"], "Different new detail")
        self.assertEqual(diagnostic["origin_reading_ids"], ["r1", "r2"])
        self.assertEqual(self.fold(recovered)["earlier"], self.previous[0]["records"][0])

    def test_unknown_wrong_kind_and_empty_change_are_held_without_target_guess(self):
        cases = [(revision("r1", {"title": "New"}, target="missing"), "unknown_or_mismatched_revision_target", None),
                 (revision("r1", {"title": "New"}, kind="event"), "unknown_or_mismatched_revision_target", "earlier"),
                 (revision("r1", {}), "empty_revision_changes", "earlier")]
        for row, code, prior in cases:
            with self.subTest(code=code, target=row["target"], kind=row["kind"]):
                recovered = self.recover(partition(row))
                self.assertFalse(recovered.partition["revisions"])
                diagnostic, = recovered.diagnostics
                self.assertEqual(diagnostic["code"], code)
                self.assertEqual(diagnostic["verified_prior_target"], prior)
                self.assertEqual(diagnostic["origin_reading_ids"], ["r1"])
                self.assertEqual(diagnostic["evidence_ids"], ["e1", "e2"])
                self.assertEqual(self.fold(recovered)["earlier"], self.previous[0]["records"][0])

    def test_reason_bound_holds_without_truncating_complete_reasons_or_changes(self):
        first, second = "a" * 800, "b" * 800
        recovered = self.recover(partition(revision("r1", {"title": "New"}, reason=first),
                                           revision("r2", {"description": "Details"}, reason=second)))
        diagnostic, = recovered.diagnostics
        self.assertEqual(diagnostic["code"], "combined_revision_exceeds_contract")
        self.assertEqual(diagnostic["reasons"], [first, second])
        self.assertEqual(diagnostic["revisions"][1]["changes"], {"description": "Details"})
        self.assertFalse(recovered.partition["revisions"])

    def test_unknown_evidence_and_graph_handles_still_reject_even_held_actions(self):
        invalid = [(revision("r1", {"title": "New"}, target="missing", evidence_ids=["not-evidence"]), "invalid_partition_evidence"),
                   (revision("missing-reading", {"title": "New"}, target="missing"), "invalid_partition_evidence"),
                   (revision("r1", {"requires": ["missing-dependency"]}, target="missing"), "invalid_partition_dependency"),
                   (revision("r1", {"links": [{"relation": "related_to", "target": "missing-link", "role": "", "qualifier": ""}]},
                             target="missing"), "invalid_partition_reference")]
        for row, code in invalid:
            with self.subTest(code=code):
                with self.assertRaisesRegex(ContractError, code):
                    self.recover(partition(row))

    def test_overlapping_augmentation_with_invalid_support_is_not_held_as_grounded(self):
        support = {"target": "earlier", "kind": "person", "reading_ids": ["r2"],
                   "evidence_ids": ["e1"], "reason": "Unrelated supporting anchor"}
        with self.assertRaisesRegex(ContractError, "invalid_partition_evidence"):
            self.recover(partition(revision("r1", {"title": "Current"}), augmentations=[support]))

    def test_single_valid_revision_remains_the_ordinary_contract(self):
        original = partition(revision("r1", {"title": "Current"}))
        recovered = self.recover(original)
        self.assertEqual(recovered.partition, original)
        self.assertFalse(recovered.diagnostics)
        self.assertEqual(self.fold(recovered)["earlier"]["title"], "Current")
