"""Synthetic offline graph isolation and replay of full provisional rows."""
from copy import deepcopy
import json
from unittest import TestCase

from .compact_output import expand_record, expand_reading
from .contracts import ContractError, content_from, validate_graph
from .graph_repair_queue import build_graph_repair_queue, restore_graph_repair_basis


def link(target, relation="related_to", role="", qualifier=""):
    return {"target": target, "relation": relation, "role": role, "qualifier": qualifier}


def candidate(key, *, kind="claim", links=(), requires=(), group="", **extra):
    return expand_record({"key": key, "kind": kind, "title": f"Synthetic {key}",
        "description": f"Exact provisional fixture {key}.", "commitment": "asserted", "operation": "create",
        "links": list(links), "requires": list(requires), "group": group,
        "reading_ids": [f"reading-{key}"], "evidence_ids": [f"anchor-{key}"], **extra})


def existing(key, *, kind="place", links=()):
    return {"id": key, "kind": kind, "revision": 4,
            "payload": expand_reading({"title": f"Saved {key}", "description": "Previously authorized fixture.",
                                       "commitment": "asserted", "links": list(links)})}


def graph(receipt):
    return {**{row["id"]: (row["kind"], row["payload"]) for row in receipt["basis"]["existing"]},
            **{row["key"]: (row["kind"], content_from(row)) for row in receipt["projection"]["candidates"]}}


