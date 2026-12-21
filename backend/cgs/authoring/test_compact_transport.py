from copy import deepcopy
import json
import unittest

from jsonschema import Draft202012Validator

from . import contracts
from .metrics import request_metrics
from .candidate_references import CandidateReferences
from .compact_output import compact_content_schema, expand_reading, expand_record
from .compact import compact_reading_batch, plan_compact_batches
from .compact_transport import (compact_prompt_schema, expand_prompt_schema, pack_global_index, unpack_global_index,
                                pack_reading, unpack_reading, pack_record, unpack_record, pack_augmentation, unpack_augmentation,
                                pack_revision, unpack_revision, pack_output, unpack_output, pack_partition_context,
                                unpack_partition_context, transport_output_schema, mapping_request)


def with_compact_rows(schema, field, properties):
    return {**schema, "properties": {**schema["properties"], field: {
        **schema["properties"][field], "items": compact_content_schema(properties)}}}


EXTRACT_V5 = with_compact_rows(contracts.EXTRACT, "readings", contracts.READING_FIELDS)
SYNTHESIS_V5 = with_compact_rows({**contracts.SYNTHESIS_V4, "properties": {**contracts.SYNTHESIS_V4["properties"],
    "context_requests": contracts.array(contracts.CONTEXT_REQUEST, 100),
    "confirmations": contracts.array(contracts.CONFIRMATION, 1000)}}, "records", contracts.SYNTH_FIELDS)
PARTITION_V5 = with_compact_rows(contracts.PARTITION_SYNTHESIS_V5, "records", contracts.SYNTH_FIELDS)


def reading():
    return expand_reading({"key": "R1", "kind": "person", "title": "Character", "description": "Exact meaning",
                           "commitment": "asserted", "evidence": [{"quote": "Exact\nquotation café.", "relation": "supports"}]})


def record():
    return expand_record({"key": "P1", "kind": "person", "title": "Character", "description": "Exact meaning",
                          "commitment": "asserted", "operation": "create", "reading_ids": ["R1"]})


def time(domain="unknown", description="", lower=None, upper=None, exact=None):
    return {"domain": domain, "description": description, "lower": lower, "upper": upper, "exact": exact}


def attribute(field, value_kind, value, polarity):
    return {"field": field, "value_kind": value_kind, "value": value, "unit": "", "polarity": polarity,
            "commitment": "open", "qualifier": "", "holder": "", "time": time()}


def feedback(route="P3→P1", action="resolved", **changes):
    reread = action == "source_reread"
    return {"route": route, "trigger": "An exact question remains.", "reading_ids": ["R01", "R2"],
            "resolution": "Keep the earlier uncertainty explicit.", "action": action, "requires_recheck": reread,
            "reread_reading_ids": ["R2"] if reread else [], "reread_question": "Which separate passage is relevant?" if reread else "",
            "reread_reason": "recoverable_evidence" if reread else "none", **changes}


