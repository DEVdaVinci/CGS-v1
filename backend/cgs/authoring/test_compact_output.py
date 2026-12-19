from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from uuid import uuid4

from .compact_output import (
    compact_content_schema, compact_reading, compact_record, expand_reading, expand_record,
)
from .contracts import (
    ContractError, READING, READING_FIELDS, SYNTH_FIELDS, SYNTH_RECORD, content_from, validate,
    ambiguous_attribute_polarity, grounded_region, grounded_synthesis,
)


COMPACT_READING = compact_content_schema(READING_FIELDS)
COMPACT_RECORD = compact_content_schema(SYNTH_FIELDS)


def reading(**changes):
    return {"key": "R1", "kind": "event", "title": "A documented event",
            "description": "A source describes the event.", "commitment": "asserted",
            "evidence": [{"quote": "The device was switched off.", "relation": "supports"}], **changes}


def record(**changes):
    return {**{key: value for key, value in reading().items() if key != "evidence"},
            "operation": "create", "reading_ids": ["R1"], **changes}


def attribute(**changes):
    return {"field": "fuel", "value_kind": "decimal", "value": "0", "unit": "kg",
            "polarity": "affirmed", "commitment": "asserted", "qualifier": "",
            "holder": "", "time": {"domain": "world", "description": "Start",
                                    "lower": 0, "upper": 0, "exact": 0}, **changes}


