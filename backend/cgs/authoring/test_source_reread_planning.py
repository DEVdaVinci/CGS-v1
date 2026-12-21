from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from .analysis import schedule_rechecks


class RegionRows(list):
    def first(self):
        return self[0] if self else None

    def order_by(self, field):
        return RegionRows(sorted(self, key=lambda row: getattr(row, field)))

    def filter(self, **filters):
        def matches(row):
            for key, value in filters.items():
                if key.endswith("__in"):
                    if getattr(row, key[:-4]) not in value:
                        return False
                elif key.endswith("__isnull"):
                    if (getattr(row, key[:-8]) is None) != value:
                        return False
                elif getattr(row, key) != value:
                    return False
            return True
        return RegionRows(row for row in self if matches(row))


class SourceRereadPlanningTests(TestCase):
    def setUp(self):
        self.extract = SimpleNamespace(ordinal=0, stage="extract", source_id="a", source="a", start=0, end=20,
            completed_at=True, result={"coverage": "partial", "limits": ["A role is unresolved."], "unresolved": ["Role?"]})
        self.audit = SimpleNamespace(ordinal=1, stage="audit", source_id="a", source="a", start=0, end=20,
            completed_at=True, result={"coverage": "partial", "limits": ["Role remains open."], "unresolved": ["Role?"]})
        self.run = SimpleNamespace(method="selective", report={"synthesis_contract": 5, "optimization_profile": "packed-v1",
            "context_followup_policy": 2}, regions=RegionRows([self.extract, self.audit]))
        self.reconcile = SimpleNamespace(ordinal=2, stage="reconcile")
        self.feedback = [{"requires_recheck": False, "action": "author_clarification", "reading_ids": ["a1"],
                          "reread_reading_ids": [], "reread_reason": "none"}]

    def test_audited_partial_extents_remain_reviewable_without_generic_reread(self):
        with patch("cgs.authoring.analysis.run_readings", return_value=[{"key": "a1", "source_region": 0}]), \
             patch("cgs.authoring.analysis.AuthoringRegion.objects.create") as create:
            self.assertFalse(schedule_rechecks(self.run, self.reconcile, {"feedback": self.feedback}))
        create.assert_not_called()
        held = self.run.report["deferred_source_rereads"]
        self.assertEqual([row["source_region"] for row in held], [0, 1])
        self.assertEqual(held[0]["limits"], self.extract.result["limits"])
        self.assertEqual(held[1]["unresolved"], self.audit.result["unresolved"])
        self.assertEqual(self.extract.result["coverage"], "partial")

    def test_unaudited_partial_and_explicit_source_reread_are_still_scheduled(self):
        cases = [(RegionRows([self.extract]), self.feedback),
                 (RegionRows([self.extract, self.audit]), [{"requires_recheck": True, "action": "source_reread",
                   "reading_ids": ["a1"], "reread_reading_ids": ["a1"], "reread_reason": "source_omission"}])]
        for rows, feedback in cases:
            with self.subTest(feedback=feedback):
                self.run.regions = rows
                self.run.report = {"synthesis_contract": 5, "optimization_profile": "packed-v1", "context_followup_policy": 2}
                with patch("cgs.authoring.analysis.run_readings", return_value=[{"key": "a1", "source_region": 0}]), \
                     patch("cgs.authoring.analysis.AuthoringRegion.objects.create") as create:
                    self.assertTrue(schedule_rechecks(self.run, self.reconcile, {"feedback": feedback}))
                self.assertEqual([call.kwargs["stage"] for call in create.call_args_list], ["recheck", "plan_synthesis"])
                self.assertNotIn("deferred_source_rereads", self.run.report)
