from unittest import TestCase

from .broader_mapping import broader_mapping_hold
from .incremental import followup_scope
from .test_incremental import baseline, proposal, reading


class BroaderMappingHoldTests(TestCase):
    def test_cross_session_correction_with_transitive_dependencies_requires_full_scope_and_hold(self):
        old = [reading(f"R{i}", f"Earlier occurrence {i}") for i in range(40)]
        records = [proposal(f"P{i}", [f"R{i}"], requires=[f"P{i-1}"] if i else []) for i in range(40)]
        base = baseline(old, records)
        new = [*old, reading("N", "Earlier occurrence 0 corrected", links=[("supersedes", "R0")])]
        scope = followup_scope(new, base)
        self.assertEqual(scope["reason"], "affected_dependency_scope_is_broad")
        self.assertEqual(set(scope["reading_ids"]), {row["key"] for row in new})
        hold = broader_mapping_hold(scope, base=base, total_readings=len(new), planned_mapping_regions=8,
            planned_reconciliations=1, observed_mapping_tokens=[60_000, 80_000], observed_reconciliation_tokens=[40_000])
        self.assertEqual((hold["status"], hold["estimated_tokens"], hold["affected_candidates"]), ("pending", 600_000, 40))
        self.assertEqual(hold["selected_readings"], 41)
        self.assertEqual(hold["scope_reason"], scope["reason"])

    def test_initial_full_mapping_local_scope_or_small_followup_is_not_held(self):
        scope = {"mode": "full", "reason": "initial_or_broader_mapping", "reading_ids": ["R"]}
        args = dict(total_readings=1, planned_mapping_regions=1, planned_reconciliations=0,
                    observed_mapping_tokens=[100], observed_reconciliation_tokens=[])
        self.assertIsNone(broader_mapping_hold(scope, base={"records": [{}]}, **args))
        args["planned_mapping_regions"] = 29
        self.assertIsNone(broader_mapping_hold(scope, base=None, **args))
        self.assertIsNone(broader_mapping_hold({**scope, "mode": "incremental"}, base={"records": [{}]}, **args))

    def test_large_request_count_holds_even_without_prior_usage(self):
        scope = {"mode": "full", "reason": "initial_or_broader_mapping", "reading_ids": ["R"]}
        hold = broader_mapping_hold(scope, base={"records": [{}]}, total_readings=1, planned_mapping_regions=29,
            planned_reconciliations=1, observed_mapping_tokens=[], observed_reconciliation_tokens=[],
            explicit_reason="A material identity conflict remains unresolved.")
        self.assertIsNone(hold["estimated_tokens"])
        self.assertEqual(hold["reason"], "A material identity conflict remains unresolved.")

    def test_small_targeted_pass_does_not_hide_cost_of_retained_full_basis(self):
        scope = {"mode": "full", "reason": "affected_dependency_scope_is_broad", "reading_ids": ["R"]}
        hold = broader_mapping_hold(scope, base={"records": [{}]}, total_readings=1, planned_mapping_regions=7,
            planned_reconciliations=1, observed_mapping_tokens=[1_000], observed_reconciliation_tokens=[1_000],
            retained_observations=[("a retained earlier analysis", [150_000] * 7, [100_000])])
        self.assertEqual(hold["estimated_tokens"], 1_150_000)
        self.assertIn("a retained earlier analysis", hold["estimate_basis"])
