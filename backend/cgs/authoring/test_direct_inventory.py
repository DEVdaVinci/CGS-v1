"""Synthetic direct-inventory regression tests."""
from copy import deepcopy
import json
from unittest import TestCase
from uuid import UUID

from .contracts import ContractError, content_from, grounded_region, grounded_synthesis, validate_graph
from .direct_audit import audit_result_digest
from .direct_inventory import build_direct_inventory
from .direct_staging import stage_direct_window
from . import test_direct_audit


class DirectInventoryTests(TestCase):
    def setUp(self):
        self.fixture = test_direct_audit.DirectAuditTests()
        self.fixture.setUp()

    def assemble(self, align=None):
        f = self.fixture
        request = f.prepare()
        result = f.decode(request, align(request) if align else f.comparison(request))
        return self.build(result, request["key"])

    def build(self, alignment, key, **kwargs):
        f = self.fixture
        defaults = {
            "expected_packet_digest": f.packet["packet_digest"], "expected_audit_digest": audit_result_digest(f.audit),
            "expected_request_key": key, "draft_region": f.region.ordinal - 1, "audit_region": f.region.ordinal,
        }
        return build_direct_inventory(f.packet, f.audit, alignment, **{**defaults, **kwargs})

    def test_conflict_qualification_and_addition_preserved_and_grounded(self):
        f = self.fixture
        snapshot = deepcopy((f.packet, f.audit))
        result = self.assemble()
        self.assertEqual(len(result["readings"]), 5)
        self.assertEqual(len(result["part"]["records"]), 5)
        self.assertEqual({row["action"] for row in result["dispositions"]},
                         {"retained", "retained_separately"})
        self.assertEqual({row["decision"]["action"] for row in result["dispositions"]}, {"conflict", "open", "add"})
        self.assertEqual(result["packet"], f.packet)
        self.assertEqual(result["audit"], f.audit)
        self.assertEqual(result["dispositions"][0]["polarity"], "denied")
        self.assertEqual(result["readings"][0]["attributes"], next(iter(f.packet["drafts"].values()))["payload"]["attributes"])
        for row in result["readings"]:
            self.assertEqual(row["source_region"], f.region.ordinal)
            self.assertFalse(row["legacy_polarity"])
            for anchor in row["evidence"]:
                self.assertEqual(anchor["quote"], f.source.text[anchor["start"]:anchor["end"]])
        direct = result["part"]["records"][0]
        original = next(iter(f.packet["drafts"].values()))["payload"]
        self.assertEqual({**content_from(direct), "links": original["links"]}, original)
        self.assertEqual(snapshot, (f.packet, f.audit))
        self.assertEqual(result, self.assemble())
        run = type("Run", (), {"id": UUID(int=5), "source_ids": [f.source.id]})()
        part = {key: result["part"][key] for key in ("records", "feedback", "unresolved", "limitations")}
        records, report = grounded_synthesis(run, json.dumps(part), result["readings"], [])
        self.assertEqual(len(records), 5)
        self.assertEqual(report["unmapped_readings"], [])
        result["packet"]["open"].clear()
        self.assertEqual(snapshot, (f.packet, f.audit))

    def test_one_to_one_match_keeps_two_readers_without_extra_candidate(self):
        f = self.fixture
        row = next(iter(f.packet["drafts"].values()))
        f.raw["readings"][0] = {"key": "r1", "kind": row["kind"], **deepcopy(row["payload"]),
                                "links": [], "evidence": [{"quote": f.source.text[:31], "relation": "supports"}]}
        f.audit = grounded_region(f.region, json.dumps(f.raw))

        def matched(request):
            value = f.comparison(request)
            value[1][0][1] = value[2][0][1] = "matched"
            value[3].pop(0)
            return value

        result = self.assemble(matched)
        self.assertEqual(len(result["readings"]), 5)
        self.assertEqual(len(result["part"]["records"]), 4)
        direct = result["part"]["records"][0]
        self.assertEqual(len(direct["reading_ids"]), 2)
        self.assertEqual(result["dispositions"][2]["action"], "matched_support")

    def test_ambiguous_match_holds_links_and_retains_each_reading(self):
        f = self.fixture
        f.raw["readings"][2]["links"] = [{"relation": "mentions", "target": "r1", "role": "", "qualifier": ""}]
        f.audit = grounded_region(f.region, json.dumps(f.raw))

        def ambiguous(request):
            body = json.loads(request["input"])
            d0, d1 = (row[4] for row in body["drafts"])
            a0, a1, a2 = (row[1] for row in body["audits"])
            d0a0 = sorted(set(d0 + a0))
            d1a0 = sorted(set(d1 + a0))
            return [request["key"], [[0, "matched", [0], d0a0, "Possible shared material"],
                                     [1, "matched", [0], d1a0, "Possible shared material"]],
                    [[0, "matched", [0, 1], sorted(set(d0+d1+a0)), "Two overlapping drafts"],
                     [1, "add", [], a1, "Unrepresented"], [2, "add", [], a2, "Unrepresented"]],
                    [[[], [1], "omission", a1, "Additional material"],
                     [[], [2], "omission", a2, "Additional material"]]]

        result = self.assemble(ambiguous)
        self.assertEqual(len(result["part"]["records"]), 5)
        issue = next(row for row in result["issues"] if row["category"] == "unresolved_link")
        self.assertEqual(issue["reason"], "ambiguous_identity")
        self.assertEqual(issue["link"], f.audit["readings"][2]["links"][0])
        self.assertTrue(issue["evidence_ids"])
        validate_graph({row["key"]: (row["kind"], content_from(row)) for row in result["part"]["records"]})

    def test_invalid_independent_links_remain_exact_held_evidence(self):
        f = self.fixture
        f.raw["readings"][1]["links"] = [{"relation": "before", "target": "r3", "role": "", "qualifier": "First"}]
        f.raw["readings"][2]["links"] = [{"relation": "before", "target": "r2", "role": "", "qualifier": "Second"}]
        f.audit = grounded_region(f.region, json.dumps(f.raw))
        result = self.assemble()
        original = [row["links"][0] for row in f.audit["readings"][1:]]
        held = [row for row in result["issues"] if row["category"] == "unresolved_link"]
        self.assertEqual([row["link"] for row in held], original)
        self.assertTrue(all(row["reason"] == "graph_review_required" for row in held))
        self.assertEqual(len(result["part"]["records"]), 5)
        self.assertEqual(sum(len(row["links"]) for row in result["part"]["records"]), 1)

    def test_material_open_observation_has_grounded_question_and_resolvable_refs(self):
        f = self.fixture
        _, response = test_direct_audit.fixture()
        response["open"][0]["owner"] = "d1"
        f.packet = stage_direct_window(f.source, *response["window"], response, receipt_status="completed",
                                        output_tokens=100, output_cap=200)
        result = self.assemble()
        row = next(item for item in result["dispositions"] if item["action"] == "retained_open_observation")
        candidate = next(item for item in result["part"]["records"] if item["key"] == row["candidate_id"])
        self.assertEqual(candidate["kind"], "question")
        self.assertEqual(candidate["commitment"], "open")
        self.assertEqual(candidate["description"], response["open"][0]["reason"])
        self.assertEqual(candidate["links"], [])
        known_readings = {item["key"] for item in result["readings"]}
        known_records = {item["key"] for item in result["part"]["records"]}
        known_evidence = {anchor["id"] for item in result["readings"] for anchor in item["evidence"]}
        for issue in result["issues"]:
            self.assertTrue(set(issue.get("reading_ids", [])) <= known_readings)
            self.assertTrue(set(issue.get("candidate_ids", [])) <= known_records)
            self.assertTrue(set(issue.get("evidence_ids", [])) <= known_evidence)

    def test_qualified_readings_keep_independent_versions(self):
        f = self.fixture

        def qualified(request):
            value = f.comparison(request)
            value[1][0][1] = value[2][0][1] = "qualified"
            value[3][0][2] = "qualification"
            return value

        result = self.assemble(qualified)
        self.assertEqual(len(result["part"]["records"]), 5)
        self.assertEqual(result["dispositions"][2]["action"], "retained_separately")
        self.assertEqual(result["dispositions"][2]["decision"]["action"], "qualified")

    def test_missing_changed_and_wrong_basis_fail_closed(self):
        f = self.fixture
        request = f.prepare()
        alignment = f.decode(request, f.comparison(request))
        for overrides in ({"expected_packet_digest": "stale"}, {"expected_audit_digest": "stale"},
                          {"expected_request_key": "stale"}, {"audit_region": 8}):
            with self.assertRaises(ContractError):
                self.build(alignment, request["key"], **overrides)
        for change in (lambda v: v["draft_decisions"].pop(),
                       lambda v: v["audit_decisions"][0].update(draft_ids=[]),
                       lambda v: v["risks"].pop(),
                       lambda v: v["packet"]["open"].clear()):
            modified = deepcopy(alignment)
            change(modified)
            with self.assertRaises(ContractError):
                self.build(modified, request["key"])
        alignment.pop("packet")
        alignment.pop("audit")
        self.assertEqual(self.build(alignment, request["key"])["status"], "provisional")

    def test_distinct_windows_do_not_share_reader_or_candidate_identities(self):
        original = self.assemble()
        f = self.fixture
        _, response = test_direct_audit.fixture()
        shift = response["window"][1] + 1
        response["window"] = [shift, len(f.source.text)]
        for row in response["evidence"].values():
            row["start"] += shift
            row["end"] += shift
        f.packet = stage_direct_window(f.source, *response["window"], response, receipt_status="completed",
                                        output_tokens=100, output_cap=200)
        f.region.start, f.region.end = response["window"]
        f.region.ordinal += 3
        f.audit = grounded_region(f.region, json.dumps(f.raw))
        second = self.assemble()
        for collection in ("readings",):
            self.assertFalse({row["key"] for row in original[collection]} & {row["key"] for row in second[collection]})
        self.assertFalse({row["key"] for row in original["part"]["records"]} &
                         {row["key"] for row in second["part"]["records"]})
