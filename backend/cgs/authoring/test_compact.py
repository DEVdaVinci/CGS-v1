from copy import deepcopy
import unittest

from .compact import (compact_partition_context, compact_reading_batch, compact_readings_index, compact_workspace_context,
                      compact_incremental_global_context, plan_compact_batches)
from .compact_output import expand_record


def candidate(key, **changes):
    return expand_record({"key": key, "kind": "note", "title": key, "description": "Complete meaning " + key,
                          "commitment": "open", "operation": "create", "reading_ids": ["R1"], **changes})


def candidate_link(relation, target, role="", qualifier=""):
    return {"relation": relation, "target": target, "role": role, "qualifier": qualifier}


class IncrementalGlobalContextTests(unittest.TestCase):
    def test_complete_directory_and_exact_scoped_rows_with_sparse_ordered_link_details(self):
        attribute = {"field": "Count", "value_kind": "decimal", "value": "0", "unit": "", "polarity": "denied",
                     "commitment": "asserted", "qualifier": "Exact qualifier", "holder": "Witness",
                     "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None}}
        rows = [candidate("earlier:affected", holder="Witness", operation="update", target="saved-id", canonical_ref="wiki-id",
                          links=[candidate_link("related_to", "earlier:boundary", "witness", "Exact scope"),
                                 candidate_link("related_to", "earlier:boundary"),
                                 candidate_link("qualifies", "another-saved-record", "", "Exact external detail")],
                          attributes=[attribute, {**attribute, "field": "Active", "value_kind": "boolean", "value": False, "polarity": "affirmed"}],
                          reading_ids=["R1", "R2"], evidence_ids=["E1", "E2"], group="joint", requires=["earlier:prerequisite"]),
                candidate("earlier:boundary", links=[candidate_link("related_to", "earlier:indirect")]),
                candidate("earlier:prerequisite"), candidate("earlier:group", group="joint"),
                candidate("earlier:incoming", links=[candidate_link("qualifies", "earlier:affected", "", "Incoming meaning")]),
                candidate("earlier:collision", operation="update", target="saved-id"),
                candidate("earlier:canonical", canonical_ref="wiki-id"), candidate("earlier:indirect"),
                candidate("new:one", requires=["earlier:new-boundary"]), candidate("earlier:new-boundary"),
                candidate("earlier:omit", links=[candidate_link("related_to", "earlier:indirect", "role", "Scope")],
                          attributes=[attribute], evidence_ids=["E9"])]
        original = deepcopy(rows)
        context = compact_incremental_global_context(rows, ["earlier:affected"], ["new:one"])
        index = context["index"]
        decoded = {row[0]: dict(zip(index["columns"], row)) for row in index["rows"]}
        self.assertEqual(list(decoded), [row["key"] for row in rows])
        for raw in rows:
            indexed = decoded[raw["key"]]
            role_details = {index: (role, qualifier) for index, role, qualifier in indexed["link_details(index,role,qualifier)"]}
            restored = [{"relation": relation, "target": target, "role": role_details.get(position, ("", ""))[0],
                         "qualifier": role_details.get(position, ("", ""))[1]}
                        for position, (relation, target) in enumerate(indexed["links(relation,target)"])]
            self.assertEqual(restored, raw["links"])
            self.assertEqual(indexed["attributes(field,polarity)"], [[a["field"], a["polarity"]] for a in raw["attributes"]])
            for key in ("kind", "title", "holder", "commitment", "reading_ids", "group", "requires", "target", "canonical_ref", "operation"):
                self.assertEqual(indexed[key], raw[key])
        detailed = {row["key"]: row for row in context["details"]}
        expected = {row["key"]: row for row in rows if row["key"] not in ("earlier:indirect", "earlier:omit")}
        self.assertEqual(detailed, expected)
        self.assertEqual(context["omitted_detail_count"], 2)
        self.assertEqual(context["boundary_detail_count"], 7)
        self.assertEqual(context["boundary_detail_omitted_count"], 0)
        self.assertEqual(rows, original)
        context["details"][0]["attributes"][0]["value"] = "5"
        self.assertEqual(rows, original)

    def test_alias_and_packed_transport_preserve_directory_and_explicit_omissions(self):
        from .candidate_references import CandidateReferences
        from .compact_transport import pack_partition_context, unpack_partition_context
        rows = [candidate("earlier:first", links=[candidate_link("related_to", "earlier:second", "role", "qualifier")]),
                candidate("earlier:second", evidence_ids=["E1"]), candidate("earlier:third")]
        ordinary = {"earlier_proposals": compact_incremental_global_context(rows, ["earlier:first"],
                    required_candidate_ids=["earlier:third"], include_direct_boundary=False)}
        self.assertEqual(ordinary["earlier_proposals"]["boundary_detail_omitted_count"], 1)
        self.assertEqual(ordinary["earlier_proposals"]["omitted_detail_count"], 1)
        self.assertEqual([row["key"] for row in ordinary["earlier_proposals"]["details"]], ["earlier:first", "earlier:third"])
        refs = CandidateReferences(rows)
        aliased = refs.encode_context(ordinary)
        packed = pack_partition_context(aliased)
        self.assertEqual(refs.decode_context(unpack_partition_context(packed)), ordinary)
        self.assertEqual(aliased["earlier_proposals"]["index"]["rows"][0][9], [["related_to", "P2"]])

    def test_no_scope_still_lists_all_identities_and_unknown_or_missing_candidates_fail(self):
        rows = [candidate("first"), candidate("second")]
        result = compact_incremental_global_context(rows)
        self.assertEqual(len(result["index"]["rows"]), 2)
        self.assertEqual(result["details"], [])
        self.assertEqual(result["omitted_detail_count"], 2)
        with self.assertRaisesRegex(ValueError, "unknown_incremental_candidate_detail"):
            compact_incremental_global_context(rows, ["unavailable"])
        with self.assertRaisesRegex(ValueError, "unknown_incremental_candidate_detail"):
            compact_incremental_global_context(rows, new_candidate_ids=["unavailable"])
        with self.assertRaisesRegex(ValueError, "invalid_incremental_candidate_identity"):
            compact_incremental_global_context([rows[0], rows[0]])
        with self.assertRaisesRegex(ValueError, "invalid_incremental_candidate_identity"):
            compact_incremental_global_context([{"title": "Missing key"}])
        with self.assertRaisesRegex(ValueError, "unknown_incremental_candidate_dependency"):
            compact_incremental_global_context([candidate("first", requires=["unavailable"])])


SOURCES = [{"id": "original"}, {"id": "revision", "parent": "original"}, {"id": "other"}]


def anchor(handle, source, support, *, start=0, relation="supports"):
    quote = "Exact wording with\nwhitespace and café."
    return {"id": handle, "source_id": source, "start": start, "end": start + len(quote),
            "quote": quote, "relation": relation, "support_id": support,
            "source_session_id": "private", "source_label": "label"}


def reading(key, title, evidence, *, region=1, description=None, links=()):
    return {"key": key, "kind": "person", "title": title, "description": description or title,
            "commitment": "tentative", "holder": "", "source_region": region, "prior_recheck": None,
            "reading_stage": "extract", "legacy_polarity": False, "evidence": evidence,
            "basis": "contextual", "confidence": "mixed", "qualifiers": ["unresolved"],
            "classifications": ["category"], "attributes": [{"field": "amount", "value": "0", "polarity": "denied"}],
            "time": {"domain": "unknown", "lower": None}, "links": list(links), "alternatives": [], "reason": ""}


class CompactInputTests(unittest.TestCase):
    def test_explicit_candidate_details_survive_narrow_budget_and_global_index(self):
        earlier = [{"key": "P1", "kind": "person", "title": "First", "commitment": "open",
                    "reading_ids": ["R1"], "description": "First supported meaning"},
                   {"key": "P2", "kind": "person", "title": "Distant", "commitment": "open",
                    "reading_ids": ["R99"], "description": "x" * 18000}]
        data = compact_partition_context(self.readings, self.readings[:1], SOURCES, earlier,
                                         required_candidate_ids=["P2"])
        self.assertEqual([row[0] for row in data["earlier_proposals"]["index"]["rows"]], ["P1", "P2"])
        self.assertEqual({row["key"]: row for row in data["earlier_proposals"]["details"]},
                         {row["key"]: row for row in earlier})
        with self.assertRaisesRegex(ValueError, "unknown_required_candidate_detail"):
            compact_partition_context(self.readings, self.readings[:1], SOURCES, earlier,
                                      required_candidate_ids=["unavailable"])

    def test_batch_limits_match_full_serialization_including_shared_and_escaped_evidence(self):
        from .compact_transport import pack_partition_context
        from .compact import _size
        rows = [{**row, "attributes": [], "time": {"domain": "unknown", "description": "",
                 "lower": None, "upper": None, "exact": None}} for row in self.readings]
        for packed in (True, False):
            for count in range(2, len(rows) + 1):
                batch = compact_reading_batch(rows[:count], SOURCES)
                limit = _size(pack_partition_context(batch) if packed else batch)
                for offset in (-1, 0):
                    with self.subTest(count=count, packed=packed, offset=offset):
                        ranges = plan_compact_batches(rows, SOURCES, max_chars=limit + offset, packed=packed)
                        self.assertEqual(ranges[0], (0, count + offset))

    def setUp(self):
        self.shared = anchor("E1", "original", "S1")
        self.direct = {"relation": "qualifies", "target": "R3", "role": "witness", "qualifier": "Exact qualifier"}
        self.readings = [reading("R1", "First", [self.shared], links=[self.direct]),
                         reading("R2", "Rendition", [anchor("E2", "revision", "S1", relation="opposes")], region=50),
                         reading("R3", "Linked", [self.shared], region=75),
                         reading("R4", "Elsewhere", [anchor("E3", "other", "S3")], region=100)]

    def test_compact_batch_preserves_content_and_exact_locator(self):
        original = deepcopy(self.readings)
        data = compact_reading_batch(self.readings, SOURCES)
        self.assertEqual(len(data["evidence_table"]), 3)
        self.assertEqual(data["readings"][0]["evidence"], ["E1"])
        self.assertEqual(data["readings"][2]["evidence"], ["E1"])
        self.assertEqual(data["evidence_table"]["E1"],
                         [0, self.shared["start"], self.shared["end"], "supports", self.shared["quote"], "S1"])
        self.assertEqual(data["evidence_table"]["E2"][3:], ["opposes", self.shared["quote"], "S1"])
        for encoded, raw in zip(data["readings"], self.readings):
            self.assertEqual({k: v for k, v in encoded.items() if k != "evidence"},
                             {k: v for k, v in raw.items() if k != "evidence"})
        self.assertEqual(original, self.readings)

    def test_conflicting_locator_is_not_silently_deduplicated(self):
        self.readings[2] = {**self.readings[2], "evidence": [{**self.shared, "quote": "Other quote"}]}
        with self.assertRaisesRegex(ValueError, "inconsistent_compact_evidence_handle"):
            compact_reading_batch(self.readings, SOURCES)

    def test_preserves_exact_source_when_manifest_lacks_source(self):
        data = compact_reading_batch(self.readings, [])
        self.assertEqual(data["evidence_table"]["E1"][0], "original")

    def test_global_index_contains_every_identity_support_and_typed_link(self):
        index = compact_readings_index(self.readings, source_ids=[source["id"] for source in SOURCES])
        self.assertEqual([row[0] for row in index["rows"]], ["R1", "R2", "R3", "R4"])
        self.assertEqual(index["rows"][0][7], [["qualifies", "R3"]])
        self.assertEqual(index["rows"][1][8], ["S1"])
        self.assertEqual(index["rows"][1][-1], [1])

    def test_related_context_retains_distant_links_and_support(self):
        data = compact_partition_context(self.readings, self.readings[:1], SOURCES)
        self.assertEqual([row["key"] for row in data["readings"]], ["R1"])
        self.assertTrue({"R2", "R3"}.issubset({row["key"] for row in data["related_readings"]}))
        self.assertEqual(data["related_readings"][0]["key"], "R3")
        self.assertEqual(data["related_readings"][0]["evidence"], ["E1"])
        self.assertEqual(len(data["session_index"]["rows"]), len(self.readings))

    def test_distant_lexical_match_is_prioritized_over_unrelated_fill(self):
        detail = reading("R1", "A knight", [self.shared], description="The hitherto unnamed hylomorph appears")
        filler = [reading(f"R{i}", f"Title {i}", [anchor(f"E{i}", "original", f"S{i}")],
                          description="Nearby unrelated observation " + "x" * 1800) for i in range(2, 20)]
        distant = reading("R20", "Unrecognized figure", [anchor("E20", "other", "S20")], region=99,
                          description="This hylomorph appears again after an unknown interval")
        data = compact_partition_context([detail, *filler, distant], [detail], SOURCES)
        self.assertIn("R20", {r["key"] for r in data["related_readings"]})
        self.assertGreater(data["related_detail_omitted_count"], 0)
        broader = compact_partition_context([detail, *filler, distant], [detail], SOURCES, broaden=True)
        self.assertLess(broader["related_detail_omitted_count"], data["related_detail_omitted_count"])

    def test_direct_incoming_outgoing_links_are_mandatory_and_leave_optional_context(self):
        detail = reading("R1", "Distinct hylomorph", [anchor("E1", "original", "S1")],
                         links=[{"relation": "supersedes", "target": "R9", "role": "", "qualifier": "Earlier meaning"}])
        outgoing = reading("R9", "Earlier distinct meaning", [anchor("E9", "other", "S9")],
                           description="x" * 30000)
        incoming = reading("R10", "Distant correction", [anchor("E10", "other", "S10")],
                           description="y" * 30000,
                           links=[{"relation": "qualifies", "target": "R1", "role": "scope", "qualifier": "Actual limitation"}])
        lexical = reading("R11", "Indirect hylomorph", [anchor("E11", "other", "S11")],
                          description="Further hylomorph detail")
        result = compact_partition_context([detail, outgoing, incoming, lexical], [detail], SOURCES)
        related = {row["key"]: row for row in result["related_readings"]}
        self.assertEqual(set(related), {"R9", "R10", "R11"})
        self.assertEqual(related["R9"]["description"], outgoing["description"])
        self.assertEqual(related["R10"]["links"], incoming["links"])
        self.assertEqual(result["related_detail_omitted_count"], 0)

    def test_requested_related_readings_are_exact_and_bypass_budget(self):
        far = reading("R5", "Distant meaning", [anchor("E5", "other", "S5")], region=99, description="x" * 36000)
        second = reading("R6", "Distant companion", [anchor("E6", "revision", "S6")], region=100, description="y" * 36000,
                         links=[{"relation": "qualifies", "target": "R5", "role": "holder", "qualifier": "Exact role and qualifier"}])
        inventory = [*self.readings, far, second]
        data = compact_partition_context(inventory, self.readings[:1], SOURCES, required_related_ids=["R1", "R5", "R6"])
        self.assertEqual([row["key"] for row in data["readings"]], ["R1"])
        related = {row["key"]: row for row in data["related_readings"]}
        self.assertEqual(related["R5"], {**far, "evidence": ["E5"]})
        self.assertEqual(related["R6"], {**second, "evidence": ["E6"]})
        self.assertEqual(data["evidence_table"]["E6"][4], second["evidence"][0]["quote"])
        self.assertNotIn("R1", related)
        with self.assertRaisesRegex(ValueError, "unknown_required_related_reading"):
            compact_partition_context(inventory, self.readings[:1], SOURCES, required_related_ids=["R99"])

    def test_scoped_followup_retains_requested_details_and_complete_link_index(self):
        detail = self.readings[0]
        linked = [reading(f"R{i}", f"Linked {i}", [anchor(f"E{i}", "other", f"S{i}")],
                          description="x" * 30000,
                          links=[{"relation": "qualifies", "target": detail["key"],
                                  "role": "scope", "qualifier": "Exact qualification"}])
                  for i in range(20, 26)]
        inventory = [detail, *linked]
        normal = compact_partition_context(inventory, [detail], SOURCES)
        scoped = compact_partition_context(inventory, [detail], SOURCES, required_related_ids=["R25"],
                                           scoped_link_details=True)
        self.assertEqual(scoped["session_index"], normal["session_index"])
        self.assertEqual(len(normal["related_readings"]), len(linked))
        self.assertLess(len(scoped["related_readings"]), len(linked))
        exact = next(row for row in scoped["related_readings"] if row["key"] == "R25")
        self.assertEqual(exact["links"], linked[-1]["links"])
        self.assertEqual(scoped["evidence_table"]["E25"][4], linked[-1]["evidence"][0]["quote"])

    def test_proposals_and_feedback_keep_global_references_when_detail_is_scoped(self):
        far = reading("R9", "Unrelated", [anchor("E9", "other", "S9")], region=99, description="x" * 14000)
        earlier = [{"key": "P1", "kind": "person", "title": "First", "commitment": "tentative", "reading_ids": ["R1"],
                    "description": "full relevant description", "evidence_ids": ["E1"]},
                   {"key": "P2", "kind": "person", "title": "Unrelated", "commitment": "asserted", "reading_ids": ["R9"],
                    "description": "other full description"}]
        feedback = [{"route": "P3→P1", "reading_ids": ["R1"], "trigger": "first", "resolution": "resolved"},
                    {"route": "P5→P3", "reading_ids": ["R9"], "trigger": "second", "resolution": "unresolved"}]
        result = compact_partition_context([*self.readings, far], self.readings[:1], SOURCES, earlier,
                                           intermediate={"connections": [], "feedback": feedback, "unresolved": ["keep"]},
                                           previous_feedback=feedback)
        self.assertEqual([row[0] for row in result["earlier_proposals"]["index"]["rows"]], ["P1", "P2"])
        self.assertEqual(result["earlier_proposals"]["details"], [{k:v for k,v in earlier[0].items() if k!="evidence_ids"}])
        self.assertEqual(len(result["previous_feedback"]["index"]["rows"]), 2)
        self.assertEqual(result["previous_feedback"]["details"], [{"index": 0, **feedback[0]}])
        self.assertEqual(result["intermediate_interpretation"]["unresolved"], ["keep"])

    def test_global_earlier_index_keeps_typed_links_requires_and_groups_even_when_detail_is_omitted(self):
        far = reading("R9", "Unrelated", [anchor("E9", "other", "S9")], region=99, description="x" * 14000)
        earlier = [{"key": "P1", "kind": "person", "title": "First", "commitment": "tentative", "reading_ids": ["R1"],
                    "description": "full relevant description", "links": [], "requires": [], "group": ""},
                   {"key": "P2", "kind": "person", "title": "Unrelated", "commitment": "asserted", "reading_ids": ["R9"],
                    "description": "other description", "links": [{"relation": "qualifies", "target": "P3"}],
                    "requires": ["P3"], "group": "remote-group"},
                   {"key": "P3", "kind": "person", "title": "Other identity", "commitment": "open", "reading_ids": ["R9"],
                    "description": "another description", "links": [], "requires": [], "group": "remote-group"}]
        data = compact_partition_context([*self.readings, far], self.readings[:1], SOURCES, earlier)
        index = data["earlier_proposals"]["index"]
        by_key = {row[0]: dict(zip(index["columns"], row)) for row in index["rows"]}
        self.assertEqual(by_key["P2"]["links(relation,target)"], [["qualifies", "P3"]])
        self.assertEqual(by_key["P2"]["requires"], ["P3"])
        self.assertEqual(by_key["P3"]["group"], "remote-group")
        self.assertEqual([row["key"] for row in data["earlier_proposals"]["details"]], ["P1"])

    def test_feedback_touching_detailed_readings_retains_full_details_even_over_budget(self):
        feedback = [{"route": "P3→P1", "reading_ids": ["R1"], "trigger": f"trigger {i}", "resolution": "x" * 2000}
                    for i in range(8)]
        result = compact_partition_context(self.readings, self.readings[:1], SOURCES, previous_feedback=feedback)
        self.assertEqual(result["previous_feedback"]["details"], [{"index": index, **row} for index, row in enumerate(feedback)])
        self.assertEqual(result["previous_feedback"]["omitted_detail_count"], 0)

    def test_small_tail_can_share_previous_batch_with_explicit_slack(self):
        rows = [reading(f"R{i}", f"Reading {i}", [anchor(f"E{i}", "original", f"S{i}")]) for i in range(31)]
        self.assertEqual(plan_compact_batches(rows, SOURCES), [(0, 30), (30, 31)])
        self.assertEqual(plan_compact_batches(rows, SOURCES, tail_slack=3), [(0, 31)])
        large_tail = [*rows[:-1], reading("R30", "Long detail", [anchor("E30", "original", "S30")],
                                        description="x"*60000)]
        self.assertEqual(plan_compact_batches(large_tail, SOURCES, tail_slack=3), [(0, 30), (30, 31)])

    def test_batches_are_stable_and_cover_every_reading_even_with_oversized_single_item(self):
        self.assertEqual(plan_compact_batches(self.readings, SOURCES, max_readings=3, max_chars=1),
                         [(0, 1), (1, 2), (2, 3), (3, 4)])
        self.assertEqual(plan_compact_batches(self.readings, SOURCES, max_readings=3), [(0, 3), (3, 4)])
        self.assertEqual(plan_compact_batches([], SOURCES), [])


def workspace_record(identifier, title, *, description="Current description", links=(), canonical=None, changes=None):
    record = {"id": identifier, "kind": "person", "revision": 4, "canonical_id": canonical, "canonical_kind": "person",
              "payload": {"title": title, "description": description, "commitment": "open", "holder": "",
                          "attributes": [{"field": "status", "value": "current"}], "links": list(links)}}
    if changes is not None:
        record["reviewed_changes"] = changes
    return record


def workspace_link(target):
    return {"relation": "qualifies", "target": target, "role": "subject", "qualifier": "current clarification"}


def unrelated_records():
    return [workspace_record(f"unrelated-{index}", f"Unrelated {index}", description="filler " + "x" * 7000)
            for index in range(8)]


class CompactWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.reading = reading("R1", "New account", [anchor("E1", "original", "S1")],
                               description="A correction concerns Seluna and a previously unsettled relationship.")

    def test_small_context_retains_full_current_permitted_values(self):
        context = {"records": [workspace_record("record-1", "Seluna", changes={"removed_attributes": ["role"]})],
                   "wiki_catalog": [], "rejected": []}
        self.assertEqual(compact_workspace_context(context, [self.reading]), context)

    def test_ambiguous_direct_name_keeps_each_record_and_canonical_identity(self):
        first = workspace_record("record-1", "Seluna", canonical="wiki-1", changes={"removed_attributes": ["role"]})
        second = workspace_record("record-2", "Seluna", description="A competing identity with uncertain holder")
        catalog = [{"id": "wiki-1", "kind": "person", "record_type": "entry", "title": "Other canonical title", "overview": "Current reference"},
                   {"id": "wiki-2", "kind": "person", "record_type": "entry", "title": "Unrelated figure", "overview": "x" * 7000}]
        context = {"records": [first, second, *unrelated_records()], "wiki_catalog": catalog, "rejected": []}
        original = deepcopy(context)
        compact = compact_workspace_context(context, [self.reading])
        self.assertEqual(compact["records"], [first, second])
        self.assertEqual(compact["wiki_catalog"], [catalog[0]])
        self.assertEqual(compact["records"][0]["reviewed_changes"], {"removed_attributes": ["role"]})
        self.assertEqual([row[0] for row in compact["record_index"]["rows"]], [row["id"] for row in context["records"]])
        self.assertEqual(compact["record_index"]["rows"][0][8], {"removed_attributes": ["role"]})
        self.assertEqual(compact["omitted_detail_counts"], {"records": 8, "wiki_catalog": 1, "rejected": 0})
        self.assertEqual(context, original)

    def test_explicit_incoming_and_outgoing_distant_links_keep_related_details(self):
        chosen = workspace_record("record-1", "Seluna", links=[workspace_link("distant-1")])
        distant = workspace_record("distant-1", "An older relation", description="Older account of an unnamed participant")
        incoming = workspace_record("distant-2", "A separate event", links=[workspace_link("record-1")])
        related = reading("R9", "Calor", [anchor("E9", "other", "S9")], region=99)
        record_related = workspace_record("record-9", "Calor", description="Cross-source mention")
        context = {"records": [chosen, *unrelated_records(), distant, incoming, record_related], "wiki_catalog": [], "rejected": []}
        data = compact_workspace_context(context, [self.reading], [related])
        self.assertEqual([row["id"] for row in data["records"]], ["record-1", "distant-1", "distant-2", "record-9"])
        indexed = {row[0]: row for row in data["record_index"]["rows"]}
        self.assertEqual(indexed["record-1"][7], [["qualifies", "distant-1"]])
        self.assertEqual(indexed["distant-2"][7], [["qualifies", "record-1"]])

    def test_exact_reading_reference_is_mandatory_without_matching_name(self):
        chosen = workspace_record("ref-10", "Unnamed canonical figure", description="x" * 32000)
        prefix = workspace_record("ref-1", "Separate unrelated figure", description="x" * 32000)
        referring = {**self.reading, "links": [workspace_link("ref-10")]}
        context = {"records": [chosen, prefix], "wiki_catalog": [], "rejected": []}
        data = compact_workspace_context(context, [referring])
        self.assertEqual(data["records"], [chosen])
        self.assertEqual(data["omitted_detail_counts"]["records"], 1)

    def test_rejection_meaning_and_global_signatures_are_preserved_without_prior_values(self):
        prior = {"id": "rejected-1", "kind": "person", "meaning_signature": "meaning-1", "context_signature": "context-1",
                 "source_ids": ["opaque-historical-source-id"], "payload": {"title": "Seluna", "commitment": "open",
                 "description": "A previously refused interpretation", "links": []}}
        distant = {**prior, "id": "rejected-2", "meaning_signature": "meaning-2", "context_signature": "context-2",
                   "payload": {"title": "Another identity", "commitment": "asserted", "description": "x" * 7000, "links": []}}
        edited = workspace_record("record-1", "Seluna", changes={"removed_attributes": ["role"], "previous_values": {"role": "private-old-role"}})
        edited["original"] = {"title": "private-original"}
        context = {"records": [edited, *unrelated_records()], "wiki_catalog": [], "rejected": [prior, distant],
                   "unselected_source": {"text": "private-unselected-source-text"}}
        data = compact_workspace_context(context, [self.reading])
        self.assertEqual(data["rejected"], [prior])
        self.assertEqual([row[4:6] for row in data["rejection_index"]["rows"]], [["meaning-1", "context-1"], ["meaning-2", "context-2"]])
        self.assertEqual(data["records"][0]["reviewed_changes"], {"removed_attributes": ["role"]})
        self.assertNotIn("private-", str(data))

    def test_browsing_context_is_rebuilt_only_from_selected_catalog(self):
        current = {"id": "wiki-1", "kind": "person", "record_type": "entry", "title": "A focused figure", "overview": "Current view"}
        context = {"records": unrelated_records(), "wiki_catalog": [current], "rejected": [],
                   "browsing_context": {**current, "overview": "stale private view", "meaning": "Authorized focus only"}}
        data = compact_workspace_context(context, [self.reading])
        self.assertEqual(data["browsing_context"], {**current, "meaning": "Authorized focus only"})
        self.assertEqual(data["wiki_catalog"], [current])
        context["browsing_context"] = {**current, "id": "unselected", "overview": "unselected private view"}
        data = compact_workspace_context(context, [self.reading])
        self.assertNotIn("browsing_context", data)
        self.assertEqual(data["wiki_catalog"], [])

    def test_broaden_preserves_all_direct_matches_and_adds_optional_graph_details(self):
        links = [workspace_link(f"related-{index}") for index in range(12)]
        chosen = workspace_record("record-1", "Seluna", links=links)
        graph = [workspace_record(f"related-{index}", f"Graph node {index}", description="x" * 7000) for index in range(12)]
        context = {"records": [chosen, *graph], "wiki_catalog": [], "rejected": []}
        compact = compact_workspace_context(context, [self.reading])
        broad = compact_workspace_context(context, [self.reading], broaden=True)
        self.assertEqual(compact["records"][0], chosen)
        self.assertEqual(broad["records"][0], chosen)
        self.assertLess(broad["omitted_detail_counts"]["records"], compact["omitted_detail_counts"]["records"])
        self.assertEqual(broad["record_index"], compact["record_index"])

    def test_required_workspace_ids_keep_exact_authorized_details_even_over_cap(self):
        record = workspace_record("record-1", "Unrelated named figure", description="x" * 32000,
                                  changes={"removed_attributes": ["old role"]})
        wiki = {"id": "wiki-1", "kind": "person", "title": "Distant figure", "record_type": "entry", "overview": "y" * 32000}
        rejection = {"id": "rejected-1", "kind": "person", "meaning_signature": "meaning", "context_signature": "context",
                     "source_ids": [], "payload": {"title": "Old account", "commitment": "open", "description": "z" * 32000, "links": []}}
        context = {"records": [record, *unrelated_records()], "wiki_catalog": [wiki], "rejected": [rejection]}
        data = compact_workspace_context(context, [self.reading], required_ids=["record-1", "wiki-1", "rejected-1"])
        self.assertEqual(data["records"], [record])
        self.assertEqual(data["wiki_catalog"], [wiki])
        self.assertEqual(data["rejected"], [rejection])
        self.assertEqual(data["omitted_detail_counts"], {"records": 8, "wiki_catalog": 0, "rejected": 0})
        with self.assertRaisesRegex(ValueError, "unknown_required_workspace_identity"):
            compact_workspace_context(context, [self.reading], required_ids=["unselected"])
        with self.assertRaisesRegex(ValueError, "unknown_required_workspace_identity"):
            compact_workspace_context({"records": [], "wiki_catalog": [], "rejected": []}, [self.reading], required_ids=["unselected"])


if __name__ == "__main__":
    unittest.main()
