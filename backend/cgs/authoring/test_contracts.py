from io import BytesIO
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
import json

from django.test import SimpleTestCase

from .contracts import (
    ContractError, region_spans, grounded_region, grounded_synthesis,
    quote_anchors, validate_graph, validate_content, ambiguous_attribute_polarity, partition_synthesis, reconcile_partitions,
    fold_partition_records, validate, validate_feedback_actions,
    SYNTHESIS, PARTITION_SYNTHESIS, RECONCILIATION, INTERMEDIATE,
    SYNTHESIS_V4, PARTITION_SYNTHESIS_V4, RECONCILIATION_V4, INTERMEDIATE_V4,
    PARTITION_SYNTHESIS_V5, RECONCILIATION_V5,
)
from .provider import ProviderError, completed_output
from .analysis import partition_context_index, defer_out_of_scope_mutations


def content(title, *, kind="person"):
    return {"kind": kind, "title": title, "description": "A grounded description",
            "commitment": "asserted", "holder": "", "basis": "expressed", "confidence": "strong",
            "qualifiers": [], "classifications": [], "attributes": [],
            "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None},
            "links": [], "alternatives": [], "reason": ""}


def stream(*items):
    return BytesIO(b"".join(b"data: " + json.dumps(item).encode() + b"\n\n" for item in items))


def feedback_action(action, **changes):
    reread = action == "source_reread"
    return {"route": "P3→P1", "trigger": "An ambiguous passage", "reading_ids": ["r1", "r2"],
            "resolution": "Retain the supported interpretation with its qualification.",
            "requires_recheck": reread, "action": action,
            "reread_reading_ids": ["r1"] if reread else [],
            "reread_question": "Does the adjoining sentence identify the speaker?" if reread else "",
            "reread_reason": "unexamined_extent" if reread else "none", **changes}



class IncrementalBoundaryTests(SimpleTestCase):
    def test_distant_revision_is_deferred_with_both_ends_and_other_changes_preserved(self):
        baseline = {"records": [{"key": "prior:a", "reading_ids": ["r1"]},
                                 {"key": "prior:b", "reading_ids": ["r2"]}]}
        outside = {"target": "prior:b", "reading_ids": ["r6"], "changes": {"title": "new"}}
        inside = {"target": "prior:a", "reading_ids": ["r5"], "changes": {"title": "current"}}
        partition = {"records": [], "revisions": [outside, inside], "augmentations": []}
        result = defer_out_of_scope_mutations(partition, baseline, {"prior:a"})
        self.assertEqual(result["revisions"], [inside])
        self.assertEqual(result["context_requests"][0]["reading_ids"], ["r2"])
        self.assertEqual(result["context_requests"][0]["origin_reading_ids"], ["r6"])
        self.assertEqual(partition["revisions"], [outside, inside])

