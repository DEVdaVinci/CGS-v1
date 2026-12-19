from copy import deepcopy
from unittest import TestCase

from .context_recovery import recover_context_requests
from .contracts import ContractError, partition_synthesis


class ContextRecoveryTests(TestCase):
    def partition(self, requests):
        return recover_context_requests(requests, known_reading_ids={"r1", "r2", "r3", "r4"},
                                        allowed_workspace_ids={"w1"}, detailed_origin_ids=["r1", "r2"])

    def test_valid_context_request_remains_exact(self):
        request = {"reading_ids": ["r3"], "workspace_ids": ["w1"], "origin_reading_ids": ["r2"], "reason": "Compare the saved relationship."}
        before = deepcopy(request)
        recovered = self.partition([request])
        self.assertEqual(recovered.requests, [before])
        self.assertEqual(request, before)
        self.assertEqual(recovered.diagnostics, [])
        self.assertEqual(recovered.limitations, [])
        self.assertTrue(all(value == 0 for value in recovered.metrics.values()))

    def test_partial_invalid_targets_and_out_of_partition_origins_recover_exactly(self):
        question = "Which qualifying condition applies?"
        request = {"reading_ids": ["r3", "invented-reading", "r4"], "workspace_ids": ["fake-workspace", "w1"],
                   "origin_reading_ids": ["r1", "r3", "bad-origin"], "reason": question}
        before = deepcopy(request)
        recovered = self.partition([request])
        self.assertEqual(request, before)
        self.assertEqual(recovered.requests, [{"reading_ids": ["r3", "r4"], "workspace_ids": ["w1"],
                                               "origin_reading_ids": ["r1", "r2"], "reason": question}])
        diagnostic = recovered.diagnostics[0]
        self.assertEqual(diagnostic["removed_handles"], {"reading_ids": 1, "workspace_ids": 1, "origin_reading_ids": 2})
        self.assertEqual(diagnostic["origin_basis"], "partition_fallback")
        self.assertEqual(diagnostic["reason"], question)
        self.assertEqual(diagnostic["codes"], ["unknown_requested_reading", "unavailable_requested_workspace",
                                                "invalid_context_origin", "context_origin_fallback"])
        self.assertTrue(diagnostic["routable"])
        self.assertIn(question, recovered.limitations[0])
        self.assertNotIn("invented-reading", repr(recovered))
        self.assertNotIn("fake-workspace", repr(recovered))
        self.assertNotIn("bad-origin", repr(recovered))
        self.assertEqual(recovered.metrics, {"context_requests_recovered": 1, "context_requests_unroutable": 0,
            "context_request_invalid_reading_handles": 1, "context_request_invalid_workspace_handles": 1,
            "context_request_invalid_origin_handles": 2, "context_request_origin_fallbacks": 1})

    def test_workspace_only_request_uses_complete_actual_partition_origin(self):
        request = {"reading_ids": [], "workspace_ids": ["w1"], "reason": "Inspect current saved fields."}
        recovered = self.partition([request])
        self.assertEqual(recovered.requests, [{**request, "origin_reading_ids": ["r1", "r2"]}])
        self.assertEqual(recovered.diagnostics[0]["origin_basis"], "partition_fallback")
        self.assertEqual(recovered.diagnostics[0]["removed_handles"], {"reading_ids": 0, "workspace_ids": 0, "origin_reading_ids": 0})

    def test_unroutable_request_keeps_question_and_verified_origin_without_scheduling_a_reread(self):
        question = "Where does the unresolved qualification attach?"
        request = {"reading_ids": ["invented"], "workspace_ids": ["unavailable"], "origin_reading_ids": ["r2"], "reason": question}
        recovered = self.partition([request])
        self.assertEqual(recovered.requests, [])
        self.assertEqual(recovered.diagnostics[0]["origin_reading_ids"], ["r2"])
        self.assertEqual(recovered.diagnostics[0]["reason"], question)
        self.assertFalse(recovered.diagnostics[0]["routable"])
        self.assertIn("no_valid_context_target", recovered.diagnostics[0]["codes"])
        self.assertIn(question, recovered.limitations[0])
        self.assertEqual(recovered.metrics["context_requests_unroutable"], 1)
        self.assertEqual(recovered.metrics["context_requests_recovered"], 0)

    def test_global_reconciliation_does_not_substitute_arbitrary_origin_readings(self):
        readings = [f"r{number}" for number in range(60)]
        request = {"reading_ids": [], "workspace_ids": ["w1"], "reason": "Missing the saved record's exact values."}
        recovered = recover_context_requests([request], known_reading_ids=readings, allowed_workspace_ids={"w1"},
                                              detailed_origin_ids=readings, global_scope=True)
        self.assertEqual(recovered.requests, [])
        self.assertEqual(recovered.diagnostics[0]["origin_reading_ids"], [])
        self.assertEqual(recovered.diagnostics[0]["workspace_ids"], ["w1"])
        self.assertIn("no_valid_context_origin", recovered.diagnostics[0]["codes"])
        self.assertIn(request["reason"], recovered.limitations[0])

    def test_global_reconciliation_uses_verified_request_or_surviving_origins(self):
        readings = [f"r{number}" for number in range(60)]
        requests = [{"reading_ids": ["r59"], "reason": "Compare omitted evidence."},
                    {"reading_ids": ["r1"], "origin_reading_ids": ["r59", "unknown"], "reason": "Revisit a specific origin."}]
        recovered = recover_context_requests(requests, known_reading_ids=readings, allowed_workspace_ids=set(),
                                              detailed_origin_ids=readings, global_scope=True)
        self.assertEqual([request["origin_reading_ids"] for request in recovered.requests], [["r59"], ["r59"]])
        self.assertEqual([row["origin_basis"] for row in recovered.diagnostics], ["requested_readings_fallback", "known_global_origins"])
        self.assertEqual(recovered.metrics["context_request_invalid_origin_handles"], 1)

    def test_small_global_scope_can_revisit_the_complete_known_origin(self):
        request = {"reading_ids": [], "workspace_ids": ["w1"], "reason": "Check the saved record details."}
        recovered = recover_context_requests([request], known_reading_ids={"r1", "r2"}, allowed_workspace_ids={"w1"},
                                              detailed_origin_ids=["r1", "r2"], global_scope=True)
        self.assertEqual(recovered.requests, [{**request, "origin_reading_ids": ["r1", "r2"]}])
        self.assertEqual(recovered.diagnostics[0]["origin_basis"], "global_scope_fallback")

    def test_invalid_caller_scope_or_structurally_malformed_output_is_not_repaired(self):
        for detailed, global_scope in ((["unknown"], False), (["r1", "r1"], False), (["r1"], True)):
            with self.subTest(detailed=detailed, global_scope=global_scope), self.assertRaisesRegex(ValueError, "invalid_context_recovery_scope"):
                recover_context_requests([], known_reading_ids={"r1", "r2"}, allowed_workspace_ids=set(),
                                         detailed_origin_ids=detailed, global_scope=global_scope)
        for request in ({"reading_ids": [12], "reason": "Question"}, {"reading_ids": "r1", "reason": "Question"},
                        {"reading_ids": ["r1"]}, {"reading_ids": [], "reason": "Question", "other": "unknown field"}):
            with self.subTest(request=request), self.assertRaisesRegex(ValueError, "invalid_context_request_shape"):
                self.partition([request])


