from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase

from .contracts import ContractError, canonical
from .direct_window_transport import decode_direct_window, prepare_direct_window


class DirectWindowTransportTests(TestCase):
    def setUp(self):
        text = "  The bell rings.\n\nThe lamp is lit.\nThe witness denies holding a key.  "
        self.source = SimpleNamespace(id="source", text=text, digest=sha256(text.encode("utf-8")).hexdigest())
        self.request = prepare_direct_window(self.source, 0, len(text), permitted_source_ids={"source"},
                                            model="synthetic", output_cap=3000, cell_words=3)
        world_time = ["world", "", None, None, None]
        self.output = [self.request["key"],
                       [["supports", "The bell rings."], ["supports", "The lamp is lit."],
                        ["supports", "The witness denies holding a key."]],
                       [["event", "Bell", "The bell rings.", "", "00000", "current", [0], {}],
                        ["event", "Lamp", "The lamp is lit.", "", "10001", "current", [1],
                         {"links": [["after", 0, "earlier event", "order unresolved", [0, 1]]]}],
                        ["claim", "Denial", "The witness denies holding a key.", "witness", "61200",
                         "reported speech", [2], {"attrs": [["possession", "text", "key", "", "denied", "reported",
                                                                      "", "witness", world_time, [2]]]}]],
                       [[1, "edge", "related_to", "Which event comes first?", [0, 1]]], [], []]

    def decode(self, output=None, **flags):
        return decode_direct_window(self.request, self.source, canonical(output or self.output),
            permitted_source_ids=flags.get("allowed", {"source"}), status=flags.get("status", "completed"),
            output_tokens=flags.get("tokens", 300))

    def test_whole_source_and_localized_order_question_preserved(self):
        import json
        body = json.loads(self.request["input"])
        self.assertEqual("".join(cell[1] for cell in body["cells"]), self.source.text)
        packet = self.decode()
        self.assertEqual(len(packet["drafts"]), 3)
        self.assertEqual(len(packet["order_questions"]), 1)
        issue = packet["order_questions"][0]
        self.assertEqual(packet["drafts"][issue["owner"]]["local_id"], "d1")
        self.assertEqual(packet["drafts"][issue["target"]]["local_id"], "d0")
        denial = next(row for row in packet["drafts"].values() if row["local_id"] == "d2")
        self.assertEqual(denial["payload"]["attributes"][0]["polarity"], "denied")
        self.assertEqual(denial["payload"]["holder"], "witness")
        self.assertEqual(packet["status"], "provisional")
        self.assertEqual(len(packet["holds"]), 1)
        self.assertTrue(packet["requires_independent_audit"])
        self.assertEqual(packet["order_domains"], [])

    def test_unknown_order_domain_stays_provisional(self):
        unresolved = deepcopy(self.output)
        unresolved[2][1][4] = "10201"
        packet = self.decode(unresolved)
        self.assertEqual(len(packet["order_domains"]), 1)
        finding = packet["order_domains"][0]
        self.assertEqual(packet["drafts"][finding["owner"]]["local_id"], "d1")
        self.assertTrue(finding["evidence_ids"])
        self.assertEqual(packet["status"], "provisional")

    def test_malformed_and_stale_receipts_are_rejected(self):
        for options in ({"status": "incomplete"}, {"tokens": 3001}, {"allowed": {"other"}}):
            with self.assertRaises(ContractError):
                self.decode(**options)
        for mutation in (
            lambda data: data.__setitem__(0, "wrong"),
            lambda data: data[1][0].__setitem__(1, "missing quote"),
            lambda data: data[1][0].__setitem__(1, [True, 2]),
            lambda data: data[2][1][-1]["links"][0].__setitem__(1, 99),
            lambda data: data[2][1].__setitem__(4, "10101"),
            lambda data: data[2][1].__setitem__(4, "Z0000"),
            lambda data: data[2][1].__setitem__(6, []),
            lambda data: data[3][0].__setitem__(2, "invented relation"),
        ):
            changed = deepcopy(self.output)
            mutation(changed)
            with self.assertRaises(ContractError):
                self.decode(changed)
        self.source.text += " A later version."
        with self.assertRaises(ContractError):
            self.decode()