class InterpretationContractTests(SimpleTestCase):
    def test_v4_feedback_fields_are_required_without_invalidating_legacy_output(self):
        empty = {"feedback": [], "unresolved": [], "limitations": []}
        schemas = (
            (SYNTHESIS, SYNTHESIS_V4, {**empty, "records": []}),
            (PARTITION_SYNTHESIS, PARTITION_SYNTHESIS_V4, {**empty, "records": [], "augmentations": []}),
            (RECONCILIATION, RECONCILIATION_V4, {**empty, "identity_merges": [], "additional_links": []}),
            (INTERMEDIATE, INTERMEDIATE_V4, {**empty, "connections": []}),
        )
        required_fields = ("requires_recheck", "action", "reread_reading_ids", "reread_question", "reread_reason")
        item = feedback_action("source_reread")
        old = {key: value for key, value in item.items() if key not in required_fields}
        for base, v4, payload in schemas:
            validate(base, {**payload, "feedback": [old, {**old, "requires_recheck": True}, item]})
            validate(v4, {**payload, "feedback": [item]})
            for field in required_fields:
                with self.subTest(schema=list(payload.keys()), missing=field), self.assertRaisesRegex(
                        ContractError, "invalid_structured_output"):
                    validate(v4, {**payload, "feedback": [{key: value for key, value in item.items() if key != field}]})

    def test_feedback_actions_accept_every_category_and_reread_reason(self):
        items = [feedback_action(action) for action in
                 ("resolved", "context_review", "author_clarification", "outside_source")]
        items.extend(feedback_action("source_reread", reread_reason=reason) for reason in
                     ("unexamined_extent", "recoverable_evidence", "new_context"))
        items.append(dict(items[-1]))
        snapshot = json.dumps(items)
        validate_feedback_actions(items, ["r1", "r2", "r3"])
        self.assertEqual(json.dumps(items), snapshot)

    def test_feedback_actions_reject_unknown_handles_and_invalid_reread_requests(self):
        reread = feedback_action("source_reread")
        no_reread = feedback_action("author_clarification")
        for item, changes, error in (
            (reread, {"reading_ids": ["r1", "missing"]}, "invalid_feedback_reference"),
            (reread, {"reread_reading_ids": ["missing"]}, "invalid_feedback_reference"),
            (reread, {"reread_reading_ids": ["r3"]}, "invalid_feedback_action"),
            (reread, {"reread_reading_ids": []}, "invalid_feedback_action"),
            (reread, {"reread_question": ""}, "invalid_feedback_action"),
            (reread, {"reread_question": "   "}, "invalid_feedback_action"),
            (reread, {"reread_reason": "none"}, "invalid_feedback_action"),
            (reread, {"requires_recheck": False}, "invalid_feedback_action"),
            (no_reread, {"reading_ids": ["missing"]}, "invalid_feedback_reference"),
            (no_reread, {"requires_recheck": True}, "invalid_feedback_action"),
            (no_reread, {"reread_reading_ids": ["r1"]}, "invalid_feedback_action"),
            (no_reread, {"reread_question": "Is the speaker identified?"}, "invalid_feedback_action"),
            (no_reread, {"reread_reason": "new_context"}, "invalid_feedback_action"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ContractError, error):
                validate_feedback_actions([{**item, **changes}], ["r1", "r2", "r3"])

    def test_reconciliation_and_grounding_keep_all_v4_feedback_and_uncertainty(self):
        reread = feedback_action("source_reread", route="P4→P2")
        open_question = feedback_action("author_clarification", route="P5→P3")
        context = feedback_action("context_review", route="P6→P4")
        resolved = feedback_action("resolved", route="P3→P1")
        empty = {"records": [], "unresolved": [], "limitations": [], "augmentations": []}
        part = partition_synthesis({**empty, "feedback": [reread, open_question, context],
                                    "unresolved": ["The author's choice remains open."]}, 5, allow_augmentations=True)
        resolution = {"identity_merges": [], "additional_links": [], "feedback": [reread, resolved],
                      "unresolved": [], "limitations": []}
        result = reconcile_partitions([part], resolution)
        expected = [reread, resolved, reread, open_question, context]
        self.assertEqual(result["feedback"], expected)
        validate(SYNTHESIS_V4, result)
        readings = [{"key": key, **content(key), "evidence": [{"id": f"e-{key}", "source_id": "source"}]}
                    for key in ("r1", "r2")]
        validate_feedback_actions(result["feedback"], (reading["key"] for reading in readings))
        proposals, report = grounded_synthesis(SimpleNamespace(id=uuid4()), json.dumps(result), readings, [])
        self.assertEqual(report["feedback"], expected)
        self.assertEqual(report["unresolved"], part["unresolved"])
        self.assertEqual(len(proposals), 2)

    def test_partition_context_retains_all_reading_handles_and_link_targets(self):
        readings = [{"key": "R1", **content("First"), "description": "A" * 350, "source_region": 0,
                     "evidence": [{"support_id": "S1"}], "links": [{"relation": "related_to", "target": "R2"}]},
                    {"key": "R2", **content("Second"), "description": "B" * 350, "source_region": 1,
                     "evidence": [{"support_id": "S2"}]},
                    {"key": "R3", **content("Third"), "description": "C" * 350, "source_region": 2,
                     "evidence": [{"support_id": "S3"}]}]
        index = partition_context_index(readings, readings[:1])
        self.assertEqual([row["key"] for row in index], ["R1", "R2", "R3"])
        self.assertEqual(index[0]["links"], [["related_to", "R2"]])
        self.assertEqual([len(row["description"]) for row in index], [0, 300, 100])
        self.assertTrue(all(row["description_abbreviated"] for row in index))
        self.assertEqual(len(readings[0]["description"]), 350)

    def test_typed_values_keep_zero_denial_and_unknown_distinct(self):
        payload = content("Gate")
        payload.pop("kind")
        base = {"field": "capacity", "value_kind": "decimal", "value": "0", "unit": "kg",
                "polarity": "affirmed", "commitment": "reported", "qualifier": "", "holder": "Observer",
                "time": payload["time"]}
        payload["attributes"] = [base, {**base, "field": "open", "value_kind": "boolean", "value": False, "unit": ""},
                                 {**base, "field": "height", "value_kind": "unknown", "value": None, "unit": ""},
                                 {**base, "field": "access", "value_kind": "text", "value": "permitted", "unit": "", "polarity": "denied"}]
        validate_content(payload)
        payload["attributes"][2]["value"] = "0"
        with self.assertRaises(ContractError):
            validate_content(payload)

    def test_denial_value_ambiguity_distinguishes_zero_and_boolean_predicate(self):
        for kind, value, polarity, ambiguous in [
            ("boolean", True, "denied", False), ("boolean", False, "affirmed", False),
            ("boolean", False, "denied", True), ("decimal", "0", "affirmed", False),
            ("decimal", "-0.00", "denied", True), ("decimal", "-3.5", "denied", False),
            ("unknown", None, "unknown", False),
        ]:
            with self.subTest(kind=kind, value=value, polarity=polarity):
                self.assertEqual(ambiguous_attribute_polarity({"attributes": [{"value_kind": kind, "value": value,
                                                                                "polarity": polarity}]}), ambiguous)

    def test_regions_cover_every_character_and_bound_overlap(self):
        text = ("x" * 180 + "\n") * 1400 + "end"
        spans = list(region_spans(text, size=1200, overlap=100))
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], len(text))
        self.assertTrue(all(0 < end - start <= 1200 for start, end in spans))
        self.assertTrue(all(previous[1] - following[0] == 100 for previous, following in zip(spans, spans[1:])))

    def test_literal_quote_locator_and_repeat(self):
        source = SimpleNamespace(id=uuid4(), text="Ada met Jo. Ada left.")
        anchors = quote_anchors(source, 0, len(source.text), "Ada", "supports")
        self.assertEqual([(a["start"], a["end"]) for a in anchors], [(0, 3), (12, 15)])
        with self.assertRaises(ContractError):
            quote_anchors(source, 0, 10, "Ada left", "supports")

    def test_unique_whitespace_locator_keeps_exact_source_quote(self):
        source = SimpleNamespace(id=uuid4(), text="Opening. Ada\tmet\n  Jo. Closing.")
        normalized = quote_anchors(source, 0, len(source.text), "Ada met Jo.", "supports")[0]
        exact = quote_anchors(source, 0, len(source.text), "Ada\tmet\n  Jo.", "supports")[0]
        self.assertEqual(normalized, exact)
        self.assertEqual(normalized["quote"], source.text[normalized["start"]:normalized["end"]])
        with self.assertRaises(ContractError):
            quote_anchors(source, 0, len(source.text), "Ada met Joe.", "supports")
        repeated = SimpleNamespace(id=uuid4(), text="Ada\tmet Jo. Ada\nmet Jo.")
        with self.assertRaises(ContractError):
            quote_anchors(repeated, 0, len(repeated.text), "Ada met Jo.", "supports")

    def test_unique_aligned_rendition_shares_support_not_locator(self):
        shared = "Before the meeting Ada climbed upstairs and looked through the window. Jo waited in the courtyard. Ada later left quietly through the back door."
        root = SimpleNamespace(id=uuid4(), text="Original opening. " + shared)
        child = SimpleNamespace(id=uuid4(), text="Other introduction. " + shared + " Ending.", parent=root, lineage_kind="rendition")
        quote = "Jo waited in the courtyard."
        original = quote_anchors(root, 0, len(root.text), quote, "supports")[0]
        rendition = quote_anchors(child, 0, len(child.text), quote, "supports")[0]
        self.assertEqual(original["support_id"], rendition["support_id"])
        self.assertNotEqual(original["id"], rendition["id"])

    def test_source_recheck_recovers_only_verified_locators_and_keeps_coverage_partial(self):
        source = SimpleNamespace(id=uuid4(), text="Opening. Ada\tmet\n Jo. Closing.")
        region = SimpleNamespace(run_id=uuid4(), ordinal=3, source=source, start=0, end=len(source.text))
        raw = {"readings": [
            {"key": "a", **content("Ada"), "evidence": [{"quote": "Ada met Jo", "relation": "supports"},
                                                       {"quote": "unverified-a", "relation": "qualifies"}],
             "links": [{"relation": "related_to", "target": "b", "role": "", "qualifier": ""},
                       {"relation": "related_to", "target": "c", "role": "", "qualifier": ""},
                       {"relation": "mentions", "target": "external", "role": "", "qualifier": ""}]},
            {"key": "b", **content("Unlocated"), "evidence": [{"quote": "unverified-b", "relation": "supports"}]},
            {"key": "c", **content("Closing"), "confidence": "weak",
             "evidence": [{"quote": "Closing.", "relation": "supports"}],
             "links": [{"relation": "mentions", "target": "b", "role": "", "qualifier": ""}]},
        ], "coverage": "checked", "unresolved": ["Original question."], "limits": ["Original limitation."]}
        with self.assertRaisesRegex(ContractError, "unverified_evidence_locator"):
            grounded_region(region, json.dumps(raw))
        result = grounded_region(region, json.dumps(raw), recover_invalid_quotes=True)
        self.assertEqual(result["coverage"], "partial")
        self.assertEqual(result["quote_recovery"], {"rejected_quotes": 2, "affected_readings": 2, "omitted_readings": 1,
                                                   "removed_links": 2, "retained_readings": 2, "retained_anchors": 2})
        self.assertEqual(result["limits"][0], raw["limits"][0])
        self.assertEqual(result["unresolved"][0], raw["unresolved"][0])
        self.assertIn("remain unresolved", result["unresolved"][-1])
        left, right = result["readings"]
        self.assertEqual([left["title"], right["title"]], ["Ada", "Closing"])
        self.assertEqual(left["evidence"], quote_anchors(source, 0, len(source.text), "Ada\tmet\n Jo", "supports"))
        self.assertEqual(right["evidence"], quote_anchors(source, 0, len(source.text), "Closing.", "supports"))
        self.assertEqual([link["target"] for link in left["links"]], [right["key"], "external"])
        self.assertEqual(right["links"], [])
        self.assertEqual(left["confidence"], "mixed")
        self.assertEqual(right["confidence"], "weak")
        self.assertEqual(left["commitment"], "asserted")
        self.assertIn("remain unresolved", left["qualifiers"][-1])
        self.assertNotIn("unverified-a", json.dumps(result))
        self.assertNotIn("unverified-b", json.dumps(result))

    def test_source_recheck_refuses_fully_unlocated_readings_and_malformed_schema(self):
        source = SimpleNamespace(id=uuid4(), text="Verified fact.")
        region = SimpleNamespace(run_id=uuid4(), ordinal=3, source=source, start=0, end=len(source.text))
        raw = {"readings": [{"key": "a", **content("Candidate"), "evidence": [{"quote": "Unlocated", "relation": "supports"}]}],
               "coverage": "checked", "unresolved": [], "limits": []}
        with self.assertRaisesRegex(ContractError, "unverified_evidence_locator"):
            grounded_region(region, json.dumps(raw), recover_invalid_quotes=True)
        raw["readings"][0]["evidence"] = [{"quote": "Verified fact.", "relation": "invalid"}]
        with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
            grounded_region(region, json.dumps(raw), recover_invalid_quotes=True)
        raw["readings"][0]["evidence"] = [{"quote": "Verified fact.", "relation": "supports"}]
        self.assertEqual(grounded_region(region, json.dumps(raw), recover_invalid_quotes=True),
                         grounded_region(region, json.dumps(raw)))

    def test_source_recheck_preserves_full_notice_lists_within_original_bounds(self):
        source = SimpleNamespace(id=uuid4(), text="Verified fact.")
        region = SimpleNamespace(run_id=uuid4(), ordinal=3, source=source, start=0, end=len(source.text))
        raw = {"readings": [{"key": "a", **content("Candidate"),
                            "qualifiers": [f"Qualifier {i}" for i in range(40)],
                            "evidence": [{"quote": "Verified fact.", "relation": "supports"},
                                         {"quote": "Unlocated", "relation": "supports"}]}],
               "coverage": "checked", "unresolved": [f"Question {i}" for i in range(60)],
               "limits": [f"Limit {i}" for i in range(20)]}
        result = grounded_region(region, json.dumps(raw), recover_invalid_quotes=True)
        for original, recovered in [(raw["limits"], result["limits"]), (raw["unresolved"], result["unresolved"]),
                                    (raw["readings"][0]["qualifiers"], result["readings"][0]["qualifiers"])]:
            self.assertEqual(len(original), len(recovered))
            self.assertEqual(original[:-1], recovered[:-1])
            self.assertTrue(recovered[-1].startswith(original[-1] + "\n"))
        raw["limits"] = ["x" * 1500] * 20
        with self.assertRaisesRegex(ContractError, "quote_recovery_limit"):
            grounded_region(region, json.dumps(raw), recover_invalid_quotes=True)

    def test_synthesis_requires_grounding_and_resolves_links(self):
        run = SimpleNamespace(id=uuid4())
        source = SimpleNamespace(id=uuid4(), text="Ada meets Jo. They may visit the city.")
        region = SimpleNamespace(run_id=run.id, ordinal=0, source=source, start=0, end=len(source.text))
        raw = {"readings": [
            {"key": "a", **content("Ada"), "evidence": [{"quote": "Ada", "relation": "supports"}]},
            {"key": "b", **content("Jo"), "evidence": [{"quote": "Jo", "relation": "supports"}]},
        ], "coverage": "checked", "unresolved": [], "limits": []}
        readings = grounded_region(region, json.dumps(raw))["readings"]
        a, b = readings
        def proposal(key, reading):
            return {"key": key, **content(reading["title"]), "evidence_ids": [reading["evidence"][0]["id"]],
                    "reading_ids": [reading["key"]], "operation": "create", "target": "", "group": "", "requires": []}
        left, right = proposal("a", a), proposal("b", b)
        left["links"] = [{"relation": "related_to", "target": "b", "role": "", "qualifier": ""}]
        result = {"records": [left, right], "feedback": [], "limitations": [], "unresolved": []}
        proposals, _ = grounded_synthesis(run, json.dumps(result), readings, [])
        self.assertEqual(proposals[0]["payload"]["links"][0]["target"], proposals[1]["record_id"])
        self.assertEqual(proposals[0]["dependencies"], [proposals[1]["record_id"]])
        left["evidence_ids"] = []
        inherited, _ = grounded_synthesis(run, json.dumps(result), readings, [])
        self.assertEqual(inherited[0]["evidence"], a["evidence"])
        left["evidence_ids"] = [a["evidence"][0]["id"]]
        left["reading_ids"] = [a["key"], b["key"]]
        with self.assertRaises(ContractError):
            grounded_synthesis(run, json.dumps(result), readings, [])
        left["reading_ids"] = [a["key"]]
        left["evidence_ids"] = [b["evidence"][0]["id"]]
        with self.assertRaises(ContractError):
            grounded_synthesis(run, json.dumps(result), readings, [])

    def test_unmapped_reading_is_retained(self):
        run = SimpleNamespace(id=uuid4())
        reading = {"key": str(uuid4()), **content("Unknown", kind="question"),
                   "evidence": [{"id": "one", "source_id": "source"}]}
        result = {"records": [], "feedback": [], "limitations": [], "unresolved": []}
        proposals, report = grounded_synthesis(run, json.dumps(result), [reading], [])
        self.assertEqual(report["unmapped_readings"], [reading["key"]])
        self.assertEqual(proposals[0]["kind"], "question")

    def test_order_and_containment_are_checked_after_combining(self):
        a, b = str(uuid4()), str(uuid4())
        left, right = content("A", kind="scene"), content("B", kind="scene")
        left.pop("kind"); right.pop("kind")
        left["links"] = [{"relation": "before", "target": b, "role": "", "qualifier": ""}]
        right["links"] = [{"relation": "before", "target": a, "role": "", "qualifier": ""}]
        with self.assertRaisesRegex(ContractError, "cyclic_draft_order_or_containment"):
            validate_graph({a: ("scene", left), b: ("scene", right)})
        right["links"] = [{"relation": "mentions", "target": a, "role": "", "qualifier": ""}]
        validate_graph({a: ("scene", left), b: ("scene", right)})

    def test_partition_reconciliation_does_not_merge_distinct_occurrences(self):
        def raw(key, evidence_id):
            return {"records": [{"key": key, **content("Visit", kind="event"), "evidence_ids": [evidence_id],
                                  "reading_ids": ["reading-" + evidence_id], "group": "", "requires": [],
                                  "operation": "create", "target": ""}],
                    "feedback": [], "unresolved": [], "limitations": []}
        parts = [partition_synthesis(raw("visit", "one"), 5), partition_synthesis(raw("visit", "two"), 6)]
        resolution = {"identity_merges": [{"from": "5:visit", "to": "6:visit", "reason": "similar title"}],
                      "additional_links": [], "feedback": [], "unresolved": [], "limitations": []}
        result = reconcile_partitions(parts, resolution)
        self.assertEqual(len(result["records"]), 2)

    def test_partition_augmentation_folds_support_without_creating_a_draft_record(self):
        readings = [{"key": f"r{i}", "evidence": [{"id": f"e{i}", "support_id": "shared" if i < 3 else "other"}]}
                    for i in range(1, 4)]
        base = {"key": "a", **content("Ada"), "operation": "create", "target": "", "group": "joint", "requires": [],
                "reading_ids": ["r1"]}
        attribute = {"field": "capacity", "value_kind": "decimal", "value": "0", "unit": "kg",
                     "polarity": "affirmed", "commitment": "reported", "qualifier": "", "holder": "Observer",
                     "time": base["time"]}
        base["attributes"] = [attribute]
        empty = {"feedback": [], "unresolved": [], "limitations": [], "augmentations": []}
        prior = partition_synthesis({**empty, "records": [base]}, 5, readings=readings[:1], allow_augmentations=True)
        original = json.dumps(prior, sort_keys=True)
        other = {"key": "b", **content("Jo"), "operation": "create", "target": "", "group": "", "requires": [],
                 "reading_ids": ["r3"], "links": [{"relation": "related_to", "target": "5:a", "role": "friend", "qualifier": ""}]}
        addition = {"target": "5:a", "kind": "person", "reading_ids": ["r2"], "reason": "Same named individual.",
                    "description": "A later supported detail.", "qualifiers": ["At the later stage."],
                    "attributes": [attribute, {**attribute, "value": "2", "commitment": "tentative", "holder": "Author"}],
                    "alternatives": ["The reported value could change."], "classifications": ["Friend"], "requires": ["b"],
                    "links": [{"relation": "related_to", "target": "b", "role": "friend", "qualifier": "Later detail"}]}
        feedback = [{"route": route, "trigger": "Later evidence", "reading_ids": ["r1", "r2"],
                     "resolution": "Preserve the scoped reading", "requires_recheck": False}
                    for route in ("P3→P1", "P4→P2", "P5→P3", "P6→P4")]
        current = partition_synthesis({**empty, "records": [other], "augmentations": [addition], "feedback": feedback},
                                      6, readings=readings[1:], all_reading_ids={r["key"] for r in readings},
                                      previous=[prior], allow_augmentations=True)
        self.assertEqual(json.dumps(prior, sort_keys=True), original)
        folded = fold_partition_records([prior, current])
        self.assertEqual([row["key"] for row in folded], ["5:a", "6:b"])
        self.assertEqual(folded[0]["reading_ids"], ["r1", "r2"])
        self.assertEqual(folded[0]["evidence_ids"], ["e1", "e2"])
        self.assertEqual(folded[0]["attributes"], addition["attributes"])
        self.assertEqual(folded[0]["links"][0]["target"], "6:b")
        self.assertEqual(folded[0]["requires"], ["6:b"])
        self.assertEqual(folded[0]["description"], base["description"] + "\n" + addition["description"])
        self.assertEqual(folded[0]["qualifiers"], addition["qualifiers"])
        self.assertEqual(folded[0]["classifications"], addition["classifications"])
        self.assertEqual(folded[0]["alternatives"], addition["alternatives"])
        self.assertEqual(folded[0]["group"], "5:joint")
        for field in ("operation", "target", "time", "commitment", "holder", "kind", "title"):
            self.assertEqual(folded[0][field], base[field])
        resolution = {"identity_merges": [], "additional_links": [], "feedback": [], "unresolved": [], "limitations": []}
        result = reconcile_partitions([prior, current], resolution)
        proposals, report = grounded_synthesis(SimpleNamespace(id=uuid4()), json.dumps(result), readings, [])
        self.assertEqual(len(proposals), 2)
        self.assertEqual(report["unmapped_readings"], [])
        self.assertEqual(report["feedback"], feedback)
        self.assertEqual(proposals[0]["evidence"], [readings[0]["evidence"][0], readings[1]["evidence"][0]])
        self.assertEqual(proposals[0]["dependencies"], [proposals[1]["record_id"]])
        self.assertEqual(proposals[0]["payload"]["links"][0]["target"], proposals[1]["record_id"])
        self.assertEqual(json.dumps(prior, sort_keys=True), original)

    def test_partition_augmentation_checks_exact_scope_and_references(self):
        reading = {"key": "r1", "evidence": [{"id": "e1"}]}
        later = {"key": "r2", "evidence": [{"id": "e2"}]}
        unrelated = {"key": "r3", "evidence": [{"id": "e3"}]}
        saved_id = str(uuid4())
        base = {"key": "a", **content("Ada"), "operation": "update", "target": saved_id, "group": "", "requires": [],
                "reading_ids": ["r1"]}
        existing = [{"id": saved_id, "kind": "person"}]
        empty = {"feedback": [], "unresolved": [], "limitations": [], "augmentations": []}
        prior = partition_synthesis({**empty, "records": [base]}, 5, readings=[reading], existing=existing,
                                    allow_augmentations=True)
        original = json.dumps(prior, sort_keys=True)
        addition = {"target": "5:a", "kind": "person", "reading_ids": ["r2"], "reason": "Same person."}
        valid = partition_synthesis({**empty, "records": [], "augmentations": [dict(addition)]}, 6, readings=[later],
                                    previous=[prior], allow_augmentations=True)
        folded = fold_partition_records([prior, valid])[0]
        self.assertEqual((folded["operation"], folded["target"]), ("update", saved_id))
        for bad, code in [
            ({"target": saved_id}, "invalid_partition_augmentation_target"),
            ({"target": "nonexistent"}, "invalid_partition_augmentation_target"),
            ({"kind": "event"}, "invalid_partition_augmentation_target"),
            ({"reading_ids": ["r1"]}, "invalid_partition_evidence"),
            ({"evidence_ids": ["e3"]}, "invalid_partition_evidence"),
            ({"reading_ids": ["r2", "r3"], "evidence_ids": ["e2"]}, "invalid_partition_evidence"),
            ({"links": [{"relation": "related_to", "target": "missing", "role": "", "qualifier": ""}]}, "invalid_partition_reference"),
            ({"links": [{"relation": "supports", "target": "5:a", "role": "", "qualifier": ""}]}, "invalid_partition_reference"),
            ({"requires": ["5:a"]}, "invalid_partition_dependency"),
            ({"requires": ["missing"]}, "invalid_partition_dependency"),
            ({"commitment": "hypothetical"}, "invalid_structured_output"),
            ({"group": "new-group"}, "invalid_structured_output"),
        ]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ContractError, code):
                partition_synthesis({**empty, "records": [], "augmentations": [{**addition, **bad}]}, 6,
                                    readings=[later, unrelated], previous=[prior], existing=existing, allow_augmentations=True)
        other = {**base, "key": "b", "reading_ids": ["r2"], "evidence_ids": [], "operation": "create", "target": ""}
        for forbidden_target in ("b", "6:b"):
            with self.subTest(forbidden_target=forbidden_target), self.assertRaisesRegex(ContractError, "invalid_partition_augmentation_target"):
                partition_synthesis({**empty, "records": [dict(other)], "augmentations": [{**addition, "target": forbidden_target}]}, 6,
                                    readings=[later], previous=[prior], existing=existing, allow_augmentations=True)
        for shadowed_key in ("5:a", saved_id):
            with self.subTest(shadowed_key=shadowed_key), self.assertRaisesRegex(ContractError, "invalid_partition_identity"):
                partition_synthesis({**empty, "records": [{**other, "key": shadowed_key}]}, 6,
                                    readings=[later], previous=[prior], existing=existing, allow_augmentations=True)
        self.assertEqual(json.dumps(prior, sort_keys=True), original)

    def test_partition_augmentation_refuses_overflow_without_losing_provenance(self):
        readings = [{"key": f"r{i}", "evidence": [{"id": f"e{i}"}]} for i in range(101)]
        base = {"key": "a", **content("Ada"), "operation": "create", "target": "", "group": "", "requires": [],
                "reading_ids": [r["key"] for r in readings[:100]]}
        empty = {"feedback": [], "unresolved": [], "limitations": [], "augmentations": []}
        prior = partition_synthesis({**empty, "records": [base]}, 5, readings=readings[:100], allow_augmentations=True)
        original = json.dumps(prior, sort_keys=True)
        addition = {"target": "5:a", "kind": "person", "reading_ids": ["r100"], "reason": "Same person."}
        with self.assertRaisesRegex(ContractError, "partition_augmentation_limit"):
            partition_synthesis({**empty, "records": [], "augmentations": [addition]}, 6, readings=readings[100:],
                                previous=[prior], allow_augmentations=True)
        self.assertEqual(json.dumps(prior, sort_keys=True), original)
        self.assertEqual(len(fold_partition_records([prior])[0]["evidence_ids"]), 100)

    def test_legacy_partition_does_not_accept_internal_augmentations(self):
        empty = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
        self.assertEqual(partition_synthesis(empty, 5), empty)
        with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
            partition_synthesis({**empty, "augmentations": []}, 5)

    def test_v5_revision_preserves_identity_provenance_and_unchanged_fields(self):
        old = {"key": "r1", "evidence": [{"id": "e1"}]}
        new = {"key": "r2", "evidence": [{"id": "e2"}]}
        base = {"key": "visit", **content("Tentative visit", kind="event"), "operation": "create",
                "target": "", "group": "joint", "requires": [], "reading_ids": ["r1"],
                "holder": "Original witness", "commitment": "tentative",
                "qualifiers": ["A later source may clarify the event."]}
        untouched = {"key": "unrelated", **content("Other event", kind="event"), "operation": "create",
                     "target": "", "group": "", "requires": [], "reading_ids": ["r1"]}
        empty = {"records": [], "augmentations": [], "revisions": [], "feedback": [],
                 "unresolved": [], "limitations": []}
        prior = partition_synthesis({**empty, "records": [base, untouched]}, "first-0", readings=[old],
                                    allow_augmentations=True, allow_revisions=True)
        frozen = deepcopy(prior)
        key = prior["records"][0]["key"]
        other = prior["records"][1]["key"]
        correction = {"target": key, "kind": "event", "reading_ids": ["r2"], "reason": "Clarified in later source",
                      "changes": {"title": "Confirmed visit", "commitment": "asserted", "qualifiers": [],
                                  "links": [{"relation": "before", "target": other, "role": "", "qualifier": "Chronology"}]}}
        current = partition_synthesis({**empty, "revisions": [correction]}, "second-0", readings=[new],
                                      previous=[prior], allow_augmentations=True, allow_revisions=True)
        changed, unchanged = fold_partition_records([prior, current])
        self.assertEqual(prior, frozen)
        self.assertEqual(unchanged, frozen["records"][1])
        self.assertEqual(changed["key"], key)
        self.assertEqual(changed["operation"], "create")
        self.assertEqual(changed["group"], frozen["records"][0]["group"])
        self.assertEqual(changed["holder"], "Original witness")
        self.assertEqual(changed["title"], "Confirmed visit")
        self.assertEqual(changed["commitment"], "asserted")
        self.assertEqual(changed["qualifiers"], [])
        self.assertEqual(changed["reading_ids"], ["r1", "r2"])
        self.assertEqual(set(changed["evidence_ids"]), {"e1", "e2"})
        self.assertEqual(changed["links"][0]["target"], other)
        resolution = {"identity_merges": [], "additional_links": [], "joint_groups": [], "feedback": [],
                      "unresolved": [], "limitations": [], "resynthesis_required": False, "resynthesis_reason": ""}
        validate(RECONCILIATION_V5, resolution)
        result = reconcile_partitions([prior, current], {k: v for k, v in resolution.items() if not k.startswith("resynthesis_")})
        self.assertEqual(result["records"], [changed, unchanged])

    def test_v5_revision_rejects_out_of_scope_or_invalid_meaning_edits(self):
        read = {"key": "r1", "evidence": [{"id": "e1"}]}
        later = {"key": "r2", "evidence": [{"id": "e2"}]}
        base = {"key": "event", **content("Event", kind="event"), "operation": "create",
                "target": "", "group": "", "requires": [], "reading_ids": ["r1"]}
        empty = {"records": [], "augmentations": [], "revisions": [], "feedback": [],
                 "unresolved": [], "limitations": []}
        prior = partition_synthesis({**empty, "records": [base]}, "first-1", readings=[read],
                                    allow_augmentations=True, allow_revisions=True)
        frozen = deepcopy(prior)
        key = prior["records"][0]["key"]
        revision = {"target": key, "kind": "event", "reading_ids": ["r2"], "reason": "Later clarification",
                    "changes": {"commitment": "tentative"}}
        for changes, error in (
            ({"target": "missing"}, "invalid_partition_revision_target"),
            ({"kind": "person"}, "invalid_partition_revision_target"),
            ({"reading_ids": ["r1"]}, "invalid_partition_evidence"),
            ({"evidence_ids": ["e1"]}, "invalid_partition_evidence"),
            ({"changes": {}}, "invalid_partition_revision_target"),
            ({"changes": {"group": "different"}}, "invalid_structured_output"),
            ({"changes": {"operation": "update"}}, "invalid_structured_output"),
            ({"changes": {"links": [{"relation": "before", "target": "missing",
                                     "role": "", "qualifier": ""}]}}, "invalid_partition_reference"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ContractError, error):
                partition_synthesis({**empty, "revisions": [{**revision, **changes}]}, "second-1",
                                    readings=[later], previous=[prior],
                                    allow_augmentations=True, allow_revisions=True)
        with self.assertRaisesRegex(ContractError, "invalid_partition_revision_target"):
            partition_synthesis({**empty, "augmentations": [{"target": key, "kind": "event",
                                "reading_ids": ["r2"], "reason": "Same evidence"}], "revisions": [revision]},
                                "second-1", readings=[later], previous=[prior],
                                allow_augmentations=True, allow_revisions=True)
        self.assertEqual(prior, frozen)
        validate(PARTITION_SYNTHESIS_V5, empty)
        with self.assertRaisesRegex(ContractError, "invalid_structured_output"):
            validate(PARTITION_SYNTHESIS_V4, empty)


class StreamContractTests(SimpleTestCase):
    def test_completed_response_uses_terminal_content(self):
        output = {"type": "response.completed", "response": {"status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": '{"ok":true}'}]}
        ], "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}}}
        self.assertEqual(completed_output(stream({"type": "response.output_text.delta", "delta": "partial"}, output)),
                         ('{"ok":true}', {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}))

    def test_partial_stream_is_not_a_result(self):
        with self.assertRaisesRegex(ProviderError, "interrupted_provider_stream"):
            completed_output(stream({"type": "response.output_text.delta", "delta": '{"ok":true}'}))
        with self.assertRaisesRegex(ProviderError, "subscription_sharing_usage_limit_exceeded"):
            completed_output(stream({"type": "response.output_text.delta", "delta": "partial"},
                                    {"type": "response.failed", "response": {"error": {
                                        "code": "subscription_sharing_usage_limit_exceeded"}}}))