class FeedbackTupleTransportTests(unittest.TestCase):
    def test_all_routes_actions_and_explicit_reread_roundtrip_exactly(self):
        ordinary = {"feedback": [feedback("P3→P1", "resolved"), feedback("P4→P2", "context_review"),
            feedback("P5→P3", "author_clarification"), feedback("P6→P4", "outside_source"),
            feedback("P6→P4", "source_reread")], "unresolved": ["Another distinct question."]}
        snapshot = deepcopy(ordinary)
        packed = pack_output(ordinary, feedback_tuples=True)
        self.assertEqual(packed["feedback"][0], ["P3→P1", "An exact question remains.", ["R01", "R2"],
                         "Keep the earlier uncertainty explicit.", "resolved"])
        self.assertEqual(packed["feedback"][-1][-3:], [["R2"], "Which separate passage is relevant?", "recoverable_evidence"])
        self.assertEqual([len(row) for row in packed["feedback"]], [5, 5, 5, 5, 8])
        self.assertEqual(unpack_output(packed, feedback_tuples=True), ordinary)
        self.assertEqual(ordinary, snapshot)
        contracts.validate_feedback_actions(unpack_output(packed, feedback_tuples=True)["feedback"], {"R01", "R2"})
        schema = transport_output_schema(PARTITION_V5, support_tuples=True, feedback_tuples=True)
        validator = Draft202012Validator(schema["properties"]["feedback"])
        self.assertTrue(validator.is_valid(packed["feedback"]))
        self.assertLess(len(contracts.canonical(packed)), len(contracts.canonical(ordinary)))
        packed["feedback"][0][2].append("R99")
        self.assertEqual(ordinary, snapshot)

    def test_invalid_feedback_shape_action_route_and_reread_are_rejected(self):
        regular = pack_output({"feedback": [feedback()]}, feedback_tuples=True)["feedback"][0]
        reread = pack_output({"feedback": [feedback(action="source_reread")]}, feedback_tuples=True)["feedback"][0]
        schema = transport_output_schema(PARTITION_V5, feedback_tuples=True)["properties"]["feedback"]["items"]
        validator = Draft202012Validator(schema)
        shape_invalid = [None, feedback(), regular[:-1], [*regular, [], "", "none"], reread[:-3], reread[:-1],
                         [*reread, "extra"], ["P9→P8", *regular[1:]], [*regular[:4], "unknown_action"],
                         [*reread[:5], [], *reread[6:]], [*reread[:6], "", reread[7]], [*reread[:-1], "none"]]
        for row in shape_invalid:
            with self.subTest(row=row):
                self.assertFalse(validator.is_valid(row))
                with self.assertRaisesRegex(ValueError, "invalid_feedback_tuple"):
                    unpack_output({"feedback": [row]}, feedback_tuples=True)
        for row in ([*reread[:5], ["R99"], *reread[6:]], [*reread[:6], "   ", reread[7]]):
            self.assertTrue(validator.is_valid(row))
            with self.assertRaisesRegex(ValueError, "invalid_feedback_tuple"):
                unpack_output({"feedback": [row]}, feedback_tuples=True)
        for row in (feedback(requires_recheck=True), feedback(action="source_reread", requires_recheck=False),
                    feedback(reread_question="Unexpected"), feedback(action="source_reread", reread_reading_ids=["R99"])):
            with self.assertRaisesRegex(ValueError, "invalid_feedback_tuple"):
                pack_output({"feedback": [row]}, feedback_tuples=True)
        with self.assertRaisesRegex(ValueError, "invalid_feedback_tuple"):
            unpack_output({"feedback": {}}, feedback_tuples=True)

    def test_opt_in_prompt_schema_cache_and_legacy_defaults_remain_distinct(self):
        content = {"feedback": [feedback()]}
        self.assertEqual(pack_output(content), content)
        self.assertEqual(unpack_output(content), content)
        self.assertEqual(transport_output_schema(PARTITION_V5)["properties"]["feedback"]["items"], contracts.FEEDBACK_V4)
        for schema in (PARTITION_V5, contracts.RECONCILIATION_V5):
            baseline = mapping_request("Check. ", schema, {}, "packed")
            opted = mapping_request("Check. ", schema, {}, "packed", feedback_tuples=True)
            self.assertEqual(baseline[1], opted[1])
            self.assertNotEqual(baseline[0], opted[0])
            self.assertIn("Feedback rows are [route,trigger,reading_ids,resolution,action]", opted[0])
            self.assertEqual(mapping_request("Check. ", schema, {}, "packed"), baseline)
            self.assertEqual(mapping_request("Check. ", schema, {}, "packed", feedback_tuples=True), opted)
        for mode in ("standard", "schema"):
            with self.assertRaisesRegex(ValueError, "feedback_tuples_require_packed_transport"):
                mapping_request("Check. ", PARTITION_V5, {}, mode, feedback_tuples=True)
        with self.assertRaisesRegex(ValueError, "feedback_tuples_require_v4_feedback"):
            transport_output_schema(contracts.PARTITION_SYNTHESIS, feedback_tuples=True)


