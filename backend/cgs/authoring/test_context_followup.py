from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from .context_followup import capture_mapping_delivery, route_context_followup


def request(readings, origins, *, workspace=(), reason="Compare the exact context."):
    return {"reading_ids": list(readings), "origin_reading_ids": list(origins),
            "workspace_ids": list(workspace), "reason": reason}


def delivery(origins, readings, workspace=()):
    return {"origin_reading_ids": list(origins), "reading_ids": list(readings), "workspace_ids": list(workspace)}


class ContextFollowupTests(TestCase):
    def test_structural_repair_has_separate_history_and_no_repeated_pass(self):
        from .analysis import bounded_context_schedule
        request_row = request(["r1", "r2"], ["r1"], reason="Repair incompatible order domains.")
        run = SimpleNamespace(pk=uuid4(), report={}, regions=MagicMock())
        run.regions.filter.return_value.order_by.return_value = [SimpleNamespace(result={
            "context_delivery": delivery(["r1"], ["r1", "r2"])})]
        region = SimpleNamespace(ordinal=5)
        with patch("cgs.authoring.analysis.unchanged_context_proof", return_value=([], [])):
            self.assertEqual(bounded_context_schedule(run, region, [request_row], "",
                structural_materialization_requests=[request_row]), (False, True))
            self.assertEqual(run.report["structural_repair_requests"], [request_row])
            self.assertNotIn("endpoint_repair_requests", run.report)
            repeated = {**request_row, "reason": "Review the same invalid ordering relation."}
            self.assertEqual(bounded_context_schedule(run, region, [repeated], "",
                structural_materialization_requests=[repeated]), (False, False))
        self.assertEqual(run.report["context_followup_trace"][-1]["held"][0]["status"], "repeated_request")
        self.assertEqual(run.report["context_followup_rounds"], 1)

    def test_server_materialization_repair_gets_one_pass_despite_co_delivery(self):
        question = request(["r1"], ["r1"], reason="Repair the grounded missing object link.")
        supplied = [delivery(["r1"], ["r1"])]
        ordinary = route_context_followup([question], successful_deliveries=supplied)
        self.assertEqual(ordinary.held_diagnostics[0]["status"], "already_supplied")
        repair = route_context_followup([question], successful_deliveries=supplied,
            previous_routed_requests=[question], materialization_requests=[question])
        self.assertEqual(repair.eligible_requests, [question])
        repeated = {**question, "reason": "Same missing link, different wording."}
        result = route_context_followup([repeated], successful_deliveries=supplied,
            materialization_requests=[repeated], previous_materialization_requests=[question])
        self.assertEqual(result.held_diagnostics, [{"status": "repeated_request", "request": repeated}])
        exhausted = route_context_followup([question], successful_deliveries=supplied,
            materialization_requests=[question], targeted_pass_count=2)
        self.assertEqual(exhausted.held_diagnostics[0]["status"], "budget_exhausted")

    def test_inherited_delivery_only_holds_the_same_question_with_complete_proof(self):
        question = request(["r3"], ["r1", "r2"], workspace=["w"], reason="Compare identity.")
        changed = {**question, "reason": "Compare chronology."}
        novel = request(["r3"], ["r1"], workspace=["w"], reason=question["reason"])
        first = delivery(["r1"], ["r1", "r2", "r3"], ["w"])
        second = delivery(["r2"], ["r1", "r2", "r3"], ["w"])
        decision = route_context_followup([question, changed, novel], inherited_questions=[question],
                                          inherited_deliveries=[first, second])
        self.assertEqual(decision.eligible_requests, [changed, novel])
        self.assertEqual(decision.held_diagnostics, [{"status": "already_supplied", "request": question}])
        self.assertEqual(decision.metrics["context_followup_already_supplied"], 1)
        for prior, current in (([], []), ([first], [second]), ([first, {**second, "workspace_ids": []}], [])):
            with self.subTest(prior=prior, current=current):
                decision = route_context_followup([question], inherited_questions=[question],
                    inherited_deliveries=prior, successful_deliveries=current)
                self.assertEqual(decision.eligible_requests, [question])

    def test_novel_initial_request_and_new_target_in_additional_pass(self):
        first = request(["r2"], ["r1"], reason="Compare the original recorded event.")
        novel = request(["r2", "r3"], ["r1"], reason="Compare this additional event against both earlier readings.")
        initial = route_context_followup([first])
        self.assertEqual(initial.eligible_requests, [first])
        later = route_context_followup([novel], previous_routed_requests=[first], targeted_pass_count=1,
            successful_deliveries=[delivery(["r1"], ["r1", "r2"])])
        self.assertEqual(later.eligible_requests, [novel])
        self.assertEqual(later.metrics["context_followup_eligible"], 1)
        self.assertFalse(later.held_diagnostics)
        self.assertEqual(later.eligible_requests[0]["reading_ids"], ["r2", "r3"])

    def test_all_origins_must_receive_the_complete_joint_context(self):
        question = request(["rt"], ["r1", "r2"], workspace=["w"])
        first = delivery(["r1"], ["r1", "r2", "rt"], ["w"])
        incomplete = delivery(["r2"], ["r2", "rt"], ["w"])
        omitted = route_context_followup([question], successful_deliveries=[first, incomplete])
        self.assertEqual(omitted.eligible_requests, [question])
        second = delivery(["r2"], ["r1", "r2", "rt"], ["w"])
        supplied = route_context_followup([question], successful_deliveries=[first, second])
        self.assertFalse(supplied.eligible_requests)
        self.assertEqual(supplied.held_diagnostics, [{"status": "already_supplied", "request": question}])
        self.assertEqual(supplied.metrics["context_followup_held"], 1)

    def test_context_only_seen_in_other_partitions_is_novel(self):
        question = request(["rt"], ["r1"])
        result = route_context_followup([question], successful_deliveries=[
            delivery(["r1"], ["r1"]), delivery(["r2", "rt"], ["r1", "r2", "rt"])])
        self.assertEqual(result.eligible_requests, [question])

    def test_previous_route_without_proven_delivery_is_repeated_not_resolved(self):
        prior = request(["r2", "r3"], ["r1", "r4"], workspace=["w"], reason="First wording.")
        repeated = request(["r3"], ["r4"], workspace=["w"], reason="A material question still needs an answer.")
        result = route_context_followup([repeated], previous_routed_requests=[prior], targeted_pass_count=1)
        self.assertFalse(result.eligible_requests)
        self.assertEqual(result.held_diagnostics, [{"status": "repeated_request", "request": repeated}])
        self.assertEqual(result.metrics["context_followup_repeated_request"], 1)

    def test_separately_requested_details_may_be_a_new_comparison(self):
        old_a = request(["r2"], ["r1"])
        old_b = request(["r3"], ["r1"])
        combined = request(["r2", "r3"], ["r1"])
        result = route_context_followup([combined], previous_routed_requests=[old_a, old_b], targeted_pass_count=1,
            successful_deliveries=[delivery(["r1"], ["r1", "r2"]), delivery(["r1"], ["r1", "r3"])])
        self.assertEqual(result.eligible_requests, [combined])

    def test_saved_workspace_detail_must_be_delivered_with_the_origin(self):
        question = request([], ["r1"], workspace=["w1", "w2"])
        result = route_context_followup([question], successful_deliveries=[
            delivery(["r1"], ["r1"], ["w1"]), delivery([], [], ["w2"])])
        self.assertEqual(result.eligible_requests, [question])
        supplied = route_context_followup([question], successful_deliveries=[delivery(["r1"], ["r1"], ["w1", "w2"])])
        self.assertEqual(supplied.held_diagnostics, [{"status": "already_supplied", "request": question}])

    def test_exact_duplicate_routes_dedupe_but_distinct_reasons_are_retained(self):
        first = request(["r2", "r3"], ["r1"], reason="Compare identity.")
        duplicate = request(["r3", "r2"], ["r1"], reason="Compare identity.")
        distinct = request(["r2", "r3"], ["r1"], reason="Compare chronology.")
        original = [first, duplicate, distinct]
        snapshot = deepcopy(original)
        result = route_context_followup(original)
        self.assertEqual(result.eligible_requests, [first, distinct])
        self.assertEqual(result.metrics["context_followup_duplicate_requests"], 1)
        self.assertEqual(original, snapshot)

    def test_targeted_budget_and_forced_global_exhaustion_hold_novel_questions(self):
        question = request(["r2"], ["r1"], reason="An unresolved relationship remains.")
        result = route_context_followup([question], targeted_pass_count=2)
        self.assertFalse(result.eligible_requests)
        self.assertEqual(result.held_diagnostics, [{"status": "budget_exhausted", "request": question}])
        self.assertEqual(result.metrics["context_followup_budget_exhausted"], 1)
        exhausted = route_context_followup([question], targeted_pass_count=1, global_exhausted=True)
        self.assertFalse(exhausted.eligible_requests)
        self.assertEqual(exhausted.held_diagnostics, [{"status": "full_mapping_exhausted", "request": question}])

    def test_capture_only_exact_detail_handles_and_no_global_index_rows(self):
        keys = {"raw-detail": "R1", "raw-related": "R2", "raw-omitted": "R3"}
        context = {"readings": [{"key": "R1", "evidence": ["E1"]}], "related_readings": [{"key": "R2"}],
            "session_index": {"columns": ["key"], "rows": [["R3"]]}, "evidence_table": {"E1": {"source_id": "S1"}},
            "permitted_context": {"records": [{"id": "w1"}], "wiki_catalog": [{"id": "w2"}],
                "rejected": [{"id": "w3"}], "record_index": {"rows": [["w4"]]}, "omitted_detail_counts": {"records": 1}}}
        self.assertEqual(capture_mapping_delivery(context, reading_keys=keys),
            delivery(["raw-detail"], ["raw-detail", "raw-related"], ["w1", "w2", "w3"]))
        single = {"readings": [{"key": "R1"}, {"key": "R2"}], "permitted_context": {}}
        self.assertEqual(capture_mapping_delivery(single, reading_keys=keys),
            delivery(["raw-detail", "raw-related"], ["raw-detail", "raw-related"]))
        global_index = {"reading_index": context["session_index"], "permitted_context": context["permitted_context"]}
        self.assertEqual(capture_mapping_delivery(global_index, reading_keys=keys), delivery([], [], ["w1", "w2", "w3"]))

    def test_malformed_delivery_cannot_claim_unseen_origin(self):
        with self.assertRaisesRegex(ValueError, "invalid_mapping_delivery_scope"):
            route_context_followup([request(["r2"], ["r1"])], successful_deliveries=[delivery(["r1"], ["r2"])])
