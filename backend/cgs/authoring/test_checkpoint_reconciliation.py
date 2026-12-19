"""Frozen candidate identity and graph protections during checkpoint recovery."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from .checkpoint_reconciliation import reconcile_checkpoint
from .contracts import ContractError, canonical, grounded_synthesis
from .test_contracts import content


def link(target, relation="related_to"):
    return {"relation": relation, "target": target, "role": "", "qualifier": ""}


def record(key, **changes):
    return {"key": key, **content(key), "operation": "create", "target": "", "canonical_ref": "",
            "reading_ids": [f"r-{key}"], "evidence_ids": [f"e-{key}"], "group": "", "requires": [], **changes}


def part(records):
    return {"records": records, "feedback": [], "unresolved": [], "limitations": []}


def resolution(**changes):
    return {"identity_merges": [], "additional_links": [], "joint_groups": [], "feedback": [],
            "unresolved": [], "limitations": [], **changes}


class CheckpointReconciliationTests(TestCase):
    def recover(self, old, new, changes, *, affected=(), existing=()):
        parts = [part(old), part(new)]
        original_parts, original_changes = deepcopy(parts), deepcopy(changes)
        recovered = reconcile_checkpoint(parts, changes, base={"records": old}, affected_targets=affected, existing=existing)
        self.assertEqual(parts, original_parts)
        self.assertEqual(changes, original_changes)
        by_key = {row["key"]: row for row in recovered.result["records"]}
        for row in old:
            if row["key"] not in affected:
                self.assertEqual(canonical(by_key[row["key"]]), canonical(row))
        return recovered, by_key

    def test_hold_unrelated_merge_and_link_and_group_but_keep_allowed_link_to_frozen(self):
        frozen_one = record("frozen-one")
        frozen_two = record("frozen-two", group="prior-group")
        related = record("related", group="prior-group")
        selected = record("selected")
        inside = record("inside")
        open_link = {"from": "selected", "link": link("frozen-one")}
        unsafe_merge = {"from": "frozen-two", "to": "frozen-one", "reason": "Unrelated proposed identity merge."}
        unsafe_link = {"from": "frozen-two", "link": link("frozen-one")}
        unsafe_group = {"members": ["related", "inside"], "reason": "Would pull in a frozen group member."}
        changes = resolution(identity_merges=[unsafe_merge], additional_links=[unsafe_link, open_link], joint_groups=[unsafe_group])
        result, mapped = self.recover([frozen_one, frozen_two, related, selected], [inside], changes,
                                     affected={"selected", "related"})
        self.assertEqual(mapped["selected"]["links"], [link("frozen-one")])
        self.assertEqual(mapped["inside"]["group"], "")
        self.assertEqual(mapped["related"]["group"], "prior-group")
        held = {row["operation"]: row for row in result.diagnostics}
        self.assertEqual(held["identity_merge"]["request"], unsafe_merge)
        self.assertEqual(held["additional_link"]["request"], unsafe_link)
        self.assertEqual(held["joint_group"]["request"], unsafe_group)
        self.assertIn("frozen-two", held["joint_group"]["frozen_keys"])

    def test_merge_cannot_redirect_frozen_incoming_link_or_prerequisite(self):
        source = record("source")
        other = record("other")
        frozen = record("frozen", links=[link("source")], requires=["other"])
        target = record("target")
        independent = record("independent")
        independent_to = record("independent-to")
        changes = resolution(identity_merges=[
            {"from": "source", "to": "target", "reason": "Would redirect the frozen link."},
            {"from": "other", "to": "target", "reason": "Would redirect the frozen prerequisite."},
            {"from": "independent", "to": "independent-to", "reason": "Independent selected merge."},
        ])
        result, mapped = self.recover([frozen, source, other, target, independent, independent_to], [], changes,
                                     affected={"source", "other", "target", "independent", "independent-to"})
        self.assertIn("source", mapped)
        self.assertIn("other", mapped)
        self.assertNotIn("independent", mapped)
        self.assertCountEqual(mapped["independent-to"]["reading_ids"], ["r-independent", "r-independent-to"])
        self.assertEqual(len(result.diagnostics), 2)
        self.assertTrue(all(row["frozen_keys"] == ["frozen"] for row in result.diagnostics))

    def test_saved_target_collision_keeps_frozen_update_and_new_grounded_open_alternative(self):
        saved_payload = content("Previously saved keeper")
        del saved_payload["kind"]
        saved = {"id": str(uuid4()), "kind": "person", "payload": saved_payload, "revision": 3}
        frozen = record("frozen-update", operation="update", target=saved["id"], description="Earlier proposed change.")
        new = record("new-update", operation="update", target=saved["id"], description="New competing modification.")
        event = record("event", kind="event", links=[link("new-update", "participant")], requires=["new-update"])
        result, mapped = self.recover([frozen], [new, event], resolution(), existing=[saved])
        self.assertEqual(mapped["new-update"]["description"], new["description"])
        self.assertEqual(mapped["new-update"]["reading_ids"], new["reading_ids"])
        self.assertEqual(mapped["new-update"]["evidence_ids"], new["evidence_ids"])
        self.assertEqual((mapped["new-update"]["operation"], mapped["new-update"]["target"], mapped["new-update"]["commitment"]),
                         ("create", "", "open"))
        self.assertTrue(any(row["relation"] == "alternative_to" and row["target"] == saved["id"]
                            for row in mapped["new-update"]["links"]))
        self.assertEqual(mapped["event"], event)
        self.assertEqual(result.diagnostics[0]["request"], new)
        readings = [{"key": row["reading_ids"][0], "evidence": [{"id": row["evidence_ids"][0]}]} for row in (frozen, new, event)]
        proposals, report = grounded_synthesis(SimpleNamespace(id=uuid4()), canonical(result.result), readings, [saved])
        self.assertEqual([row["record_id"] for row in proposals if row["operation"] == "update"], [saved["id"]])
        self.assertEqual(report["unmapped_readings"], [])

    def test_canonical_collision_does_not_detach_frozen_wiki_identity(self):
        canonical_id = str(uuid4())
        frozen = record("frozen-canonical", canonical_ref=canonical_id)
        new = record("new-canonical", canonical_ref=canonical_id, description="Another proposed description.")
        result, mapped = self.recover([frozen], [new], resolution())
        self.assertEqual(mapped["new-canonical"]["canonical_ref"], "")
        self.assertEqual(mapped["new-canonical"]["commitment"], "open")
        self.assertTrue(any(row["relation"] == "alternative_to" and row["target"] == "frozen-canonical"
                            for row in mapped["new-canonical"]["links"]))
        self.assertEqual(result.diagnostics[0]["request"], new)
        readings = [{"key": row["reading_ids"][0], "evidence": [{"id": row["evidence_ids"][0]}]} for row in (frozen, new)]
        catalog = [{"id": canonical_id, "kind": "person", "record_type": "entry"}]
        proposals, _ = grounded_synthesis(SimpleNamespace(id=uuid4()), canonical(result.result), readings, [], catalog)
        self.assertEqual(sum(row["canonical_id"] == canonical_id for row in proposals), 1)

    def test_saved_update_inherits_canonical_alias_and_reserves_it(self):
        saved_payload = content("Saved Wiki keeper")
        del saved_payload["kind"]
        canonical_id = str(uuid4())
        saved = {"id": str(uuid4()), "kind": "person", "payload": saved_payload, "revision": 2,
                 "canonical_id": canonical_id, "canonical_kind": "entry"}
        frozen = record("frozen-update", operation="update", target=saved["id"])
        new = record("alias-copy", canonical_ref=canonical_id, description="Alternative description of that Wiki identity.")
        result, mapped = self.recover([frozen], [new], resolution(), existing=[saved])
        self.assertEqual(mapped["alias-copy"]["canonical_ref"], "")
        self.assertEqual(mapped["alias-copy"]["commitment"], "open")
        self.assertEqual(result.diagnostics[0]["frozen_keys"], ["frozen-update"])
        readings = [{"key": row["reading_ids"][0], "evidence": [{"id": row["evidence_ids"][0]}]} for row in (frozen, new)]
        catalog = [{"id": canonical_id, "kind": "person", "record_type": "entry"}]
        proposals, _ = grounded_synthesis(SimpleNamespace(id=uuid4()), canonical(result.result), readings, [saved], catalog)
        self.assertEqual(sum(row["canonical_id"] == canonical_id for row in proposals), 1)

    def test_invalid_resolution_reference_rejects_even_if_operation_would_be_held(self):
        old = [record("frozen")]
        invalid = [resolution(identity_merges=[{"from": "frozen", "to": "unavailable", "reason": "Invalid reference."}]),
                   resolution(additional_links=[{"from": "frozen", "link": link("unavailable")}]),
                   resolution(joint_groups=[{"members": ["frozen", "unavailable"], "reason": "Invalid group."}])]
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ContractError):
                self.recover(old, [], changes)

    def test_ordinary_frozen_dedup_falls_back_with_explicit_diagnostic(self):
        reference = record("reference")
        frozen = record("frozen", links=[link("reference"), link("reference")])
        independent = record("independent")
        result, mapped = self.recover([reference, frozen], [independent], resolution())
        self.assertEqual(mapped["independent"], independent)
        self.assertTrue(any(row["code"] == "checkpoint_frozen_normalization_held" for row in result.diagnostics))

    def test_collision_that_cannot_be_represented_holds_dependent_new_rows(self):
        saved_payload = content("Saved identity")
        del saved_payload["kind"]
        saved = {"id": str(uuid4()), "kind": "person", "payload": saved_payload, "revision": 1}
        frozen = record("frozen-update", operation="update", target=saved["id"])
        reference = record("reference")
        collision = record("collision", operation="update", target=saved["id"], links=[
            {**link("reference"), "qualifier": f"Separate asserted relation {index}"} for index in range(100)])
        dependent = record("dependent", kind="event", links=[link("collision", "participant")], requires=["collision"])
        independent = record("independent")
        result, mapped = self.recover([frozen, reference], [collision, dependent, independent], resolution(), existing=[saved])
        self.assertEqual(set(mapped), {"frozen-update", "reference", "independent"})
        self.assertEqual(mapped["independent"], independent)
        held_candidates = {row["request"]["key"] for row in result.diagnostics if row["operation"] == "candidate"}
        self.assertEqual(held_candidates, {"collision", "dependent"})
