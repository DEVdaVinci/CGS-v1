from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4, uuid5

from .contracts import CONTEXT_REQUEST, canonical, validate
from .structural_reconciliation import structural_review_requests


def content(kind, label, domain="unknown"):
    return {"kind": kind, "title": label, "description": "Invented source-grounded description",
            "commitment": "tentative", "holder": "Unresolved speaker", "basis": "expressed", "confidence": "mixed",
            "qualifiers": ["A qualification"], "classifications": [], "attributes": [],
            "time": {"domain": domain, "description": "", "lower": None, "upper": None, "exact": None},
            "links": [], "alternatives": [], "reason": ""}


def edge(relation, target):
    return {"relation": relation, "target": target, "role": "specific role", "qualifier": "source qualifier"}


def reading(n):
    return {"key": f"R{n}", **content("claim", f"Reading {n}"), "evidence": [
        {"id": f"E{n}", "source_id": "test-source", "start": n, "end": n + 1, "quote": "a", "relation": "supports"}]}


def record(key, number, kind="person", domain="unknown", links=(), **changes):
    return {"key": key, **content(kind, f"Candidate {key}", domain), "links": list(links),
            "reading_ids": [f"R{number}"], "evidence_ids": [f"E{number}"], "operation": "create",
            "target": "", "canonical_ref": "", "group": "", "requires": [], **changes}


def existing(identifier, kind="event", domain="unknown", links=()):
    payload = content(kind, f"Saved {identifier}", domain)
    payload.pop("kind")
    payload["links"] = list(links)
    return {"id": identifier, "kind": kind, "payload": payload, "revision": 3,
            "canonical_id": None, "canonical_kind": ""}


def run(workspace=(), catalog=()):
    return SimpleNamespace(id=uuid4(), source_ids=["test-source"],
                           context={"records": list(workspace), "wiki_catalog": list(catalog)})


