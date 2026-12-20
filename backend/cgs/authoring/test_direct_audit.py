"""Offline independent audit pairing, with deliberately conflicting readings."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest import TestCase
from uuid import UUID

from .contracts import ContractError, grounded_region
from .direct_audit import audit_result_digest, decode_audit_comparison, prepare_audit_comparison
from .direct_staging import stage_direct_window
from .test_direct_staging import fixture


class DirectAuditTests(TestCase):
    def setUp(self):
        self.source, response = fixture()
        start, end = response["window"]
        self.packet = stage_direct_window(self.source, start, end, response, receipt_status="completed",
                                          output_tokens=100, output_cap=200)
        self.region = SimpleNamespace(source=self.source, start=start, end=end, stage="audit",
                                      run_id=UUID(int=4), ordinal=3)
        draft, other = self.packet["drafts"].values()
        self.raw = {"readings": [
            {**deepcopy(draft["payload"]), "kind": "claim", "key": "r1", "links": [],
             "evidence": [{"quote": self.source.text[:31], "relation": "opposes"}]},
            {**deepcopy(other["payload"]), "kind": "question", "key": "r2", "links": [],
             "title": "Possible second owner", "evidence": [{"quote": "Perhaps somebody else owns it.", "relation": "qualifies"}]},
            {**deepcopy(other["payload"]), "kind": "note", "key": "r3", "links": [],
             "title": "Additional uncertainty", "evidence": [{"quote": "Perhaps somebody else owns it.", "relation": "supports"}]}],
            "coverage": "checked", "limits": ["No identified holder"], "unresolved": ["Ownership remains open"]}
        self.audit = grounded_region(self.region, json.dumps(self.raw))

    def prepare(self, **overrides):
        args = {"expected_packet_digest": self.packet["packet_digest"], "expected_audit_digest": audit_result_digest(self.audit),
                "permitted_source_ids": [self.source.id],
                "audit_receipt": {"status": "completed", "output_tokens": 100, "output_cap": 200},
                "model": "example", "output_cap": 2000}
        return prepare_audit_comparison(self.packet, self.source, self.region, self.audit, **{**args, **overrides})

    def comparison(self, request):
        body = json.loads(request["input"])
        d0, d1 = (row[4] for row in body["drafts"])
        a0, a1, a2 = (row[1] for row in body["audits"])
        p0, p1 = sorted(set(d0+a0)), sorted(set(d1+a1))
        return [request["key"], [[0, "conflict", [0], p0, "Conflicting ownership"],
                                 [1, "open", [1], p1, "Identity unresolved"]],
                [[0, "conflict", [0], p0, "Conflicting ownership"],
                 [1, "open", [1], p1, "Identity unresolved"],
                 [2, "add", [], a2, "Separate unrepresented implication"]],
                [[[0], [0], "polarity", p0, "Contradiction"],
                 [[1], [1], "identity", p1, "Unidentified holder"],
                 [[], [2], "omission", a2, "Additional idea"]]]

    def decode(self, request, value, **overrides):
        args = {"status": "completed", "output_tokens": 100, "expected_packet_digest": self.packet["packet_digest"],
                "expected_audit_digest": audit_result_digest(self.audit), "expected_request_key": request["key"]}
        return decode_audit_comparison(request, json.dumps(value), **{**args, **overrides})

    def test_retains_both_readers_and_holds_all_decisions(self):
        snapshot = deepcopy((self.packet, self.audit))
        request = self.prepare()
        body = json.loads(request["input"])
        self.assertEqual(body["rank"], [[0, 1], [1, 0], [0, 1]])
        result = self.decode(request, self.comparison(request))
        self.assertEqual(result["status"], "held")
        self.assertTrue(result["requires_semantic_verification"])
        self.assertEqual(result["packet"], self.packet)
        self.assertEqual(result["audit"], self.audit)
        self.assertEqual(result["audit_decisions"][2]["action"], "add")
        self.assertEqual(len(result["risks"]), 3)
        self.assertEqual(snapshot, (self.packet, self.audit))
        self.assertEqual(request, self.prepare())
        self.assertLessEqual(request["reservation"], 40000)

    def test_no_match_and_partial_audit_remains_held(self):
        self.audit["coverage"] = "partial"
        request = self.prepare()
        body = json.loads(request["input"])
        drafts = [[i,"open",[],row[4],"No match"] for i,row in enumerate(body["drafts"])]
        audits = [[i,"add",[],row[1],"No match"] for i,row in enumerate(body["audits"])]
        risks = [[[i],[],"scope",row[4],"Unresolved draft"] for i,row in enumerate(body["drafts"])]
        risks += [[[],[i],"omission",row[1],"New claim"] for i,row in enumerate(body["audits"])]
        result = self.decode(request, [request["key"],drafts,audits,risks])
        self.assertEqual(result["audit"]["coverage"], "partial")
        self.assertEqual(result["audit"]["limits"], ["No identified holder"])

    def test_stale_scope_anchor_and_receipt_reject(self):
        for overrides in ({"permitted_source_ids": []}, {"expected_packet_digest": "invalid"},
                          {"expected_audit_digest": "invalid"}, {"reservation_cap": 1},
                          {"audit_receipt": {"status": "incomplete", "output_tokens":100,"output_cap":200}}):
            with self.assertRaises(ContractError):
                self.prepare(**overrides)
        self.region.stage = "read"
        with self.assertRaises(ContractError):
            self.prepare()
        self.region.stage = "audit"
        self.audit["readings"][0]["evidence"][0]["source_id"] = "different"
        with self.assertRaisesRegex(ContractError, "direct_audit_invalid_anchor"):
            self.prepare()

    def test_rejects_missing_asymmetric_wrong_proof_and_unreported_risk(self):
        request = self.prepare()
        value = self.comparison(request)
        variants = []
        for change in (lambda v: v[2].pop(), lambda v: v[1][0].__setitem__(2,[1]),
                       lambda v: v[2][2].__setitem__(3,v[2][0][3]),
                       lambda v: v[3].pop(), lambda v: v[2][2].__setitem__(0,True),
                       lambda v: v[2][2].__setitem__(1,"matched")):
            changed = deepcopy(value)
            change(changed)
            variants.append(changed)
        for changed in variants:
            with self.assertRaises(ContractError):
                self.decode(request, changed)
        for overrides in ({"expected_request_key":"stale"}, {"status":"incomplete"},
                          {"output_tokens":2001}, {"expected_audit_digest":"different"}):
            with self.assertRaises(ContractError):
                self.decode(request,value,**overrides)
        request["audit"]["unresolved"].append("changed")
        with self.assertRaisesRegex(ContractError, "direct_audit_stale_basis"):
            self.decode(request,value)


    def test_empty_draft_directory_still_routes_every_reading(self):
        _, response = fixture()
        response["drafts"] = {}
        response["open"] = response["holds"] = []
        response["residual"] = [{"owner": "", "category": "coverage", "relation": "",
                                 "reason": "Unresolved window", "evidence_ids": ["e1", "e2"]}]
        self.packet = stage_direct_window(self.source, *response["window"], response, receipt_status="completed",
                                          output_tokens=100, output_cap=200)
        request = self.prepare()
        body = json.loads(request["input"])
        self.assertEqual(body["rank"], [[], [], []])
        audits = [[i,"add",[],row[1],"No draft"] for i,row in enumerate(body["audits"])]
        risks = [[[],[i],"omission",row[1],"Grounded additional reading"] for i,row in enumerate(body["audits"])]
        result = self.decode(request, [request["key"],[],audits,risks])
        self.assertEqual(len(result["audit_decisions"]), 3)

    def test_input_tampering_and_forged_locator_are_rejected(self):
        request = self.prepare()
        value = self.comparison(request)
        body = json.loads(request["input"])
        body["excerpt"] += " altered"
        request["input"] = json.dumps(body)
        with self.assertRaisesRegex(ContractError, "direct_audit_stale_request"):
            self.decode(request, value)
        self.audit["readings"][0]["evidence"][0]["id"] = "forged"
        with self.assertRaisesRegex(ContractError, "direct_audit_invalid_anchor"):
            self.prepare()