class GraphRepairQueueTests(TestCase):
    def test_authorized_external_target_is_valid_and_omitted_context_is_explicit(self):
        saved = existing("court-yard")
        event = candidate("visit", kind="event", links=[link("court-yard", "place", "location")])
        free = candidate("free")
        queue = build_graph_repair_queue([event, free], [saved])
        self.assertEqual(queue["projection"]["candidates"], [event, free])
        self.assertEqual(queue["held_owners"], [])
        self.assertEqual(queue["link_findings"], [])
        validate_graph(graph(queue))

        omitted = build_graph_repair_queue([event, free], [])
        self.assertEqual(omitted["projection"]["candidates"], [free])
        finding, = omitted["link_findings"]
        self.assertEqual(finding["link"], event["links"][0])
        self.assertEqual(finding["contract_errors"], {"direct": "dangling_draft_reference"})
        self.assertEqual(omitted["held_owners"][0]["candidate_id"], "visit")
        self.assertEqual(restore_graph_repair_basis(omitted)["candidates"], [event, free])
        validate_graph(graph(omitted))

    def test_multiple_invalid_link_appearances_preserve_duplicate_indices_and_direction(self):
        target = candidate("destination", kind="place")
        bad_link = link("destination", "depicts", qualifier="Original exact qualifier.")
        bad = candidate("person", kind="person", links=[bad_link, link("destination"), bad_link,
                       link("destination", "reveals"), None])
        solo = candidate("unknown", links=[link("does-not-exist")])
        queue = build_graph_repair_queue([target, bad, solo], [])
        self.assertEqual(queue["projection"]["candidates"], [target])
        held = queue["link_findings"]
        self.assertEqual([(row["owner_id"], row["link_index"]) for row in held],
                         [("person", 0), ("person", 2), ("person", 3), ("person", 4), ("unknown", 0)])
        self.assertEqual(held[0]["link"], held[1]["link"])
        self.assertNotEqual(held[0]["appearance_id"], held[1]["appearance_id"])
        self.assertEqual(held[0]["contract_errors"], {"forward": "invalid_narrative_link", "reverse": "invalid_narrative_link"})
        self.assertEqual(held[3]["contract_errors"], {"direct": "invalid_structured_output"})
        self.assertEqual(held[4]["contract_errors"], {"direct": "dangling_draft_reference"})
        self.assertEqual(queue["basis"]["candidates"][1]["links"], bad["links"])
        validate_graph(graph(queue))

    def test_order_interaction_reports_both_cycle_endpoints_and_holds_entire_owners(self):
        a = candidate("a", kind="event", links=[link("b", "before")])
        b = candidate("b", kind="event", links=[link("a", "before")])
        free = candidate("free")
        queue = build_graph_repair_queue([a, b, free], [])
        self.assertEqual(queue["projection"]["candidates"], [free])
        self.assertEqual([row["candidate_id"] for row in queue["held_owners"]], ["a", "b"])
        self.assertEqual([(item["owner_id"], item["contract_errors"]) for item in queue["link_findings"]], [
            ("a", {"reverse": "cyclic_draft_order_or_containment"}),
            ("b", {"forward": "cyclic_draft_order_or_containment"})])
        self.assertTrue(all(item["order_dependent"] for item in queue["link_findings"]))
        validate_graph(graph(queue))
        self.assertEqual(restore_graph_repair_basis(json.loads(json.dumps(queue)))["candidates"], [a, b, free])

    def test_unknown_bridge_order_interaction_is_held_without_rewriting_time(self):
        world = {"domain": "world", "description": "World time", "lower": None, "upper": None, "exact": 0}
        presentation = {"domain": "presentation", "description": "Narrative time", "lower": None, "upper": None, "exact": 0}
        left = candidate("left", kind="event", time=world, links=[link("bridge", "before")])
        bridge = candidate("bridge", kind="event", links=[link("right", "before")])
        right = candidate("right", kind="event", time=presentation)
        queue = build_graph_repair_queue([left, bridge, right], [])
        self.assertEqual(queue["projection"]["candidates"], [right])
        self.assertEqual({row["owner_id"] for row in queue["link_findings"]}, {"left", "bridge"})
        self.assertEqual({error for row in queue["link_findings"] for error in row["contract_errors"].values()},
                         {"incompatible_order_domains"})
        self.assertEqual(queue["basis"]["candidates"][0]["time"], world)
        self.assertEqual(queue["basis"]["candidates"][2]["time"], presentation)
        validate_graph(graph(queue))

    def test_invalid_nonlink_content_holds_owners_and_valid_independent_projection(self):
        broken_time = {"domain": "world", "description": "Reversed interval", "lower": 8, "upper": 1, "exact": None}
        bad = candidate("bad-time", time=broken_time)
        referring = candidate("referring", links=[link("bad-time")])
        dependent = candidate("prerequisite", requires=["bad-time"])
        unresolved = candidate("unknown-prerequisite", requires=["other"])
        valid = candidate("valid")
        queue = build_graph_repair_queue([bad, referring, dependent, unresolved, valid], [])
        self.assertEqual(queue["projection"]["candidates"], [valid])
        reasons = {row["candidate_id"]: row["reasons"] for row in queue["held_owners"]}
        self.assertIn({"code": "non_link_content_or_structure", "contract_error": "invalid_interval"}, reasons["bad-time"])
        self.assertIn("linked_candidate_held", {row["code"] for row in reasons["referring"]})
        self.assertIn("required_candidate_held", {row["code"] for row in reasons["prerequisite"]})
        self.assertIn("unresolved_proposal_dependency", {row["code"] for row in reasons["unknown-prerequisite"]})
        self.assertEqual(queue["link_findings"][0]["contract_errors"], {"direct": "target_candidate_unavailable"})
        self.assertEqual(queue["basis"]["candidates"][0]["time"], broken_time)
        validate_graph(graph(queue))

    def test_dependency_and_joint_group_closure_preserves_support_and_unrelated_rows(self):
        saved = existing("saved")
        bad = candidate("bad", links=[link("missing")])
        dependent = candidate("requires-bad", requires=["bad"])
        linked = candidate("links-dependent", links=[link("requires-bad")], group="review-together")
        grouped = candidate("group-peer", group="review-together")
        transitive = candidate("transitive", requires=["group-peer"])
        valid = candidate("independent", links=[link("saved")])
        rows = [bad, dependent, linked, grouped, transitive, valid]
        provenance = {"bad": [{"reading": "reading-bad", "anchor": "anchor-bad", "quote": "Exact fixture quote."}],
                      "independent": [{"revision": 4, "author_note": "Fixture context"}]}
        before = deepcopy((rows, [saved], provenance))
        receipt = build_graph_repair_queue(rows, [saved], provenance=provenance)
        self.assertEqual((rows, [saved], provenance), before)
        self.assertEqual(receipt["projection"]["candidates"], [valid])
        self.assertEqual([item["candidate_id"] for item in receipt["held_owners"]], [row["key"] for row in rows[:-1]])
        self.assertEqual(receipt["held_owners"][0]["evidence_ids"], ["anchor-bad"])
        self.assertEqual(receipt["held_owners"][3]["reasons"][0]["code"], "joint_group_held")
        self.assertEqual(receipt["held_owners"][4]["reasons"][0]["code"], "required_candidate_held")
        basis = restore_graph_repair_basis(json.loads(json.dumps(receipt)))
        self.assertEqual(basis, {"candidates": rows, "existing": [saved], "provenance": provenance})
        basis["candidates"][0]["links"][0]["target"] = "mutated"
        self.assertEqual(receipt["basis"]["candidates"][0], bad)
        validate_graph(graph(receipt))

    def test_context_failure_and_budget_exhaustion_never_present_unverified_projection(self):
        broken_context = existing("saved", links=[link("omitted-saved-context")])
        row = candidate("independent")
        invalid = build_graph_repair_queue([row], [broken_context])
        self.assertEqual(invalid["status"], "unresolved")
        self.assertEqual(invalid["issue"], {"code": "authorized_context_not_valid", "contract_error": "dangling_draft_reference"})
        self.assertEqual(invalid["projection"]["state"], "unavailable")
        self.assertEqual(invalid["projection"]["candidates"], [])
        self.assertEqual(invalid["held_owners"][0]["candidate_id"], "independent")
        bounded = build_graph_repair_queue([row], [existing("saved")], max_graph_checks=1)
        self.assertEqual(bounded["status"], "unresolved")
        self.assertEqual(bounded["issue"], {"code": "graph_check_limit_reached"})
        self.assertEqual(bounded["graph_checks"], 1)
        self.assertEqual(bounded["projection"]["candidates"], [])
        validate_graph(graph(bounded))

    def test_duplicate_identity_and_tampered_receipt_are_rejected(self):
        row = candidate("identity")
        for candidates, saved in (([row, row], []), ([], [existing("x"), existing("x")])):
            with self.subTest(candidates=len(candidates), existing=len(saved)), self.assertRaises(ContractError):
                build_graph_repair_queue(candidates, saved)
        receipt = build_graph_repair_queue([row], [], provenance={"identity": "Original evidence manifest."})
        for mutate in (lambda value: value["basis"]["provenance"].update(identity="Different"),
                       lambda value: value["projection"]["candidates"][0].update(title="Changed"),
                       lambda value: value.update(graph_checks=0),
                       lambda value: value["basis"]["candidates"][0].update(key="Different")):
            tampered = deepcopy(receipt)
            mutate(tampered)
            with self.assertRaises(ContractError):
                restore_graph_repair_basis(tampered)

    def test_update_overlay_matches_exact_existing_identity_kind_and_revision(self):
        saved = existing("target")
        neighbour = existing("neighbour")
        update = candidate("target", kind="place", links=[link("neighbour")])
        update.update(operation="update", target="target", expected_revision=4, before=saved["payload"])
        receipt = build_graph_repair_queue([update], [saved, neighbour])
        self.assertEqual(receipt["projection"]["candidates"], [update])
        self.assertEqual(receipt["held_owners"], [])
        self.assertEqual(graph(receipt)["target"][1]["links"], [link("neighbour")])
        self.assertEqual(receipt["basis"]["existing"][0], saved)
        validate_graph(graph(receipt))

        for overlay, expected in (
                ({**update, "expected_revision": 3}, "graph_repair_update_stale"),
                ({**update, "before": {**saved["payload"], "title": "Different baseline"}}, "graph_repair_update_stale"),
                ({**update, "kind": "theme"}, "graph_repair_update_kind_mismatch"),
                ({**update, "operation": "create"}, "graph_repair_non_update_overlap_or_operation"),
                ({**update, "key": "other"}, "graph_repair_update_identity_unavailable")):
            result = build_graph_repair_queue([overlay], [saved, neighbour])
            self.assertEqual(result["projection"]["candidates"], [])
            self.assertEqual(graph(result)["target"][1], saved["payload"])
            self.assertIn(expected, [reason.get("contract_error") for reason in result["held_owners"][0]["reasons"]])
            validate_graph(graph(result))

    def test_held_update_restores_baseline_links_and_holds_incoming_candidate(self):
        neighbour = existing("neighbour")
        saved = existing("target", links=[link("neighbour")])
        update = candidate("target", kind="place", links=[link("missing")])
        update.update(operation="update", target="target", expected_revision=4, before=saved["payload"])
        depends = candidate("linked", links=[link("target")])
        independent = candidate("independent", links=[link("neighbour")])
        receipt = build_graph_repair_queue([update, depends, independent], [saved, neighbour])
        self.assertEqual(receipt["projection"]["candidates"], [independent])
        self.assertEqual(graph(receipt)["target"][1]["links"], saved["payload"]["links"])
        self.assertEqual([row["candidate_id"] for row in receipt["held_owners"]], ["target", "linked"])
        validate_graph(graph(receipt))

    def test_overlay_invalidates_frozen_incoming_order_link_as_nonlink_root(self):
        world = {"domain": "world", "description": "World", "lower": None, "upper": None, "exact": 0}
        presentation = {"domain": "presentation", "description": "Story", "lower": None, "upper": None, "exact": 0}
        target = existing("target", kind="event")
        earlier = existing("earlier", kind="event", links=[link("target", "before")])
        earlier["payload"]["time"] = world
        update = candidate("target", kind="event", time=presentation)
        update.update(operation="update", target="target", expected_revision=4, before=target["payload"])
        independent = candidate("independent")
        receipt = build_graph_repair_queue([update, independent], [target, earlier])
        self.assertEqual(receipt["projection"]["candidates"], [independent])
        self.assertIn({"code": "update_non_link_graph_conflict", "contract_error": "incompatible_order_domains"},
                      receipt["held_owners"][0]["reasons"])
        self.assertEqual(graph(receipt)["target"][1], target["payload"])
        validate_graph(graph(receipt))

    def test_already_saved_dependency_can_be_explicitly_satisfied(self):
        saved = existing("already-saved")
        row = candidate("remaining", requires=["already-saved"])
        held = build_graph_repair_queue([row], [saved])
        self.assertEqual(held["projection"]["candidates"], [])
        receipt = build_graph_repair_queue([row], [saved], satisfied_dependencies=["already-saved"])
        self.assertEqual(receipt["projection"]["candidates"], [row])
        self.assertEqual(restore_graph_repair_basis(receipt)["satisfied_dependencies"], ["already-saved"])
