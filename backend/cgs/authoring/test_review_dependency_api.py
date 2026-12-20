"""Read-only save dependency preview through the existing authoring API."""
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from . import test_saved_update_provenance as fixtures
from .analysis import run_readings
from .contracts import canonical, grounded_synthesis
from .models import (
    AuthoringDecision, AuthoringProposal, AuthoringReceipt, AuthoringRecord,
    AuthoringRegion, AuthoringRevision, AuthoringRun, AuthoringSession, AuthoringWorkspace,
)


class ReviewDependencyApiTests(TestCase):
    setUp = fixtures.SavedUpdateProvenanceTests.setUp
    post = fixtures.SavedUpdateProvenanceTests.post
    source = fixtures.SavedUpdateProvenanceTests.source
    new_run = fixtures.SavedUpdateProvenanceTests.new_run
    ground = fixtures.SavedUpdateProvenanceTests.ground
    finish_candidate = fixtures.SavedUpdateProvenanceTests.finish_candidate

    def linked_run(self):
        source = self.source("Dependency transcript", "A visitor knows a guide.")
        run = self.new_run(source)
        self.ground(run, source, (source.text, "supports"))
        readings = run_readings(run)
        shared = {"kind": "person", "operation": "create", "target": "", "group": "",
                  "requires": [], "reading_ids": [row["key"] for row in readings], "evidence_ids": []}
        records = [
            {**fixtures.payload("Visitor"), **shared, "key": "visitor",
             "links": [{"relation": "related_to", "target": "guide", "role": "", "qualifier": ""}]},
            {**fixtures.payload("Guide"), **shared, "key": "guide"},
        ]
        result, report = grounded_synthesis(run, canonical({"records": records, "feedback": [],
                                                            "unresolved": [], "limitations": []}),
                                           readings, run.context["records"], run.context["wiki_catalog"])
        self.assertEqual(len(result), 2)
        first, second = [AuthoringProposal.objects.create(run=run, **row) for row in result]
        self.assertEqual(first.payload["title"], "Visitor")
        self.assertEqual(second.payload["title"], "Guide")
        self.assertEqual(first.dependencies, [str(second.record_id)])
        self.assertEqual(first.decision, "pending")
        self.assertEqual(second.decision, "pending")
        run.state = "complete"
        run.report.update(report)
        run.save(update_fields=["state", "report"])
        return run, first, second

    def preview(self, session_id, run_id, proposal_ids, *, client=None):
        return (client or self.client).post(
            f"/api/v1/authoring/sessions/{session_id}/runs/{run_id}/save-dependencies",
            {"proposal_ids": proposal_ids}, format="json")

    def snapshot(self):
        # Include durable state outside the proposal table to detect a new run,
        # receipt, review transition, workspace revision or unexpected save.
        models = (AuthoringSession, AuthoringWorkspace, AuthoringRun, AuthoringRegion, AuthoringProposal,
                  AuthoringDecision, AuthoringRecord, AuthoringRevision, AuthoringReceipt)
        return {model.__name__: list(model.objects.order_by("pk").values()) for model in models}

    def test_exact_linked_pending_closure_is_read_only_and_repeatable(self):
        run, first, second = self.linked_run()
        before = self.snapshot()
        response = self.preview(self.session_id, run.pk, [str(first.pk)])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        data = response.data
        self.assertEqual(data["scope"], "structural_dependency_preview")
        self.assertEqual(data["selected_ids"], [str(first.pk)])
        self.assertEqual((data["selected_count"], data["closure_count"], data["additional_count"]), (1, 2, 1))
        self.assertEqual(data["closure_ids"], sorted([str(first.pk), str(second.pk)]))
        self.assertEqual(data["unresolved"], [])
        self.assertTrue(data["structural_complete"])
        self.assertTrue(data["requires_fresh_save_check"])
        extra, = data["additional"]
        self.assertEqual({key: extra[key] for key in ("id", "record_id", "title", "decision", "review_revision")},
                         {"id": str(second.pk), "record_id": str(second.record_id), "title": "Guide",
                          "decision": "pending", "review_revision": second.review_revision})
        self.assertEqual({reason["type"] for reason in extra["reasons"]}, {"dependency", "link"})
        for reason in extra["reasons"]:
            self.assertEqual(reason["parent_id"], str(first.pk))
            self.assertEqual(reason["parent_title"], "Visitor")
            self.assertEqual(reason["parent_record_id"], str(first.record_id))
            self.assertEqual(reason["target_record_id"], str(second.record_id))
        self.assertEqual({row["id"]: row["decision"] for row in data["non_approved"]},
                         {str(first.pk): "pending", str(second.pk): "pending"})

        again = self.preview(self.session_id, run.pk, [str(first.pk)])
        self.assertEqual(again.status_code, 200, again.data)
        self.assertEqual(again.data, data)
        independent = self.preview(self.session_id, run.pk, [str(second.pk)])
        self.assertEqual(independent.status_code, 200, independent.data)
        self.assertEqual(independent.data["closure_ids"], [str(second.pk)])
        self.assertEqual(independent.data["additional_count"], 0)
        self.assertEqual(self.snapshot(), before)

    def test_wrong_owner_missing_or_unrelated_run_and_proposal_404(self):
        run, first, _ = self.linked_run()
        session = self.session_id
        other_session = self.post("/sessions", {"title": "Other fixture"}, expected=201)["id"]
        self.session_id = other_session
        other_source = self.source("Other transcript", "An unrelated witness speaks.")
        other_run = self.new_run(other_source)
        self.ground(other_run, other_source, (other_source.text, "supports"))
        other_proposal = self.finish_candidate(other_run, "Other witness")
        self.session_id = session
        outsider = APIClient()
        outsider.force_authenticate(get_user_model().objects.create_user(
            username="other-dependency-author", password="test-password"))
        before = self.snapshot()
        attempts = [
            self.preview(session, run.pk, [str(first.pk)], client=outsider),
            self.preview(uuid4(), run.pk, [str(first.pk)]),
            self.preview(session, uuid4(), [str(first.pk)]),
            self.preview(session, other_run.pk, [str(first.pk)]),
            self.preview(session, run.pk, [str(uuid4())]),
            self.preview(session, run.pk, [str(first.pk), str(other_proposal.pk)]),
        ]
        for result in attempts:
            self.assertEqual(result.status_code, 404, result.data)
        self.assertEqual(self.snapshot(), before)

    def test_duplicate_invalid_input_and_changed_basis_do_not_mutate(self):
        run, first, _ = self.linked_run()
        before = self.snapshot()
        for selected in ([str(first.pk), str(first.pk)], [], ["invalid"], str(first.pk)):
            response = self.preview(self.session_id, run.pk, selected)
            self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(self.snapshot(), before)

        # Another permitted edit advances the session's source basis. The
        # preview must check freshness before returning a stale closure.
        self.source("Added transcript", "The source context is revised.")
        after_source = self.snapshot()
        stale = self.preview(self.session_id, run.pk, [str(first.pk)])
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assertEqual(self.snapshot(), after_source)