class PromptSchemaTransportTests(unittest.TestCase):
    def test_packed_directory_prefix_is_stable_and_exactly_accounted(self):
        directory = {"columns": ["key", "title"], "rows": [["R1", "Quotation \"名\""]]}
        prefix = '{"session_index":' + contracts.canonical(directory) + ','
        for label in ("first", "second"):
            context = {"session_index": directory, "variable": label, "readings": []}
            instructions, data = mapping_request("Map.", PARTITION_V5, context, "packed", index_first=True)
            self.assertTrue(data.startswith(prefix))
            self.assertEqual(unpack_partition_context(json.loads(data)), context)
            legacy = mapping_request("Map.", PARTITION_V5, context, "packed")[1]
            self.assertEqual(request_metrics(instructions, data), request_metrics(instructions, legacy))
            self.assertEqual(legacy, contracts.canonical(json.loads(data)))

    def test_packed_planner_uses_transmitted_detail_budget_without_increasing_count_limit(self):
        manifest = [{"id": "selected-source"}]
        rows = []
        for index in range(4):
            rows.append({**reading(), "key": f"R{index + 1}", "source_region": index,
                         "evidence": [{"id": f"E{index + 1}", "source_id": "selected-source",
                                       "start": index, "end": index + 1, "quote": "x", "relation": "supports",
                                       "support_id": f"S{index + 1}"}]})
        full = compact_reading_batch(rows, manifest)
        packed = pack_partition_context(full)
        budget = len(contracts.canonical(packed))
        self.assertEqual(unpack_partition_context(packed), full)
        self.assertLess(budget, len(contracts.canonical(full)))
        self.assertGreater(len(plan_compact_batches(rows, manifest, max_chars=budget)), 1)
        self.assertEqual(plan_compact_batches(rows, manifest, max_chars=budget, packed=True), [(0, 4)])
        self.assertEqual(plan_compact_batches(rows, manifest, max_chars=budget, max_readings=2, packed=True), [(0, 2), (2, 4)])

    def test_all_current_v5_schemas_have_exact_canonical_expansion_and_valid_references(self):
        for schema in (EXTRACT_V5, SYNTHESIS_V5, PARTITION_V5, contracts.RECONCILIATION_V5):
            with self.subTest(size=len(contracts.canonical(schema))):
                compact = compact_prompt_schema(schema)
                self.assertEqual(contracts.canonical(expand_prompt_schema(compact)), contracts.canonical(schema))
                self.assertLess(len(contracts.canonical(compact)), len(contracts.canonical(schema)))
                Draft202012Validator.check_schema(compact)
        compact_partition = compact_prompt_schema(PARTITION_V5)
        self.assertGreater(len(compact_partition["$defs"]), 0)
        self.assertLess(len(contracts.canonical(compact_partition)), len(contracts.canonical(PARTITION_V5)) * .6)

    def test_valid_and_invalid_instances_agree_with_original_partition_validator(self):
        example = {"records": [record()], "feedback": [], "unresolved": [], "limitations": [], "augmentations": [], "revisions": []}
        variants = [deepcopy(example) for _ in range(5)]
        variants[1]["records"][0].update(operation="update", target="")
        variants[2]["records"][0]["attributes"] = [attribute("Active", "boolean", False, "denied")]
        del variants[2]["records"][0]["attributes"][0]["time"]
        variants[3]["records"][0]["unsupported"] = "No"
        variants[4]["records"][0]["reading_ids"] = []
        original, compact = Draft202012Validator(PARTITION_V5), Draft202012Validator(compact_prompt_schema(PARTITION_V5))
        self.assertEqual([original.is_valid(value) for value in variants], [True, False, False, False, False])
        self.assertEqual([compact.is_valid(value) for value in variants], [True, False, False, False, False])

    def test_reference_bearing_or_invalid_expansion_fails_explicitly(self):
        with self.assertRaisesRegex(ValueError, "reference_bearing_prompt_schema"):
            compact_prompt_schema({"type": "array", "items": {"$ref": "other.json"}})
        with self.assertRaisesRegex(ValueError, "invalid_prompt_schema_reference"):
            expand_prompt_schema({"$ref": "#/$defs/a", "$defs": {"a": {"$ref": "#/$defs/a"}}})


