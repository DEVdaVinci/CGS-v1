"""Synthetic semantic checks spanning the direct decoder, audit and save projection.

These are contract checks with deliberately supplied interpretations. They do
not measure the model's ability to discover those interpretations independently.
"""
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase
from uuid import UUID
import json

from .contracts import (ContractError, canonical, grounded_region,
                        grounded_synthesis, reconcile_partitions, validate_graph)
from .direct_audit import (audit_result_digest, decode_audit_comparison,
                           prepare_audit_comparison)
from .direct_inventory import build_direct_inventory
from .direct_window_transport import decode_direct_window, prepare_direct_window
from .semantic_review import affected_proposals, proposal_order_questions


def link(relation, target):
    return {"relation": relation, "target": target, "role": "", "qualifier": ""}


def source(identity, text):
    return SimpleNamespace(id=identity, text=text, digest=sha256(text.encode()).hexdigest())


def draft(title, description, index, *, kind="event", flags="00200", holder="", extras=None):
    return [kind, title, description, holder, flags, "source account", [index], extras or {}]


def decode_window(s, drafts, citations, *, span=None, opened=None, residual=None):
    start, end = span or (0, len(s.text))
    request = prepare_direct_window(s, start, end, permitted_source_ids={s.id},
                                    model="synthetic", output_cap=3072)
    raw = [request["key"], citations, drafts, opened or [], residual or [], []]
    return decode_direct_window(request, s, canonical(raw), permitted_source_ids={s.id},
                                status="completed", output_tokens=500)


def audit_reading(kind, title, description, quote, **facets):
    return {"key": title.replace(" ", "-").lower(), "kind": kind, "title": title,
            "description": description, "commitment": "asserted", "holder": "",
            "basis": "expressed", "confidence": "strong", "qualifiers": [],
            "classifications": [], "attributes": [], "links": [], "alternatives": [],
            "time": {"domain": "unknown", "description": "", "lower": None,
                     "upper": None, "exact": None}, "reason": "",
            "evidence": [{"quote": quote, "relation": "supports"}], **facets}


def align_inventory(s, packet, audit_rows, decisions, *, ordinal=2, coverage="checked"):
    region = SimpleNamespace(source=s, start=packet["basis"]["window"][0],
                             end=packet["basis"]["window"][1], stage="audit",
                             run_id=UUID(int=9), ordinal=ordinal)
    raw = {"readings": audit_rows, "unresolved": [], "coverage": coverage, "limits": []}
    audit = grounded_region(region, canonical(raw))
    packet_digest = packet["packet_digest"]
    audit_digest = audit_result_digest(audit)
    request = prepare_audit_comparison(
        packet, s, region, audit, expected_packet_digest=packet_digest,
        expected_audit_digest=audit_digest, permitted_source_ids={s.id},
        audit_receipt={"status": "completed", "output_tokens": 300, "output_cap": 4096},
        model="synthetic", output_cap=3072)
    reply = decisions(request, json.loads(request["input"]))
    alignment = decode_audit_comparison(
        request, canonical(reply), status="completed", output_tokens=400,
        expected_packet_digest=packet_digest, expected_audit_digest=audit_digest,
        expected_request_key=request["key"])
    return build_direct_inventory(
        packet, audit, alignment, expected_packet_digest=packet_digest,
        expected_audit_digest=audit_digest, expected_request_key=request["key"],
        draft_region=ordinal - 1, audit_region=ordinal)


def paired(request, body, action="matched", category="polarity"):
    refs = sorted(set(body["drafts"][0][4] + body["audits"][0][1]))
    risks = [] if action == "matched" else [[[0], [0], category, refs, "Disputed reading"]]
    return [request["key"], [[0, action, [0], refs, "Compared"]],
            [[0, action, [0], refs, "Compared"]], risks]


def result_projection(inventories, resolution=None, **kwargs):
    readings = [row for inventory in inventories for row in inventory["readings"]]
    parts = [inventory["part"] for inventory in inventories]
    result = reconcile_partitions(parts, {
        "identity_merges": [], "additional_links": [], "joint_groups": [],
        "feedback": [], "limitations": [], "unresolved": [], **(resolution or {}),
    }, **kwargs)
    run = SimpleNamespace(id=UUID(int=9),
                          source_ids={anchor["source_id"] for row in readings for anchor in row["evidence"]})
    return grounded_synthesis(run, canonical(result), readings, [])


