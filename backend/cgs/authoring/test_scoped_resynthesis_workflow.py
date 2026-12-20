import json
import sys
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import test_workflow
from .models import AuthoringRecord
from .resynthesis_scope import SCOPED_RESYNTHESIS_INSTRUCTIONS


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1",
                          "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard",
                          "CGS_AUTHORING_SCOPED_RESYNTHESIS_ENABLED": "1"})
class ScopedResynthesisWorkflowTests(TestCase):
    setUp = test_workflow.AuthoringWorkflowTests.setUp
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    start = test_workflow.AuthoringWorkflowTests.start
    drain = test_workflow.AuthoringWorkflowTests.drain
    earlier_rows = staticmethod(test_workflow.AuthoringWorkflowTests.earlier_rows)
    evidence_handles = staticmethod(test_workflow.AuthoringWorkflowTests.evidence_handles)
    localized_candidate_fixture = test_workflow.AuthoringWorkflowTests.localized_candidate_fixture

    def complete(self, run_id, model):
        from .attempt_history import record_failure

        errors = []

        def capture_error(*args, **kwargs):
            error = sys.exc_info()[1]
            if error is not None:
                errors.append(error)
            return record_failure(*args, **kwargs)

        def scoped_model(token, name, instructions, data, **kwargs):
            response, usage = model(token, name, instructions, data, **kwargs)
            request = json.loads(data)
            if "proposals" not in request:
                return response, usage
            self.assertIn(SCOPED_RESYNTHESIS_INSTRUCTIONS, instructions)
            output = json.loads(response)
            ordinary_requests = output.pop("context_requests", [])
            if ordinary_requests:
                self.assertEqual(len(ordinary_requests), 1)
                original_request = ordinary_requests[0]
                candidates = {row["title"]: row for row in request["proposals"]}
                detail = candidates["Blue tower"]
                self.assertTrue(set(original_request["reading_ids"]) <= set(detail["reading_ids"]))
                self.detail_readings = set(detail["reading_ids"])
                origin = candidates["Dock bell"]["reading_ids"][0]
                self.declared = {"mode": "targeted", "origin_reading_ids": [origin],
                                 "reading_ids": [], "candidate_ids": [detail["key"]]}
                self.reason = original_request["reason"]
            # Request exact candidate support even if the previous mapping
            # already received it. The scheduler must keep the question open
            # rather than request the same material again.
            self.assertIsNotNone(self.declared)
            output.update(resynthesis_required=True, resynthesis_reason=self.reason,
                          resynthesis_scope=self.declared)
            return json.dumps(output), usage

        # The prior run and localized follow-up both retain the scope contract
        # pinned at submission even when the worker configuration changes.
        with patch.dict("os.environ", {"CGS_AUTHORING_SCOPED_RESYNTHESIS_ENABLED": "0"}), \
                patch("cgs.authoring.attempt_history.record_failure", side_effect=capture_error):
            try:
                return test_workflow.AuthoringWorkflowTests.complete(self, run_id, scoped_model)
            except AssertionError:
                if errors:
                    raise errors[-1]
                raise

    def test_candidate_scoped_request_holds_already_supplied_detail_without_full_mapping(self):
        self.declared = None
        self.reason = None
        run = self.localized_candidate_fixture(context_request=True)
        self.assertEqual(run.report["scoped_resynthesis_contract"], 1)
        diagnostic = {
            "scope_history": run.report["scope_history"],
            "resynthesis_scope_trace": run.report.get("resynthesis_scope_trace", []),
            "context_followup_trace": run.report.get("context_followup_trace", []),
            "delivery_counts": [
                {"ordinal": part.ordinal, "fields": sorted(part.result.get("context_delivery", {})),
                 "counts": {key: len(value) for key, value in part.result.get("context_delivery", {}).items()
                            if isinstance(value, (list, dict))}}
                for part in run.regions.filter(stage="partition")
            ],
        }
        self.assertEqual([scope["mode"] for scope in run.report["scope_history"]],
                         ["incremental"], json.dumps(diagnostic))
        self.assertTrue(all(scope["selected"] < scope["total"] for scope in run.report["scope_history"]))
        part = run.regions.get(stage="partition", completed_at__isnull=False)
        self.assertEqual(run.regions.filter(stage="partition").count(), 1)
        self.assertEqual(run.regions.filter(stage="reconcile").count(), 1)
        self.assertFalse(run.regions.filter(stage__in=("recheck", "synthesize")).exists())
        self.assertFalse(run.report.get("broader_mapping_hold"))
        trace = run.report["resynthesis_scope_trace"]
        self.assertEqual(len(trace), 1)
        self.assertTrue(all(item["declared"]["mode"] == "targeted" and not item["global_reason"] for item in trace))
        request = trace[0]["request"]
        self.assertEqual(request["reason"], self.reason)
        self.assertTrue(request["origin_reading_ids"])
        self.assertEqual(len(request["reading_ids"]), len(self.detail_readings))
        delivery = part.result["context_delivery"]
        self.assertTrue(set(request["reading_ids"]) <= set(delivery["reading_ids"]))
        self.assertTrue(set(request["origin_reading_ids"]) <= set(delivery["origin_reading_ids"]))
        self.assertEqual([entry["decision"] for entry in run.report["context_followup_trace"]], ["held"])
        self.assertEqual(run.report["context_followup_trace"][-1]["scheduled"], [])
        held = run.report["context_followup_trace"][-1]["held"]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["status"], "already_supplied")
        self.assertEqual(held[0]["request"], request)
        self.assertEqual(run.report["remaining_context_requests"], [request])
        self.assertEqual(run.report["mapping_coverage_status"], "requires_review")
        final = run.regions.filter(stage="reconcile").order_by("-ordinal").first().result["candidate_checkpoint"]
        self.assertEqual(final["resynthesis_scope_trace"], trace)
        candidate_id = trace[0]["declared"]["candidate_ids"][0]
        candidate = next(row for row in final["records"] if row["key"] == candidate_id)
        self.assertEqual(set(candidate["reading_ids"]), set(request["reading_ids"]))
        reopened = self.client.get(f"/api/v1/authoring/sessions/{run.session_id}/runs/{run.pk}")
        self.assertEqual(reopened.status_code, 200, reopened.data)
        self.assertEqual(reopened.data["report"]["remaining_context_requests"], [request])
        self.assertTrue(all(proposal.decision == "pending" for proposal in run.proposals.all()))
        self.assertFalse(AuthoringRecord.objects.exists())