class RowTransportTests(unittest.TestCase):
    def test_full_grounded_reading_reconstructs_exact_semantic_and_locator_fields(self):
        original = {**reading(), "reading_stage": "extract", "source_region": 4, "legacy_polarity": False, "prior_recheck": None,
                    "evidence": ["E1", "E2"], "holder": "Named holder", "time": time("world", "Explicit bound", 0, 8, None),
                    "links": [{"relation": "qualifies", "target": "R2", "role": "", "qualifier": "Exact condition"}],
                    "attributes": [attribute("Active", "boolean", False, "denied"), attribute("Amount", "decimal", "0", "affirmed"),
                                   attribute("Unknown", "unknown", None, "unknown")]}
        original["attributes"][0]["time"] = time("world", "Explicit zero", 0, 0, 0)
        self.assertEqual(unpack_reading(pack_reading(original)), original)
        self.assertEqual(original["evidence"], ["E1", "E2"])
        self.assertEqual(unpack_reading(pack_reading(reading())), reading())

    def test_absent_default_fields_and_extra_storage_metadata_are_not_conflated(self):
        original = reading()
        original.pop("attributes")
        original["extra_metadata"] = {"retained": False}
        packed = pack_reading(original)
        self.assertIn("attrs", packed["_missing"])
        self.assertEqual(unpack_reading(packed), original)
        self.assertNotIn("attributes", unpack_reading(packed))
        self.assertEqual(unpack_reading(pack_reading(reading()))["attributes"], [])

    def test_augmentation_and_revision_preserve_omission_and_explicit_clears(self):
        augmentation = {"target": "P1", "kind": "person", "reading_ids": ["R1"], "reason": "New supporting detail",
                        "attributes": [attribute("Count", "decimal", "0", "denied")], "links": []}
        revision = {"target": "P1", "kind": "person", "reading_ids": ["R1"], "reason": "Correction",
                    "changes": {"holder": "", "attributes": [], "links": [], "time": time()}}
        self.assertEqual(unpack_augmentation(pack_augmentation(augmentation)), augmentation)
        self.assertEqual(unpack_revision(pack_revision(revision)), revision)
        self.assertNotIn("description", unpack_revision(pack_revision(revision))["changes"])
        self.assertEqual(pack_revision(revision)["changes"]["time"], [])

    def test_output_schema_accepts_compact_tuples_and_decoder_restores_original_rows(self):
        row = record()
        row["attributes"] = [attribute("Active", "boolean", False, "denied")]
        row["links"] = [{"relation": "mentions", "target": "P2", "role": "", "qualifier": ""}]
        example = {"records": [row], "feedback": [], "unresolved": [], "limitations": [], "augmentations": [], "revisions": [
            {"target": "P1", "kind": "person", "reading_ids": ["R1"], "reason": "Correction", "changes": {"attributes": [], "holder": ""}}]}
        schema = transport_output_schema(PARTITION_V5)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        packed = pack_output(example)
        self.assertTrue(validator.is_valid(packed))
        self.assertEqual(unpack_output(packed), example)
        self.assertTrue(Draft202012Validator(PARTITION_V5).is_valid(unpack_output(packed)))
        invalid = deepcopy(packed)
        invalid["records"][0]["attrs"][0][2] = 17
        self.assertFalse(validator.is_valid(invalid))
        invalid = deepcopy(packed)
        invalid["records"][0]["op"] = "update"
        self.assertFalse(validator.is_valid(invalid))
        invalid = deepcopy(packed)
        invalid["records"][0]["links"][0].append("role")
        invalid["records"][0]["links"][0].append("qualifier")
        invalid["records"][0]["links"][0].append("extra")
        self.assertFalse(validator.is_valid(invalid))

    def test_record_and_extraction_output_decode_exactly_with_optional_defaults(self):
        self.assertEqual(unpack_record(pack_record(record())), record())
        row = reading()
        output = {"readings": [row], "coverage": "checked", "limits": [], "unresolved": []}
        packed = pack_output(output)
        self.assertTrue(Draft202012Validator(transport_output_schema(EXTRACT_V5)).is_valid(packed))
        self.assertEqual(unpack_output(packed), output)
        with self.assertRaisesRegex(ValueError, "invalid_transport_tuple_length"):
            unpack_record({"links": [["mentions"]]})
        with self.assertRaisesRegex(ValueError, "invalid_transport_field"):
            unpack_record({"holder": "A name", "_missing": ["holder"]})


