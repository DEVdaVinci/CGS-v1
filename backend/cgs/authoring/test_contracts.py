from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4
import json

from django.test import SimpleTestCase

from .contracts import (
    ContractError, region_spans, grounded_region, grounded_synthesis,
    quote_anchors, validate_graph, validate_content, partition_synthesis, reconcile_partitions,
)
from .provider import ProviderError, completed_output


def content(title, *, kind="person"):
    return {"kind": kind, "title": title, "description": "A grounded description",
            "commitment": "asserted", "holder": "", "basis": "expressed", "confidence": "strong",
            "qualifiers": [], "classifications": [], "attributes": [],
            "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None},
            "links": [], "alternatives": [], "reason": ""}


def stream(*items):
    return BytesIO(b"".join(b"data: " + json.dumps(item).encode() + b"\n\n" for item in items))


class InterpretationContractTests(SimpleTestCase):
    def test_typed_values_keep_zero_denial_and_unknown_distinct(self):
        payload = content("Gate")
        payload.pop("kind")
        base = {"field": "capacity", "value_kind": "decimal", "value": "0", "unit": "kg",
                "polarity": "affirmed", "commitment": "reported", "qualifier": "", "holder": "Observer",
                "time": payload["time"]}
        payload["attributes"] = [base, {**base, "field": "open", "value_kind": "boolean", "value": False, "unit": ""},
                                 {**base, "field": "height", "value_kind": "unknown", "value": None, "unit": ""},
                                 {**base, "field": "access", "value_kind": "text", "value": "permitted", "unit": "", "polarity": "denied"}]
        validate_content(payload)
        payload["attributes"][2]["value"] = "0"
        with self.assertRaises(ContractError):
            validate_content(payload)

    def test_regions_cover_every_character_and_bound_overlap(self):
        text = ("x" * 180 + "\n") * 1400 + "end"
        spans = list(region_spans(text, size=1200, overlap=100))
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], len(text))
        self.assertTrue(all(0 < end - start <= 1200 for start, end in spans))
        self.assertTrue(all(previous[1] - following[0] == 100 for previous, following in zip(spans, spans[1:])))

    def test_literal_quote_locator_and_repeat(self):
        source = SimpleNamespace(id=uuid4(), text="Ada met Jo. Ada left.")
        anchors = quote_anchors(source, 0, len(source.text), "Ada", "supports")
        self.assertEqual([(a["start"], a["end"]) for a in anchors], [(0, 3), (12, 15)])
        with self.assertRaises(ContractError):
            quote_anchors(source, 0, 10, "Ada left", "supports")

    def test_unique_whitespace_locator_keeps_exact_source_quote(self):
        source = SimpleNamespace(id=uuid4(), text="Opening. Ada\tmet\n  Jo. Closing.")
        normalized = quote_anchors(source, 0, len(source.text), "Ada met Jo.", "supports")[0]
        exact = quote_anchors(source, 0, len(source.text), "Ada\tmet\n  Jo.", "supports")[0]
        self.assertEqual(normalized, exact)
        self.assertEqual(normalized["quote"], source.text[normalized["start"]:normalized["end"]])
        with self.assertRaises(ContractError):
            quote_anchors(source, 0, len(source.text), "Ada met Joe.", "supports")
        repeated = SimpleNamespace(id=uuid4(), text="Ada\tmet Jo. Ada\nmet Jo.")
        with self.assertRaises(ContractError):
            quote_anchors(repeated, 0, len(repeated.text), "Ada met Jo.", "supports")

    def test_unique_aligned_rendition_shares_support_not_locator(self):
        shared = "Before the meeting Ada climbed upstairs and looked through the window. Jo waited in the courtyard. Ada later left quietly through the back door."
        root = SimpleNamespace(id=uuid4(), text="Original opening. " + shared)
        child = SimpleNamespace(id=uuid4(), text="Other introduction. " + shared + " Ending.", parent=root, lineage_kind="rendition")
        quote = "Jo waited in the courtyard."
        original = quote_anchors(root, 0, len(root.text), quote, "supports")[0]
        rendition = quote_anchors(child, 0, len(child.text), quote, "supports")[0]
        self.assertEqual(original["support_id"], rendition["support_id"])
        self.assertNotEqual(original["id"], rendition["id"])

    def test_synthesis_requires_grounding_and_resolves_links(self):
        run = SimpleNamespace(id=uuid4())
        source = SimpleNamespace(id=uuid4(), text="Ada meets Jo. They may visit the city.")
        region = SimpleNamespace(run_id=run.id, ordinal=0, source=source, start=0, end=len(source.text))
        raw = {"readings": [
            {"key": "a", **content("Ada"), "evidence": [{"quote": "Ada", "relation": "supports"}]},
            {"key": "b", **content("Jo"), "evidence": [{"quote": "Jo", "relation": "supports"}]},
        ], "coverage": "checked", "unresolved": [], "limits": []}
        readings = grounded_region(region, json.dumps(raw))["readings"]
        a, b = readings
        def proposal(key, reading):
            return {"key": key, **content(reading["title"]), "evidence_ids": [reading["evidence"][0]["id"]],
                    "reading_ids": [reading["key"]], "operation": "create", "target": "", "group": "", "requires": []}
        left, right = proposal("a", a), proposal("b", b)
        left["links"] = [{"relation": "related_to", "target": "b", "role": "", "qualifier": ""}]
        result = {"records": [left, right], "feedback": [], "limitations": [], "unresolved": []}
        proposals, _ = grounded_synthesis(run, json.dumps(result), readings, [])
        self.assertEqual(proposals[0]["payload"]["links"][0]["target"], proposals[1]["record_id"])
        self.assertEqual(proposals[0]["dependencies"], [proposals[1]["record_id"]])
        left["evidence_ids"] = []
        inherited, _ = grounded_synthesis(run, json.dumps(result), readings, [])
        self.assertEqual(inherited[0]["evidence"], a["evidence"])
        left["evidence_ids"] = [a["evidence"][0]["id"]]
        left["reading_ids"] = [a["key"], b["key"]]
        with self.assertRaises(ContractError):
            grounded_synthesis(run, json.dumps(result), readings, [])
        left["reading_ids"] = [a["key"]]
        left["evidence_ids"] = [b["evidence"][0]["id"]]
        with self.assertRaises(ContractError):
            grounded_synthesis(run, json.dumps(result), readings, [])

    def test_unmapped_reading_is_retained(self):
        run = SimpleNamespace(id=uuid4())
        reading = {"key": str(uuid4()), **content("Unknown", kind="question"),
                   "evidence": [{"id": "one", "source_id": "source"}]}
        result = {"records": [], "feedback": [], "limitations": [], "unresolved": []}
        proposals, report = grounded_synthesis(run, json.dumps(result), [reading], [])
        self.assertEqual(report["unmapped_readings"], [reading["key"]])
        self.assertEqual(proposals[0]["kind"], "question")

    def test_order_and_containment_are_checked_after_combining(self):
        a, b = str(uuid4()), str(uuid4())
        left, right = content("A", kind="scene"), content("B", kind="scene")
        left.pop("kind"); right.pop("kind")
        left["links"] = [{"relation": "before", "target": b, "role": "", "qualifier": ""}]
        right["links"] = [{"relation": "before", "target": a, "role": "", "qualifier": ""}]
        with self.assertRaisesRegex(ContractError, "cyclic_draft_order_or_containment"):
            validate_graph({a: ("scene", left), b: ("scene", right)})
        right["links"] = [{"relation": "mentions", "target": a, "role": "", "qualifier": ""}]
        validate_graph({a: ("scene", left), b: ("scene", right)})

    def test_partition_reconciliation_does_not_merge_distinct_occurrences(self):
        def raw(key, evidence_id):
            return {"records": [{"key": key, **content("Visit", kind="event"), "evidence_ids": [evidence_id],
                                  "reading_ids": ["reading-" + evidence_id], "group": "", "requires": [],
                                  "operation": "create", "target": ""}],
                    "feedback": [], "unresolved": [], "limitations": []}
        parts = [partition_synthesis(raw("visit", "one"), 5), partition_synthesis(raw("visit", "two"), 6)]
        resolution = {"identity_merges": [{"from": "5:visit", "to": "6:visit", "reason": "similar title"}],
                      "additional_links": [], "feedback": [], "unresolved": [], "limitations": []}
        result = reconcile_partitions(parts, resolution)
        self.assertEqual(len(result["records"]), 2)


class StreamContractTests(SimpleTestCase):
    def test_completed_response_uses_terminal_content(self):
        output = {"type": "response.completed", "response": {"status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": '{"ok":true}'}]}
        ], "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}}}
        self.assertEqual(completed_output(stream({"type": "response.output_text.delta", "delta": "partial"}, output)),
                         ('{"ok":true}', {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}))

    def test_partial_stream_is_not_a_result(self):
        with self.assertRaisesRegex(ProviderError, "interrupted_provider_stream"):
            completed_output(stream({"type": "response.output_text.delta", "delta": '{"ok":true}'}))
        with self.assertRaisesRegex(ProviderError, "subscription_sharing_usage_limit_exceeded"):
            completed_output(stream({"type": "response.output_text.delta", "delta": "partial"},
                                    {"type": "response.failed", "response": {"error": {
                                        "code": "subscription_sharing_usage_limit_exceeded"}}}))
