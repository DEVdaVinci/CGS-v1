"""The actor can use a reviewed rate only at its independently learned position."""
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_authoring as temporal
from .models import WikiArtifactObservation, WikiAssertion, WikiRuleWork
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class PairedOrderedRateTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.source = self.entry("Mint schedule", "source")
        self.market = self.entry("Harbor exchange")
        self.actor = self.entry("Morgan", "person")
        self.subject = self.entry("Harbor toll gate")
        self.tokens = self.declare(self.entry("Harbor tokens", "resource"), "tokens")
        self.marks = self.declare(self.entry("Mint marks", "resource"), "marks")
        self.event = self.apply({"op": "record_event", "name": "Exchange session",
            "date_precision": "unknown", "tick": None})

    def declare(self, identity, label):
        assertion = self.fact(identity, "unit", label, citation_id=self.source)
        return str(WikiAssertion.objects.get(pk=assertion).unit_revisions.get().pk)

    def request(self, path, payload, *, key=None):
        headers = {"X-CSRFToken": self.token, "X-CGS-Wiki-Read-Version": "10"}
        if key:
            headers["Idempotency-Key"] = str(key)
        return self.browser.post(self.path + path, payload, content_type="application/json", headers=headers)

    def anchor(self, step):
        return {"kind": "event_step", "event_id": self.event, "step_id": step}

    def seed_positions(self):
        basis = {"source_id": self.source, "basis": "world_authored_canon"}
        steps = [self.apply({"op": "record_event_step", "event_id": self.event,
            "name": name, "ordinal": ordinal, **basis})
            for ordinal, name in enumerate(("Market bell", "Late session"), 1)]
        for status, step in zip(("Open", "Closing"), steps, strict=True):
            self.apply({"op": "record_canonical_history", "intent": "canonical_history", "entry_id": self.subject,
                "field": "status", "declaration": "value", "persistence": "instant", "value": status,
                "event_id": self.event, "step_id": step, **basis})
        return steps

    def teach_position(self, step, learned_at):
        key = uuid4()
        evaluated = self.request("/state-assessments", {"kind": "state_assessment", "version": 1,
            "source_edit": self.edit, "questions": [{"entry_id": self.subject, "field": "status",
                "query": self.anchor(step)}]}, key=key)
        self.assertEqual(evaluated.status_code, 200, evaluated.json())
        work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=str(key))
        review = self.request("/state-assessments/position-disclosure", {"work_id": str(work.pk), "position_question": 0})
        self.assertEqual(review.status_code, 200, review.json())
        return self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "named_position_assessment", "source_id": str(work.pk), "position_question": 0,
            "learned_at": learned_at, "disclosure_digest": review.json()["digest"]})

    def save_rate(self, step, multiplier, *, from_time=None, **changes):
        return self.apply({"op": "save_unit_conversion", "from_unit_id": self.tokens, "to_unit_id": self.marks,
            "source_id": self.source, "from_time": from_time or self.anchor(step), "context_ids": [self.market],
            "numerator": multiplier, "denominator": "1", **changes})

    def review(self, rate, position, learned_at):
        return self.request("/entries/" + self.actor + "/ordered-rate-review",
            {"source_id": rate, "unit_position_lesson_id": position, "learned_at": learned_at,
                "expected_edit": self.edit})

    def teach_rate(self, rate, position, learned_at):
        response = self.review(rate, position, learned_at)
        self.assertEqual(response.status_code, 200, response.json())
        return self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "unit_conversion_revision", "source_id": rate, "unit_position_lesson_id": position,
            "learned_at": learned_at, "disclosure_digest": response.json()["digest"]})

    def check(self, lesson, position, when):
        reply = self.request("/entries/" + self.actor + "/ordered-rate-check",
            {"rate_lesson_id": lesson, "position_lesson_id": position, "learned_by": when, "amount": "6"})
        self.assertEqual(reply.status_code, 200, reply.json())
        return reply.json()

    def test_absent_pair_leaves_the_authorized_actor_check_unresolved(self):
        result = self.check(str(uuid4()), str(uuid4()), 9)
        self.assertEqual(result, {"kind": "actor_ordered_unit_rate", "version": 1, "state": "unresolved"})

    def test_exact_separately_taught_position_and_rate_survive_private_current_canon(self):
        with temporal.TemporalAuthoringTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.inline_preview_adapter.stop()
            bell, late = self.seed_positions()
            bell_lesson = self.teach_position(bell, 4)
            other_lesson = self.teach_position(late, 4)
            original = self.save_rate(bell, "2")
            self.assertEqual(self.review(original, bell_lesson, 3).status_code, 404)
            taught = self.teach_rate(original, bell_lesson, 6)
            self.assertEqual(self.check(taught, bell_lesson, 5)["state"], "unresolved")
            self.assertEqual(self.check(taught, other_lesson, 6)["state"], "unresolved")
            self.assertEqual(self.check(taught, str(uuid4()), 6)["state"], "unresolved")
            original_row = WikiArtifactObservation.objects.get(pk=taught)
            self.assertEqual(str(original_row.unit_conversion_revision_id), original)
            self.assertEqual(original_row.snapshot["_audit"]["position"]["lesson_id"], bell_lesson)
            self.assertEqual(original_row.snapshot["rate"]["from_unit_id"], self.tokens)

            with patch("cgs.worlds.wiki_ordered_rate_knowledge.capture_conversion", side_effect=AssertionError("current canonical rate")):
                old = self.check(taught, bell_lesson, 6)
            self.assertEqual((old["state"], old["amount"], old["unit_version_id"]), ("value", "12", self.marks))
            self.assertEqual((old["position"]["step_id"], old["position"]["step_name"]), (bell, "Market bell"))
            replacement = self.save_rate(bell, "3", supersedes=original)
            self.assertEqual(self.check(taught, bell_lesson, 6), old)
            revision_lesson = self.teach_rate(replacement, bell_lesson, 8)
            self.assertEqual(self.check(taught, bell_lesson, 8)["state"], "superseded")
            self.assertEqual(self.check(taught, bell_lesson, 6), old)
            self.assertEqual(self.check(revision_lesson, bell_lesson, 8)["amount"], "18")


    def test_a_whole_occurrence_rate_can_be_taught_at_a_proven_inner_position(self):
        with temporal.TemporalAuthoringTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.inline_preview_adapter.stop()
            bell, _ = self.seed_positions()
            position = self.teach_position(bell, 4)
            rate = self.save_rate(bell, "2", from_time={"kind": "event", "event_id": self.event})
            taught = self.teach_rate(rate, position, 6)
            result = self.check(taught, position, 6)
            self.assertEqual((result["amount"], result["rate_revision_id"]), ("12", rate))
            self.assertEqual(result["position"]["step_id"], bell)
            self.assertEqual(self.check(taught, position, 5)["state"], "unresolved")

    def test_ambiguous_author_review_and_equal_scope_actor_lessons_fail_closed(self):
        with temporal.TemporalAuthoringTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.inline_preview_adapter.stop()
            bell, late = self.seed_positions()
            position = self.teach_position(bell, 4)
            first_rate = self.save_rate(bell, "2")
            first = self.teach_rate(first_rate, position, 6)
            competing = self.save_rate(bell, "3")
            ambiguous = self.review(competing, position, 8)
            self.assertEqual(ambiguous.status_code, 422, ambiguous.json())
            self.assertIn("UNIT_RATE_POSITION_UNRESOLVED", str(ambiguous.json()))
            self.save_rate(late, "2", supersedes=first_rate)
            second = self.teach_rate(competing, position, 8)
            self.assertEqual(self.check(first, position, 6)["amount"], "12")
            for identity in (first, second):
                observed = self.check(identity, position, 8)
                self.assertEqual(observed["state"], "conflict")
                self.assertNotIn("amount", observed)
