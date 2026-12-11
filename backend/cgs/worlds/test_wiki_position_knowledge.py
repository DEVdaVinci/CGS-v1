
import json
from uuid import uuid4

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from .models import WikiArtifactObservation, WikiEntry, WikiRuleWork, WorldAccess
from .services import create_world
from .tests import provision
from . import test_wiki as fixtures
from . import test_wiki_occurrence_positions as positions


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class NamedPositionKnowledgeTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    article = fixtures.WikiTests.article
    history = positions.OccurrencePersistenceTests.history
    event = positions.OccurrencePersistenceTests.event
    step = positions.OccurrencePersistenceTests.step
    declaration = positions.OccurrencePersistenceTests.declaration

    def preview(self, occurrence, step, *, field="status", qualifier=None):
        result = self.browser.post(self.path + "/state-assessments", {
            "kind": "state_assessment", "version": 1, "source_edit": self.edit, "questions": [{
                "entry_id": self.door, "field": field, "qualifier_id": qualifier, "member_value": None,
                "query": {"kind": "event_step", "event_id": occurrence, "step_id": step},
            }]}, content_type="application/json", headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
        self.assertEqual(result.status_code, 200, result.json())
        return result.json()

    def review(self, work, *, coverage=(), caller=None, token=None, path=None):
        return (caller or self.browser).post((path or self.path) + "/state-assessments/position-disclosure",
            {"work_id": work, "position_question": 0, "coverage_ids": list(coverage)},
            content_type="application/json", headers={"X-CSRFToken": token or self.token})

    def check(self, actor, lesson, learned_by, *, path=None):
        return self.browser.get((path or self.path) + f"/actor-position-lessons/{actor}/{lesson}", {"learned_by": learned_by})

    def teach(self, actor, work, review, learned_at, **extra):
        return {"op": "record_artifact_observation", "observer_id": actor, "source_kind": "named_position_assessment",
            "source_id": work, "position_question": 0, "disclosure_digest": review["digest"],
            "learned_at": learned_at, **extra}

    def scenario(self):
        occurrence = self.event("Undated gate inspection")
        first = self.step(occurrence, "First inspection", 1)
        flash = self.step(occurrence, "Brief signal", 2)
        last = self.step(occurrence, "Recorded finish", 3)
        hidden = self.step(occurrence, "Unselected private note", 4)
        coverage_source = self.entry("Separately reviewed coverage", "source")
        coverage = self.apply({**self.basis, "source_id": coverage_source, "op": "record_history_coverage",
            "entry_id": self.door, "field": "status", "selection": "slot", "scope": "all_producers",
            "initial_state_complete": True, "from": {"kind": "event_step", "event_id": occurrence, "step_id": first},
            "through": {"kind": "event_step", "event_id": occurrence, "step_id": last}})
        self.apply({**self.declaration(occurrence, value="Flash", persistence="instant"), "step_id": flash})
        return occurrence, first, flash, last, hidden, coverage, coverage_source

    def test_exact_review_teaching_and_ordinary_actor_cutoffs_survive_retiring_preview(self):
        with self.history():
            occurrence, first, flash, last, hidden, coverage, coverage_source = self.scenario()
            actor = self.entry("First witness", "person")
            other = self.entry("Second witness", "person")
            preview = self.preview(occurrence, flash)
            self.assertEqual(preview["slots"][0]["value"]["value"], "Flash")
            self.assertIn("work_id", preview, "Named author assessment should offer reviewed actor teaching.")
            work = preview["work_id"]

            reviewed = self.review(work)
            self.assertEqual(reviewed.status_code, 200, reviewed.json())
            reviewed = reviewed.json()
            bare = reviewed["disclosure"]
            self.assertEqual(bare["assessment"]["query"], {
                "kind": "occurrence", "id": occurrence, "step_id": flash,
                "name": "Undated gate inspection", "step_name": "Brief signal"})
            self.assertEqual(bare["assessment"]["value"], {"kind": "text", "value": "Flash"})
            self.assertEqual(bare["positions"], [{"event_id": occurrence, "step_id": flash, "name": "Brief signal"}])
            self.assertEqual(bare["coverages"], [])
            self.assertNotIn(self.source, json.dumps(bare))
            self.assertNotIn("_audit", bare)

            chosen = self.review(work, coverage=[coverage])
            self.assertEqual(chosen.status_code, 200, chosen.json())
            chosen = chosen.json()
            self.assertCountEqual((position["step_id"] for position in chosen["disclosure"]["positions"]), [first, flash, last])
            self.assertNotIn(hidden, json.dumps(chosen["disclosure"]))
            self.assertEqual(chosen["disclosure"]["coverages"][0]["source_id"], coverage_source)

            before = self.edit
            changed_review = self.post(self.teach(actor, work, reviewed, 20, disclosed_coverage_ids=[coverage]))
            self.assertEqual(changed_review.status_code, 409, changed_review.json())
            self.assertEqual(self.edit, before)
            first_lesson = self.apply(self.teach(actor, work, reviewed, 20))
            second_lesson = self.apply(self.teach(other, work, chosen, 31, disclosed_coverage_ids=[coverage]))
            self.assertEqual(self.check(actor, first_lesson, 19).status_code, 404)
            self.assertEqual(self.check(other, second_lesson, 30).status_code, 404)
            first_read = self.check(actor, first_lesson, 20)
            self.assertEqual(first_read.status_code, 200, first_read.json())
            self.assertEqual(first_read.json()["assessment"], bare["assessment"])
            self.assertEqual(first_read.json()["evidence"], [{"kind": "artifact_observation", "id": first_lesson}])
            second_read = self.check(other, second_lesson, 31)
            self.assertEqual(second_read.status_code, 200, second_read.json())
            self.assertEqual(second_read.json()["assessment"], bare["assessment"])

            self.apply({"op": "edit_event", "event_id": occurrence, "name": "Updated inspection title", "tick": None,
                        "date_precision": "unknown"})
            fresh = self.preview(occurrence, flash)
            fresh_review = self.review(fresh["work_id"])
            self.assertEqual(fresh_review.status_code, 200, fresh_review.json())
            self.assertEqual(fresh_review.json()["disclosure"]["assessment"]["query"]["name"], "Updated inspection title")
            retained = WikiArtifactObservation.objects.get(pk=first_lesson).snapshot
            self.assertEqual(retained["_audit"]["work"], work)
            self.assertEqual(retained["_audit"]["disclosure_digest"], reviewed["digest"])
            self.assertEqual(retained["_audit"]["visibility_refs"], [self.source])
            WikiRuleWork.objects.get(pk=work).chunks.all().delete()
            WikiRuleWork.objects.get(pk=work).process_attempts.all().delete()
            WikiRuleWork.objects.filter(pk=work).delete()
            self.assertEqual(self.check(actor, first_lesson, 20).json(), first_read.json())

            WikiEntry.objects.filter(pk=self.source).update(author_only=True)
            self.assertEqual(self.check(actor, first_lesson, 20).status_code, 404)
            self.assertEqual(self.check(other, second_lesson, 31).status_code, 404)

        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate([("worlds", "0084_ordered_unit_rate_compatibility")])

    def test_completed_review_belongs_to_the_author_and_world_that_captured_it(self):
        editor = provision("other-position-editor")
        WorldAccess.objects.create(world_id=self.world, account=editor, role=WorldAccess.Role.EDITOR,
            enabled=True, capabilities=["edit_world"])
        browser, token = self.sign_in(editor)
        _, another_world = create_world(self.owner.pk, uuid4(), "Other owned world")
        other_path = f'/api/v1/worlds/{another_world["world"]["id"]}/wiki'
        with self.history():
            occurrence, _, flash, _, _, _, _ = self.scenario()
            preview = self.preview(occurrence, flash)
            self.assertIn("work_id", preview)
            work = preview["work_id"]
            review = self.review(work)
            self.assertEqual(review.status_code, 200, review.json())
            self.assertEqual(self.review(work, caller=browser, token=token).status_code, 404)
            self.assertEqual(self.review(work, path=other_path).status_code, 404)