class DirectSemanticRegressionTests(TestCase):
    def test_reported_denial_cannot_match_affirmed_claim_even_with_identical_title(self):
        phrase = "A courier denies possessing the seal."
        s = source("denial", phrase)
        attrs = ["possession", "text", "seal", "", "denied", "reported",
                 "A courier denies this", "unidentified courier",
                 ["unknown", "", None, None, None], [0]]
        packet = decode_window(s, [draft("Possession", phrase, 0, kind="claim", holder="unidentified courier",
                                        flags="61200", extras={"attrs": [attrs]})], [["supports", phrase]])
        payload = deepcopy(next(iter(packet["drafts"].values()))["payload"])
        payload["attributes"][0]["polarity"] = "affirmed"
        # Simulate a mutually matched but semantically incompatible audit.
        audit = audit_reading("claim", "Possession", phrase, phrase, **{
            key: val for key, val in payload.items() if key not in ("title", "description")})
        inventory = align_inventory(s, packet, [audit], paired)
        self.assertEqual(len(inventory["part"]["records"]), 2)
        self.assertEqual({row["attributes"][0]["polarity"] for row in inventory["part"]["records"]},
                         {"denied", "affirmed"})
        self.assertEqual([issue["category"] for issue in inventory["issues"]].count("ambiguous_match"), 1)
        self.assertEqual(inventory["dispositions"][0]["polarity"], "denied")

    def test_omitted_alternative_becomes_separate_grounded_candidate(self):
        first = "The witness suggests a blue boat."
        second = "A green boat remains an alternative."
        s = source("alternatives", first + " " + second)
        packet = decode_window(s, [draft("Blue boat", first, 0, kind="claim", holder="witness",
                                        flags="31200", extras={"alts": [[first, [0]]]})],
                               [["supports", first]])
        self.assertEqual(packet["uncovered_ranges"], [[len(first), len(s.text)]])
        direct = next(iter(packet["drafts"].values()))["payload"]
        audit = [audit_reading("claim", "Blue boat", first, first, **{
            key: val for key, val in direct.items() if key not in ("title", "description")}),
            audit_reading("alternative", "Green boat", second, second, commitment="open")]

        def alignment(request, body):
            answer = paired(request, body)
            refs = body["audits"][1][1]
            answer[2].append([1, "add", [], refs, "Alternative omitted"])
            answer[3].append([[], [1], "omission", refs, "Alternative omitted"])
            return answer

        inventory = align_inventory(s, packet, audit, alignment)
        rows, report = result_projection([inventory])
        self.assertEqual(report["unmapped_readings"], [])
        green = next(row for row in rows if row["payload"]["title"] == "Green boat")
        self.assertEqual(green["payload"]["commitment"], "open")
        self.assertEqual(green["evidence"][0]["quote"], second)
        self.assertEqual(next(row for row in rows if row["payload"]["title"] == "Blue boat")["payload"]["alternatives"], [first])
        self.assertTrue(any(issue["category"] == "uncovered_ranges" for issue in inventory["issues"]))

    def test_same_moment_overlap_is_valid_but_strict_order_is_not(self):
        first, second = "The gong sounds at noon.", "The light flashes at noon."
        s = source("time", first + " " + second)
        items = [
            draft("Gong", first, 0, flags="00000", extras={"time": ["noon", None, None, 12, [0]]}),
            draft("Flash", second, 1, flags="00000", extras={"time": ["noon", None, None, 12, [1]],
                                                            "links": [["overlaps", 0, "", "", [0, 1]]]})]
        citations = [["supports", first], ["supports", second]]
        packet = decode_window(s, items, citations)
        flash = next(row for row in packet["drafts"].values() if row["payload"]["title"] == "Flash")
        self.assertEqual(flash["payload"]["links"][0]["relation"], "overlaps")
        for relation in ("before", "after"):
            changed = deepcopy(items)
            changed[1][-1]["links"][0][0] = relation
            with self.subTest(relation=relation), self.assertRaisesRegex(ContractError, "incompatible_order_bounds"):
                decode_window(s, changed, citations)

    def test_distinct_world_event_and_presentation_scene_cannot_reverse_depiction(self):
        first, second = "The flood occurs.", "A scene depicts the flood."
        s = source("depicts", first + " " + second)
        items = [draft("Flood", first, 0, flags="00000"),
                 draft("Scene", second, 1, kind="scene", flags="00100",
                       extras={"links": [["depicts", 0, "", "", [0, 1]]]})]
        citations = [["supports", first], ["supports", second]]
        packet = decode_window(s, items, citations)
        graph = {key: (row["kind"], row["payload"]) for key, row in packet["drafts"].items()}
        validate_graph(graph)
        reversed_items = deepcopy(items)
        reversed_items[1][-1].pop("links")
        reversed_items[0][-1]["links"] = [["depicts", 1, "", "", [0, 1]]]
        with self.assertRaisesRegex(ContractError, "invalid_narrative_link"):
            decode_window(s, reversed_items, citations)
        reversed_items[0][-1]["links"][0][0] = "before"
        with self.assertRaisesRegex(ContractError, "incompatible_order_domains"):
            decode_window(s, reversed_items, citations)

    def test_distinct_name_holders_and_cross_window_links_survive_global_reconciliation(self):
        first = "Sam the pilot joins the crew."
        second = "Sam the medic is a different person."
        s = source("people", first + " " + second)
        inventories = []
        for ordinal, text, span, holder in ((2, first, (0, len(first)), "pilot"),
                                            (5, second, (len(first)+1, len(s.text)), "medic")):
            packet = decode_window(s, [draft("Sam", text, 0, kind="person", holder=holder)],
                                   [["supports", text]], span=span)
            audit = audit_reading("person", "Sam", text, text, holder=holder)
            inventories.append(align_inventory(s, packet, [audit], paired, ordinal=ordinal))
        a, b = (item["part"]["records"][0]["key"] for item in inventories)
        rows, report = result_projection(inventories, {
            "identity_merges": [{"from": a, "to": b, "reason": "Repeated name"}],
            "additional_links": [{"from": b, "link": link("related_to", a)}],
        })
        self.assertEqual(report["unmapped_readings"], [])
        self.assertEqual(len(rows), 2)
        pilot = next(row for row in rows if row["payload"]["holder"] == "pilot")
        medic = next(row for row in rows if row["payload"]["holder"] == "medic")
        self.assertEqual(medic["dependencies"], [pilot["record_id"]])
        self.assertEqual(medic["payload"]["links"][0]["target"], pilot["record_id"])
        self.assertEqual({anchor["quote"] for anchor in medic["evidence"]}, {second})

    def test_repeated_occurrence_from_overlapping_windows_merges_only_exact_shared_support(self):
        first, shared = "A bird sings.", "The bell rings."
        s = source("overlap", first + " " + shared)
        inventories = []
        for ordinal, span in ((2, (0, len(s.text))), (5, (len(first)+1, len(s.text)))):
            packet = decode_window(s, [draft("Bell", shared, 0)], [["supports", shared]], span=span)
            inventories.append(align_inventory(s, packet, [audit_reading("event", "Bell", shared, shared)],
                                               paired, ordinal=ordinal))
        a, b = (item["part"]["records"][0]["key"] for item in inventories)
        # Exact source ranges may have different private reading IDs but retain identical evidence.
        left, right = (item["part"]["records"][0]["evidence_ids"] for item in inventories)
        support = {identity: "same-source-interval" for identity in left + right}
        rows, report = result_projection(inventories, {
            "identity_merges": [{"from": a, "to": b, "reason": "One overlapping occurrence"}],
        }, evidence_support=support)
        self.assertEqual(report["unmapped_readings"], [])
        self.assertEqual(len(rows), 1)
        self.assertEqual({anchor["quote"] for anchor in rows[0]["evidence"]}, {shared})

    def test_conflicting_source_versions_do_not_merge_merely_on_title(self):
        inventories = []
        for source_id, text, action, holder in (
            ("older", "Mira believes the gate is open.", "reported", "Mira"),
            ("newer", "Jo denies that the gate is open.", "reported", "Jo"),
        ):
            s = source(source_id, text)
            flags = "60200" if holder == "Mira" else "61200"
            packet = decode_window(s, [draft("Gate status", text, 0, kind="claim",
                                            holder=holder, flags=flags)], [["supports", text]])
            audit = audit_reading("claim", "Gate status", text, text, commitment=action, holder=holder)
            inventories.append(align_inventory(s, packet, [audit], paired))
        a, b = (item["part"]["records"][0]["key"] for item in inventories)
        rows, report = result_projection(inventories, {
            "identity_merges": [{"from": a, "to": b, "reason": "Same topic"}],
            "additional_links": [{"from": b, "link": link("opposes", a)}],
        })
        self.assertEqual(report["unmapped_readings"], [])
        self.assertEqual(len(rows), 2)
        self.assertEqual({anchor["source_id"] for row in rows for anchor in row["evidence"]}, {"older", "newer"})
        self.assertEqual(next(row for row in rows if row["payload"]["holder"] == "Jo")["payload"]["links"][0]["relation"], "opposes")

    def test_fabricated_support_or_unselected_source_rejected(self):
        s = source("permitted", "The witness was unable to identify the rider.")
        with self.assertRaisesRegex(ContractError, "direct_transport_ambiguous_locator"):
            decode_window(s, [draft("Named rider", "A named rider", 0)], [["supports", "The rider is Finn."]])
        packet = decode_window(s, [draft("Rider identity", s.text, 0, kind="question", flags="52200")],
                               [["supports", s.text]])
        audit = audit_reading("question", "Rider identity", s.text, s.text, commitment="open")
        inventory = align_inventory(s, packet, [audit], paired)
        result = inventory["part"]
        reading = inventory["readings"]
        run = SimpleNamespace(id=UUID(int=9), source_ids={"permitted"})
        projected = {field: deepcopy(result[field]) for field in ("records", "feedback", "limitations", "unresolved")}
        bad = deepcopy(projected)
        bad["records"][0]["evidence_ids"] = ["fictional"]
        with self.assertRaisesRegex(ContractError, "unverified_synthesis_support"):
            grounded_synthesis(run, canonical(bad), reading, [])
        reading = deepcopy(reading)
        reading[0]["evidence"][0]["source_id"] = "private-other"
        with self.assertRaisesRegex(ContractError, "unselected_synthesis_evidence_source"):
            grounded_synthesis(run, canonical(projected), reading, [])
        reading[0]["evidence"][0]["source_id"] = "permitted"
        reading[0]["evidence"][0]["quote"] = "different quote with same evidence ID"
        with self.assertRaisesRegex(ContractError, "conflicting_synthesis_evidence_identity"):
            grounded_synthesis(run, canonical(projected), reading, [])


