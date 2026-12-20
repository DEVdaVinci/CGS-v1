"""Synthetic exact and fail-closed alternate input tests, no live calls."""
from copy import deepcopy
from hashlib import sha256
import json
from unittest import TestCase

from . import test_direct_audit as fixtures
from .contracts import ContractError, canonical
from .direct_audit import MAX_ALIGNMENT_SNAPSHOT_BYTES, audit_result_digest
from .direct_alignment_transport import (
    _expand, prepare_alignment_transport, decode_alignment_transport,
)


class AlignmentTransportTests(TestCase):
    def setUp(self):
        self.fixture = fixtures.DirectAuditTests()
        self.fixture.setUp()
        f = self.fixture
        self.base = f.prepare()
        self.options = {"expected_packet_digest": f.packet["packet_digest"],
                        "expected_audit_digest": audit_result_digest(f.audit),
                        "permitted_source_ids": [f.source.id],
                        "audit_receipt": {"status": "completed", "output_tokens": 100, "output_cap": 200},
                        "model": "example", "output_cap": 2000}
        self.request = self.prepare()
        self.old = f.comparison(self.base)

    def prepare(self, **overrides):
        f = self.fixture
        return prepare_alignment_transport(f.packet, f.source, f.region, f.audit, **{**self.options, **overrides})

    def decode(self, value=None, **overrides):
        payload = [self.request["key"], *self.old[1:]] if value is None else value
        raw = payload if isinstance(payload, str) else canonical(payload)
        args = {"status": "completed", "output_tokens": 100,
                "expected_packet_digest": self.options["expected_packet_digest"],
                "expected_audit_digest": self.options["expected_audit_digest"],
                "expected_request_key": self.request["key"]}
        return decode_alignment_transport(self.request, raw, **{**args, **overrides})

    def test_exact_input_roundtrip_and_distinct_reader_decisions(self):
        before = deepcopy(self.request)
        packed = json.loads(self.request["input"])
        self.assertNotEqual(packed["key"], self.base["key"])
        packed["key"] = self.base["key"]
        restored = _expand(packed, expected_body_digest=self.request["transport_basis"]["legacy_body_digest"])
        self.assertEqual(canonical(restored), self.base["input"])
        self.assertEqual(self.base["basis"], self.request["basis"])
        self.assertEqual(self.prepare(), self.request)
        # Explicitly keep different citations and reasons for the two readers.
        old = deepcopy(self.old)
        drefs = restored["drafts"][0][4]
        arefs = restored["audits"][0][1]
        old[1][0][3] = sorted(set(drefs[:1] + arefs))
        old[1][0][4] = "Draft records the denial"
        old[2][0][3] = sorted(set(drefs[-1:] + arefs))
        old[2][0][4] = "Audit raises different holder and polarity"
        self.assertNotEqual(old[1][0][3], old[2][0][3])
        self.assertNotEqual(old[1][0][4], old[2][0][4])
        comparison = self.fixture.decode(self.base, old)
        raw = json.dumps([self.request["key"], *old[1:]], indent=2)
        decoded = self.decode(raw)
        for field in ("packet", "audit", "draft_decisions", "audit_decisions", "risks", "basis", "receipt",
                      "status", "requires_author_review", "requires_semantic_verification", "audit_graph_issue"):
            self.assertEqual(decoded[field], comparison[field])
        self.assertEqual(decoded["response_digest"], sha256(raw.encode()).hexdigest())
        rebound = canonical([self.base["key"], *old[1:]])
        self.assertEqual(decoded["transport"]["legacy_response_digest"], sha256(rebound.encode()).hexdigest())
        self.assertEqual(decoded["transport"]["legacy_request_key"], self.base["key"])
        self.assertEqual(decoded["request_key"], self.request["key"])
        self.assertEqual(self.request, before)

    def test_missing_duplicate_stale_and_forged_input(self):
        original = deepcopy(self.request)
        changes = [lambda p: p["drafts"].pop(), lambda p: p["audits"].pop(),
                   lambda p: p["drafts"][0][5].append(deepcopy(p["drafts"][0][5][0])),
                   lambda p: p["proofs"].append(deepcopy(p["proofs"][0])),
                   lambda p: p["rank"][0].extend([0,0]), lambda p: p["citations"][0].__setitem__(0, 999),
                   lambda p: p["facets"]["k"].__setitem__(0, "forged"), lambda p: p["open"].pop(),
                   lambda p: p["audit_notices"]["limits"].append("changed")]
        for change in changes:
            self.request = deepcopy(original)
            packed = json.loads(self.request["input"])
            change(packed)
            self.request["input"] = canonical(packed)
            with self.assertRaises(ContractError):
                self.decode()
            packed["key"] = self.base["key"]
            with self.assertRaises(ContractError):
                _expand(packed, expected_body_digest=original["transport_basis"]["legacy_body_digest"])
        self.request = original
        self.request["legacy"]["audit"]["unresolved"].append("changed")
        with self.assertRaises(ContractError):
            self.decode()

    def test_output_uses_ordinary_complete_bidirectional_dispositions(self):
        value = [self.request["key"], *deepcopy(self.old[1:])]
        variants = [lambda v: v[1].pop(), lambda v: v[2].pop(), lambda v: v[3].pop(),
                    lambda v: v[1][0].__setitem__(3,[99]), lambda v: v[2][0].__setitem__(2,[0,0]),
                    lambda v: v[1][0].__setitem__(0, True), lambda v: v[1][0].__setitem__(2,[1])]
        for change in variants:
            changed = deepcopy(value)
            change(changed)
            with self.assertRaises(ContractError):
                self.decode(changed)
        for overrides in ({"expected_request_key": self.base["key"]}, {"expected_audit_digest":"invalid"},
                          {"expected_packet_digest":"invalid"}, {"output_tokens":2001}, {"status":"incomplete"}):
            with self.assertRaises(ContractError):
                self.decode(value, **overrides)
        with self.assertRaises(ContractError):
            self.decode([self.base["key"], *self.old[1:]])
        with self.assertRaises(ContractError):
            self.decode('["' + self.request["key"] + '",{},{"x":0,"x":1},[]]')

    def test_bound_uses_actual_wire(self):
        self.assertEqual(self.request["reservation"], len(self.request["input"].encode())
                         + len(self.request["instructions"].encode()) + len(self.options["model"].encode())
                         + 7000 + self.options["output_cap"])
        with self.assertRaisesRegex(ContractError, "alignment_input_reservation_exceeded"):
            self.prepare(reservation_cap=self.request["reservation"] - 1)
        with self.assertRaises(ContractError):
            self.prepare(permitted_source_ids=[])
        self.request["reservation"] -= 1
        with self.assertRaises(ContractError):
            self.decode()

    def expand_audit(self, count, *, description=None):
        """Produce a large synthetic inventory with shared facets and exact evidence."""
        f = self.fixture
        template = f.audit["readings"][1]
        shared_holder = "A repeated shared holder label for a synthetic report. " * 8
        for i in range(count):
            row = deepcopy(template)
            row.update(key=f"synthetic-{i}", title=f"Uncertain reading {i}", holder=shared_holder)
            if description is not None:
                row["description"] = description
            f.audit["readings"].append(row)
        self.options["expected_audit_digest"] = audit_result_digest(f.audit)

    def test_large_local_snapshot_can_fit_exact_packed_dispatch(self):
        self.expand_audit(80)
        with self.assertRaisesRegex(ContractError, "direct_audit_reservation_exceeded"):
            self.fixture.prepare()
        with self.assertRaisesRegex(ContractError, "direct_audit_request_scope"):
            self.fixture.prepare(reservation_cap=MAX_ALIGNMENT_SNAPSHOT_BYTES)

        self.request = self.prepare()
        legacy = self.request["legacy"]
        self.assertGreater(legacy["reservation"], 40000)
        self.assertLessEqual(legacy["reservation"], MAX_ALIGNMENT_SNAPSHOT_BYTES)
        self.assertLessEqual(self.request["reservation"], 40000)
        self.assertEqual(self.prepare(reservation_cap=self.request["reservation"])["reservation"],
                         self.request["reservation"])
        with self.assertRaisesRegex(ContractError, "alignment_input_reservation_exceeded"):
            self.prepare(reservation_cap=self.request["reservation"] - 1)

        packed = json.loads(self.request["input"])
        packed["key"] = legacy["key"]
        restored = _expand(packed, expected_body_digest=self.request["transport_basis"]["legacy_body_digest"])
        self.assertEqual(canonical(restored), legacy["input"])
        self.assertEqual(len(restored["audits"]), len(self.fixture.audit["readings"]))
        # Require independent decisions for every draft and audit, still held for review.
        drafts = [[i, "open", [], row[4], "Unresolved draft"] for i, row in enumerate(restored["drafts"])]
        audits = [[i, "add", [], row[1], "Additional grounded reading"] for i, row in enumerate(restored["audits"])]
        risks = [[[i], [], "scope", row[4], "Unresolved draft"] for i, row in enumerate(restored["drafts"])]
        risks += [[[], [i], "omission", row[1], "Additional reading"] for i, row in enumerate(restored["audits"])]
        expected = self.fixture.decode(legacy, [legacy["key"], drafts, audits, risks])
        actual = self.decode([self.request["key"], drafts, audits, risks])
        for field in ("packet", "audit", "draft_decisions", "audit_decisions", "risks", "basis", "receipt", "status"):
            self.assertEqual(actual[field], expected[field])
        self.assertEqual(actual["status"], "held")
        self.assertEqual(len(actual["audit_decisions"]), len(self.fixture.audit["readings"]))

    def test_oversized_local_snapshot_is_rejected_before_packing(self):
        self.expand_audit(180, description="Synthetic unresolved detail. " * 40)
        with self.assertRaisesRegex(ContractError, "direct_audit_reservation_exceeded"):
            self.prepare()