class ContextRecoveryBoundaryTests(TestCase):
    def test_optional_context_repair_does_not_relax_partition_evidence_validation(self):
        time = {"domain": "unknown", "description": "", "exact": None, "lower": None, "upper": None}
        record = {"key": "item", "kind": "item", "title": "A prop", "description": "A grounded prop.",
            "commitment": "asserted", "holder": "", "basis": "expressed", "confidence": "strong",
            "qualifiers": [], "classifications": [], "attributes": [], "time": time, "links": [], "alternatives": [],
            "reason": "", "operation": "create", "target": "", "group": "", "requires": [],
            "reading_ids": ["r1"], "evidence_ids": ["e1"]}
        request = {"reading_ids": ["unavailable-reading"], "origin_reading_ids": ["unavailable-origin"], "reason": "A genuine question."}
        result = {"records": [record], "augmentations": [], "revisions": [], "feedback": [], "unresolved": [],
                  "limitations": [], "context_requests": [request]}
        readings = [{"key": "r1", "evidence": [{"id": "e1"}]}]

        with self.assertRaisesRegex(ContractError, "invalid_context_request"):
            partition_synthesis(deepcopy(result), 1, readings=readings, all_reading_ids={"r1"},
                                allow_augmentations=True, allow_revisions=True)
        recovered = recover_context_requests(result["context_requests"], known_reading_ids={"r1"},
                                             allowed_workspace_ids=set(), detailed_origin_ids=["r1"])
        fixed = {**deepcopy(result), "context_requests": recovered.requests, "limitations": recovered.limitations}
        partition = partition_synthesis(fixed, 1, readings=readings, all_reading_ids={"r1"},
                                        allow_augmentations=True, allow_revisions=True)
        self.assertEqual(partition["records"][0]["evidence_ids"], ["e1"])
        self.assertEqual(partition["records"][0]["reading_ids"], ["r1"])
        self.assertIn(request["reason"], partition["limitations"][0])
        for field, values, code in (("reading_ids", ["fabricated-reading"], "invalid_partition_reading"),
                                    ("evidence_ids", ["fabricated-evidence"], "invalid_partition_evidence")):
            damaged = deepcopy(fixed)
            damaged["records"][0][field] = values
            with self.subTest(field=field), self.assertRaisesRegex(ContractError, code):
                partition_synthesis(damaged, 1, readings=readings, all_reading_ids={"r1"},
                                    allow_augmentations=True, allow_revisions=True)
