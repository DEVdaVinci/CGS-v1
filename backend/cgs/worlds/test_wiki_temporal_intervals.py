import json
from unittest import TestCase
from unittest.mock import patch

from .wiki_temporal import ZERO, SharedPlacement, UpperBound
from .wiki_temporal_intervals import ProjectionProgress, project_region_intervals
from .wiki_temporal_regions import RegionalValue, evaluate_regions


class TemporalIntervalTests(TestCase):
    def test_projection_resumes_its_saved_prefix_and_rejects_another_graph(self):
        graph = SharedPlacement(["opening", "query"], [UpperBound(ZERO, "opening", -4), UpperBound("opening", ZERO, 8)])
        proof = evaluate_regions(graph, lambda frame: RegionalValue.known(frame.test(UpperBound("opening", "query", 0))))
        saved = {}
        def checkpoint(state):
            saved.update(state)
            raise InterruptedError("Retain the completed projection prefix")
        with self.assertRaises(InterruptedError):
            project_region_intervals(graph, proof, "query", lambda row: row.value_json,
                progress=ProjectionProgress(save=checkpoint))
        self.assertEqual(len(saved["complete"]), 1)
        original = SharedPlacement.project_integer
        called = []
        def project(instance, point):
            called.append(point)
            return original(instance, point)
        with patch.object(SharedPlacement, "project_integer", project):
            resumed = project_region_intervals(graph, proof, "query", lambda row: row.value_json,
                progress=ProjectionProgress(saved))
        self.assertEqual(len(called), len(proof.alternatives) - 1)
        self.assertEqual(resumed, project_region_intervals(graph, proof, "query", lambda row: row.value_json))
        with self.assertRaises(ValueError):
            project_region_intervals(graph.fork([UpperBound("query", ZERO, 12)]), proof, "query", lambda row: row.value_json,
                progress=ProjectionProgress(saved))

    def test_bounded_change_projects_all_possible_queries_and_preserves_coverage_end(self):
        graph = SharedPlacement(["opening", "query"], [UpperBound(ZERO, "opening", -4), UpperBound("opening", ZERO, 8)])
        def read(frame):
            if not frame.test(UpperBound("opening", "query", 0)):
                return RegionalValue.known("failed")
            return RegionalValue.known("passed") if frame.test(UpperBound("query", ZERO, 10)) else RegionalValue("undetermined")
        proof = evaluate_regions(graph, read)
        classify = lambda row: json.loads(row.value_json) if row.state == "value" else row.state
        intervals = project_region_intervals(graph, proof, "query", classify)
        def answers(tick):
            return next(set(row["conclusions"]) for row in intervals if row["from_tick"] <= tick and
                (row["until_tick"] is None or tick < row["until_tick"]))
        self.assertEqual(answers(3), {"failed"})
        self.assertEqual(answers(4), {"passed", "failed"})
        self.assertEqual(answers(7), {"passed", "failed"})
        self.assertEqual(answers(8), {"passed"})
        self.assertEqual(answers(10), {"passed"})
        self.assertEqual(answers(11), {"undetermined"})
        self.assertTrue(any(len(row["cases"]) == 2 for row in intervals))

    def test_shared_exchange_is_always_true_and_incomparable_changes_retain_a_failing_history(self):
        def run(shared):
            names = ["query", "first"] + ([] if shared else ["second"])
            graph = SharedPlacement(names, [edge for name in names if name != "query" for edge in
                (UpperBound(ZERO, name, -4), UpperBound(name, ZERO, 8))])
            def evaluate(frame):
                first = frame.test(UpperBound("query", "first", -1))
                second = frame.test(UpperBound("first" if shared else "second", "query", 0))
                return RegionalValue.known(first or second)
            proof = evaluate_regions(graph, evaluate)
            return project_region_intervals(graph, proof, "query", lambda row: json.loads(row.value_json), minimum=0, maximum=12)
        self.assertTrue(all(row["conclusions"] == [True] for row in run(True)))
        self.assertTrue(any(row["conclusions"] == [False, True] for row in run(False)))

    def test_base_conflict_is_preserved_instead_of_vacuously_passing(self):
        graph = SharedPlacement(["query"], [UpperBound("query", ZERO, 1, ("before",)), UpperBound(ZERO, "query", -2, ("after",))])
        proof = evaluate_regions(graph, lambda frame: RegionalValue.known(True))
        intervals = project_region_intervals(graph, proof, "query", lambda row: True, minimum=0, maximum=5)
        self.assertEqual(intervals[0]["conclusions"], [])
        self.assertTrue(intervals[0]["conflict"])
        self.assertEqual(set(intervals[0]["evidence"]), {"before", "after"})
