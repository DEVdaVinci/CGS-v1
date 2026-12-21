from copy import deepcopy
import json
import unittest

from .compact_output import expand_reading
from .contracts import CONTENT, ContractError, canonical, content_from, validate_graph
from .seeded_mapping import SeedInventory, apply_batch, combine_receipts, directory, prepare_batch, seed_inventory


def link(target, relation="related_to", role="participant", qualifier="Tentative if both exist."):
    return {"target": target, "relation": relation, "role": role, "qualifier": qualifier}


def reading(key, *, kind="event", evidence=None, **changes):
    return expand_reading({"key": key, "kind": kind, "title": f"Reading {key}",
                           "description": f"Detailed reading {key}.", "commitment": "tentative",
                           "evidence": evidence if evidence is not None else [
                               {"id": f"anchor-{key}", "source_id": "source", "start": 0,
                                "end": 5, "quote": "Exact", "relation": "supports", "support_id": f"support-{key}"}],
                           **changes})


def decision(key, action="retain", *, changes=None, additional=None, target=""):
    return {"reading_id": key, "action": action, "reason": "Scoped interpretation.",
            "changes": changes or {}, "additional": additional or [], "merge_target": target}


def response(scope, decisions):
    return {"scope_digest": scope["scope_digest"], "decisions": decisions}


