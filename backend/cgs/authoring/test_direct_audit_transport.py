"""Synthetic independent audit codec checks; no provider or database operations."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest import TestCase
from uuid import UUID

from .compact_output import expand_reading
from .contracts import ContractError, canonical, grounded_region
from .direct_audit import _audit
from .direct_audit_transport import TABLES, UNKNOWN_TIME, decode_independent_audit, prepare_independent_audit
from .inference_budget import request_reservation


def code(table, value):
    return TABLES[table].index(value)


class IndependentAuditTransportTests(TestCase):
    def setUp(self):
        text = "  Mira observes no ignition.\nSignal flashes. Signal flashes.\nA later plan asks whether backup could start.  "
        self.source = SimpleNamespace(id="source", text=text, digest=sha256(text.encode()).hexdigest(), kind="transcript",
            label="Synthetic report", ordinal=1, lineage_kind="independent", parent_id=None, start_ms=0, end_ms=1000,
            session_id="session", parent=None)
        self.region = SimpleNamespace(stage="audit", source=self.source, source_id=self.source.id, start=0, end=len(text),
                                     run_id=UUID(int=1), ordinal=4)
        self.kw = {"permitted_source_ids": {"source"}, "model": "synthetic", "output_cap": 4096}
        self.request = prepare_independent_audit(self.region, **self.kw)
        self.world = {"domain": "world", "description": "at initiation", "lower": 0, "upper": 0, "exact": 0}
        self.attributes = [
            {"field": "ignition", "value_kind": "boolean", "value": True, "unit": "", "polarity": "denied",
             "commitment": "asserted", "qualifier": "during inspection", "holder": "Mira", "time": self.world},
            {"field": "activated", "value_kind": "boolean", "value": False, "unit": "", "polarity": "affirmed",
             "commitment": "reported", "qualifier": "", "holder": "", "time": UNKNOWN_TIME},
            {"field": "quantity", "value_kind": "decimal", "value": "0", "unit": "litre", "polarity": "affirmed",
             "commitment": "hypothetical", "qualifier": "alternative", "holder": "operator", "time": UNKNOWN_TIME},
        ]
        self.ordinary = {"readings": [
            expand_reading({"key": "absence", "kind": "claim", "title": "Absence", "description": "There is a reported absence.",
                "commitment": "reported", "holder": "Mira", "basis": "expressed", "confidence": "mixed",
                "qualifiers": ["during inspection"], "classifications": ["condition"], "attributes": self.attributes,
                "time": self.world, "links": [{"relation": "related_to", "target": "signal", "role": "other event",
                    "qualifier": "no cause implied"}], "alternatives": ["Backup might start"], "reason": "Later plan remains open.",
                "evidence": [{"quote": "Mira observes no ignition.", "relation": "supports"},
                             {"quote": "A later plan asks whether backup could start.", "relation": "qualifies"}]}),
            expand_reading({"key": "signal", "kind": "event", "title": "Signal", "description": "Signal wording recurs.",
                "commitment": "open", "basis": "contextual", "confidence": "weak", "evidence": [
                    {"quote": "Signal flashes.", "relation": "opposes"}, {"quote": "Signal flashes.", "relation": "supersedes"}]}),
        ], "coverage": "partial", "limits": ["Sequence is unclear"], "unresolved": ["Which occurrence?"]}
        self.output = [self.request["key"], [[code("evidence", "supports"), [0, 3]],
            [code("evidence", "qualifies"), "A later plan asks whether backup could start."],
            [code("evidence", "opposes"), "Signal flashes."], [code("evidence", "supersedes"), "Signal flashes."]],
            [["absence", code("kind", "claim"), "Absence", "There is a reported absence.", "6010", [0, 1], {
                "h": "Mira", "q": ["during inspection"], "c": ["condition"], "u": ["Backup might start"],
                "r": "Later plan remains open.", "t": ["at initiation", 0, 0, 0],
                "l": [[code("relation", "related_to"), 1, "other event", "no cause implied"]],
                "a": [["ignition", code("value_kind", "boolean"), True, "", code("polarity", "denied"),
                       code("commitment", "asserted"), "during inspection", "Mira", [code("domain", "world"), "at initiation", 0, 0, 0]],
                      ["activated", code("value_kind", "boolean"), False, "", code("polarity", "affirmed"), code("commitment", "reported")],
                      ["quantity", code("value_kind", "decimal"), "0", "litre", code("polarity", "affirmed"),
                       code("commitment", "hypothetical"), "alternative", "operator"]]}],
             ["signal", code("kind", "event"), "Signal", "Signal wording recurs.", "5122", [2, 3], {}]],
            code("coverage", "partial"), ["Sequence is unclear"], ["Which occurrence?"]]
        self.named_request = prepare_independent_audit(self.region, wire_version=2, **self.kw)
        self.named_output = [self.named_request["key"], [
            ["supports", [0, 3]], ["qualifies", "A later plan asks whether backup could start."],
            ["opposes", "Signal flashes."], ["supersedes", "Signal flashes."]],
            [["absence", "claim", "Absence", "There is a reported absence.",
              ["reported", "expressed", "mixed", "world"], [0, 1], {
                  "h": "Mira", "q": ["during inspection"], "c": ["condition"], "u": ["Backup might start"],
                  "r": "Later plan remains open.", "t": ["at initiation", 0, 0, 0],
                  "l": [["related_to", 1, "other event", "no cause implied"]],
                  "a": [["ignition", "boolean", True, "", "denied", "asserted", "during inspection", "Mira",
                         ["world", "at initiation", 0, 0, 0]],
                        ["activated", "boolean", False, "", "affirmed", "reported"],
                        ["quantity", "decimal", "0", "litre", "affirmed", "hypothetical", "alternative", "operator"]]}],
             ["signal", "event", "Signal", "Signal wording recurs.",
              ["open", "contextual", "weak", "unknown"], [2, 3], {}]],
            "partial", ["Sequence is unclear"], ["Which occurrence?"]]

    def decode(self, output=None, *, request=None, region=None, **overrides):
        value = self.output if output is None else output
        raw = value if isinstance(value, str) else canonical(value)
        return decode_independent_audit(request or self.request, region or self.region, raw, **{
            **self.kw, "status": "completed", "output_tokens": 100, "read_basis": "synthetic-basis", **overrides})

    def test_raw_only_pin_exact_source_and_cap(self):
        body = json.loads(self.request["input"])
        self.assertEqual(set(body), {"key", "cells", "tables", "source_context"})
        self.assertEqual("".join(cell[1] for cell in body["cells"]), self.source.text)
        self.assertEqual(body["source_context"]["window"], [0, len(self.source.text)])
        self.assertEqual(body["source_context"]["lineage_kind"], "independent")
        self.assertEqual(self.request, prepare_independent_audit(self.region, **self.kw))
        self.assertEqual(self.request["reservation"], request_reservation(self.kw["model"], self.request["instructions"],
                         self.request["input"], output_limit_tokens=self.kw["output_cap"]))
        self.assertEqual(self.request["basis"]["output_cap"], 4096)

    def test_complete_grounded_parity_including_attributes_and_repeated_evidence(self):
        expected = grounded_region(self.region, canonical(self.ordinary), recover_invalid_quotes=True)
        expected["read_basis"] = "synthetic-basis"
        actual = self.decode()
        self.assertEqual(actual, expected)
        first, second = actual["readings"]
        self.assertEqual(first["attributes"], self.attributes)
        self.assertEqual(first["links"][0]["target"], second["key"])
        self.assertEqual(len(second["evidence"]), 4)
        self.assertEqual({anchor["relation"] for anchor in second["evidence"]}, {"opposes", "supersedes"})
        self.assertEqual(_audit(self.source, self.region, actual, 0, len(self.source.text)), "")
        self.assertEqual(actual["limits"], ["Sequence is unclear"])
        self.assertEqual(actual["unresolved"], ["Which occurrence?"])

    def test_named_wire_preserves_complete_grounded_parity_and_pins_version(self):
        self.assertNotIn("wire_version", self.request["basis"])
        self.assertEqual(self.named_request["basis"]["wire_version"], 2)
        self.assertNotEqual(self.request["key"], self.named_request["key"])
        self.assertEqual(self.named_request, prepare_independent_audit(self.region, wire_version=2, **self.kw))
        self.assertEqual(self.named_request["reservation"], request_reservation(
            self.kw["model"], self.named_request["instructions"], self.named_request["input"],
            output_limit_tokens=self.kw["output_cap"]))
        self.assertIn("never numeric enum codes", self.named_request["instructions"])
        self.assertEqual(self.decode(self.named_output, request=self.named_request), self.decode())

    def test_named_wire_rejects_numeric_mixed_and_malformed_enums(self):
        mutations = (
            lambda d: d[1][0].__setitem__(0, 0),
            lambda d: d[1][0].__setitem__(0, 999),
            lambda d: d[2][0].__setitem__(1, 0),
            lambda d: d[2][0].__setitem__(4, "6010"),
            lambda d: d[2][0][4].__setitem__(0, 6),
            lambda d: d[2][0][4].__setitem__(3, "unknown domain"),
            lambda d: d[2][0][6]["l"][0].__setitem__(0, 0),
            lambda d: d[2][0][6]["a"][0].__setitem__(1, 999),
            lambda d: d[2][0][6]["a"][0].__setitem__(4, 0),
            lambda d: d[2][0][6]["a"][0].__setitem__(5, "unknown commitment"),
            lambda d: d[2][0][6]["a"][0][8].__setitem__(0, 0),
            lambda d: d.__setitem__(3, 0),
            lambda d: d.__setitem__(3, ["partial", "Sequence is unclear"]),
            lambda d: d.__setitem__(3, "partial: Sequence is unclear"),
            lambda d: d.__setitem__(4, "Sequence is unclear"),
        )
        for index, mutate in enumerate(mutations):
            output = deepcopy(self.named_output)
            mutate(output)
            with self.subTest(mutation=index), self.assertRaises(ContractError):
                self.decode(output, request=self.named_request)
        output = deepcopy(self.output)
        output[2][0][1] = "claim"
        with self.assertRaisesRegex(ContractError, "independent_audit_invalid_enum"):
            self.decode(output)

    def test_named_wire_rejects_stale_version_and_cross_wire_receipts(self):
        for version in (0, 3, True, "2"):
            with self.subTest(version=version), self.assertRaisesRegex(ContractError, "independent_audit_wire_version"):
                prepare_independent_audit(self.region, wire_version=version, **self.kw)
        for original, changed in ((self.request, {"wire_version": 2}), (self.named_request, {"wire_version": 1})):
            request = deepcopy(original)
            request["basis"].update(changed)
            with self.assertRaisesRegex(ContractError, "independent_audit_stale_basis"):
                self.decode(request=request)
        for output, request in ((self.output, self.named_request), (self.named_output, self.request)):
            with self.assertRaisesRegex(ContractError, "independent_audit_wrong_response"):
                self.decode(output, request=request)
            copied = deepcopy(output)
            copied[0] = request["key"]
            with self.assertRaisesRegex(ContractError, "independent_audit_invalid_enum"):
                self.decode(copied, request=request)

    def test_ordinary_invalid_graph_is_preserved_for_existing_alignment_hold(self):
        output = deepcopy(self.output)
        output[2][0][6]["l"] = [[code("relation", "reveals"), 1]]
        audit = self.decode(output)
        self.assertEqual(audit["readings"][0]["links"][0]["relation"], "reveals")
        self.assertEqual(_audit(self.source, self.region, audit, 0, len(self.source.text)), "invalid_narrative_link")

    def test_quote_failure_keeps_verified_siblings_with_original_notices(self):
        output = deepcopy(self.output)
        output[1][0][1] = "Invented unavailable quote"
        actual = self.decode(output)
        self.assertEqual(actual["coverage"], "partial")
        self.assertEqual(actual["quote_recovery"]["rejected_quotes"], 1)
        self.assertEqual(actual["limits"][0], "Sequence is unclear")
        self.assertEqual(actual["unresolved"][0], "Which occurrence?")
        self.assertEqual(len(actual["readings"]), 2)
        self.assertTrue(all(self.source.text[a["start"]:a["end"]] == a["quote"] for row in actual["readings"] for a in row["evidence"]))
        # When a reading has no verified evidence, its dependent links are held.
        output = deepcopy(self.output)
        output[1][2][1] = output[1][3][1] = "No matching text"
        actual = self.decode(output)
        self.assertEqual(actual["quote_recovery"]["omitted_readings"], 1)
        self.assertEqual(actual["quote_recovery"]["removed_links"], 1)
        self.assertEqual(actual["readings"][0]["links"], [])
        for citation in output[1]:
            citation[1] = "Not in the source"
        with self.assertRaisesRegex(ContractError, "unverified_evidence_locator"):
            self.decode(output)

    def test_receipt_and_scope_are_bound_to_current_region(self):
        for overrides in ({"status": "incomplete"}, {"output_tokens": 0}, {"output_tokens": True}, {"output_tokens": 4097},
                          {"permitted_source_ids": {"other"}}, {"model": "other"}, {"output_cap": 3072}):
            with self.subTest(overrides=overrides), self.assertRaises(ContractError):
                self.decode(**overrides)
        for changed in ({"end": self.region.end - 1}, {"ordinal": 5}, {"run_id": UUID(int=2)}, {"stage": "extract"}, {"source_id": "other"}):
            with self.subTest(changed=changed), self.assertRaises(ContractError):
                self.decode(region=SimpleNamespace(**{**vars(self.region), **changed}))
        request = deepcopy(self.request)
        request["input"] += " "
        with self.assertRaisesRegex(ContractError, "independent_audit_stale_basis"):
            self.decode(request=request)
        self.source.text += "new"
        with self.assertRaises(ContractError):
            self.decode()

    def test_malformed_response_and_invalid_references_reject(self):
        mutations = (
            lambda d: d.__setitem__(0, "wrong key"),
            lambda d: d[1][0].__setitem__(0, True),
            lambda d: d[1][0].__setitem__(1, [0, 9999]),
            lambda d: d[1][2].__setitem__(1, [4, 5]),
            lambda d: d[2][0].__setitem__(1, 999),
            lambda d: d[2][0].__setitem__(4, "000x"),
            lambda d: d[2][0].__setitem__(5, []),
            lambda d: d[2][0].__setitem__(5, [999]),
            lambda d: d[2][0][6].__setitem__("unknown", True),
            lambda d: d[2][0][6]["l"][0].__setitem__(1, 999),
            lambda d: d[2][1].__setitem__(0, "absence"),
            lambda d: d[2][0][6]["a"][0].__setitem__(2, "not boolean"),
            lambda d: d[2][0][6].__setitem__("t", ["invalid", 9, 0, 0]),
            lambda d: d[1].append([0, "unused"]),
            lambda d: d.__setitem__(3, 999),
            lambda d: d.__setitem__(slice(1, None), [[], [], 0, [], []]),
        )
        for mutate in mutations:
            output = deepcopy(self.output)
            mutate(output)
            with self.subTest(mutation=mutations.index(mutate)), self.assertRaises(ContractError):
                self.decode(output)
        raw = canonical(self.output).replace('"h":"Mira"', '"h":"Mira","h":"other"')
        with self.assertRaisesRegex(ContractError, "independent_audit_duplicate_key"):
            self.decode(raw)
        raw = canonical(self.output).replace('"Absence"', '"\\ud800"')
        with self.assertRaisesRegex(ContractError, "independent_audit_invalid_response"):
            self.decode(raw)

    def test_empty_partial_result_explicitly_preserves_unresolved_material(self):
        result = self.decode([self.request["key"], [], [], code("coverage", "partial"),
                              ["Uninterpreted passage"], ["Meaning remains unclear"]])
        self.assertEqual(result, {"readings": [], "coverage": "partial", "limits": ["Uninterpreted passage"],
                                  "unresolved": ["Meaning remains unclear"], "read_basis": "synthetic-basis"})
