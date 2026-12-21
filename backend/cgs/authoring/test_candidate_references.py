from copy import deepcopy
import unittest

from .candidate_references import CandidateReferences
from .compact import _earlier_context
from .compact_output import expand_record
from .contracts import ContractError, fold_partition_records, partition_synthesis, reconcile_partitions


SAVED = "e302dbcb-7b01-4d82-966a-30749267ed74"
CANONICAL = "ffa75cf5-47f2-4292-85dc-1461a429c4a6"
EMPTY = {"feedback": [], "unresolved": [], "limitations": [], "augmentations": [], "revisions": []}
READINGS = [{"key": f"R{i}", "evidence": [{"id": f"E{i}"}]} for i in range(1, 5)]


def link(target):
    return {"target": target, "relation": "related_to", "role": "P1", "qualifier": "Retain P2 literally."}


def record(key, reading, **fields):
    return expand_record({"key": key, "kind": "person", "title": "P1 and P2", "description": "A precise prior P2.",
                          "operation": "create", "commitment": "asserted", "reading_ids": [reading], **fields})


def prior_parts():
    return [partition_synthesis({**EMPTY, "records": [record("long-first-key", "R1"),
                                                       record("long-second-key", "R2")]},
                                 "earlier-partition", readings=READINGS[:2], allow_augmentations=True,
                                 allow_revisions=True)]


