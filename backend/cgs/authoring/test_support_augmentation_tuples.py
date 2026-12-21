from copy import deepcopy
import json
import unittest

from .compact_transport import (
    PROMPT_SCHEMA_INSTRUCTIONS, SUPPORT_TUPLE_INSTRUCTIONS, expand_prompt_schema, mapping_request,
    pack_output, transport_output_schema, unpack_output,
)
from .contracts import AUGMENTATION, ContractError, partition_synthesis, validate
from .test_compact_transport import PARTITION_V5, record


KINDS = {"P1": "person", "P2": "event"}


def support(**changes):
    return {"target": "P1", "kind": "person", "reading_ids": ["R1"], "reason": "New independent support.",
            "evidence_ids": ["E1"], "links": [], "requires": [], **changes}


def partition(*augmentations):
    return {"records": [], "augmentations": list(augmentations), "revisions": [],
            "feedback": [], "unresolved": [], "limitations": []}


class SupportAugmentationTupleTests(unittest.TestCase):
    def test_normalized_support_roundtrip_preserves_all_fields_and_order(self):
        source = partition(support(), support(target="P2", kind="event", reading_ids=["R2"], evidence_ids=[]))
        before = deepcopy(source)
        encoded = pack_output(source, support_kinds=KINDS)
        self.assertEqual(encoded["augmentations"], [
            ["P1", ["R1"], "New independent support.", ["E1"]],
            ["P2", ["R2"], "New independent support.", []],
        ])
        self.assertEqual(unpack_output(encoded, support_kinds=KINDS), source)
        encoded["augmentations"][0][1].append("R2")
        self.assertEqual(source, before)

    def test_mixed_ordinary_and_tuple_preserves_explicit_semantic_changes(self):
        semantic_rows = [
            support(description="New supported meaning."),
            support(qualifiers=["Only in this context."]),
            support(links=[{"relation": "before", "target": "P2", "role": "sequence", "qualifier": ""}]),
            support(requires=["P2"]),
        ]
        source = partition(support(), *semantic_rows, support(target="P2", kind="event"))
        encoded = pack_output(source, support_kinds=KINDS)
        self.assertIsInstance(encoded["augmentations"][0], list)
        self.assertIsInstance(encoded["augmentations"][-1], list)
        self.assertTrue(all(isinstance(row, dict) for row in encoded["augmentations"][1:-1]))
        self.assertEqual(unpack_output(encoded, support_kinds=KINDS), source)
        # Even an explicitly empty semantic field belongs to the ordinary
        # shape, so nothing is removed merely because it has no contents.
        explicit = partition(support(attributes=[]))
        self.assertIsInstance(pack_output(explicit, support_kinds=KINDS)["augmentations"][0], dict)

    def test_ordinary_grounding_inherits_all_evidence_or_accepts_exact_subset(self):
        earlier = {"records": [{**record(), "reading_ids": ["R0"], "evidence_ids": ["E0"]}],
                   "feedback": [], "unresolved": [], "limitations": []}
        reads = [{"key": "R1", "evidence": [{"id": "E1"}, {"id": "E2"}]}]
        for row, expected in ((["P1", ["R1"], "Additional support"], ["E1", "E2"]),
                              (["P1", ["R1"], "Additional support", ["E2"]], ["E2"])):
            decoded = unpack_output(partition(row), support_kinds=KINDS)
            validate(AUGMENTATION, decoded["augmentations"][0])
            normalized = partition_synthesis(decoded, 1, readings=reads, previous=[earlier],
                                             allow_augmentations=True, allow_revisions=True)
            self.assertEqual(normalized["augmentations"][0]["evidence_ids"], expected)
        invalid = unpack_output(partition(["P1", ["R1"], "Additional support", ["unknown"]]), support_kinds=KINDS)
        with self.assertRaises(ContractError):
            partition_synthesis(invalid, 1, readings=reads, previous=[earlier],
                                allow_augmentations=True, allow_revisions=True)

    def test_invalid_tuple_or_unknown_alias_is_rejected(self):
        for row in (["unknown", ["R1"], "Reason"], ["P1", ["R1"]],
                    ["P1", "R1", "Reason"], ["P1", ["R1"], None],
                    ["P1", ["R1"], "Reason", "E1"],
                    ["P1", ["R1"], "Reason", ["E1"], {"qualifiers": ["Hidden change"]}]):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "invalid_support_augmentation_tuple"):
                unpack_output(partition(row), support_kinds=KINDS)
        for row in (support(target="unknown"), support(kind="event")):
            packed = pack_output(partition(row), support_kinds=KINDS)
            self.assertIsInstance(packed["augmentations"][0], dict)

    def test_opt_in_closed_schema_roundtrip_and_default_compatibility(self):
        baseline = deepcopy(PARTITION_V5)
        source = partition(support())
        ordinary = pack_output(source)
        self.assertIsInstance(ordinary["augmentations"][0], dict)
        self.assertEqual(unpack_output(ordinary), source)
        default_schema = transport_output_schema(PARTITION_V5)
        opted_schema = transport_output_schema(PARTITION_V5, support_tuples=True)
        wire = pack_output(source, support_kinds=KINDS)
        validate(opted_schema, wire)
        validate(default_schema, ordinary)
        with self.assertRaises(ContractError):
            validate(default_schema, wire)
        with self.assertRaises(ContractError):
            validate(opted_schema, partition(["P1", ["R1"], "Reason", [], {"description": "hidden"}]))
        context = {"readings": []}
        normal_instructions, normal_data = mapping_request("Map.", PARTITION_V5, context, "packed")
        new_instructions, new_data = mapping_request("Map.", PARTITION_V5, context, "packed", support_tuples=True)
        self.assertEqual(new_data, normal_data)
        self.assertNotIn(SUPPORT_TUPLE_INSTRUCTIONS, normal_instructions)
        self.assertIn(SUPPORT_TUPLE_INSTRUCTIONS, new_instructions)
        schema_text = new_instructions.split(PROMPT_SCHEMA_INSTRUCTIONS)[1]
        self.assertEqual(expand_prompt_schema(json.loads(schema_text)), json.loads(json.dumps(opted_schema)))
        self.assertEqual(PARTITION_V5, baseline)
        with self.assertRaisesRegex(ValueError, "support_tuples_require_packed_transport"):
            mapping_request("Map.", PARTITION_V5, context, "standard", support_tuples=True)
