from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from django.test import SimpleTestCase

from .contracts import canonical, consolidate_append_only_updates, grounded_synthesis, reconcile_partitions
from .test_contracts import content


def attribute(field, value):
    return {"field": field, "value_kind": "text", "value": value, "unit": "", "polarity": "affirmed",
            "commitment": "asserted", "qualifier": "", "holder": "Author", "time": content("Time")["time"]}


class SavedUpdateConsolidationTests(SimpleTestCase):
    def setUp(self):
        base = content("Keeper")
        base.pop("kind")
        base["description"] = "The keeper tends a lantern."
        base["attributes"] = [attribute("role", "keeper")]
        self.saved = {"id": str(uuid4()), "kind": "person", "payload": base, "revision": 3,
                      "canonical_id": None, "reviewed_changes": {"removed_attributes": ["birth order"],
                                                                  "changed_attributes": ["role"]}}
        self.first = self.update("u1", "r1", "e1", "She owns a brass key.", attribute("ownership", "key"))
        self.second = self.update("u2", "r2", "e2", "She inspects the beacon.", attribute("responsibility", "inspection"))
        self.event = {"key": "event", **content("Inspection", kind="event"), "operation": "create", "target": "",
                      "group": "", "requires": ["u2"], "reading_ids": ["r3"], "evidence_ids": ["e3"],
                      "links": [{"relation": "participant", "target": "u2", "role": "keeper", "qualifier": ""}]}
        self.resolution = {"identity_merges": [{"from": "u2", "to": "u1", "reason": "Compatible independent additions."}],
                           "additional_links": [{"from": "event", "link": {"relation": "subject", "target": "u2",
                                                                          "role": "", "qualifier": ""}}],
                           "joint_groups": [], "feedback": [], "unresolved": [], "limitations": []}

    def update(self, key, reading, evidence, text, extra):
        payload = deepcopy(self.saved["payload"])
        payload["description"] += "\n" + text
        payload["attributes"].append(extra)
        return {"key": key, "kind": self.saved["kind"], **payload, "operation": "update", "target": self.saved["id"],
                "group": "", "requires": [], "reading_ids": [reading], "evidence_ids": [evidence]}

    def parts(self, second=None):
        return [{"records": [self.first, second or self.second, self.event],
                 "feedback": [], "unresolved": [], "limitations": []}]

    def test_supported_additions_preserve_existing_identity_and_remap_incoming_dependencies(self):
        log = []
        result = reconcile_partitions(self.parts(), self.resolution, existing=[self.saved], update_merge_log=log)
        records = {row["key"]: row for row in result["records"]}
        self.assertEqual(set(records), {"u1", "event"})
        updated = records["u1"]
        self.assertEqual((updated["operation"], updated["target"]), ("update", self.saved["id"]))
        self.assertTrue(updated["description"].startswith(self.saved["payload"]["description"]))
        self.assertIn("She owns a brass key.", updated["description"])
        self.assertIn("She inspects the beacon.", updated["description"])
        self.assertEqual({row["field"] for row in updated["attributes"]}, {"role", "ownership", "responsibility"})
        self.assertEqual(set(updated["reading_ids"]), {"r1", "r2"})
        self.assertEqual(set(updated["evidence_ids"]), {"e1", "e2"})
        self.assertEqual(records["event"]["requires"], ["u1"])
        self.assertEqual({row["target"] for row in records["event"]["links"]}, {"u1"})
        self.assertTrue(log[0]["consolidated"])
        readings = [{"key": f"r{i}", "evidence": [{"id": f"e{i}"}]} for i in range(1,4)]
        proposals, report = grounded_synthesis(SimpleNamespace(id=uuid4()), canonical(result), readings, [self.saved])
        proposal = next(row for row in proposals if row["operation"] == "update")
        self.assertEqual(proposal["record_id"], self.saved["id"])
        self.assertEqual(proposal["expected_revision"], 3)
        self.assertEqual(proposal["before"], self.saved["payload"])
        self.assertEqual({row["id"] for row in proposal["evidence"]}, {"e1", "e2"})
        self.assertEqual(report["unmapped_readings"], [])

    def test_nonadditive_protected_conflicting_or_self_referential_changes_are_individually_reviewable(self):
        replacements = []
        changed = deepcopy(self.second)
        changed["description"] = "Replace prior meaning."
        replacements.append(changed)
        changed = deepcopy(self.second)
        changed["attributes"].append(attribute("birth_order", "second"))
        replacements.append(changed)
        changed = deepcopy(self.second)
        changed["attributes"].append(attribute("ownership", "different exclusive item"))
        replacements.append(changed)
        changed = deepcopy(self.second)
        changed["attributes"].append(attribute("role", "new role"))
        replacements.append(changed)
        changed = deepcopy(self.second)
        changed["links"] = [{"relation": "related_to", "target": "u1", "role": "", "qualifier": ""}]
        replacements.append(changed)
        changed = deepcopy(self.second)
        changed["group"] = "separate"
        replacements.append(changed)
        changed = deepcopy(self.second)
        changed["holder"] = "Different holder"
        replacements.append(changed)
        for candidate in replacements:
            with self.subTest(candidate=candidate):
                self.assertIsNone(consolidate_append_only_updates(candidate,self.first,self.saved,"Check."))
                log = []
                result = reconcile_partitions(self.parts(candidate),self.resolution,existing=[self.saved],update_merge_log=log)
                alternatives = [row for row in result["records"] if row["kind"]=="person"]
                self.assertEqual(len(alternatives),2)
                self.assertTrue(all(row["operation"]=="create" and row["commitment"]=="open" for row in alternatives))
                self.assertFalse(log[0]["consolidated"])

    def test_no_semantic_merge_request_or_legacy_contract_keeps_alternatives(self):
        without_request = {**self.resolution,"identity_merges":[]}
        for result in (reconcile_partitions(self.parts(),without_request,existing=[self.saved]),
                       reconcile_partitions(self.parts(),self.resolution)):
            self.assertEqual(sum(row["operation"]=="update" for row in result["records"]),0)
            self.assertEqual(sum(row["kind"]=="person" for row in result["records"]),2)
