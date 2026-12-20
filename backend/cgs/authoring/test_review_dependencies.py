"""Pure synthetic selective-save dependency preview checks."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase

from .contracts import ContractError
from .review_dependencies import preview_save_dependencies


def proposal(n, *, record=None, dependencies=(), links=(), group="", decision="accept"):
    return SimpleNamespace(id=f"p{n:03}", record_id=record or f"r{n:03}",
                           payload={"title": f"Record {n}", "links": [{"target": target} for target in links]},
                           group=group, decision=decision, dependencies=list(dependencies), review_revision=2)


def save_structure_ok(proposals, active, selected):
    """Independent transcription of the group/record/proposal checks in save_selection."""
    chosen = [p for p in proposals if p.id in selected]
    chosen_records = {p.record_id for p in chosen}
    saved = {p.record_id for p in proposals if p.decision == "saved"}
    if len(chosen) != len(selected):
        return False
    for p in chosen:
        if p.group and any(other.group == p.group and other.id not in selected and other.decision != "saved"
                           for other in proposals):
            return False
        if (set(p.dependencies) | {link["target"] for link in p.payload["links"]}) - (chosen_records | active):
            return False
        if set(p.dependencies) - (chosen_records | saved):
            return False
    return True


class DependencyPreviewTests(TestCase):
    def test_129_chain_and_independent_group(self):
        chain = [proposal(i, dependencies=[f"r{i+1:03}"] if i < 128 else []) for i in range(129)]
        independent = [proposal(200, group="separate"), proposal(201, group="separate", decision="defer")]
        all_rows = chain + independent
        snapshot = deepcopy(all_rows)
        result = preview_save_dependencies(all_rows, [], ["p000"])
        self.assertEqual(result["scope"], "structural_dependency_preview")
        self.assertEqual((result["selected_count"], result["closure_count"], result["additional_count"]), (1, 129, 128))
        self.assertEqual(result["additional"][0]["reasons"][0]["parent_title"], "Record 0")
        self.assertFalse(result["non_approved"])
        self.assertTrue(save_structure_ok(all_rows, set(), set(result["closure_ids"])))
        self.assertFalse(save_structure_ok(all_rows, set(), {"p000"}))
        self.assertEqual(snapshot, all_rows)
        separate = preview_save_dependencies(all_rows, [], ["p200"])
        self.assertEqual(separate["closure_ids"], ["p200", "p201"])
        self.assertEqual(separate["non_approved"][0]["decision"], "defer")
        self.assertTrue(separate["requires_fresh_save_check"])

    def test_active_link_does_not_require_update_but_dependency_does(self):
        rows = [proposal(1, links=["r002", "r003"]),
                proposal(2, decision="pending"), proposal(3, decision="reject")]
        active = {"r002", "r003"}
        preview = preview_save_dependencies(rows, active, ["p001"])
        self.assertEqual(preview["closure_ids"], ["p001"])
        self.assertTrue(save_structure_ok(rows, active, set(preview["closure_ids"])))
        rows[0].dependencies = ["r002"]
        preview = preview_save_dependencies(rows, active, ["p001"])
        self.assertEqual(preview["closure_ids"], ["p001", "p002"])
        self.assertEqual(preview["additional"][0]["reasons"][0]["type"], "dependency")
        self.assertEqual(len(preview["additional"][0]["reasons"]), 1)
        self.assertEqual(preview["non_approved"][0]["decision"], "pending")
        self.assertTrue(save_structure_ok(rows, active, set(preview["closure_ids"])))

    def test_active_and_saved_are_independent_requirements(self):
        rows = [proposal(1, dependencies=["r002", "r003", "r004"], links=["r005"]),
                proposal(2, decision="saved"), proposal(3, decision="saved")]
        active = {"r002", "r004", "r005"}
        result = preview_save_dependencies(rows, active, ["p001"])
        self.assertEqual(result["closure_ids"], ["p001"])
        self.assertEqual({(r["target_record_id"], r["code"]) for r in result["unresolved"]},
                         {("r003", "missing_active_record"), ("r004", "missing_required_proposal")})
        self.assertFalse(result["structural_complete"])
        self.assertFalse(save_structure_ok(rows, active, set(result["closure_ids"])))
        rows[0].dependencies.remove("r004")
        result = preview_save_dependencies(rows, active | {"r003"}, ["p001"])
        self.assertTrue(result["structural_complete"])
        self.assertTrue(save_structure_ok(rows, active | {"r003"}, set(result["closure_ids"])))

    def test_cycle_groups_and_rejected_members_remain_required(self):
        rows = [proposal(1, links=["r002"], group="joint"),
                proposal(2, dependencies=["r001"], group="joint", decision="reject"),
                proposal(3, group="joint", decision="saved"),
                proposal(4, group="joint", decision="open")]
        result = preview_save_dependencies(rows, [], ["p001"])
        self.assertEqual(result["closure_ids"], ["p001", "p002", "p004"])
        self.assertEqual({r["type"] for r in result["additional"][0]["reasons"]}, {"joint_group", "link"})
        self.assertEqual(result["non_approved"][0]["id"], "p002")
        self.assertTrue(save_structure_ok(rows, set(), set(result["closure_ids"])))
        self.assertEqual(result, preview_save_dependencies(reversed(rows), [], ["p001"]))

    def test_missing_selection_and_inactive_link(self):
        rows = [proposal(1, links=["r002"]), proposal(2, decision="saved")]
        result = preview_save_dependencies(rows, [SimpleNamespace(id="r002", active=False)], ["p001","p999"])
        self.assertEqual(result["selection_missing"], ["p999"])
        self.assertEqual(result["selected_count"], 2)
        self.assertEqual(result["closure_count"], 1)
        self.assertEqual(result["unresolved"][0]["target_record_id"], "r002")
        self.assertEqual(result["unresolved"][0]["type"], "link")
        self.assertTrue(result["requires_fresh_save_check"])

    def test_duplicate_and_selected_nonapproved_fail_visibly(self):
        with self.assertRaises(ContractError):
            preview_save_dependencies([proposal(1), proposal(2, record="r001")], [], ["p001"])
        with self.assertRaises(ContractError):
            preview_save_dependencies([proposal(1)], [], ["p001", "p001"])
        result = preview_save_dependencies([proposal(1, decision="saved")], ["r001"], ["p001"])
        self.assertEqual(result["non_approved"][0]["decision"], "saved")
        self.assertEqual(result["non_approved"][0]["review_revision"], 2)

    def test_minimality_against_independent_save_checks(self):
        from itertools import combinations
        from random import Random
        rng = Random(917)
        for _ in range(100):
            rows = [proposal(i, dependencies=[f"r{j:03}" for j in range(5) if rng.random() < .18],
                             links=[f"r{j:03}" for j in range(5) if rng.random() < .18],
                             group=rng.choice(["", "", "g"]),
                             decision=rng.choice(["accept", "accept", "defer", "saved"])) for i in range(4)]
            rows[0].decision = "accept"
            active = {f"r{j:03}" for j in range(5) if rng.random() < .45}
            others = [row.id for row in rows[1:] if row.decision != "saved"]
            valid = [{"p000", *subset} for size in range(len(others) + 1)
                     for subset in combinations(others, size)
                     if save_structure_ok(rows, active, {"p000", *subset})]
            result = preview_save_dependencies(rows, active, ["p000"])
            if valid:
                self.assertTrue(result["structural_complete"])
                self.assertEqual(set(result["closure_ids"]), set.intersection(*valid))
            else:
                self.assertFalse(result["structural_complete"])
