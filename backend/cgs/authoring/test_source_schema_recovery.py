import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from .analysis import ground_source, source_read_basis
from .contracts import ContractError, canonical


class OrdinarySourceSchemaRecoveryTests(TestCase):
    def setUp(self):
        self.text = "A bell rang. Later the witness waited. A possible signal followed."
        self.source = SimpleNamespace(id=uuid4(), text=self.text)
        self.region = SimpleNamespace(stage="audit", source=self.source, start=0, end=len(self.text),
                                      run_id=uuid4(), ordinal=3)
        self.run = SimpleNamespace(report={"synthesis_contract": 5, "read_basis": source_read_basis()})
        self.output = {"coverage": "checked", "limits": [], "unresolved": [], "readings": [
            {"key": "a", "kind": "event", "title": "Bell", "description": "A bell rang.",
             "commitment": "asserted", "evidence": [{"relation": "superseded", "quote": "A bell rang."},
                                                       {"relation": "supports", "quote": "A bell rang."}],
             "links": [{"relation": "related_to", "target": "b", "role": "", "qualifier": ""},
                       {"relation": "related_to", "target": "c", "role": "", "qualifier": ""},
                       {"relation": "unknown_relation", "target": "b", "role": "Open", "qualifier": ""}]},
            {"key": "b", "kind": "event", "title": "Wait", "description": "The witness waited.",
             "commitment": "asserted", "evidence": [{"relation": "supports", "quote": "Later the witness waited."}]},
            {"key": "c", "kind": "event", "title": "Signal", "description": "A signal may follow.",
             "commitment": "tentative", "evidence": [{"relation": "undefined_role", "quote": "A possible signal followed."}]},
        ]}

    def test_holds_unknown_evidence_and_relationships_without_removing_independent_material(self):
        raw = canonical(self.output)
        result = ground_source(self.run, self.region, raw)
        self.assertEqual(result["coverage"], "partial")
        self.assertEqual([row["title"] for row in result["readings"]], ["Bell", "Wait"])
        first, second = result["readings"]
        self.assertEqual(first["links"], [{"relation": "related_to", "target": second["key"], "role": "", "qualifier": ""}])
        self.assertEqual(first["evidence"][0]["relation"], "supports")
        self.assertEqual(len(first["evidence"]), 1)
        self.assertEqual(self.text[first["evidence"][0]["start"]:first["evidence"][0]["end"]], "A bell rang.")
        receipt = result["source_wire_recovery"]
        self.assertEqual(receipt["original"], raw)
        held = receipt["ordinary_schema"]
        self.assertEqual(len(held["held_evidence"]), 2)
        self.assertEqual(len(held["held_links"]), 2)
        self.assertEqual(held["held_readings"]["c"], self.output["readings"][2])
        self.assertEqual(held["held_evidence"][0]["evidence"], self.output["readings"][0]["evidence"][0])
        self.assertIn("held for review", first["qualifiers"][-1])
        self.assertTrue(result["limits"] and result["unresolved"])

    def test_unrelated_invalid_structure_and_empty_retained_inventory_still_fail(self):
        for edit in (
            lambda value: value["readings"][0].update(commitment="invalid"),
            lambda value: value["readings"][0].update(invented_field="invalid"),
            lambda value: value["readings"][1].update(key="a"),
            lambda value: value.update(readings=[value["readings"][2]]),
        ):
            changed = deepcopy(self.output)
            edit(changed)
            with self.assertRaises(ContractError):
                ground_source(self.run, self.region, json.dumps(changed))
