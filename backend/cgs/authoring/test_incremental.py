from copy import deepcopy
import unittest

from .incremental import followup_scope


def reading(key, title=None, *, support=None, links=(), source_region=0, description=""):
    return {"key": key, "title": title or f"Identity {key}", "description": description, "holder": "", "kind": "person",
            "source_region": source_region, "evidence": [{"id": f"E{key}", "support_id": support or f"S{key}", "quote": ""}],
            "links": [{"relation": relation, "target": target} for relation, target in links]}


def proposal(key, reading_ids, *, title=None, group="", requires=(), links=(), target="", canonical_ref=""):
    return {"key": key, "title": title or f"Proposal {key}", "reading_ids": list(reading_ids), "group": group,
            "requires": list(requires), "links": [{"relation": relation, "target": target} for relation, target in links],
            "target": target, "canonical_ref": canonical_ref}


def baseline(readings, proposals):
    return {"reading_ids": [row["key"] for row in readings], "records": proposals}


def filler(count=12):
    return [reading(f"F{index}", f"Background {index}", source_region=100 + index) for index in range(count)]


class IncrementalScopeTests(unittest.TestCase):
    def test_context_only_comparison_does_not_regenerate_connected_inventory(self):
        old = [reading(f"R{i}", links=[("related_to", f"R{(i+1)%20}")]) for i in range(20)]
        prior = baseline(old, [proposal(f"P{i}", [f"R{i}"], requires=[f"P{(i+1)%20}"]) for i in range(20)])
        requested = ["R1", "R7", "R8"]
        context = followup_scope(old, prior, challenged_ids=requested, context_only=True)
        self.assertEqual(context["mode"], "incremental")
        self.assertEqual(context["reason"], "targeted_existing_context")
        self.assertEqual(context["reading_ids"], requested)
        self.assertEqual(context["affected_targets"], ["P1", "P7", "P8"])
        correction = followup_scope([*old, reading("N", links=[("qualifies", "R1")])], prior,
                                   challenged_ids=requested, context_only=True)
        self.assertEqual(correction["mode"], "full")

    def test_unchanged_inventory_needs_no_mapping(self):
        old = [reading("A")]
        result = followup_scope(old, baseline(old, [proposal("PA", ["A"])]))
        self.assertEqual(result, {"mode": "incremental", "reason": "unchanged_grounded_inventory", "reading_ids": [], "affected_targets": []})

    def test_independent_new_identity_remains_local(self):
        old = [reading("A", "Existing character"), reading("B", "Old event")]
        data = baseline(old, [proposal("PA", ["A"]), proposal("PB", ["B"])])
        result = followup_scope([*old, reading("N", "New distinct artifact")], data)
        self.assertEqual(result["mode"], "incremental")
        self.assertEqual(result["reading_ids"], ["N"])
        self.assertEqual(result["affected_targets"], [])

    def test_two_reading_scope_can_remain_local_in_small_inventory(self):
        old = [reading("A", "The Seluna"), reading("B", "Unrelated")]
        data = baseline(old, [proposal("PA", ["A"], title="Seluna"), proposal("PB", ["B"])])
        result = followup_scope([*old, reading("N", "seluna")], data)
        self.assertEqual(result["mode"], "incremental")
        self.assertEqual(result["reading_ids"], ["A", "N"])
        self.assertEqual(result["affected_targets"], ["PA"])

    def test_name_match_in_description_preserves_each_ambiguous_identity(self):
        old = [reading("A", "Earlier version"), reading("B", "Second version"), *filler()]
        data = baseline(old, [proposal("PA", ["A"], title="Silversong"), proposal("PB", ["B"], title="Silversong")])
        result = followup_scope([*old, reading("N", "New account", description="Silversong was never seen at the meeting")], data)
        self.assertEqual(result["reading_ids"], ["A", "B", "N"])
        self.assertEqual(result["affected_targets"], ["PA", "PB"])

    def test_transitive_evidence_origins_and_reading_links_close_at_fixed_point(self):
        old = [reading("A", support="shared", links=[("related_to", "B")]),
               reading("B", support="second"), reading("C", support="second"),
               reading("D", links=[("mentions", "C")]), *filler()]
        data = baseline(old, [proposal("PA", ["A"]), proposal("PC", ["C"]), proposal("PD", ["D"])])
        before = deepcopy(data)
        result = followup_scope([*old, reading("N", support="shared")], data)
        self.assertEqual(result["mode"], "incremental")
        self.assertEqual(result["reading_ids"], ["A", "B", "C", "D", "N"])
        self.assertEqual(result["affected_targets"], ["PA", "PC", "PD"])
        self.assertEqual(data, before)

    def test_joint_group_prerequisite_and_dependents_keep_all_supporting_readings(self):
        old = [reading(key) for key in ("A", "B", "C", "D", "E", "F")] + filler(20)
        records = [proposal("PA", ["A"], group="group", requires=["PB"], links=[("qualifies", "PE"), ("mentions", "PF")]),
                   proposal("PB", ["B"]), proposal("PC", ["C"], group="group"), proposal("PD", ["D"], requires=["PC"]),
                   proposal("PE", ["E"]), proposal("PF", ["F"])]
        result = followup_scope(old, baseline(old, records), challenged_ids=["A"])
        self.assertEqual(result["reading_ids"], ["A", "B", "C", "D", "E"])
        self.assertEqual(result["affected_targets"], ["PA", "PB", "PC", "PD", "PE"])

    def test_saved_target_and_canonical_aliases_are_included_without_name_match(self):
        old = [reading("A"), reading("B"), reading("C"), *filler()]
        records = [proposal("PA", ["A"], target="saved-id", canonical_ref="wiki-id"),
                   proposal("PB", ["B"], canonical_ref="wiki-id"),
                   proposal("PC", ["C"], links=[("mentions", "saved-id")])]
        result = followup_scope([*old, reading("N", links=[("qualifies", "saved-id")])], baseline(old, records))
        self.assertEqual(result["reading_ids"], ["A", "B", "C", "N"])
        self.assertEqual(result["affected_targets"], ["PA", "PB", "PC"])

    def test_missing_baseline_reading_or_candidate_support_requires_full_mapping(self):
        old = [reading("A"), reading("B")]
        data = baseline(old, [proposal("PA", ["A"])])
        result = followup_scope([old[0]], data)
        self.assertEqual(result["reason"], "baseline_source_or_candidates_unavailable")
        data["records"][0]["reading_ids"] = ["missing"]
        self.assertEqual(followup_scope(old, data)["mode"], "full")
        self.assertEqual(followup_scope(old, None)["mode"], "full")

    def test_missing_challenged_handle_or_region_cannot_be_silently_skipped(self):
        old = [reading("A"), reading("B")]
        data = baseline(old, [proposal("PA", ["A"])])
        for kwargs in ({"challenged_ids": ["absent"]}, {"broad_region_ids": [99]}):
            result = followup_scope(old, data, **kwargs)
            self.assertEqual(result["reason"], "affected_evidence_scope_unavailable")
            self.assertEqual(result["reading_ids"], ["A", "B"])

    def test_unknown_correction_target_requires_comprehensive_context(self):
        old = [reading("A"), *filler()]
        data = baseline(old, [proposal("PA", ["A"])])
        result = followup_scope([*old, reading("N", "A correction", links=[("supersedes", "unidentified reference")])], data)
        self.assertEqual(result["mode"], "full")
        self.assertEqual(result["reason"], "affected_identity_scope_unavailable")

    def test_unnamed_new_fragment_with_no_inferable_scope_requires_full_mapping(self):
        old = [reading("A"), *filler()]
        result = followup_scope([*old, reading("N", "Someone")], baseline(old, [proposal("PA", ["A"])]))
        self.assertEqual(result["reason"], "affected_identity_scope_unavailable")

    def test_broad_affected_dependency_scope_requires_full_mapping(self):
        old = [reading("A", support="shared"), reading("B", support="shared"), reading("C", support="shared"), reading("D")]
        data = baseline(old, [proposal("PA", ["A"]), proposal("PB", ["B"]), proposal("PC", ["C"])])
        result = followup_scope([*old, reading("N", support="shared")], data)
        self.assertEqual(result["reason"], "affected_dependency_scope_is_broad")
        self.assertEqual(result["reading_ids"], ["A", "B", "C", "D", "N"])
        self.assertEqual(result["affected_targets"], ["PA", "PB", "PC"])

    def test_explicit_broad_region_seeds_each_reading_in_that_region(self):
        old = [reading("A", source_region=12), reading("B", source_region=12), *filler()]
        data = baseline(old, [proposal("PA", ["A"]), proposal("PB", ["B"])])
        result = followup_scope(old, data, broad_region_ids=[12])
        self.assertEqual(result["reading_ids"], ["A", "B"])
        self.assertEqual(result["affected_targets"], ["PA", "PB"])
