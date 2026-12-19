"""Synthetic, public-neutral replay of offline grounded claim decisions."""
from copy import deepcopy
from hashlib import sha256
import json
from unittest import TestCase

from .claim_shadow import claim_basis_digest, merge_claim_decisions, restore_claim_basis, select_claim_context
from .contracts import ContractError


def reading(key, title, description, *, origin=None, links=()):
    source = "synthetic-source-" + key
    quote = description
    locator = sha256(f"{source}:0:{len(quote)}:supports".encode()).hexdigest()
    return {"key": key, "title": title, "description": description, "links": list(links),
            "evidence": [{"id": locator, "source_id": source, "start": 0, "end": len(quote), "relation": "supports",
                          "quote": quote, "support_id": origin or "synthetic-origin-" + key}]}


def claim(key, statement, *, status="intended", readings=(), **extra):
    return {"id": key, "statement": statement, "status": status,
            "reading_ids": [row["key"] for row in readings],
            "evidence_ids": [anchor["id"] for row in readings for anchor in row["evidence"]], **extra}


def decision(key, action="unchanged", *, readings=(), reason=None, evidence_ids=None):
    row = {"claim_id": key, "action": action, "reading_ids": [item["key"] for item in readings],
           "reason": reason if reason is not None else ("" if action == "unchanged" else "Exact fixture decision.")}
    if evidence_ids is not None:
        row["evidence_ids"] = evidence_ids
    return row