class StructuralReviewTests(TestCase):
    def setUp(self):
        self.readings = [reading(n) for n in range(1, 9)]

    def test_exact_cross_domain_and_narrative_roots(self):
        configured = run()
        rows = [record("p", 1, "placement", "presentation", [edge("before", "world")]),
                record("world", 2, "event", "world"),
                record("theme", 3, "theme", links=[edge("reveals", "thread")]),
                record("thread", 4, "thread"),
                record("incoming", 5, links=[edge("related_to", "p")])]
        original = deepcopy(rows)
        requests, findings, issue = structural_review_requests(configured, rows, self.readings)
        self.assertIsNone(issue)
        self.assertEqual(len(requests), 2)
        self.assertEqual(rows, original)
        self.assertEqual({f["owner_key"] for f in findings}, {"p", "theme"})
        by_owner = {f["owner_key"]: f for f in findings}
        self.assertEqual(by_owner["p"]["contract_errors"], ["incompatible_order_domains"])
        self.assertEqual(by_owner["theme"]["contract_errors"], ["invalid_narrative_link"])
        self.assertEqual(by_owner["p"]["target_key"], "world")
        self.assertEqual(by_owner["p"]["owner_id"], str(uuid5(configured.id, "record:p")))
        self.assertEqual(by_owner["p"]["relation"], "before")
        self.assertEqual(by_owner["p"]["role"], "specific role")
        self.assertEqual(by_owner["p"]["qualifier"], "source qualifier")
        self.assertEqual(by_owner["p"]["origin_reading_ids"], ["R1"])
        self.assertEqual(by_owner["p"]["reading_ids"], ["R2"])
        self.assertEqual(by_owner["p"]["evidence_ids"], ["E1", "E2"])
        self.assertTrue(all(f["eligible"] for f in findings))
        for request in requests:
            validate(CONTEXT_REQUEST, request)
        self.assertEqual(structural_review_requests(configured, rows, self.readings), (requests, findings, issue))

    def test_existing_update_and_authorized_workspace_target(self):
        configured = run([existing("owner", "event", "world"), existing("prior", "event", "presentation")])
        rows = [record("update-key", 1, "event", "world", [edge("before", "prior")], operation="update", target="owner")]
        requests, findings, issue = structural_review_requests(configured, rows, self.readings)
        self.assertIsNone(issue)
        self.assertEqual(len(requests), 1)
        finding = findings[0]
        self.assertEqual((finding["owner_key"], finding["owner_id"], finding["target_key"], finding["target_id"]),
                         ("update-key", "owner", "prior", "prior"))
        self.assertEqual(finding["workspace_ids"], ["owner", "prior"])
        self.assertEqual(finding["reading_ids"], ["R1"])
        self.assertEqual(requests[0]["origin_reading_ids"], ["R1"])

    def test_update_target_alias_maps_to_raw_key_and_reads(self):
        configured = run([existing("saved-id", "event", "world")])
        rows = [record("new", 1, "placement", "presentation", [edge("before", "saved-id")]),
                record("update-key", 2, "event", "world", operation="update", target="saved-id")]
        requests, findings, issue = structural_review_requests(configured, rows, self.readings)
        self.assertIsNone(issue)
        self.assertEqual(findings[0]["target_key"], "update-key")
        self.assertEqual(requests[0]["reading_ids"], ["R2"])
        self.assertEqual(requests[0]["workspace_ids"], ["saved-id"])

    def test_combined_scope_guard_preserves_every_finding(self):
        configured = run()
        rows = [record("p", 1, "placement", "presentation", [edge("before", "w")]), record("w", 2, "event", "world"),
                record("theme", 3, "theme", links=[edge("reveals", "t")]), record("t", 4, "thread")]
        other = {"reading_ids": ["R5"], "origin_reading_ids": ["R5"], "workspace_ids": [], "reason": "Other bounded request"}
        requests, findings, issue = structural_review_requests(configured, rows, self.readings, other_requests=[other])
        self.assertEqual(requests, [])
        self.assertEqual(len(findings), 2)
        self.assertTrue(all(not f["eligible"] for f in findings))
        self.assertEqual(issue["code"], "structural_request_scope_limit")
        other["origin_reading_ids"] = ["unknown"]
        requests, findings, issue = structural_review_requests(configured, rows, self.readings, other_requests=[other])
        self.assertFalse(requests)
        self.assertEqual(len(findings), 2)
        self.assertEqual(issue["code"], "invalid_structural_request_scope")

    def test_other_requests_allow_pinned_catalog_and_rejected_context_only(self):
        configured = run(catalog=[{"id": "catalog-id", "kind": "person", "record_type": "entry"}])
        configured.context["rejected"] = [{"id": "rejected-id"}]
        rows = [record("theme", 1, "theme", links=[edge("reveals", "t")]), record("t", 2, "thread")]
        other = {"reading_ids": ["R3"], "origin_reading_ids": ["R3"],
                 "workspace_ids": ["catalog-id", "rejected-id"], "reason": "Other permitted context"}
        requests, findings, issue = structural_review_requests(configured, rows, self.readings, other_requests=[other])
        self.assertIsNone(issue)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["workspace_ids"], [])
        self.assertTrue(findings[0]["eligible"])
        other["workspace_ids"].append("unpermitted-id")
        requests, findings, issue = structural_review_requests(configured, rows, self.readings, other_requests=[other])
        self.assertEqual(requests, [])
        self.assertFalse(findings[0]["eligible"])
        self.assertEqual(issue, {"code": "invalid_structural_request_scope"})
        # Catalog context can identify canonical records but is not a permitted
        # direct link target in the draft graph.
        rows[0]["links"] = [edge("related_to", "catalog-id")]
        self.assertEqual(structural_review_requests(configured, rows, self.readings)[2]["contract_error"],
                         "unresolved_proposal_reference")

    def test_oversized_target_support_keeps_finding(self):
        readings = [reading(n) for n in range(1, 91)]
        rows = [record("p", 1, "placement", "presentation", [edge("before", "w")]),
                record("w", 2, "event", "world", reading_ids=[f"R{i}" for i in range(2, 44)],
                       evidence_ids=[f"E{i}" for i in range(2, 44)])]
        requests, findings, issue = structural_review_requests(run(), rows, readings)
        self.assertFalse(requests)
        self.assertEqual(len(findings[0]["reading_ids"]), 42)
        self.assertFalse(findings[0]["eligible"])
        self.assertEqual(issue["code"], "structural_request_schema_limit")

    def test_invalid_grounding_and_incomplete_existing_graph(self):
        configured = run()
        failures = [([record("a", 1, links=[edge("related_to", "unknown")])], "unresolved_proposal_reference"),
                    ([record("a", 1, reading_ids=["unknown"])], "unverified_synthesis_support"),
                    ([record("same", 1), record("same", 2)], "duplicate_structural_identity"),
                    ([record("a", 1, links=[{"relation": "before", "target": "a"}])], "invalid_structured_output"),
                    ([record("u", 1, "person", operation="update", target="unknown")], "invalid_update_target")]
        for rows, code in failures:
            with self.subTest(code=code):
                requests, findings, issue = structural_review_requests(configured, rows, self.readings)
                self.assertEqual((requests, findings), ([], []))
                self.assertEqual(issue["contract_error"], code)
        incomplete = run([existing("saved", links=[edge("before", "unavailable")])])
        requests, findings, issue = structural_review_requests(incomplete, [record("a", 1)], self.readings)
        self.assertEqual((requests, findings), ([], []))
        self.assertEqual(issue["contract_error"], "dangling_draft_reference")
        del configured.context["wiki_catalog"]
        self.assertEqual(structural_review_requests(configured, [], self.readings)[2]["code"], "structural_grounding_unavailable")

    def test_duplicate_link_is_not_dispatched_or_dropped(self):
        rows = [record("a", 1, links=[edge("related_to", "b"), edge("related_to", "b")]), record("b", 2)]
        original = canonical(rows)
        requests, findings, issue = structural_review_requests(run(), rows, self.readings)
        self.assertFalse(requests)
        self.assertEqual(issue["code"], "duplicate_structural_link")
        self.assertEqual(findings[0]["contract_errors"], ["duplicate_structural_link"])
        self.assertFalse(findings[0]["eligible"])
        self.assertEqual(canonical(rows), original)

    def test_repeated_invalid_appearance_retains_both_codes_once(self):
        rows = [record("a", 1, "theme", links=[edge("reveals", "b"), edge("reveals", "b")]), record("b", 2, "thread")]
        requests, findings, issue = structural_review_requests(run(), rows, self.readings)
        self.assertFalse(requests)
        self.assertEqual(issue["code"], "duplicate_structural_link")
        self.assertEqual(len(findings), 2)
        self.assertEqual(findings[1]["contract_errors"], ["duplicate_structural_link", "invalid_narrative_link"])

    def test_valid_graph_with_unmapped_residual_is_unchanged(self):
        rows = [record("a", 1, "event", "world", [edge("before", "b")]), record("b", 2, "event", "world")]
        original = deepcopy(rows)
        self.assertEqual(structural_review_requests(run(), rows, self.readings), ([], [], None))
        self.assertEqual(rows, original)

    def test_non_link_update_conflict_fails_closed(self):
        configured = run([existing("incoming", "event", "world", [edge("before", "saved")]), existing("saved", "event", "world")])
        rows = [record("update", 1, "event", "presentation", operation="update", target="saved")]
        requests, findings, issue = structural_review_requests(configured, rows, self.readings)
        self.assertEqual((requests, findings), ([], []))
        self.assertEqual(issue["code"], "structural_unlocalized_invariant")
