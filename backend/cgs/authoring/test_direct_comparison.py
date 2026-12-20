from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

from unittest import TestCase

from .contracts import ContractError, canonical
from .direct_comparison import decode_comparison, prepare_comparison
from .direct_staging import stage_direct_window


def source(identity, text):
    return SimpleNamespace(id=identity, text=text, digest=sha256(text.encode("utf-8")).hexdigest())


class DirectComparisonTests(TestCase):
    def setUp(self):
        self.earlier = source("earlier", "Perhaps someone awakens a power.")
        self.later = source("later", "Duel | They already knew magic. | Form remains uncertain.")
        self.additional = [(self.later, 0, len(self.later.text))]
        text = self.earlier.text
        payload = {"title": "Possible awakening", "description": text, "commitment": "hypothetical"}
        fields = ["kind", "polarity", "frame", "payload.title", "payload.description", "payload.commitment"]
        draft = {"kind": "event", "payload": payload, "polarity": "unknown", "frame": "brainstorm",
                 "field_evidence": {field: ["c1"] for field in fields}, "evidence_ids": ["c1"]}
        response = {"source_id": self.earlier.id, "source_digest": self.earlier.digest, "window": [0, len(text)],
                    "status": "complete", "drafts": {"d0": draft},
                    "evidence": {"c1": {"start": 0, "end": len(text), "quote": text, "relation": "supports",
                                        "quote_digest": sha256(text.encode("utf-8")).hexdigest()}},
                    "open": [{"owner": "d0", "category": "identity", "relation": "",
                              "reason": "Who is the fighter?", "evidence_ids": ["c1"]}],
                    "residual": [], "holds": []}
        self.packet = stage_direct_window(self.earlier, 0, len(text), response, receipt_status="completed", output_tokens=100, output_cap=200)

    def prepare(self, packet=None, extra=None, allowed=None):
        return prepare_comparison(packet or self.packet, self.earlier, extra or self.additional,
            expected_packet_digest=self.packet["packet_digest"], permitted_source_ids=allowed or {"earlier", "later"},
            model="synthetic", output_cap=3000)

    def test_compact_review_retains_original_and_exact_context(self):
        before = deepcopy(self.packet)
        req = self.prepare()
        value = [req["key"], [[0, "Magic already known.", "Identity and form open."]],
                 [[0, "compare", [0]]], [[[0], [0], "identity", "Could refer to a different person."]]]
        result = decode_comparison(req, canonical(value), status="completed", output_tokens=120,
                                   expected_packet_digest=self.packet["packet_digest"])
        self.assertEqual(self.packet, before)
        self.assertEqual(result["status"], "held")
        self.assertTrue(result["requires_independent_audit"])
        self.assertEqual(result["context"][0]["source"]["text"], self.later.text)
        self.assertEqual(result["dispositions"][0]["draft_id"], next(iter(self.packet["drafts"])))
        self.assertEqual(result["risks"][0]["context_indices"], [0])
        self.assertEqual(result["basis"]["packet_digest"], self.packet["packet_digest"])
        self.assertGreater(req["reservation"], 10000)

    def test_reject_stale_scope_hidden_omission_and_incomplete_receipt(self):
        with self.assertRaises(ContractError):
            self.prepare(allowed={"earlier"})
        changed = deepcopy(self.packet)
        next(iter(changed["drafts"].values()))["payload"]["description"] += " Changed."
        with self.assertRaises(ContractError):
            self.prepare(packet=changed)
        req = self.prepare()
        valid = [req["key"], [[0, "Meaning.", "Open."]], [[0, "compare", [0]]],
                 [[[0], [0], "identity", "Unresolved."]]]

        def decode(value, **flags):
            return decode_comparison(req, canonical(value), status=flags.get("status", "completed"),
                                     output_tokens=flags.get("output_tokens", 120),
                                     expected_packet_digest=flags.get("digest", self.packet["packet_digest"]))
        for change in (["wrong", *valid[1:]], [req["key"], [], *valid[2:]],
                       [req["key"], valid[1], [], valid[3]], [req["key"], valid[1], valid[2], []],
                       [req["key"], valid[1], [[0, "compare", [False]]], valid[3]],
                       [req["key"], valid[1], [[0, "keep", []]], []]):
            with self.assertRaises(ContractError):
                decode(change)
        for flags in ({"status": "incomplete"}, {"output_tokens": 3001}, {"digest": "stale"}):
            with self.assertRaises(ContractError):
                decode(valid, **flags)
        stale = deepcopy(req)
        stale["input"] = stale["input"].replace("Duel", "Different")
        with self.assertRaises(ContractError):
            decode_comparison(stale, canonical(valid), status="completed", output_tokens=120,
                              expected_packet_digest=self.packet["packet_digest"])
