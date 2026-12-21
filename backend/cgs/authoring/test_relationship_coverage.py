from copy import deepcopy
from unittest import TestCase

from .relationship_coverage import endpoint_review_requests, required_endpoint_context


class RelationshipCoverageTests(TestCase):
    def test_exact_affected_and_immediate_linked_context(self):
        records = [
            {"key": "r", "reading_ids": ["a", "b"], "group": "joint", "links": [{"target": "p"}], "requires": ["q"]},
            {"key": "p", "reading_ids": ["c"], "links": [{"target": "distant"}]},
            {"key": "q", "reading_ids": ["d"], "links": []},
            {"key": "g", "reading_ids": ["e"], "group": "joint", "links": []},
            {"key": "incoming", "reading_ids": ["f"], "links": [{"target": "r"}]},
            {"key": "distant", "reading_ids": ["g"], "links": []},
        ]
        records[0]["links"].append({"target": "saved-party"})
        candidates, support, workspace = required_endpoint_context(records, ["a"], ["r", "distant"])
        self.assertEqual(candidates, {"r", "p", "q", "g", "incoming"})
        self.assertEqual(support, {"a", "b"})
        self.assertEqual(workspace, {"saved-party"})

    def test_one_ended_relationship_requests_exact_grounded_materialization(self):
        record = {"key": "association", "title": "Guild association", "kind": "relationship",
                  "links": [{"relation": "subject", "target": "guild"}], "reading_ids": ["r1", "r2"]}
        original = deepcopy(record)
        requests, findings = endpoint_review_requests([record], ["r1", "r2", "r3"])
        self.assertEqual(findings[0]["missing_role"], "object")
        self.assertEqual(requests[0]["reading_ids"], ["r1", "r2"])
        self.assertEqual(requests[0]["origin_reading_ids"], ["r1", "r2"])
        self.assertEqual(requests[0]["workspace_ids"], [])
        self.assertIn("open referent", requests[0]["reason"])
        self.assertIn("Do not invent", requests[0]["reason"])
        self.assertEqual(record, original)
        self.assertEqual(endpoint_review_requests([record], ["r1"])[0], [])
        requests, findings = endpoint_review_requests([record], ["r1", "r2", "r3"],
            other_requests=[{"reading_ids": ["r3"], "origin_reading_ids": ["r1"]}])
        self.assertEqual(requests, [])
        self.assertFalse(findings[0]["eligible"])
        record["links"].append({"relation": "object", "target": "unnamed-keeper"})
        self.assertEqual(endpoint_review_requests([record], ["r1", "r2"]), ([], []))

    def test_other_kinds_and_untyped_connections_do_not_create_repairs(self):
        record = {"key": "other", "title": "Other", "kind": "event",
                  "links": [{"relation": "subject", "target": "guild"}], "reading_ids": ["r1"]}
        self.assertEqual(endpoint_review_requests([record], ["r1"]), ([], []))
        record["kind"] = "relationship"
        record["links"][0]["relation"] = "related_to"
        self.assertEqual(endpoint_review_requests([record], ["r1"]), ([], []))