class SelectiveCorrectionProjectionTests(TestCase):
    @staticmethod
    def proposal(name, *, decision="accept", refs=(), group="", links=(), evidence=(), kind="event", commitment="asserted"):
        return SimpleNamespace(pk=name, record_id=name, decision=decision, group=group,
                               dependencies=list(refs), kind=kind, evidence=list(evidence),
                               payload={"links": list(links), "commitment": commitment})

    def test_only_reverse_dependency_closure_is_returned_including_pending_bridges(self):
        proposal = self.proposal
        records = [
            proposal("direct-dependent", refs=("corrected",), group="joint"),
            proposal("pending-bridge", decision="pending", refs=("direct-dependent",)),
            proposal("indirect", links=(link("after", "pending-bridge"),)),
            proposal("joint-peer", group="joint", decision="open"),
            proposal("unrelated-approved"),
            proposal("prior-saved", decision="saved", refs=("corrected",)),
        ]
        before = deepcopy(records)
        # The service excludes saved records before walking this closure.
        active = [row for row in records if row.decision != "saved"]
        affected = list(affected_proposals(active, {"corrected"}, set()))
        self.assertEqual({row.pk for row in affected}, {"direct-dependent", "pending-bridge", "indirect", "joint-peer"})
        self.assertEqual({row.pk for row in affected if row.decision in ("accept", "open")},
                         {"direct-dependent", "indirect", "joint-peer"})
        self.assertEqual(records, before)

    def test_exact_question_evidence_holds_only_affected_order_and_not_overlap(self):
        def evidence(identity, start, quote):
            return {"source_id": identity, "start": start, "end": start+len(quote), "quote": quote}
        first, second = evidence("story", 0, "A horn sounds."), evidence("story", 15, "A gate opens.")
        p = self.proposal
        earlier = p("horn", evidence=[first])
        later = p("gate", links=[link("after", "horn")], evidence=[second])
        simultaneous = p("light", links=[link("overlaps", "horn")], evidence=[second])
        question = p("open-order", kind="question", commitment="open",
                     links=[link("related_to", "gate")], evidence=[first, second])
        unrelated = p("other-order", links=[link("after", "horn")],
                      evidence=[evidence("different-source", 15, "A gate opens.")])
        records = [earlier, later, simultaneous, question, unrelated]
        snapshot = deepcopy(records)
        self.assertEqual(proposal_order_questions(records, {"story", "different-source"}), [
            {"owner": "gate", "link_index": 0, "target": "horn", "question": "open-order"}])
        self.assertEqual(proposal_order_questions(records, {"different-source"}), [])
        self.assertEqual(records, snapshot)