class CompactOutputTests(unittest.TestCase):
    def test_minimal_reading_and_record_expand_to_normal_contract(self):
        for compact, original, row, expand, essential in (
            (COMPACT_READING, READING, reading(), expand_reading,
             {"key", "kind", "title", "description", "commitment", "evidence"}),
            (COMPACT_RECORD, SYNTH_RECORD, record(), expand_record,
             {"key", "kind", "title", "description", "commitment", "operation", "reading_ids"}),
        ):
            self.assertEqual(set(compact["required"]), essential)
            validate(compact, row)
            expanded = expand(row)
            validate(original, expanded)
            payload = content_from(expanded)
            self.assertEqual(payload["holder"], "")
            self.assertEqual(payload["basis"], "unknown")
            self.assertEqual(payload["confidence"], "unknown")
            self.assertEqual(payload["time"],
                             {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None})
            for key in ("qualifiers", "classifications", "attributes", "links", "alternatives"):
                self.assertEqual(payload[key], [])
            if "operation" in row:
                self.assertEqual(expanded["target"], "")
                self.assertEqual(expanded["group"], "")
                self.assertEqual(expanded["canonical_ref"], "")
                self.assertEqual(expanded["evidence_ids"], [])
                self.assertEqual(expanded["requires"], [])

    def test_required_and_grounding_fields_cannot_be_omitted_or_empty(self):
        for schema, factory in ((COMPACT_READING, reading), (COMPACT_RECORD, record)):
            for key in schema["required"]:
                with self.subTest(field=key), self.assertRaisesRegex(ContractError, "invalid_structured_output"):
                    validate(schema, {k: v for k, v in factory().items() if k != key})
        for row in (reading(evidence=[]), reading(evidence=[{"quote": "", "relation": "supports"}])):
            with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
                validate(COMPACT_READING, row)
        with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
            validate(COMPACT_RECORD, record(reading_ids=[]))
        validate(COMPACT_RECORD, record(operation="update", target="saved-identity"))
        for row in (record(operation="update"), record(operation="update", target="")):
            with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
                validate(COMPACT_RECORD, row)

    def test_schema_is_closed_and_keeps_supplied_nested_contracts(self):
        fields = deepcopy(READING_FIELDS)
        schema = compact_content_schema(fields, required_extra=("holder",))
        self.assertIn("holder", schema["required"])
        self.assertEqual(schema["properties"]["attributes"], READING_FIELDS["attributes"])
        self.assertEqual(schema["properties"]["time"], READING_FIELDS["time"])
        self.assertEqual(schema["properties"]["evidence"]["minItems"], 1)
        self.assertNotIn("minItems", fields["evidence"])
        schema["properties"]["time"]["properties"]["domain"]["enum"].append("other")
        self.assertEqual(fields, READING_FIELDS)
        with self.assertRaisesRegex(ValueError, "unknown_required_compact_field"):
            compact_content_schema(fields, required_extra=("not_a_field",))
        with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
            validate(COMPACT_READING, reading(unrecognized="anything"))
        with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
            validate(COMPACT_RECORD, record(attributes=[{"field": "fuel", "value": "0"}]))

    def test_explicit_null_remains_invalid_where_original_schema_forbids_it(self):
        for schema, original, factory, expand in (
            (COMPACT_READING, READING, reading, expand_reading),
            (COMPACT_RECORD, SYNTH_RECORD, record, expand_record),
        ):
            for field in ("holder", "time", "attributes", "reason", "basis"):
                row = factory(**{field: None})
                self.assertIsNone(expand(row)[field])
                with self.subTest(field=field), self.assertRaisesRegex(ContractError, "invalid_structured_output"):
                    validate(schema, row)
                with self.subTest(field=field), self.assertRaisesRegex(ContractError, "invalid_structured_output"):
                    validate(original, expand(row))
        valid = reading(attributes=[attribute(value_kind="unknown", value=None)])
        validate(COMPACT_READING, valid)
        self.assertEqual(content_from(expand_reading(valid))["attributes"][0]["value"], None)

    def test_roundtrip_preserves_explicit_content_and_nondefault_evidence(self):
        full = expand_record(record(
            operation="update", target="saved-identity", group="joint-group", requires=["P2"],
            canonical_ref="canonical-identity", reading_ids=["R1", "R2"], evidence_ids=["E2"],
            holder="Witness", basis="contextual", confidence="mixed", reason="Separate experience.",
            qualifiers=["Only applicable to the witnessed event."], classifications=["fixture"],
            links=[{"relation": "before", "target": "P2", "role": "sequence",
                    "qualifier": "Before the later event."}], alternatives=["Another possible cause."],
            time={"domain": "world", "description": "Start", "lower": 0, "upper": 0, "exact": 0},
            attributes=[attribute(),
                        attribute(field="operating", value_kind="boolean", value=False, unit="", polarity="denied"),
                        attribute(field="certainty", value_kind="text", value="proposed", unit="", holder="Witness")],
        ))
        encoded = compact_record(full)
        validate(COMPACT_RECORD, encoded)
        self.assertEqual(expand_record(encoded), full)
        payload = content_from(expand_record(encoded))
        self.assertEqual(payload["attributes"][0]["value"], "0")
        self.assertIs(payload["attributes"][1]["value"], False)
        self.assertEqual(payload["attributes"][1]["polarity"], "denied")
        self.assertTrue(ambiguous_attribute_polarity(payload))
        self.assertEqual(payload["time"]["exact"], 0)
        self.assertEqual(payload["attributes"][2]["holder"], "Witness")
        self.assertEqual(encoded["evidence_ids"], ["E2"])
        self.assertEqual(encoded["canonical_ref"], "canonical-identity")
        observed = expand_reading(reading(
            basis="expressed", time={"domain": "unknown", "description": "After the event",
                                    "lower": None, "upper": None, "exact": None},
            evidence=[{"quote": "Exact\nwording, including café.", "relation": "qualifies"}],
        ))
        sparse = compact_reading(observed)
        self.assertEqual(sparse["evidence"], observed["evidence"])
        self.assertEqual(sparse["time"], observed["time"])
        self.assertEqual(expand_reading(sparse), observed)
        validate(COMPACT_READING, sparse)

    def test_default_omission_and_expansion_do_not_alias_mutable_data(self):
        raw = reading(attributes=[attribute()])
        original = deepcopy(raw)
        expanded = expand_reading(raw)
        another = expand_reading(raw)
        expanded["attributes"][0]["time"]["exact"] = 1
        expanded["evidence"][0]["quote"] = "Changed"
        expanded["qualifiers"].append("Changed")
        expanded["time"]["description"] = "Changed"
        self.assertEqual(raw, original)
        self.assertEqual(another["attributes"][0]["time"]["exact"], 0)
        self.assertEqual(another["evidence"], original["evidence"])
        self.assertEqual(another["qualifiers"], [])
        self.assertEqual(another["time"]["description"], "")
        compressed = compact_reading(another)
        self.assertNotIn("qualifiers", compressed)
        self.assertNotIn("time", compressed)
        self.assertNotIn("basis", compressed)
        compressed["attributes"][0]["qualifier"] = "Changed again"
        self.assertEqual(another["attributes"][0]["qualifier"], "")

    def test_minimal_roundtrip_has_no_inferred_values(self):
        for row, compact, expand in ((reading(), compact_reading, expand_reading),
                                     (record(), compact_record, expand_record)):
            expanded = expand(row)
            self.assertEqual(compact(expanded), row)
            self.assertEqual(expand(compact(expanded)), expanded)

    def test_roundtrip_uses_normal_grounding_and_inherits_exact_evidence(self):
        text = "Earlier note. The device was switched off. Later note."
        source = SimpleNamespace(id=uuid4(), text=text)
        run = SimpleNamespace(id=uuid4())
        region = SimpleNamespace(source=source, run_id=run.id, start=0, end=len(text), ordinal=0)
        observed = expand_reading(reading(attributes=[attribute()]))
        original = {"readings": [observed], "unresolved": [], "coverage": "checked", "limits": []}
        from_compact = {**original, "readings": [expand_reading(compact_reading(observed))]}
        grounded = grounded_region(region, json.dumps(original))
        self.assertEqual(grounded_region(region, json.dumps(from_compact)), grounded)
        evidence = grounded["readings"][0]["evidence"][0]
        self.assertEqual(evidence["quote"], text[evidence["start"]:evidence["end"]])

        proposal = expand_record(record(reading_ids=[grounded["readings"][0]["key"]], attributes=[attribute()]))
        synthesis = {"records": [proposal], "feedback": [], "unresolved": [], "limitations": []}
        compact = compact_record(proposal)
        self.assertNotIn("evidence_ids", compact)
        from_compact = {**synthesis, "records": [expand_record(compact)]}
        actual = grounded_synthesis(run, json.dumps(from_compact), grounded["readings"], [])
        self.assertEqual(actual, grounded_synthesis(run, json.dumps(synthesis), grounded["readings"], []))
        self.assertEqual(actual[0][0]["evidence"], [evidence])
        wrong_quote = expand_reading(reading(evidence=[{"quote": "Not an original quote.", "relation": "supports"}]))
        with self.assertRaisesRegex(ContractError, "unverified_evidence_locator"):
            grounded_region(region, json.dumps({**original, "readings": [wrong_quote]}))


if __name__ == "__main__":
    unittest.main()