class ClaimShadowTests(TestCase):
    def setUp(self):
        self.old_route = reading("old-route", "Lantern trail", "The lantern trail starts beside the gate.")
        self.old_bridge = reading("old-bridge", "Bridge route", "The bridge was considered for the trail.")
        self.old_marker = reading("old-marker", "Marker", "A marker was mentioned near the entry.")
        self.route_support = reading("route-support", "Lantern trail", "The trail starts beside the gate again.")
        self.bridge_change = reading("bridge-change", "Bridge route", "The bridge route was abandoned.")
        self.dispute = reading("dispute", "Marker", "The marker description is contested.", origin="contested-origin")
        self.defer = reading("defer", "Bell", "The bell's purpose has not been decided.")
        self.related = reading("related", "Marker detail", "An overlapping rendition discusses the contested marker.",
                               origin="contested-origin")
        self.independent = reading("independent", "Blanket", "A picnic blanket is planned for the courtyard.")
        self.prior = [claim("route", "The trail starts beside the gate.", readings=[self.old_route],
                          provenance=[{"action": "prior_author_review", "note": "Saved public-neutral fixture."}]),
                      claim("bridge", "The route would cross the bridge.", status="possible", readings=[self.old_bridge]),
                      claim("marker", "The marker identifies the entry.", readings=[self.old_marker]),
                      claim("bell", "The bell has a decided purpose.", status="unknown"),
                      claim("unchanged", "The courtyard has a proposed entrance.", metadata={"reviewed": True})]
        self.selected = [self.route_support, self.bridge_change, self.dispute, self.defer, self.related, self.independent]
        # Deliberately supply decisions out of inventory order. IDs, rather
        # than array position or a model-generated rank, determine the target.
        self.decisions = [decision("marker", "conflict", readings=[self.dispute]), decision("unchanged"),
                          decision("bridge", "historical", readings=[self.bridge_change]),
                          decision("route", "corroborate", readings=[self.route_support]),
                          decision("bell", "defer", readings=[self.defer])]
        self.additions = [claim("marker-idea", "An alternative marker description is proposed.", readings=[self.dispute]),
                          claim("related-idea", "An overlapping reading proposes a marker detail.", readings=[self.related]),
                          claim("blanket", "A blanket is planned for the courtyard.", readings=[self.independent])]

    def merge(self, *, prior=None, decisions=None, additions=None, selected=None, digest=None):
        prior = self.prior if prior is None else prior
        return merge_claim_decisions(prior, self.decisions if decisions is None else decisions,
            self.additions if additions is None else additions,
            expected_basis_digest=claim_basis_digest(prior) if digest is None else digest,
            selected_readings=self.selected if selected is None else selected)

    def test_full_ledger_preserves_exact_old_claims_citations_historical_status_and_held_additions(self):
        before = deepcopy((self.prior, self.decisions, self.additions, self.selected))
        result = self.merge()
        self.assertEqual((self.prior, self.decisions, self.additions, self.selected), before)
        self.assertEqual([row["claim_id"] for row in result.decisions], [row["id"] for row in self.prior])
        self.assertEqual(result.submitted_decisions, self.decisions)
        self.assertEqual(result.submitted_additions, self.additions)
        self.assertEqual([row["id"] for row in result.claims], [row["id"] for row in self.prior] + ["blanket"])
        route, bridge, marker, bell, unchanged, blanket = result.claims
        self.assertEqual(route["statement"], self.prior[0]["statement"])
        self.assertEqual(route["status"], "intended")
        self.assertEqual(route["reading_ids"], [self.old_route["key"], self.route_support["key"]])
        self.assertEqual(route["evidence_ids"], self.prior[0]["evidence_ids"] + [self.route_support["evidence"][0]["id"]])
        self.assertEqual(route["provenance"][0], self.prior[0]["provenance"][0])
        self.assertEqual(route["provenance"][-1]["action"], "corroborate")
        self.assertEqual(bridge["status"], "historical")
        self.assertEqual(bridge["statement"], self.prior[1]["statement"])
        self.assertEqual(bridge["evidence_ids"][:1], self.prior[1]["evidence_ids"])
        self.assertEqual(bridge["provenance"][-1]["prior_status"], "possible")
        self.assertEqual(bridge["provenance"][-1]["evidence_ids"], [self.bridge_change["evidence"][0]["id"]])
        self.assertEqual([marker, bell, unchanged], self.prior[2:])
        self.assertEqual([row["claim_id"] for row in result.held_decisions], ["marker", "bell"])
        self.assertEqual(result.accepted_addition_ids, ["blanket"])
        self.assertEqual(blanket["provenance"][0]["action"], "addition")
        self.assertEqual([row["addition"]["id"] for row in result.held_additions], ["marker-idea", "related-idea"])
        self.assertEqual([row["blocked_by"] for row in result.held_additions], [["marker"], ["marker"]])
        self.assertEqual(result.selected_support[0]["evidence"], self.route_support["evidence"])
        self.assertEqual({row["addition"]["id"] for row in result.held_additions} | set(result.accepted_addition_ids),
                         {row["id"] for row in self.additions})

    def test_json_reopen_is_reversible_and_caller_mutations_do_not_alias_the_basis(self):
        result = self.merge()
        snapshot = result.snapshot()
        reopened = json.loads(json.dumps(snapshot, ensure_ascii=False))
        self.assertEqual(reopened, snapshot)
        self.assertEqual(restore_claim_basis(reopened), self.prior)
        restored = restore_claim_basis(reopened)
        restored[0]["provenance"][0]["note"] = "Changed outside the replay."
        self.assertEqual(restore_claim_basis(reopened), self.prior)
        self.assertEqual(result.prior_claims, self.prior)
        for field in ("prior_claims", "claims", "submitted_decisions", "held_additions"):
            tampered = deepcopy(snapshot)
            tampered[field].pop()
            with self.subTest(field=field), self.assertRaisesRegex(ContractError, "claim_shadow_snapshot_changed"):
                restore_claim_basis(tampered)

    def test_missing_duplicate_unknown_and_unwarranted_decisions_are_rejected_atomically(self):
        base = deepcopy(self.prior)
        bad_cases = [self.decisions[:-1], [*self.decisions, self.decisions[0]],
                     [{**self.decisions[0], "claim_id": "unavailable"}, *self.decisions[1:]],
                     [{**self.decisions[0], "action": "overwrite"}, *self.decisions[1:]],
                     [self.decisions[0], decision("unchanged", readings=[self.independent]), *self.decisions[2:]],
                     [{**self.decisions[0], "reason": ""}, *self.decisions[1:]],
                     [{**self.decisions[0], "claim_id": []}, *self.decisions[1:]]]
        for invalid in bad_cases:
            with self.subTest(invalid=invalid), self.assertRaises(ContractError):
                self.merge(decisions=invalid)
            self.assertEqual(self.prior, base)
        with self.assertRaisesRegex(ContractError, "claim_shadow_stale_basis"):
            self.merge(digest="0" * 64)

    def test_every_selected_reading_and_exact_anchor_must_be_accounted_for(self):
        with self.assertRaisesRegex(ContractError, "claim_shadow_unaccounted_readings"):
            self.merge(additions=self.additions[:-1])
        bad = deepcopy(self.decisions)
        bad[3]["evidence_ids"] = [self.independent["evidence"][0]["id"]]
        with self.assertRaisesRegex(ContractError, "claim_shadow_invalid_grounding"):
            self.merge(decisions=bad)
        bad = deepcopy(self.decisions)
        bad[3]["reading_ids"] += [self.independent["key"]]
        bad[3]["evidence_ids"] = [self.route_support["evidence"][0]["id"]]
        with self.assertRaisesRegex(ContractError, "claim_shadow_invalid_grounding"):
            self.merge(decisions=bad)
        foreign = deepcopy(self.additions)
        foreign[-1]["reading_ids"] = [self.old_route["key"]]
        with self.assertRaisesRegex(ContractError, "claim_shadow_invalid_grounding"):
            self.merge(additions=foreign)
        with self.assertRaisesRegex(ContractError, "claim_shadow_duplicate_addition_identity"):
            self.merge(additions=[*self.additions, self.additions[0]])
        collision = deepcopy(self.additions)
        collision[-1]["id"] = self.prior[0]["id"]
        with self.assertRaisesRegex(ContractError, "claim_shadow_duplicate_addition_identity"):
            self.merge(additions=collision)
        anchor_conflict = deepcopy(self.related)
        anchor_conflict["evidence"][0]["id"] = self.dispute["evidence"][0]["id"]
        with self.assertRaisesRegex(ContractError, "claim_shadow_conflicting_evidence_identity"):
            self.merge(selected=[*self.selected[:-2], anchor_conflict, self.independent])

    def test_explicit_evidence_subsets_and_later_corroboration_do_not_revive_historical_claims(self):
        initial = [self.prior[1]]
        result = self.merge(prior=initial, decisions=[decision("bridge", "historical", readings=[self.bridge_change])],
                            additions=[], selected=[self.bridge_change])
        later = reading("later", "Bridge history", "The bridge proposal is recalled as a discarded option.")
        later["evidence"].append(deepcopy(self.route_support["evidence"][0]))
        choice = decision("bridge", "corroborate", readings=[later], evidence_ids=[later["evidence"][0]["id"]])
        renewed = self.merge(prior=result.claims, decisions=[choice], additions=[], selected=[later])
        self.assertEqual(renewed.claims[0]["status"], "historical")
        self.assertEqual(renewed.claims[0]["statement"], initial[0]["statement"])
        self.assertEqual(renewed.claims[0]["evidence_ids"], result.claims[0]["evidence_ids"] + choice["evidence_ids"])
        self.assertEqual(renewed.claims[0]["provenance"][-1]["prior_status"], "historical")
        rejected = [{**initial[0], "status": "rejected"}]
        with self.assertRaisesRegex(ContractError, "claim_shadow_invalid_status_transition"):
            self.merge(prior=rejected, decisions=[decision("bridge", "historical", readings=[self.bridge_change])],
                       additions=[], selected=[self.bridge_change])

    def test_empty_inventory_and_no_new_readings_are_valid_without_inventing_support(self):
        no_change = self.merge(prior=self.prior, decisions=[decision(row["id"]) for row in self.prior], additions=[], selected=[])
        self.assertEqual(no_change.claims, self.prior)
        self.assertEqual(no_change.selected_support, [])
        first = claim("first", "The blanket belongs in a proposed scene.", readings=[self.independent])
        fresh = self.merge(prior=[], decisions=[], additions=[first], selected=[self.independent])
        self.assertEqual(fresh.accepted_addition_ids, ["first"])
        self.assertEqual(restore_claim_basis(fresh.snapshot()), [])

    def test_context_selection_keeps_every_id_and_exact_selected_detail(self):
        seed = reading("seed", "Gate beacon", "A lantern signal guides visitors.", origin="shared-beacon")
        same_origin = reading("origin", "Beacon record", "An overlapping rendition mentions the signal.", origin="shared-beacon")
        linked = reading("linked", "Path access", "A visitor reaches the gate.", links=[{"target": "seed"}])
        lexical = reading("lexical", "Lantern signal", "A lantern signal marks the visitor route.")
        unrelated = reading("elsewhere", "Far meadow", "Wildflowers line a meadow.")
        prior = [claim("origin-claim", "An older account records the beacon.", readings=[same_origin], requires=["neighbor"]),
                 claim("reverse-claim", "The visitor reaches the gate.", readings=[linked]),
                 claim("neighbor", "A separate related identity.", readings=[unrelated]),
                 claim("lexical-claim", "A lantern signal is considered.", readings=[lexical]),
                 claim("exact-title", "The beacon is a planned landmark.", title="Gate beacon"),
                 claim("decoy", "A basket contains apples.", readings=[unrelated]),
                 claim("historic", "A ship's captain appears in a discarded story.", status="historical",
                       readings=[reading("old-unavailable", "Captain", "An unavailable historical passage.")])]
        all_readings = [seed, unrelated, lexical, linked, same_origin]
        selected = select_claim_context(prior, all_readings, [seed["key"]], score_levels=2)
        self.assertEqual([row["id"] for row in selected.directory], [row["id"] for row in prior])
        self.assertTrue({"origin-claim", "reverse-claim", "neighbor", "lexical-claim", "exact-title"} <= set(selected.selected_ids))
        self.assertNotIn("decoy", selected.selected_ids)
        self.assertNotIn("historic", selected.selected_ids)
        self.assertEqual(selected.unavailable_prior_reading_ids, ["old-unavailable"])
        self.assertEqual(selected.details, [row for row in prior if row["id"] in selected.selected_ids])
        self.assertEqual(selected, select_claim_context(prior, list(reversed(all_readings)), [seed["key"]], score_levels=2))
        with self.assertRaisesRegex(ContractError, "claim_shadow_invalid_retrieval_scope"):
            select_claim_context(prior, all_readings, ["unavailable"])

    def test_omitted_prior_detail_does_not_preclude_a_grounded_defer(self):
        old = reading("old-count", "Vessel inventory", "A vessel contains a dozen lanterns.")
        fresh = reading("new-count", "Crate contents", "The crate held exactly eleven lights.")
        prior = [claim("earlier-count", old["description"], readings=[old]),
                 claim("crate", "The crate contains lights.")]
        context = select_claim_context(prior, [old, fresh], [fresh["key"]], score_levels=1)
        self.assertEqual([row["id"] for row in context.directory], ["earlier-count", "crate"])
        self.assertNotIn("earlier-count", context.selected_ids)
        self.assertTrue(context.directory[1]["detail_selected"])
        proposed = [decision("earlier-count", "defer", readings=[fresh],
                             reason="The quantities differ if the vessel and crate are the same object; their identity remains uncertain."),
                    decision("crate")]
        result = self.merge(prior=prior, decisions=proposed, additions=[], selected=[fresh])
        self.assertEqual(result.claims, prior)
        self.assertEqual(result.held_decisions[0]["claim_id"], "earlier-count")
        self.assertEqual(result.held_decisions[0]["evidence_ids"], [fresh["evidence"][0]["id"]])
        self.assertEqual(restore_claim_basis(result.snapshot()), prior)
