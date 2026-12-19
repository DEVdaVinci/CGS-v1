import unittest

from .audit_plan import extraction_audit_reasons, plan_selective_audits


def reading(**values):
    return {"confidence": "strong", "basis": "expressed", "commitment": "asserted",
            "evidence": [{"id": "E1", "support_id": "S1"}], "links": [], "attributes": [], **values}


def extraction(ordinal, source_id="source-a", *, start=None, coverage="checked", readings=None, **result_fields):
    start = ordinal * 100 if start is None else start
    return {"ordinal": ordinal, "source_id": source_id, "start": start, "end": start + 100,
            "result": {"coverage": coverage, "readings": [reading()] if readings is None else readings, **result_fields}}


class SelectiveAuditTests(unittest.TestCase):
    def test_required_risks_are_preserved_even_when_optional_sampling_is_disabled(self):
        extracts = [extraction(0, coverage="partial"), extraction(1, readings=[]), extraction(2, readings=[reading(confidence="unknown")]),
                    extraction(3, readings=[reading(basis="speculative")]), extraction(4, readings=[reading(links=[{"relation": "supersedes"}])]),
                    extraction(5, readings=[reading(evidence=[])]), extraction(6)]
        selected = plan_selective_audits(extracts, sample_fraction=0, minimum_per_source=0)
        self.assertEqual(selected, [{"ordinal": 0, "reasons": ["partial_coverage"]},
                                    {"ordinal": 1, "reasons": ["missing_reading_inventory"]},
                                    {"ordinal": 2, "reasons": ["missing_or_weak_confidence"]},
                                    {"ordinal": 3, "reasons": ["uncertain_inference"]},
                                    {"ordinal": 4, "reasons": ["meaning_changing_or_conflicting_readings"]},
                                    {"ordinal": 5, "reasons": ["missing_grounded_support"]}])

    def test_evenly_distributed_sample_per_source_has_no_input_order_dependency(self):
        one_source = [extraction(i) for i in range(10)]
        other_source = [extraction(10 + i, "source-b", start=i * 100) for i in range(3)]
        result = plan_selective_audits([*one_source, *other_source])
        self.assertEqual([row["ordinal"] for row in result], [2, 7, 11])
        self.assertTrue(all(row["reasons"] == ["distributed_source_sample"] for row in result))
        self.assertEqual(result, plan_selective_audits([*reversed(other_source), *reversed(one_source)]))

    def test_sample_adds_healthy_windows_when_a_source_also_has_mandatory_audits(self):
        extracts = [extraction(0, coverage="partial"), extraction(1), extraction(2), extraction(3), extraction(4, coverage="partial")]
        result = plan_selective_audits(extracts)
        self.assertEqual([row["ordinal"] for row in result], [0, 2, 4])
        self.assertEqual(result[1]["reasons"], ["distributed_source_sample"])

    def test_unresolved_story_detail_is_not_itself_incomplete_source_coverage(self):
        result = {"coverage": "checked", "readings": [reading()], "unresolved": ["A future event remains unknown"], "limits": ["Date unstated"]}
        self.assertEqual(extraction_audit_reasons(result), [])
        result["coverage"] = "partial"
        self.assertEqual(extraction_audit_reasons(result), ["partial_coverage"])

    def test_mixed_confidence_density_and_ambiguous_polarity_are_risk_signals(self):
        result = extraction(0, readings=[reading(confidence="mixed"), reading(), reading(), reading()])["result"]
        self.assertIn("substantial_mixed_confidence", extraction_audit_reasons(result))
        result = extraction(0, readings=[reading(attributes=[{"value_kind": "boolean", "value": False, "polarity": "denied"}])])["result"]
        self.assertIn("ambiguous_attribute_polarity", extraction_audit_reasons(result))
        result = extraction(0, readings=[reading(attributes=[{"value_kind": "boolean", "value": True, "polarity": "denied"}])])["result"]
        self.assertNotIn("ambiguous_attribute_polarity", extraction_audit_reasons(result))

    def test_missing_result_and_duplicate_ordinal_are_handled_explicitly(self):
        result = plan_selective_audits([{"ordinal": 5, "source_id": "source", "start": 0, "end": 100}])
        self.assertEqual(result, [{"ordinal": 5, "reasons": ["unverified_coverage", "missing_reading_inventory"]}])
        with self.assertRaisesRegex(ValueError, "duplicate_selective_audit_ordinal"):
            plan_selective_audits([extraction(0), extraction(0)])

    def test_full_sampling_selects_every_window_and_invalid_fraction_fails(self):
        result = plan_selective_audits([extraction(0), extraction(1), extraction(2)], sample_fraction=1)
        self.assertEqual([row["ordinal"] for row in result], [0, 1, 2])
        with self.assertRaisesRegex(ValueError, "invalid_selective_audit_sample"):
            plan_selective_audits([], sample_fraction=1.1)