class SeededMappingTests(unittest.TestCase):
    def setUp(self):
        self.readings = [reading("a", links=[link("b", "before")], qualifiers=["An earlier possibility remains."],
                                 holder="Author", alternatives=["Different version."], attributes=[{
                                     "field": "will_transform", "value_kind": "boolean", "value": False,
                                     "unit": "", "holder": "Speaker", "commitment": "tentative", "polarity": "affirmed",
                                     "qualifier": "Only this moment.", "time": {"domain": "world", "description": "Start",
                                                                                   "lower": 0, "upper": 0, "exact": 0}}]),
                         reading("b", kind="state", commitment="reported", links=[link("a", "after")]),
                         reading("c", kind="claim", commitment="open", links=[link("absent")]),
                         reading("d", kind="observation", commitment="disputed")]
        self.batches = [["a", "c"], ["b", "d"]]
        self.inventory = seed_inventory(self.readings, self.batches, source_ids=["source"])
        self.snapshot = self.inventory.snapshot()
        self.ids = self.snapshot["by_reading"]
        self.first = prepare_batch(self.inventory, 0)
        self.second = prepare_batch(self.inventory, 1)

    def apply(self, scope, decisions):
        return apply_batch(self.inventory, scope, response(scope, decisions))

    def test_exact_content_seed_ids_evidence_and_immutable_input(self):
        self.assertEqual(self.snapshot["readings"], self.readings)
        self.assertEqual(self.inventory, SeedInventory(self.inventory.wire))
        self.assertEqual(seed_inventory(self.readings, self.batches, source_ids=["source"]), self.inventory)
        for original, seed in zip(self.readings, self.snapshot["candidates"], strict=True):
            expected = {**content_from(original), "links": [{**item, "target": self.ids.get(item["target"], item["target"])}
                                                            for item in original["links"]]}
            self.assertEqual(content_from(seed), expected)
            self.assertEqual(seed["reading_ids"], [original["key"]])
            self.assertEqual(seed["evidence_ids"], [anchor["id"] for anchor in original["evidence"]])
            self.assertEqual(seed["operation"], "create")
            self.assertEqual(self.snapshot["by_seed"][seed["key"]], original["key"])
        self.assertEqual(self.snapshot["candidates"][0]["attributes"][0]["value"], False)
        self.readings[0]["description"] = "Later local edit"
        self.snapshot["candidates"][0]["description"] = "Attempted edit"
        self.assertEqual(self.inventory.snapshot()["readings"][0]["description"], "Detailed reading a.")
        self.assertEqual([row["key"] for row in directory(self.inventory)], list(self.ids.values()))

    def test_scoped_receipts_preserve_other_seeds_cross_reference_and_open_hold(self):
        self.assertEqual([row["seed_id"] for row in self.first["details"]], [self.ids["a"], self.ids["c"]])
        self.assertEqual([row["key"] for row in self.first["linked_references"]], [self.ids["b"]])
        self.assertEqual({row["owner"] for row in self.first["cross_batch_links"]}, {self.ids["a"], self.ids["b"]})
        self.assertEqual(self.first["unresolved_links"][0]["link"], link("absent"))
        # Deliberately return decisions out of order. Receipts have stable order.
        left = self.apply(self.first, [decision("c", "unresolved"), decision("a", "revise", changes={"title": "Changed title"})])
        right = self.apply(self.second, [decision("b"), decision("d")])
        combined = combine_receipts(self.inventory, [right, left])
        self.assertTrue(combined["review_required"])
        self.assertEqual(combined["candidates"][0]["title"], "Changed title")
        self.assertEqual(combined["candidates"][1:], self.snapshot["candidates"][1:])
        self.assertEqual(combined["graph_review"]["basis"]["candidates"], combined["candidates"])
        codes = {(hold["candidate_id"], hold["code"]) for hold in combined["semantic_holds"]}
        self.assertIn((self.ids["a"], "cross_batch_link"), codes)
        self.assertIn((self.ids["b"], "cross_batch_endpoint"), codes)
        self.assertIn((self.ids["c"], "unresolved_nonlocal_link"), codes)
        self.assertIn((self.ids["c"], "unresolved_mapping"), codes)
        graph = combined["graph_review"]
        self.assertIn(self.ids["c"], {row["candidate_id"] for row in graph["held_owners"]})
        validate_graph({row["key"]: (row["kind"], content_from(row)) for row in graph["projection"]["candidates"]})

    def test_additional_and_merge_keep_originals_and_exact_evidence(self):
        addition = {name: self.snapshot["candidates"][2][name] for name in CONTENT}
        addition = {**addition, "title": "Additional qualified reading", "links": []}
        left = self.apply(self.first, [decision("a", "merge_candidate", target=self.ids["b"]),
                                       decision("c", "additional", additional=[{"local_id": "one", "content": addition}])])
        right = self.apply(self.second, [decision("b"), decision("d")])
        combined = combine_receipts(self.inventory, [left, right])
        self.assertEqual(combined["candidates"][:4], self.snapshot["candidates"])
        added = combined["candidates"][4]
        self.assertEqual(added["reading_ids"], ["c"])
        self.assertEqual(added["evidence_ids"], ["anchor-c"])
        self.assertEqual(added["title"], "Additional qualified reading")
        merge = [row for row in combined["semantic_holds"] if row["code"] == "merge_requires_global_adjudication"]
        self.assertEqual({row["candidate_id"] for row in merge}, {self.ids["a"], self.ids["b"]})

    def test_invalid_graph_remains_exact_and_structurally_held(self):
        left = self.apply(self.first, [decision("a", "revise", changes={"links": [link(self.ids["b"], "after")]}),
                                       decision("c")])
        right = self.apply(self.second, [decision("b"), decision("d")])
        result = combine_receipts(self.inventory, [left, right])
        queue = result["graph_review"]
        self.assertEqual(queue["basis"]["candidates"][0]["links"], [link(self.ids["b"], "after")])
        self.assertTrue({self.ids["a"], self.ids["b"], self.ids["c"]} <= {row["candidate_id"] for row in queue["held_owners"]})
        self.assertEqual(queue["projection"]["candidate_ids"], [self.ids["d"]])

    def test_stale_inventory_scope_and_receipt_refused(self):
        changed = self.inventory.snapshot()
        changed["candidates"][0]["title"] = "Tampered"
        with self.assertRaises(ContractError):
            SeedInventory(canonical(changed))
        changed_scope = deepcopy(self.first)
        changed_scope["reading_ids"].append("b")
        with self.assertRaises(ContractError):
            self.apply(changed_scope, [decision("a"), decision("c")])
        with self.assertRaises(ContractError):
            apply_batch(self.inventory, self.first, response(self.second, [decision("a"), decision("c")]))
        left = self.apply(self.first, [decision("a"), decision("c")])
        right = self.apply(self.second, [decision("b"), decision("d")])
        with self.assertRaises(ContractError):
            combine_receipts(self.inventory, [left])
        right["candidates"][0]["description"] = "Tampered after validation"
        with self.assertRaises(ContractError):
            combine_receipts(self.inventory, [left, right])

    def test_missing_duplicate_cross_batch_identity_and_unknown_links_rejected(self):
        bad_lists = ([decision("a")], [decision("a"), decision("a")], [decision("a"), decision("b")],
                     [decision("a", "revise", changes={"key": self.ids["b"]}), decision("c")],
                     [decision("a", "revise", changes={"evidence_ids": ["anchor-b"]}), decision("c")],
                     [decision("a", "revise", changes={"links": [link("invented")]}), decision("c")],
                     [decision("a", "merge_candidate", target="invented"), decision("c")],
                     [decision("a", "revise", changes={"operation": "update"}), decision("c")])
        for bad in bad_lists:
            with self.subTest(bad=bad), self.assertRaises(ContractError):
                self.apply(self.first, bad)
        with self.assertRaises(ContractError):
            seed_inventory(self.readings, [["a", "a"], ["b", "c", "d"]], source_ids=["source"])
        with self.assertRaises(ContractError):
            seed_inventory([*self.readings, self.readings[0]], self.batches, source_ids=["source"])
        with self.assertRaises(ContractError):
            seed_inventory(self.readings, self.batches, source_ids=["other"])
        damaged = deepcopy(self.readings)
        damaged[1]["evidence"][0] = {**damaged[0]["evidence"][0], "quote": "Wrong"}
        with self.assertRaises(ContractError):
            seed_inventory(damaged, self.batches, source_ids=["source"])

    def test_cross_link_revision_never_silently_releases_original_hold(self):
        left = self.apply(self.first, [decision("a", "revise", changes={"links": []}), decision("c")])
        self.assertEqual(left["candidates"][0]["links"], [])
        self.assertTrue(any(item["candidate_id"] == self.ids["a"] and item["code"] == "cross_batch_link"
                            and item["original"] for item in left["holds"]))
        self.assertEqual(self.inventory.snapshot()["candidates"][0]["links"], [link(self.ids["b"], "before")])

    def test_distant_directory_reference_and_context_request_are_held_for_global_review(self):
        response = {"scope_digest": self.first["scope_digest"], "decisions": [
            decision("a", "merge_candidate", target=self.ids["d"]), decision("c")],
            "context_requests": [{"reading_ids": ["d"], "origin_reading_ids": ["a"],
                                  "workspace_ids": [], "reason": "Verify the distant identity."}]}
        left = apply_batch(self.inventory, self.first, response)
        right = self.apply(self.second, [decision("b"), decision("d")])
        combined = combine_receipts(self.inventory, [right, left])
        self.assertEqual(combined["context_requests"], response["context_requests"])
        self.assertTrue(any(hold["code"] == "merge_requires_global_adjudication" and hold["target"] == self.ids["d"]
                            for hold in combined["semantic_holds"]))
        self.assertEqual(next(row for row in combined["candidates"] if row["key"] == self.ids["d"]),
                         next(row for row in self.inventory.snapshot()["candidates"] if row["key"] == self.ids["d"]))
        response["context_requests"][0]["origin_reading_ids"] = ["d"]
        with self.assertRaises(ContractError):
            apply_batch(self.inventory, self.first, response)

    def test_revision_and_additional_meaning_can_share_one_source_reading(self):
        from .test_contracts import content
        added = content("Separate event", kind="event")
        left = self.apply(self.first, [decision("a", "revise", changes={"description": "Explicitly qualified event."},
                         additional=[{"local_id": "one", "content": added}]), decision("c")])
        self.assertEqual(left["candidates"][0]["description"], "Explicitly qualified event.")
        self.assertEqual(left["additional"][0]["reading_ids"], ["a"])
        self.assertEqual(left["additional"][0]["evidence_ids"], left["candidates"][0]["evidence_ids"])

    def test_model_wire_has_global_discovery_short_aliases_and_exact_decision_coverage(self):
        from .seeded_mapping import apply_mapping_wire, prepare_mapping_wire
        from .test_contracts import feedback_action
        wire = prepare_mapping_wire(self.inventory, 0)
        self.assertEqual(len(wire["directory"]), len(self.readings))
        self.assertEqual(len(wire["details"]), len(self.first["reading_ids"]))
        aliases = {detail["reading_id"]: detail for detail in wire["details"]}
        self.assertTrue(all(key.startswith("R") for key in aliases))
        reading_alias = next(iter(aliases))
        response = {"scope_digest": wire["scope_digest"], "decisions": [{"reading_id": key, "action": "retain"}
                                                                     for key in aliases],
                    "feedback": [feedback_action("author_clarification", reading_ids=[reading_alias])]}
        receipt = apply_mapping_wire(self.inventory, 0, response)
        self.assertEqual(len(receipt["candidates"]), len(aliases))
        self.assertEqual(receipt["feedback"][0]["reading_ids"], [self.first["reading_ids"][0]])
        response["decisions"][0] = {"reading_id": next(iter(aliases)), "action": "merge_candidate",
                                    "reason": "Possible common identity", "merge_target": "invented"}
        with self.assertRaises(ContractError):
            apply_mapping_wire(self.inventory, 0, response)