class GlobalTransportTests(unittest.TestCase):
    def test_codebooks_preserve_all_exact_rows_links_support_and_unknown_targets(self):
        index = {"columns": ["key", "kind", "title", "commitment", "holder", "links(relation,target)", "support_ids"], "rows": []}
        for number in range(1, 100):
            index["rows"].append([f"R{number}", "relationship", f"Unique title {number}", "conditional", "Repeated long holder name",
                                  [["alternative_to", "R2"], ["qualifies", "R01"], ["qualifies", "unresolved target"]], ["S12", "S01"]])
        packed = pack_global_index(index)
        self.assertEqual(unpack_global_index(packed), index)
        self.assertLess(len(contracts.canonical(packed)), len(contracts.canonical(index)) * .8)
        self.assertEqual(packed["rows"][0][0], "R1")
        self.assertEqual(packed["rows"][0][2], "Unique title 1")
        self.assertIn("R01", packed["rows"][0][5][1])
        self.assertIn("S01", packed["rows"][0][6])

    def test_complete_partition_context_reconstructs_exact_remaining_fields(self):
        context = {"readings": [{**reading(), "evidence": ["E1"]}], "related_readings": [],
                   "evidence_table": {"E1": [0, 0, 3, "supports", "abc", "S1"]}, "source_ids": ["source-id"],
                   "session_index": {"columns": ["key", "kind", "title", "commitment", "holder", "links(relation,target)", "support_ids"],
                                     "rows": [["R1", "person", "Character", "asserted", "", [], ["S1"]]]},
                   "earlier_proposals": {"index": {"columns": ["key", "kind", "title", "commitment", "holder", "links(relation,target)", "requires", "group"],
                                                    "rows": [["P1", "person", "Character", "asserted", "", [["mentions", "P2"]], ["P2"], "G"]]},
                                         "details": [record()], "omitted_detail_count": 0}, "previous_feedback": {"unmodified": True}}
        self.assertEqual(unpack_partition_context(pack_partition_context(context)), context)

    def test_reconciliation_context_uses_existing_record_codec_and_preserves_aliases_and_extensions(self):
        saved = "55410fe3-ecce-4da8-93df-cc239cefa3dc"
        first = {**record(), "key": "long-first-partition:candidate", "description": "Exact abbreviated meaning",
                 "operation": "update", "target": saved, "reading_ids": ["R1", "R2"], "evidence_ids": ["E1", "E2"],
                 "attributes": [attribute("Active", "boolean", False, "denied"), attribute("Count", "decimal", "0", "affirmed")],
                 "links": [{"relation": "qualifies", "target": "long-second-partition:candidate", "role": "", "qualifier": "Condition"},
                           {"relation": "related_to", "target": saved, "role": "", "qualifier": ""}],
                 "requires": ["long-second-partition:candidate"], "description_abbreviated": True,
                 "reason_abbreviated": False, "support_origins": ["S1", "S2"]}
        second = {**record(), "key": "long-second-partition:candidate", "description_abbreviated": False,
                  "reason_abbreviated": True, "support_origins": ["S3"]}
        second.pop("attributes")
        context = {"proposals": [first, second], "incremental_scope": {"active": True, "affected_targets": [first["key"]]},
                   "permitted_context": {"records": [{"id": saved, "title": "Unchanged saved material"}]}}
        original = deepcopy(context)
        references = CandidateReferences(context["proposals"])
        aliased = references.encode_context(context)
        packed = pack_partition_context(aliased)
        self.assertEqual(packed["proposals"], [pack_record(row) for row in aliased["proposals"]])
        self.assertEqual(packed["proposals"][0]["id"], "P1")
        self.assertEqual(packed["proposals"][0]["links"][0][1], "P2")
        self.assertEqual(packed["proposals"][0]["req"], ["P2"])
        self.assertEqual(packed["proposals"][0]["target"], saved)
        self.assertEqual(packed["proposals"][0]["attrs"][0][2], False)
        self.assertEqual(packed["proposals"][0]["_extra"], {"description_abbreviated": True,
            "reason_abbreviated": False, "support_origins": ["S1", "S2"]})
        self.assertEqual(packed["proposals"][1]["_missing"], ["attrs"])
        self.assertEqual(unpack_partition_context(packed), aliased)
        self.assertEqual(references.decode_context(unpack_partition_context(packed)), original)
        self.assertEqual(context, original)
        self.assertLess(len(contracts.canonical(packed)), len(contracts.canonical(aliased)))
        for mode in ("standard", "schema"):
            _, transmitted = mapping_request("Audit the proposals. ", contracts.RECONCILIATION_V5, context, mode)
            self.assertEqual(json.loads(transmitted), original)
        instructions, transmitted = mapping_request("Audit the proposals. ", contracts.RECONCILIATION_V5, aliased, "packed")
        self.assertIn("Reconciliation proposals use the same compact record rows", instructions)
        self.assertEqual(json.loads(transmitted), packed)
        self.assertEqual(references.decode_context(unpack_partition_context(json.loads(transmitted))), original)

    def test_direct_review_preserves_every_issue_and_candidate_alias(self):
        known = "long-current-candidate-key"
        earlier = "superseded-candidate-key"
        issue = {"category": "order_questions", "reason": "Timing remains open",
                 "subtype": None, "relation": "before", "qualifier": None,
                 "limits": ["Date unknown"], "unresolved": ["Which event first?"],
                 "source_id": "source-id", "range": [0, 12], "candidate_ids": [known, earlier],
                 "reading_ids": ["R1"], "evidence_ids": ["E1"]}
        context = {"proposals": [{**record(), "key": known}],
                   "direct_review": {"issues": [issue], "unresolved": ["Question"], "limitations": []}}
        references = CandidateReferences(context["proposals"])
        aliased = references.encode_context(context)
        packed = pack_partition_context(aliased)
        table = packed["direct_review"]["issues"]
        self.assertEqual(table["rows"][0][table["columns"].index("candidate_ids")], ["P1", earlier])
        self.assertEqual(references.decode_context(unpack_partition_context(packed)), context)
        instructions, transmitted = mapping_request("Audit. ", contracts.RECONCILIATION_V5, aliased, "packed")
        self.assertIn("Direct review issues use a table", instructions)
        self.assertEqual(json.loads(transmitted), packed)
        damaged = deepcopy(packed)
        damaged["direct_review"]["issues"]["rows"][0].pop()
        with self.assertRaises(ValueError):
            unpack_partition_context(damaged)
