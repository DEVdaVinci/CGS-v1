import json
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
import unittest
from uuid import uuid4

from .compact_output import expand_reading
from .contracts import ContractError, canonical, grounded_region
from .source_compact_transport import (
    INSTRUCTIONS, INSTRUCTIONS_V2, SCHEMA, SCHEMA_V2, VERSION, VERSION_V2,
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

    def decode(self, raw, request=None, extent=None, basis=None, ids=(), protocol=1):
        return decode_response(request or self.request, raw, current_extent=extent or self.extent,
                               current_context_basis=basis or self.request.context_basis, current_known_ids=ids,
                               current_protocol=protocol)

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

    def test_v1_exact_pinned_schema_instructions_and_request_key_are_unchanged(self):
        extent = SourceExtent.from_source("source", "before Alpha beta gamma after", 7, 23)
        request = prepare_request(extent, context_basis="fixture-v1", known_ids=("external",))
        self.assertEqual(request, prepare_request(extent, context_basis="fixture-v1", known_ids=("external",), protocol=1))
        self.assertEqual(request.key, "aa5f23812a621a9b2c3f75823e3fab501ee6ae33d85f8b8dd9549673967adc72")
        self.assertEqual(json.loads(request.input)["schema"], VERSION)
        self.assertEqual(sha256(canonical(SCHEMA).encode()).hexdigest(),
                         "c6f40e63d070334c2d86fe41fb948266636244b9b36d23d4caa7814291be422c")
        self.assertEqual(sha256(INSTRUCTIONS.encode()).hexdigest(),
                         "1a137e90797f87a542e5a18784a008c002f1c9f0f5e345f5360b53aa02d8ebb7")
        self.assertNotEqual(INSTRUCTIONS_V2, INSTRUCTIONS)
        self.assertNotEqual(SCHEMA_V2, SCHEMA)
        self.assertNotIn("exactStartFragment", INSTRUCTIONS_V2)

    def test_v2_roundtrip_full_literal_and_cross_cell_quote_preserves_nested_fields(self):
        request = prepare_request(self.extent, context_basis=self.request.context_basis, protocol=2)
        self.assertEqual(json.loads(request.input)["schema"], VERSION_V2)
        self.assertNotEqual(request.key, self.request.key)
        wire = encode_response(request, self.output, self.spans)
        result = self.decode(wire, request=request, protocol=2)
        self.assertEqual(result.output, self.output)
        self.assertEqual(result.spans, self.spans)
        for row in json.loads(wire)["readings"]:
            for _, locator in row[5]:
                self.assertTrue(type(locator) is str or len(locator) == 2)
        self.assertEqual(result.ordinary_grounding_input(self.extent), canonical(self.output))

    def test_v2_recovers_only_unique_missing_reading_array_delimiters(self):
        request = prepare_request(self.extent, context_basis=self.request.context_basis, protocol=2)
        value = json.loads(encode_response(request, self.output, self.spans))
        rows = [canonical(row) for row in value.pop("readings")]
        # Missing closure of the links optional pair before the alternatives
        # pair, as opposed to missing or changed source content.
        links = canonical(next(pair for pair in json.loads(rows[0])[-1] if pair[0] == 7))
        self.assertTrue(links.endswith(']]]'))
        broken = rows[0].replace(links, links[:-1], 1)
        self.assertNotEqual(broken, rows[0])
        envelope = canonical(value)
        raw = envelope[:-1] + ',\n"readings": [\n' + broken + ',\n' + rows[1] + '\n]\n}'
        with self.assertRaises(ContractError):
            self.decode(raw, request=request, protocol=2)
        recovered = decode_response(request, raw, current_extent=self.extent,
            current_context_basis=request.context_basis, current_protocol=2, recover_delimiters=True)
        self.assertEqual(recovered.output, self.output)
        self.assertEqual(recovered.spans, self.spans)
        self.assertEqual(recovered.syntax_recovery['original'], raw)
        self.assertEqual(len(recovered.syntax_recovery['inserted_closing_array_offsets']), 1)
        # Neither a missing comma nor a truncated envelope can be repaired.
        for invalid in (raw[:-1], raw.replace('"readings": [', '"readings" [', 1), raw.replace(broken, broken[:-2], 1)):
            with self.assertRaises(ContractError):
                decode_response(request, invalid, current_extent=self.extent,
                    current_context_basis=request.context_basis, current_protocol=2, recover_delimiters=True)

    def test_v2_locator_recovery_corrects_unique_exact_quote_and_holds_unverified_reading(self):
        text = "Bell rang. " + "word " * 20 + "The device stopped. Bell rang."
        extent = SourceExtent.from_source("source", text, 0, len(text))
        request = prepare_request(extent, context_basis="fixture", protocol=2)
        first, second = deepcopy(self.reading), deepcopy(self.second)
        first['evidence'] = [{"quote": "The device stopped.", "relation": "supports"}]
        second['evidence'] = [{"quote": "Bell rang.", "relation": "supports"}]
        a = text.index(first['evidence'][0]['quote'])
        b = text.rfind(second['evidence'][0]['quote'])
        output = {**self.output, "coverage": "checked", "readings": [first, second]}
        wire = json.loads(encode_response(request, output, {
            'r1': ((a, a + 19, 'supports'),), 'r2': ((b, b + 10, 'supports'),)}))
        wire['readings'][0][5][0][1] = [0, "The device stopped."]
        wire['readings'][1][5][0][1] = "Bell rang."
        raw = canonical(wire)
        with self.assertRaises(ContractError):
            self.decode(raw, request=request, extent=extent, basis="fixture", protocol=2)
        recovered = decode_response(request, raw, current_extent=extent, current_context_basis="fixture",
            current_protocol=2, recover_locators=True)
        self.assertEqual(recovered.spans, {'r1': ((a, a + 19, 'supports'),)})
        self.assertEqual(recovered.output['coverage'], 'partial')
        self.assertEqual([row['key'] for row in recovered.output['readings']], ['r1'])
        self.assertEqual(recovered.output['readings'][0]['links'], [])
        self.assertEqual(set(recovered.locator_recovery['held']), {'r2'})
        self.assertEqual(set(recovered.locator_recovery['corrected']), {'r1'})
        self.assertEqual(len(recovered.locator_recovery['removed_links']), 1)
        self.assertIn('held for recovery', recovered.output['unresolved'][-1])
        self.assertEqual(recovered.locator_recovery['original'], raw)
        # A quote that differs in case is still unverified; no fuzzy correction.
        wire['readings'][0][5][0][1] = "the device stopped."
        with self.assertRaisesRegex(ContractError, "source_compact_unverified_readings"):
            decode_response(request, canonical(wire), current_extent=extent, current_context_basis="fixture",
                current_protocol=2, recover_locators=True)

    def test_v2_recovers_nested_optional_pair_and_holds_only_unknown_relation(self):
        request = prepare_request(self.extent, context_basis=self.request.context_basis, protocol=2)
        wire = json.loads(encode_response(request, self.output, self.spans))
        first, second = wire["readings"]
        first_options = first[-1]
        links = next(pair for pair in first_options if pair[0] == 7)
        alternatives = next(pair for pair in first_options if pair[0] == 8)
        links.append(alternatives)
        first_options.remove(alternatives)
        second[-1].append([7, [["associated_with_placeholder", "r1", "Unclear relationship", "Open."]]])
        raw = canonical(wire)
        with self.assertRaises(ContractError):
            self.decode(raw, request=request, protocol=2)
        recovered = decode_response(request, raw, current_extent=self.extent,
            current_context_basis=request.context_basis, current_protocol=2, recover_structure=True)
        self.assertEqual(recovered.spans, self.spans)
        self.assertEqual(recovered.output["readings"][0], self.reading)
        self.assertEqual(recovered.output["readings"][1]["links"], [])
        self.assertEqual(recovered.output["readings"][1]["title"], self.second["title"])
        self.assertEqual(recovered.output["coverage"], "partial")
        self.assertEqual(len(recovered.structure_recovery["split_optional_pairs"]), 1)
        held = recovered.structure_recovery["held_links"]
        self.assertEqual(held[0]["link"]["relation"], "associated_with_placeholder")
        self.assertEqual(held[0]["link"]["target"], "r1")
        self.assertEqual(recovered.structure_recovery["original"], raw)
        self.assertIn("unrecognized type", recovered.output["readings"][1]["qualifiers"][-1])
        self.assertIn("no substitute relation", recovered.output["unresolved"][-1])
        # Unsupported targets and unknown optional pair shapes remain rejected.
        wire["readings"][1][-1][-1][1][0][1] = "unknown"
        with self.assertRaises(ContractError):
            decode_response(request, canonical(wire), current_extent=self.extent,
                current_context_basis=request.context_basis, current_protocol=2, recover_structure=True)

        text = "The " + "word " * 14 + "The important complete phrase."
        extent = SourceExtent.from_source("cross", text, 0, len(text))
        start = text.rindex("The ")
        quote = text[start:]
        self.assertEqual(extent.resolve([0, quote], protocol=2), (start, len(text)))
        self.assertEqual(extent.resolve(quote, protocol=2), (start, len(text)))
        with self.assertRaises(ContractError):
            extent.resolve([0, "The "], protocol=2)
        with self.assertRaises(ContractError):
            extent.resolve([0, "The ", 1, "phrase."], protocol=2)

    def test_v2_repeated_between_cells_is_selected_exactly_but_repeated_in_cell_holds(self):
        text = "echo " + "one " * 16 + "echo tail"
        extent = SourceExtent.from_source("repeat", text, 0, len(text))
        start = text.rindex("echo")
        req = prepare_request(extent, context_basis="repeat", protocol=2)
        row = expand_reading({"key": "x", "kind": "event", "title": "Echo", "description": "One echo.",
                              "commitment": "tentative", "evidence": [{"quote": "echo", "relation": "supports"}]})
        output = {"readings": [row], "coverage": "checked", "unresolved": [], "limits": []}
        spans = {"x": ((start, start + 4, "supports"),)}
        wire = encode_response(req, output, spans)
        decoded = self.decode(wire, req, extent, "repeat", protocol=2)
        self.assertEqual(decoded.spans, spans)
        source = SimpleNamespace(id="repeat", text=text)
        region = SimpleNamespace(source=source, run_id=uuid4(), ordinal=0, start=0, end=len(text))
        persisted = grounded_region(region, canonical(decoded.output), exact_spans=decoded.spans)
        self.assertEqual([(e["start"], e["end"]) for e in persisted["readings"][0]["evidence"]], [(start, start + 4)])
        value = json.loads(wire)
        value["readings"][0][5][0][1] = "echo"
        with self.assertRaises(ContractError):
            self.decode(canonical(value), req, extent, "repeat", protocol=2)
        value["readings"][0][5][0][1] = [0, "one"]
        with self.assertRaises(ContractError):
            self.decode(canonical(value), req, extent, "repeat", protocol=2)
        duplicate = SourceExtent.from_source("same", "aaaa", 0, 4)
        with self.assertRaises(ContractError):
            duplicate.encode(0, 2, protocol=2)

    def test_v2_rejects_boundary_wire_and_cross_protocol_or_stale_basis(self):
        request = prepare_request(self.extent, context_basis=self.request.context_basis, protocol=2)
        wire = encode_response(request, self.output, self.spans)
        for version in (True, 0, 3):
            with self.assertRaises(ContractError):
                prepare_request(self.extent, context_basis=self.request.context_basis, protocol=version)
        with self.assertRaises(ContractError):
            self.decode(wire, request=request)
        with self.assertRaises(ContractError):
            self.decode(wire, request=request, basis="new-context", protocol=2)
        with self.assertRaises(ContractError):
            self.decode(self.wire(), request=request, protocol=2)
        mutated = json.loads(wire)
        mutated["readings"][0][5][0][1] = [0, "The device", 0, "operator waited."]
        with self.assertRaises(ContractError):
            self.decode(canonical(mutated), request=request, protocol=2)
        mutated["key"] = self.request.key
        self.assertEqual(self.decode(canonical(mutated)).spans["r1"], (self.span,))
