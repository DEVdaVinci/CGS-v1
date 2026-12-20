"""Synthetic direct-window staging tests. No provider, database or owner data."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest import TestCase

from .contracts import ContractError
from .direct_staging import stage_direct_window, verify_staged_window


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def fixture():
    passage = "A speaker denies owning the key. Perhaps somebody else owns it."
    source = SimpleNamespace(id="source", text=passage + " " + passage)
    source.digest = digest(source.text)
    time = {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None}
    attribute = {"field": "ownership", "value_kind": "text", "value": "key", "unit": "",
                 "polarity": "denied", "commitment": "reported", "qualifier": "speaker denies",
                 "holder": "unidentified speaker", "time": time}
    first, second = passage.split(" Perhaps ")
    second = "Perhaps " + second
    evidence = {key: {"start": start, "end": start + len(quote), "quote": quote,
                      "relation": relation, "quote_digest": digest(quote)}
                for key, start, quote, relation in
                [("e1", 0, first, "supports"), ("e2", len(first) + 1, second, "qualifies")]}
    payload = {"title": "Reported ownership denial", "description": first,
               "commitment": "reported", "holder": "unidentified speaker",
               "qualifiers": ["reported speech"], "attributes": [attribute],
               "links": [{"relation": "qualifies", "target": "d2", "role": "", "qualifier": "uncertain"}]}
    d1 = {"kind": "claim", "payload": payload, "polarity": "denied", "frame": "reported speech",
          "evidence_ids": ["e1", "e2"],
          "field_evidence": {path: ["e2"] if path == "payload.links.0" else ["e1"] for path in
                             ("kind", "polarity", "frame", "payload.title", "payload.description",
                              "payload.commitment", "payload.holder", "payload.qualifiers.0",
                              "payload.attributes.0", "payload.links.0")}}
    d2 = {"kind": "question", "payload": {"title": "Other owner?", "description": second,
                                         "commitment": "open"},
          "frame": "hypothesis", "polarity": "unknown", "evidence_ids": ["e2"],
          "field_evidence": {path: ["e2"] for path in
                             ("kind", "frame", "polarity", "payload.title", "payload.description",
                              "payload.commitment")}}
    observation = {"owner": "d2", "category": "identity", "relation": "holder",
                   "reason": "Other owner unidentified", "evidence_ids": ["e2"]}
    result = {"source_id": source.id, "source_digest": source.digest, "window": [0, len(passage)],
              "status": "complete", "drafts": {"d1": d1, "d2": d2}, "evidence": evidence,
              "open": [deepcopy(observation)],
              "residual": [{**deepcopy(observation), "owner": ""}],
              "holds": [deepcopy(observation)]}
    return source, result


class DirectStagingTests(TestCase):
    def test_terminal_usage_and_uncovered_source_are_retained(self):
        source, response = fixture()
        for status, tokens, cap in (("incomplete", 100, 200), ("completed", 201, 200),
                                    ("completed", True, 200), ("completed", 100, 0)):
            with self.assertRaisesRegex(ContractError, "direct_incomplete_receipt"):
                stage_direct_window(source, *response["window"], response, receipt_status=status,
                                    output_tokens=tokens, output_cap=cap)
        evidence = response["evidence"]["e2"]
        evidence["end"] -= 6
        evidence["quote"] = source.text[evidence["start"]:evidence["end"]]
        evidence["quote_digest"] = digest(evidence["quote"])
        staged = self.stage(source, response)
        self.assertEqual(staged["uncovered_ranges"], [[evidence["end"], response["window"][1]]])
        self.assertTrue(staged["requires_independent_audit"])

    def stage(self, source, response):
        return stage_direct_window(source, *response["window"], response, receipt_status="completed", output_tokens=100, output_cap=200)

    def test_preserves_exact_evidence_links_qualifications_and_uncertainty(self):
        source, response = fixture()
        original = deepcopy(response)
        staged = self.stage(source, response)
        self.assertEqual(response, original)
        self.assertEqual(staged["status"], "provisional")
        self.assertTrue(staged["requires_independent_audit"])
        self.assertEqual(staged["packet_digest"], verify_staged_window(staged, source))
        self.assertEqual(staged, self.stage(source, deepcopy(response)))
        d1, d2 = staged["drafts"].values()
        self.assertEqual(d1["polarity"], "denied")
        self.assertEqual(d1["frame"], "reported speech")
        self.assertEqual(d1["payload"]["holder"], "unidentified speaker")
        self.assertEqual(d1["payload"]["attributes"], response["drafts"]["d1"]["payload"]["attributes"])
        self.assertEqual(d1["payload"]["qualifiers"], ["reported speech"])
        self.assertEqual(d1["payload"]["links"][0]["target"], d2["id"])
        self.assertEqual(d2["payload"]["commitment"], "open")
        self.assertEqual(staged["open"][0]["owner"], d2["id"])
        self.assertEqual(staged["residual"][0]["owner"], "")
        self.assertEqual(staged["holds"][0]["reason"], response["holds"][0]["reason"])
        for row in staged["evidence"].values():
            self.assertEqual(source.text[row["start"]:row["end"]], row["quote"])
            self.assertEqual(digest(row["quote"]), row["quote_digest"])
        refs = d1["field_evidence"]["payload.links.0"]
        self.assertEqual([staged["evidence"][key]["relation"] for key in refs], ["qualifies"])
        staged["drafts"][d1["id"]]["payload"]["description"] = "changed"
        self.assertEqual(response, original)
        with self.assertRaisesRegex(ContractError, "direct_staged_packet_changed"):
            verify_staged_window(staged, source)

    def test_repeated_local_ids_in_distinct_windows_do_not_merge(self):
        source, response = fixture()
        first_packet = self.stage(source, response)
        shift = response["window"][1] + 1
        response["window"] = [shift, len(source.text)]
        for row in response["evidence"].values():
            row["start"] += shift
            row["end"] += shift
        second_packet = self.stage(source, response)
        self.assertFalse(first_packet["drafts"].keys() & second_packet["drafts"].keys())
        self.assertFalse(first_packet["evidence"].keys() & second_packet["evidence"].keys())
        self.assertEqual({row["local_id"] for row in second_packet["drafts"].values()}, {"d1", "d2"})

    def test_stale_source_and_bad_quote_fail_closed(self):
        source, response = fixture()
        staged = self.stage(source, response)
        source.text += " Correction."
        with self.assertRaisesRegex(ContractError, "direct_stale_source"):
            self.stage(source, response)
        source.digest = digest(source.text)
        with self.assertRaisesRegex(ContractError, "direct_stale_response"):
            self.stage(source, response)
        with self.assertRaisesRegex(ContractError, "direct_stale_source"):
            verify_staged_window(staged, source)
        response["source_digest"] = source.digest
        response["evidence"]["e1"]["end"] -= 1
        with self.assertRaisesRegex(ContractError, "direct_invalid_anchor"):
            self.stage(source, response)

    def test_missing_references_and_duplicate_keys_fail_closed(self):
        for mutation, error in (
            (lambda row: row["drafts"]["d1"]["field_evidence"].pop("payload.links.0"), "direct_unaccounted_field"),
            (lambda row: row["drafts"]["d1"]["evidence_ids"].remove("e2"), "direct_field_evidence_outside_draft"),
            (lambda row: row["evidence"].pop("e1"), "direct_unknown_evidence"),
            (lambda row: row["open"][0].update(owner="missing"), "direct_unknown_observation_owner"),
            (lambda row: row["drafts"]["d1"]["payload"]["links"][0].update(target="missing"), "direct_unknown_link_target"),
            (lambda row: row["evidence"].update(duplicate=deepcopy(row["evidence"]["e1"])), "direct_duplicate_anchor"),
        ):
            with self.subTest(error=error):
                source, response = fixture()
                mutation(response)
                with self.assertRaisesRegex(ContractError, error):
                    self.stage(source, response)
        source, response = fixture()
        raw = json.dumps(response)
        raw = raw.replace('"d1":', '"d1":{}, "d1":', 1)
        with self.assertRaisesRegex(ContractError, "direct_duplicate_identity_or_field"):
            stage_direct_window(source, *response["window"], raw, receipt_status="completed", output_tokens=100, output_cap=200)

    def test_incompatible_time_domains_and_bad_narrative_link_fail_closed(self):
        source, response = fixture()
        for key, domain in [("d1", "world"), ("d2", "presentation")]:
            row = response["drafts"][key]
            row["payload"]["time"] = {"domain": domain, "description": "", "lower": None,
                                      "upper": None, "exact": None}
            row["field_evidence"]["payload.time"] = row["evidence_ids"]
        response["drafts"]["d1"]["payload"]["links"][0]["relation"] = "before"
        with self.assertRaisesRegex(ContractError, "incompatible_order_domains"):
            self.stage(source, response)
        response["drafts"]["d1"]["payload"]["links"][0]["relation"] = "reveals"
        with self.assertRaisesRegex(ContractError, "invalid_narrative_link"):
            self.stage(source, response)

    def test_incomplete_and_unaccounted_response_fail_closed(self):
        source, response = fixture()
        response["status"] = "partial"
        with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
            self.stage(source, response)
        response["status"] = "complete"
        response["drafts"] = {}
        response["residual"] = []
        with self.assertRaisesRegex(ContractError, "direct_unaccounted_window"):
            self.stage(source, response)
        with self.assertRaisesRegex(ContractError, "direct_invalid_json"):
            stage_direct_window(source, *response["window"], '{"status":', receipt_status="completed", output_tokens=100, output_cap=200)