class CandidateReferenceTests(unittest.TestCase):
    def test_inventory_roundtrip_preserves_every_nonreference_value_and_original(self):
        a, b = "ordinary-long-candidate:alpha", "ordinary-long-candidate:beta"
        rows = [record(a, "R5", links=[link(b), link(SAVED)], requires=[b], group=b,
                       operation="update", target=SAVED, canonical_ref=CANONICAL, evidence_ids=["E2"]),
                record(b, "R6", requires=[a], links=[link(a)], group=b)]
        original = deepcopy(rows)
        aliases = CandidateReferences(rows)
        encoded = aliases.encode_rows(rows)
        self.assertEqual(encoded[0]["key"], "P1")
        self.assertEqual(encoded[1]["key"], "P2")
        self.assertEqual(encoded[0]["links"], [link("P2"), link(SAVED)])
        self.assertEqual(encoded[0]["requires"], ["P2"])
        self.assertEqual(encoded[0]["group"], b)
        self.assertEqual(encoded[0]["title"], "P1 and P2")
        self.assertEqual(encoded[0]["target"], SAVED)
        self.assertEqual(encoded[0]["canonical_ref"], CANONICAL)
        self.assertEqual(encoded[0]["reading_ids"], ["R5"])
        self.assertEqual(encoded[0]["evidence_ids"], ["E2"])
        self.assertEqual(aliases.decode_rows(encoded), rows)
        self.assertEqual(CandidateReferences(reversed(rows)).encode_rows(rows), encoded)
        affected = [b, a, SAVED, b]
        self.assertEqual(aliases.encode_targets(affected), ["P2", "P1", SAVED, "P2"])
        self.assertEqual(aliases.decode_targets(aliases.encode_targets(affected)), affected)
        encoded[0]["links"][0]["qualifier"] = "Changed"
        self.assertEqual(rows, original)

    def test_existing_handle_does_not_collide_or_ambiguously_remap(self):
        keys = ["P1", "P03", "newer-long-candidate", "older-long-candidate"]
        rows = [{"key": key} for key in keys]
        aliases = CandidateReferences(rows)
        self.assertEqual(aliases.encode_targets(keys), ["P1", "P03", "P2", "P3"])
        self.assertEqual(aliases.decode_targets(["P1", "P03", "P2", "P3", "P999"]), [*keys, "P999"])
        self.assertEqual(aliases.decode_rows(aliases.encode_rows(rows)), rows)
        for bad in (rows + [{"key": "P1"}], [{"key": ""}], [{"key": None}]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ContractError, "invalid_partition_identity"):
                CandidateReferences(bad)

    def test_context_reconstruction_preserves_earlier_index_details_and_scope(self):
        keys = ["long-prior-key:one", "long-prior-key:two"]
        rows = [record(keys[0], "R1", links=[link(keys[1]), link(SAVED)], requires=[keys[1]], group=keys[1]),
                record(keys[1], "R2", links=[link(keys[0])])]
        aliases = CandidateReferences(rows)
        detailed = [record("R1", "R1")]
        original = {"earlier_proposals": _earlier_context(rows, detailed, {"R1"}, broaden=False),
                    "incremental_scope": {"active": True, "affected_targets": keys},
                    "session_index": {"literal": "P2"}}
        encoded = {**original, "earlier_proposals": _earlier_context(aliases.encode_rows(rows), detailed, {"R1"}, broaden=False),
                   "incremental_scope": {"active": True, "affected_targets": aliases.encode_targets(keys)}}
        self.assertEqual(aliases.encode_context(original), encoded)
        self.assertEqual(aliases.decode_context(encoded), original)
        self.assertEqual(encoded["earlier_proposals"]["index"]["rows"][0][0], "P1")
        self.assertEqual(encoded["earlier_proposals"]["details"][0]["key"], "P1")
        original_reconcile = {"proposals": rows, "incremental_scope": original["incremental_scope"], "literal": "P1"}
        encoded_reconcile = {"proposals": aliases.encode_rows(rows), "incremental_scope": encoded["incremental_scope"], "literal": "P1"}
        self.assertEqual(aliases.encode_context(original_reconcile), encoded_reconcile)
        self.assertEqual(aliases.decode_context(encoded_reconcile), original_reconcile)

        original_reconcile["structural_review"] = {"issue": None, "findings": [
            {"owner_key": keys[0], "target_key": keys[1], "relation": "before", "role": "P1 is literal",
             "reading_ids": ["R1", "R2"]}, {"owner_key": keys[1], "target_key": SAVED}]}
        encoded_reconcile["structural_review"] = {"issue": None, "findings": [
            {**original_reconcile["structural_review"]["findings"][0], "owner_key": "P1", "target_key": "P2"},
            {"owner_key": "P2", "target_key": SAVED}]}
        self.assertEqual(aliases.encode_context(original_reconcile), encoded_reconcile)
        self.assertEqual(aliases.decode_context(encoded_reconcile), original_reconcile)

    def test_packed_partition_expanded_response_retains_new_keys_and_exact_earlier_references(self):
        prior = prior_parts()
        folded = fold_partition_records(prior)
        aliases = CandidateReferences(folded)
        a, b = [row["key"] for row in folded]
        new = record("new-local-key", "R3", links=[link("P1"), link(SAVED)], requires=["P2"], group="P2")
        augmentation = {"target": "P1", "kind": "person", "reading_ids": ["R4"], "reason": "P1 literal reason.",
                        "links": [link("P2"), link("new-local-key")], "requires": ["P2", "new-local-key"]}
        revision = {"target": "P2", "kind": "person", "reading_ids": ["R3"], "reason": "P2 literal reason.",
                    "changes": {"description": "P1 literal prose.", "links": [link("P1")], "requires": ["new-local-key"]}}
        confirmation = {"target": SAVED, "kind": "person", "reading_ids": ["R4"], "reason": "P1 literal prose."}
        result = {**EMPTY, "records": [new], "augmentations": [augmentation], "revisions": [revision], "confirmations": [confirmation]}
        original = deepcopy(result)
        decoded = aliases.decode_partition(result)
        self.assertEqual(decoded["records"][0]["key"], new["key"])
        self.assertEqual(decoded["records"][0]["links"], [link(a), link(SAVED)])
        self.assertEqual(decoded["records"][0]["requires"], [b])
        self.assertEqual(decoded["records"][0]["group"], "P2")
        self.assertEqual(decoded["augmentations"][0]["target"], a)
        self.assertEqual(decoded["augmentations"][0]["links"], [link(b), link(new["key"])])
        self.assertEqual(decoded["revisions"][0]["target"], b)
        self.assertEqual(decoded["revisions"][0]["changes"]["links"], [link(a)])
        self.assertEqual(decoded["revisions"][0]["changes"]["description"], "P1 literal prose.")
        self.assertEqual(decoded["confirmations"], [confirmation])
        self.assertEqual(result, original)
        part = partition_synthesis(decoded, "later-partition", readings=READINGS[2:], previous=prior,
                                   existing=[{"id": SAVED, "kind": "person"}], allow_augmentations=True,
                                   allow_revisions=True)
        combined = {row["key"]: row for row in fold_partition_records([*prior, part])}
        self.assertEqual(combined[a]["reading_ids"], ["R1", "R4"])
        self.assertEqual(combined[b]["description"], "P1 literal prose.")
        self.assertEqual(combined[b]["requires"], ["later-partition:new-local-key"])

    def test_partition_unknown_and_reserved_handles_cannot_gain_candidate_identity(self):
        prior = prior_parts()
        aliases = CandidateReferences(fold_partition_records(prior))
        for key in ("P1", "P999", "P03", "P0"):
            with self.subTest(key=key), self.assertRaisesRegex(ContractError, "invalid_partition_identity"):
                aliases.decode_partition({**EMPTY, "records": [record(key, "R3")]})

        for result, error in (
            ({"records": [record("new", "R3", requires=["P999"])]}, "invalid_partition_dependency"),
            ({"records": [record("new", "R3", links=[link("P999")])]}, "invalid_partition_reference"),
            ({"records": [], "augmentations": [{"target": "P999", "kind": "person", "reading_ids": ["R3"],
                                               "reason": "Unknown target."}]}, "invalid_partition_augmentation_target"),
            ({"records": [], "revisions": [{"target": "P999", "kind": "person", "reading_ids": ["R3"],
                                           "reason": "Unknown target.", "changes": {"title": "Change"}}]},
             "invalid_partition_revision_target"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ContractError, error):
                partition_synthesis(aliases.decode_partition({**EMPTY, **result}), "later-partition",
                                    readings=READINGS[2:], previous=prior, allow_augmentations=True, allow_revisions=True)

    def test_reconciliation_expands_all_reference_positions_and_rejects_unknowns(self):
        prior = prior_parts()
        folded = fold_partition_records(prior)
        a, b = [row["key"] for row in folded]
        aliases = CandidateReferences(folded)
        empty = {"identity_merges": [], "additional_links": [], "joint_groups": [], "feedback": [],
                 "unresolved": ["P1 is literal unresolved prose."], "limitations": []}
        response = {**empty, "identity_merges": [{"from": "P1", "to": "P2", "reason": "P1 and P2 literal."}],
                    "additional_links": [{"from": "P2", "link": link("P1")}],
                    "joint_groups": [{"members": ["P1", "P2"], "reason": "P2 literal."}]}
        decoded = aliases.decode_reconciliation(response)
        self.assertEqual(decoded["identity_merges"], [{"from": a, "to": b, "reason": "P1 and P2 literal."}])
        self.assertEqual(decoded["additional_links"], [{"from": b, "link": link(a)}])
        self.assertEqual(decoded["joint_groups"], [{"members": [a, b], "reason": "P2 literal."}])
        self.assertEqual(decoded["unresolved"], empty["unresolved"])
        self.assertEqual(response["identity_merges"][0]["from"], "P1")
        valid = {**empty, "additional_links": response["additional_links"], "joint_groups": response["joint_groups"]}
        reconciled = reconcile_partitions(prior, aliases.decode_reconciliation(valid))
        self.assertEqual(reconciled["records"][1]["links"], [link(a)])
        self.assertEqual(reconciled["records"][0]["group"], reconciled["records"][1]["group"])
        for invalid, error in (
            ({"identity_merges": [{"from": "P9", "to": "P2", "reason": "Unknown."}]}, "invalid_identity_merge"),
            ({"additional_links": [{"from": "P1", "link": link("P9")}]}, "unknown_cross_partition_link"),
            ({"joint_groups": [{"members": ["P1", "P9"], "reason": "Unknown."}]}, "unknown_joint_group_member"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ContractError, error):
                reconcile_partitions(prior, aliases.decode_reconciliation({**empty, **invalid}))


if __name__ == "__main__":
    unittest.main()