class DirectGlobalMergeGuardTests(TestCase):
    def test_typed_and_polarity_conflicts_hold_merge_chain_and_dependencies(self):
        from .direct_pipeline import filter_direct_merges

        claim = "The witness reports that the lock is open."
        s = source("claim", claim)
        packet = decode_window(s, [draft("Lock", claim, 0, kind="claim", holder="witness",
                                        flags="60200")], [["supports", claim]])
        inventory = align_inventory(s, packet, [audit_reading("claim", "Lock", claim, claim,
                                                    commitment="reported", holder="witness")], paired)
        base = inventory["part"]["records"][0]
        records = [{**deepcopy(base), "key": key} for key in ("a", "b", "c", "safe-1", "safe-2", "separate")]
        records[0]["alternatives"] = ["Perhaps the lock is jammed"]
        records[0]["attributes"] = [{"field": "status", "value_kind": "text", "value": "open", "unit": "",
            "polarity": "denied", "commitment": "reported", "qualifier": "", "holder": "witness",
            "time": deepcopy(base["time"])}]
        records[5]["evidence_ids"] = ["different"]
        parts = [{**inventory["part"], "records": records}]
        resolution = {
            "identity_merges": [
                {"from": "a", "to": "b", "reason": "Claim identity on disputed evidence"},
                {"from": "b", "to": "c", "reason": "Repeated claim"},
                {"from": "safe-1", "to": "safe-2", "reason": "Same supported occurrence"},
                {"from": "separate", "to": "safe-1", "reason": "Same title without shared support"},
            ],
            "additional_links": [{"from": "a", "link": link("related_to", "c")}],
            "joint_groups": [{"members": ["b", "c"], "reason": "Assumed same identity"}],
            "feedback": [], "unresolved": [], "limitations": [],
        }
        facets = {"a": ("denied", "reported account"), "b": ("affirmed", "reported account")}
        original = deepcopy((parts, resolution, facets))
        filtered, held = filter_direct_merges(parts, resolution, {}, facets)
        self.assertEqual(filtered["identity_merges"], [])
        self.assertEqual(filtered["additional_links"], [])
        self.assertEqual(filtered["joint_groups"], [])
        self.assertEqual(len(held), 6)
        reasons = {row["request"]["reason"]: row["reasons"] for row in held
                   if row["operation"] == "identity_merge"}
        self.assertIn("different_attributes", reasons["Claim identity on disputed evidence"])
        self.assertIn("different_alternatives", reasons["Claim identity on disputed evidence"])
        self.assertIn("different_polarity_or_frame", reasons["Claim identity on disputed evidence"])
        self.assertIn("connected_to_unresolved_identity", reasons["Repeated claim"])
        self.assertIn("no_shared_verified_support", reasons["Same title without shared support"])
        self.assertEqual(original, (parts, resolution, facets))
        for finding in held:
            self.assertTrue(finding["reading_ids"])
            self.assertTrue(finding["evidence_ids"])
            self.assertTrue(finding["candidate_ids"])
        resolution["identity_merges"].pop()
        filtered, held = filter_direct_merges(parts, resolution, {}, facets)
        self.assertEqual(filtered["identity_merges"], [resolution["identity_merges"][2]])

    def test_prose_polarity_conflict_holds_even_when_typed_fields_equal(self):
        from .direct_pipeline import filter_direct_merges

        s = source("report", "A witness denies owning a lantern.")
        packet = decode_window(s, [draft("Lantern", s.text, 0, kind="claim", flags="61200")],
                               [["supports", s.text]])
        inventory = align_inventory(s, packet, [audit_reading("claim", "Lantern", s.text, s.text,
                                                               commitment="reported")], paired)
        base = inventory["part"]["records"][0]
        a, b = ({**deepcopy(base), "key": key} for key in ("a", "b"))
        a["description"] = "The witness denies ownership."
        b["description"] = "The witness confirms ownership."
        parts = [{**inventory["part"], "records": [a, b]}]
        merge = {"from": "a", "to": "b", "reason": "Assumed identity"}
        resolution = {"identity_merges": [merge], "additional_links": [], "joint_groups": []}
        filtered, held = filter_direct_merges(parts, resolution, {},
                                              {"a": ("denied", "reported"), "b": ("affirmed", "reported")})
        self.assertEqual(filtered["identity_merges"], [])
        self.assertEqual(held[0]["request"], merge)
        self.assertEqual(set(held[0]["reasons"]), {"different_description", "different_polarity_or_frame"})
