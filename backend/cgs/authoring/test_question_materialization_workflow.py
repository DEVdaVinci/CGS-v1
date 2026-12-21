import json
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import test_workflow
from .models import AuthoringRecord


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1",
                          "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard",
                          "CGS_AUTHORING_MATERIALIZE_FEEDBACK_QUESTIONS_ENABLED": "1"})
class QuestionMaterializationWorkflowTests(TestCase):
    setUp = test_workflow.AuthoringWorkflowTests.setUp
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    start = test_workflow.AuthoringWorkflowTests.start
    complete = test_workflow.AuthoringWorkflowTests.complete
    drain = test_workflow.AuthoringWorkflowTests.drain
    synthetic_model = staticmethod(test_workflow.AuthoringWorkflowTests.synthetic_model)

    def question_fixture(self):
        session, source = self.session(self.world_id)
        trigger = "How precisely should the scene depict the visit?"
        resolution = "The source establishes the visit and the depiction, but the exact staging remains open."

        def model(token, name, instructions, data, **kwargs):
            response, usage = self.synthetic_model(token, name, instructions, data, **kwargs)
            submitted = json.loads(data)
            if "readings" in submitted and "original" not in submitted and "earlier_proposals" not in submitted:
                self.assertIn("CGS can prepare an independent", instructions)
                parsed = json.loads(response)
                parsed["feedback"] = [{"route": "P5→P3", "trigger": trigger,
                    "reading_ids": [r["key"] for r in submitted["readings"]], "resolution": resolution,
                    "requires_recheck": False, "action": "author_clarification", "reread_reading_ids": [],
                    "reread_question": "", "reread_reason": "none"}]
                response = json.dumps(parsed)
            return response, usage

        run_id = self.start(session, source)
        with patch.dict("os.environ", {"CGS_AUTHORING_MATERIALIZE_FEEDBACK_QUESTIONS_ENABLED": "0"}):
            run = self.complete(run_id, model)
        return session, run, trigger, resolution

    def test_open_question_is_materialized_once_and_saved_only_with_review(self):
        session, run, trigger, resolution = self.question_fixture()
        self.assertTrue(run.report["materialize_feedback_questions"])
        self.assertEqual(run.proposals.count(), 3)
        self.assertEqual(run.report["unmapped_readings"], [])
        question = run.proposals.get(kind="question")
        self.assertEqual(question.payload["title"], trigger)
        self.assertEqual(question.payload["commitment"], "open")
        self.assertIn(resolution, question.payload["description"])
        self.assertEqual({anchor["quote"] for anchor in question.evidence}, {"Ada visits Jo.", "A scene depicts the visit."})
        self.assertFalse(question.dependencies)
        self.assertFalse(AuthoringRecord.objects.exists())
        item = run.report["materialized_feedback_questions"][0]
        self.assertEqual(item["feedback_indices"], [0])
        self.assertEqual(item["record_id"], str(question.record_id))
        path = f"/sessions/{session}/runs/{run.id}"
        preview = self.client.get(f"/api/v1/authoring{path}/feedback/0/question-preview")
        self.assertEqual(preview.status_code, 200)
        self.assertFalse(preview.data["available"])
        self.assertIn("already included", preview.data["reason"])
        self.assertEqual(self.post(path + "/save", {"selection": [{"id": str(question.pk), "revision": 0}]}).status_code, 409)
        approved = self.post(path + f"/proposals/{question.pk}", {"decision": "open", "expected_revision": 0})
        self.assertEqual(approved.status_code, 200, approved.data)
        question.refresh_from_db()
        saved = self.post(path + "/save", {"selection": [{"id": str(question.pk), "revision": question.review_revision}]})
        self.assertEqual(saved.status_code, 200, saved.data)
        record = AuthoringRecord.objects.get(pk=question.record_id)
        self.assertEqual(record.payload, question.payload)
        self.assertEqual(record.evidence, question.evidence)
        reopened = self.client.get(f"/api/v1/authoring{path}")
        self.assertEqual(reopened.status_code, 200)
        self.assertEqual(sum(p["decision"] == "saved" for p in reopened.data["proposals"]), 1)
        self.assertEqual(run.proposals.filter(decision="pending").count(), 2)
