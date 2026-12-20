"""Offline exact routing checks for scoped reconciliation."""
from copy import deepcopy
import unittest

from .contracts import ContractError, RECONCILIATION_V5, validate
from .resynthesis_scope import route_resynthesis_scope, scoped_reconciliation_schema


class ScopedResynthesisTests(unittest.TestCase):
    def setUp(self):
        self.readings = ["origin", "target", "other"]
        self.candidates = [{"key": "candidate", "reading_ids": ["target", "other"]}]
        self.response = {"identity_merges": [], "additional_links": [], "feedback": [],
                         "unresolved": [], "limitations": [], "resynthesis_required": True,
                         "resynthesis_reason": "Compare exact prior support and current direction.",
                         "resynthesis_scope": {"mode": "targeted", "origin_reading_ids": ["origin"],
                                               "reading_ids": ["target"], "candidate_ids": ["candidate"]}}

    def route(self, response=None, candidates=None, readings=None):
        return route_resynthesis_scope(response or self.response, readings or self.readings,
                                       self.candidates if candidates is None else candidates)

    def test_targeted_scope_reuses_exact_candidate_reading_support(self):
        validate(scoped_reconciliation_schema(RECONCILIATION_V5), self.response)
        with self.assertRaises(ContractError):
            validate(RECONCILIATION_V5, self.response)
        snapshot = deepcopy(self.response)
        result = self.route()
        self.assertEqual(result["global_reason"], "")
        self.assertEqual(result["request"], {"origin_reading_ids": ["origin"], "reading_ids": ["target", "other"],
                                              "workspace_ids": [], "reason": self.response["resynthesis_reason"]})
        self.assertEqual(result["declared"], self.response["resynthesis_scope"])
        self.assertEqual(self.response, snapshot)

    def test_genuine_global_scope_keeps_reason_and_known_references(self):
        self.response["resynthesis_scope"]["mode"] = "global"
        result = self.route()
        self.assertEqual(result["global_reason"], self.response["resynthesis_reason"])
        self.assertIsNone(result["request"])
        self.assertEqual(result["declared"], self.response["resynthesis_scope"])

    def test_none_requires_empty_scope_and_no_global_request(self):
        self.response.update(resynthesis_required=False, resynthesis_reason="")
        self.response["resynthesis_scope"] = {"mode": "none", "origin_reading_ids": [], "reading_ids": [], "candidate_ids": []}
        self.assertIsNone(self.route()["request"])
        self.response["resynthesis_scope"]["reading_ids"] = ["other"]
        with self.assertRaises(ContractError):
            self.route()

    def test_unavailable_duplicate_or_unproven_references_fail_closed(self):
        for field, values in (("origin_reading_ids", ["unknown"]), ("reading_ids", ["target", "target"]),
                              ("candidate_ids", ["unknown"]), ("origin_reading_ids", [])):
            response = deepcopy(self.response)
            response["resynthesis_scope"][field] = values
            with self.subTest(field=field, values=values), self.assertRaises(ContractError):
                self.route(response)
        with self.assertRaises(ContractError):
            self.route(candidates=[{"key": "candidate", "reading_ids": ["absent"]}])
        with self.assertRaises(ContractError):
            self.route(candidates=[*self.candidates, *self.candidates])

    def test_overlong_targeted_request_stays_held_with_full_reason(self):
        readings = ["origin", *[f"r{i}" for i in range(42)]]
        self.response["resynthesis_scope"]["reading_ids"] = []
        result = self.route(candidates=[{"key": "candidate", "reading_ids": readings[1:]}], readings=readings)
        self.assertEqual(result["held"], "targeted_scope_limit_exceeded")
        self.assertEqual(result["requested_reading_ids"], readings[1:])
        self.assertIsNone(result["request"])
        self.assertEqual(result["global_reason"], "")
        self.response["resynthesis_scope"]["reading_ids"] = ["target"]
        self.response["resynthesis_reason"] = "x" * 1201
        result = self.route()
        self.assertEqual(result["held"], "targeted_scope_limit_exceeded")
        self.assertEqual(result["reason"], self.response["resynthesis_reason"])
