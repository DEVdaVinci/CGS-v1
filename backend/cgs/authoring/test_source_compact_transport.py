import json
from copy import deepcopy
from types import SimpleNamespace
import unittest
from uuid import uuid4

from .compact_output import expand_reading
from .contracts import ContractError, canonical, grounded_region
from .source_compact_transport import (
    SourceExtent, decode_response, encode_response, prepare_request,
)


class SourceCompactTransportTests(unittest.TestCase):
    def setUp(self):
        self.text = "Outside. The device was switched off.\r\nThe operator waited. Outside."
        self.extent = SourceExtent.from_source("source", self.text, 9, len(self.text) - 9)
        self.request = prepare_request(self.extent, context_basis="frozen-extract-v5")
        self.quote = "The device was switched off.\r\nThe operator waited."
        self.span = (9, 9 + len(self.quote), "supports")
        self.reading = expand_reading({
            "key": "r1", "kind": "event", "title": "Stopped device", "description": "Operator waited after stopping.",
            "commitment": "tentative", "holder": "Witness", "basis": "contextual", "confidence": "mixed",
            "qualifiers": ["Only the indicated interval."], "classifications": ["example"],
            "attributes": [
                {"field": "fuel", "value_kind": "decimal", "value": "-0.50", "unit": "kg", "holder": "Witness",
                 "commitment": "reported", "polarity": "denied", "qualifier": "Signed estimate.",
                 "time": {"domain": "presentation", "description": "Earlier", "lower": -1, "upper": 0, "exact": -1}},
                {"field": "running", "value_kind": "boolean", "value": False, "unit": "", "holder": "Operator",
                 "commitment": "asserted", "polarity": "affirmed", "qualifier": "At this beat.",
                 "time": {"domain": "world", "description": "Start", "lower": 0, "upper": 0, "exact": 0}},
                {"field": "count", "value_kind": "decimal", "value": "0", "unit": "", "holder": "",
                 "commitment": "asserted", "polarity": "affirmed", "qualifier": "",
                 "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None}},
                {"field": "cause", "value_kind": "unknown", "value": None, "unit": "", "holder": "Witness",
                 "commitment": "open", "polarity": "unknown", "qualifier": "Unsettled.",
                 "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None}},
            ],
            "time": {"domain": "world", "description": "Start", "lower": 0, "upper": 1, "exact": 0},
            "links": [{"relation": "after", "target": "r2", "role": "world sequence", "qualifier": "Possible."}],
            "alternatives": ["An earlier reading remains possible."], "reason": "Source wording is approximate.",
            "evidence": [{"quote": self.quote, "relation": "supports"}],
        })
        self.second = expand_reading({"key": "r2", "kind": "event", "title": "Device stopped",
                                      "description": "The switch was turned off.", "commitment": "asserted",
                                      "evidence": [{"quote": "switched off", "relation": "qualifies"}]})
        offset = self.text.index("switched off")
        self.spans = {"r1": (self.span,), "r2": ((offset, offset + len("switched off"), "qualifies"),)}
        self.output = {"readings": [self.reading, self.second], "coverage": "partial", "limits": ["One open issue."],
                       "unresolved": ["Cause remains open."]}

    def decode(self, raw, request=None, extent=None, basis=None, ids=()):
        return decode_response(request or self.request, raw, current_extent=extent or self.extent,
                               current_context_basis=basis or self.request.context_basis, current_known_ids=ids)

    def wire(self):
        return encode_response(self.request, self.output, self.spans)

    def test_roundtrip_every_semantic_field_and_grounding(self):
        wire = self.wire()
        result = self.decode(wire)
        self.assertEqual(result.output, self.output)
        self.assertEqual(result.spans, self.spans)
        self.assertEqual(result.output["readings"][0]["attributes"][0]["value"], "-0.50")
        self.assertIs(result.output["readings"][0]["attributes"][1]["value"], False)
        self.assertEqual(result.output["readings"][0]["attributes"][2]["value"], "0")
        self.assertIsNone(result.output["readings"][0]["attributes"][3]["value"])
        self.assertEqual(result.output["readings"][0]["time"]["exact"], 0)
        source = SimpleNamespace(id="source", text=self.text)
        region = SimpleNamespace(source=source, run_id=uuid4(), ordinal=3, start=self.extent.start, end=self.extent.end)
        ordinary = grounded_region(region, result.ordinary_grounding_input(self.extent))
        self.assertEqual([(e["start"], e["end"], e["relation"]) for e in ordinary["readings"][0]["evidence"]],
                         list(self.spans["r1"]))
        self.assertEqual(ordinary["readings"][0]["links"][0]["target"], ordinary["readings"][1]["key"])
        self.assertEqual(json.loads(wire)["readings"][1][-1], [])

    def test_cells_are_exact_including_whitespace_and_unicode(self):
        text = " \t" + "é中  \r\n" * 19 + "last  "
        extent = SourceExtent.from_source("one", text, 0, len(text))
        self.assertEqual("".join(cell[1] for cell in extent.cells()), text)
        self.assertGreater(len(extent.cells()), 1)
        white = SourceExtent.from_source("white", " \r\n", 0, 3)
        self.assertEqual(white.cells(), [[0, " \r\n"]])

    def test_repeated_quote_requires_exact_label_and_legacy_grounding_holds(self):
        text = "echo " + "one " * 16 + "echo tail"
        extent = SourceExtent.from_source("repeat", text, 0, len(text))
        start = text.rindex("echo")
        request = prepare_request(extent, context_basis="repeat")
        value = {"readings": [expand_reading({"key": "x", "kind": "event", "title": "Echo", "description": "One echo.",
                                             "commitment": "tentative", "evidence": [{"quote": "echo", "relation": "supports"}]})],
                 "coverage": "checked", "unresolved": [], "limits": []}
        spans = {"x": ((start, start + 4, "supports"),)}
        result = self.decode(encode_response(request, value, spans), request, extent, "repeat")
        self.assertEqual(result.spans, spans)
        self.assertEqual(result.output, value)
        with self.assertRaises(ContractError):
            result.ordinary_grounding_input(extent)
        with self.assertRaises(ContractError):
            extent.resolve("echo")
        with self.assertRaises(ContractError):
            extent.resolve([0, "one"])
        same = SourceExtent.from_source("overlap", "aaaa", 0, 4)
        with self.assertRaises(ContractError):
            same.resolve("aa")
        with self.assertRaises(ContractError):
            same.resolve([0, "aa"])
        self.assertEqual(same.resolve("aaaa"), (0, 4))

    def test_boundary_spans_reject_wrong_cells_fragments_and_crossed_order(self):
        text = "first " + "middle " * 16 + "last final."
        extent = SourceExtent.from_source("s", text, 0, len(text))
        self.assertEqual(extent.resolve([0, "first", 1, "final."]), (0, len(text)))
        self.assertEqual(extent.resolve(extent.encode(0, len(text))), (0, len(text)))
        for bad in ([1, "first"], [0, "middle", 1, "last"], [1, "last", 0, "first"],
                    [0, "first", 1, "missing"], [True, "first"], [0, "", 1, "last"],
                    [0, "first", 0, "fir"], [0, "first", 5, "last"]):
            with self.subTest(bad=bad), self.assertRaises(ContractError):
                extent.resolve(bad)

    def test_stale_source_context_and_request_key_rejected(self):
        wire = self.wire()
        for extent, basis in (
            (SourceExtent.from_source("different", self.text, self.extent.start, self.extent.end), None),
            (SourceExtent.from_source("source", self.text.replace("Outside.", "Changed."), self.extent.start, self.extent.end), None),
            (self.extent, "changed-basis"),
        ):
            with self.assertRaises(ContractError):
                self.decode(wire, extent=extent, basis=basis)
        mutated = json.loads(wire)
        mutated["key"] = "wrong"
        with self.assertRaises(ContractError):
            self.decode(canonical(mutated))

    def test_closed_wire_schema_and_nested_semantics(self):
        valid = json.loads(self.wire())
        for edit in (
            lambda doc: doc.update(extra=True),
            lambda doc: doc["readings"][0].append("extra"),
            lambda doc: doc["readings"][0][-1].append([10, "unknown"]),
            lambda doc: doc["readings"][0][-1].append([True, "boolean-index"]),
            lambda doc: doc["readings"][0][-1].append([0, "duplicate"]),
            lambda doc: doc["readings"][0].__setitem__(1, "unknown_kind"),
            lambda doc: doc["readings"][0].__setitem__(5, []),
            lambda doc: doc["readings"][0][5][0].__setitem__(0, "changed_relation"),
            lambda doc: next(row for row in doc["readings"][0][-1] if row[0] == 5)[1][1].__setitem__(2, "false"),
            lambda doc: next(row for row in doc["readings"][0][-1] if row[0] == 5)[1][0].pop(),
            lambda doc: next(row for row in doc["readings"][0][-1] if row[0] == 7)[1][0].__setitem__(1, "invented"),
            lambda doc: doc["readings"][1].__setitem__(0, "r1"),
            lambda doc: doc["readings"][0][5].append(deepcopy(doc["readings"][0][5][0])),
        ):
            altered = deepcopy(valid)
            edit(altered)
            with self.subTest(altered=altered), self.assertRaises(ContractError):
                self.decode(canonical(altered))
        wire = self.wire()
        with self.assertRaises(ContractError):
            self.decode(wire[:-1] + ',"key":"duplicate"}')
        with self.assertRaises(ContractError):
            self.decode(wire[:-2])

    def test_external_link_targets_explicitly_pinned_and_invalid_spans_rejected(self):
        output = deepcopy(self.output)
        output["readings"][0]["links"][0]["target"] = "known"
        with self.assertRaises(ContractError):
            encode_response(self.request, output, self.spans)
        request = prepare_request(self.extent, context_basis="external", known_ids=["known"])
        wire = encode_response(request, output, self.spans)
        self.assertEqual(self.decode(wire, request, basis="external", ids=["known"]).output, output)
        with self.assertRaises(ContractError):
            self.decode(wire, request, basis="external")
        spans = deepcopy(self.spans)
        spans["r1"] = ((1, self.span[1], "supports"),)
        with self.assertRaises(ContractError):
            encode_response(self.request, self.output, spans)
