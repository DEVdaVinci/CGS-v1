from copy import deepcopy
import json
from uuid import uuid4

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from . import test_wiki as fixtures
from . import test_wiki_temporal_expressions as temporal
from .models import MutationReceipt, WikiArtifactObservation, WikiEntry, WikiRuleEvaluation, WikiRuleWork, WikiWorld
from .wiki_temporal_knowledge import assessed_input, captured_questions, temporal_disclosure
from .wiki_actor_temporal import disclosed_temporal_state
from .wiki_artifact_knowledge import eligible_artifacts, public_artifact


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalKnowledgeProjectionTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    corpus = temporal.TemporalExpressionTests.corpus
    request = temporal.TemporalExpressionTests.request
    evaluate = temporal.TemporalExpressionTests.evaluate

    def capture(self, expression=None):
        result, captures, _ = self.evaluate(self.request(expression))
        return result, captures[0]

    def test_a_failed_rule_does_not_turn_its_open_input_into_a_failed_state(self):
        self.corpus()
        expression = temporal.scoped(temporal.call("O03.EQ", temporal.status(), temporal.text("Closed")))
        result, capture = self.capture(expression)
        self.assertFalse(result["outcome"]["value"]["value"])
        selection = captured_questions(capture)[0]["id"]
        with CaptureQueriesContext(connection) as queries:
            packet = temporal_disclosure(capture, selection)
        self.assertEqual(len(queries), 0)
        self.assertEqual(packet["assessment"]["state"], "value")
        self.assertEqual(packet["assessment"]["value"], {"kind": "text", "value": "Open"})
        self.assertEqual(packet["assessment"]["query"], {"kind": "occurrence", "id": self.departure, "name": "Departure"})
        self.assertEqual((packet["orders"], packet["coverages"]), ([], []))
        text = json.dumps(packet)
        for private in ("source_edit", self.source, self.closed, str(self.opened.pk), self.opening, str(self.coverage.pk)):
            self.assertNotIn(private, text)

    def test_private_correction_does_not_rewrite_an_old_conclusion_and_support_is_explicit(self):
        self.corpus()
        _, capture = self.capture()
        selection = captured_questions(capture)[0]["id"]
        old = temporal_disclosure(capture, selection)
        self.coverage.active = False
        self.coverage.save(update_fields=["active"])
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        _, current = self.capture()
        self.assertEqual(assessed_input(current, captured_questions(current)[0]["id"])["state"], "undetermined")
        self.assertEqual(temporal_disclosure(capture, selection), old)
        disclosed = temporal_disclosure(capture, selection, order_ids=[str(self.order.pk)], coverage_ids=[str(self.coverage.pk)])
        self.assertEqual(disclosed["orders"][0]["before_id"], self.opening)
        self.assertEqual(disclosed["coverages"][0]["source_id"], self.source)
        self.assertNotIn("source_edit", json.dumps(disclosed))
        self.assertNotIn(self.closed, json.dumps(disclosed))

    def test_uncaptured_questions_and_unknown_profiles_are_rejected(self):
        self.corpus()
        _, capture = self.capture()
        selection = captured_questions(capture)[0]["id"]
        with self.assertRaises(ValueError):
            temporal_disclosure(capture, "0" * 64)
        with self.assertRaises(ValueError):
            temporal_disclosure(capture, selection, order_ids=[self.source])
        future = deepcopy(capture)
        future["profile"] = "future"
        with self.assertRaises(ValueError):
            captured_questions(future)

    def test_repeated_position_evidence_is_merged_without_consuming_a_larger_graph_profile(self):
        self.corpus()
        _, capture = self.capture()
        selection = captured_questions(capture)[0]["id"]
        repeated = deepcopy(capture)
        repeated["positions"] *= 64
        self.assertEqual(assessed_input(repeated, selection), assessed_input(capture, selection))


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalKnowledgeSaveTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    corpus = temporal.TemporalExpressionTests.corpus
    request = temporal.TemporalExpressionTests.request
    article = fixtures.WikiTests.article

    def native(self, *, constant_occurrence=False):
        self.corpus()
        self.actor = self.entry("Observer", "person")
        request = self.request()
        if constant_occurrence:
            definition = request["definition"]["definition"]
            definition["roles"].pop("departure")
            definition["expression"]["bindings"]["occurrence"] = {"kind": "const",
                "value": {"kind": "ref", "ref": {"id": self.departure, "kind": "occurrence"}}}
            request["bindings"].pop("departure")
        self.revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": request["definition"]["definition"], "policy": "flag"})
        self.evaluation = self.apply({"op": "record_rule_evaluation", "revision_id": self.revision,
            "subject_id": self.door, "occurrence_id": self.departure, "bindings": request["bindings"], "policy": "flag"})
        self.saved = WikiRuleEvaluation.objects.get(pk=self.evaluation)
        self.snapshot = self.saved.snapshots[0]
        self.question = captured_questions(self.snapshot)[0]

    def review(self, **support):
        response = self.browser.post(self.path + "/artifact-disclosures", {"kind": "temporal_assessment",
            "evaluation": self.evaluation, "snapshot": self.snapshot["id"], "question": self.question["id"], **support},
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 200, response.json())
        return response.json()

    def teach(self, review, **changes):
        return self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "temporal_assessment", "source_id": self.evaluation, "learned_at": 6,
            "temporal_snapshot_id": self.snapshot["id"], "temporal_question_id": self.question["id"],
            "disclosure_digest": review["digest"], **changes})

    def actor_state(self, learned):
        actor = WikiEntry.objects.get(pk=self.actor)
        packets = [public_artifact(row) for row in eligible_artifacts(actor, learned).filter(format_version=4)]
        return disclosed_temporal_state(packets, self.question)

    def test_first_review_save_reopen_pair_preserves_private_corrections_and_learning_boundary(self):
        self.native()
        unknown = self.actor_state(5)
        self.assertEqual(unknown["state"], "undetermined")
        self.coverage.active = False
        self.coverage.save(update_fields=["active"])
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        self.assertEqual(self.actor_state(5), unknown)
        catalog = self.browser.get(self.path + "/artifact-disclosures", {"temporal_subject": self.door})
        self.assertEqual(catalog.status_code, 200, catalog.json())
        self.assertEqual(catalog.json()["assessments"][0]["snapshots"][0]["questions"], [self.question])
        review = self.review()
        identity = self.teach(review)
        row = WikiArtifactObservation.objects.get(pk=identity)
        self.assertEqual((row.format_version, str(row.temporal_evaluation_id)), (4, self.evaluation))
        self.assertEqual(self.actor_state(5), unknown)
        permitted = self.actor_state(6)
        self.assertEqual((permitted["state"], permitted["value"]), ("value", {"kind": "text", "value": "Open"}))
        public = json.dumps(permitted)
        for private in ("source_edit", "_audit", self.evaluation, self.source, self.opening, self.closed):
            self.assertNotIn(private, public)
        self.coverage.active = True
        self.coverage.save(update_fields=["active"])
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        self.assertEqual(self.actor_state(6), permitted)
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=self.evaluation).snapshots, self.saved.snapshots)

    def test_bounded_actor_preview_uses_only_disclosed_temporal_state_and_reopens_after_private_edits(self):
        from .wiki_rule_wire import actor_validator
        self.native(constant_occurrence=True)
        lesson = self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "definition_revision", "source_id": self.revision, "learned_at": 5})
        def preview(learned, key=None):
            response = self.browser.post(self.path + "/actor-previews", {"kind": "actor_preview", "version": 2,
                "actor": self.actor, "definition_observation": lesson, "learned_by": learned, "tick": 0,
                "bindings": {"subject": {"id": self.door, "kind": "place"}}}, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": str(key or uuid4())})
            self.assertEqual(response.status_code, 200, response.json())
            actor_validator("ActorResult").validate(response.json())
            return response.json()
        unknown = preview(5)
        self.assertEqual((unknown["computation"], unknown["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.coverage.active = False
        self.coverage.save(update_fields=["active"])
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        self.assertEqual(preview(5), unknown)
        identity = self.teach(self.review())
        self.assertEqual(preview(5), unknown)
        before = (self.edit, MutationReceipt.objects.filter(world_id=self.world).count())
        key = uuid4()
        permitted = preview(6, key)
        self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn({"kind": "artifact_observation", "id": identity}, permitted["visible_dependencies"])
        self.assertEqual(permitted["effects"], [])
        self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()))
        for private in ("source_edit", "_audit", self.evaluation, self.source, self.opening, self.closed):
            self.assertNotIn(private, json.dumps(permitted))
        self.coverage.active = True
        self.coverage.save(update_fields=["active"])
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        self.assertEqual(preview(6), permitted)
        self.assertEqual(preview(6, key), permitted)
        work = WikiRuleWork.objects.filter(wiki_id=self.world, payload__preview_key=str(key)).get()
        self.assertIsNone(work.original_receipt_id)
        reopened = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(reopened.status_code, 200, reopened.json())
        self.assertEqual(reopened.json(), permitted)

    def test_support_is_selected_reviewed_and_protected_before_public_teaching(self):
        self.native()
        selection = {"order_ids": [str(self.order.pk)], "coverage_ids": [str(self.coverage.pk)]}
        review = self.review(**selection)
        self.assertEqual(len(review["disclosure"]["orders"]), 1)
        identity = self.teach(review, disclosed_order_ids=selection["order_ids"], disclosed_coverage_ids=selection["coverage_ids"])
        lesson = public_artifact(WikiArtifactObservation.objects.get(pk=identity))
        self.assertEqual(lesson["orders"][0]["before_id"], self.opening)
        self.assertNotIn("source_edit", json.dumps(lesson))
        WikiEntry.objects.filter(pk=self.source).update(author_only=True)
        self.assertEqual(self.actor_state(6)["state"], "undetermined")
        protected = self.review(**selection)
        self.assertTrue(protected["requires_author_only"])
        before = WikiArtifactObservation.objects.count()
        response = self.post({"op": "record_artifact_observation", "observer_id": self.actor, "source_kind": "temporal_assessment",
            "source_id": self.evaluation, "learned_at": 6, "temporal_snapshot_id": self.snapshot["id"],
            "temporal_question_id": self.question["id"], "disclosure_digest": protected["digest"],
            "disclosed_order_ids": selection["order_ids"], "disclosed_coverage_ids": selection["coverage_ids"]})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(response.json()["field_errors"][0]["code"], "PRIVATE_KNOWLEDGE_REFERENCE")
        self.assertEqual(WikiArtifactObservation.objects.count(), before)
        plain = self.review()
        self.assertFalse(plain["requires_author_only"])
        public_identity = self.teach(plain)
        self.assertEqual(self.actor_state(6)["value"], {"kind": "text", "value": "Open"})
        self.assertEqual(self.article(self.actor, 6, self.actor)["artifact_knowledge"][0]["id"], public_identity)

    def test_occurrence_inputs_come_from_permitted_packets_before_paging_and_keep_captured_names(self):
        self.native(constant_occurrence=True)
        path = self.path + "/entries/" + self.actor + "/artifact-knowledge"
        params = {"at": 5, "view_as": self.actor, "occurrences": True}
        self.assertEqual(self.browser.get(path, params).json()["occurrences"], [])
        self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "definition_revision", "source_id": self.revision, "learned_at": 5})
        unnamed = self.browser.get(path, params).json()
        self.assertEqual(unnamed["occurrences"], [{"id": self.departure, "names": []}])
        self.teach(self.review())
        named = self.browser.get(path, {**params, "at": 6}).json()
        self.assertEqual(named["occurrences"], [{"id": self.departure, "names": ["Departure"]}])
        from .models import WikiEvent
        WikiEvent.objects.filter(pk=self.departure).update(name="Private replacement name")
        self.assertEqual(self.browser.get(path, {**params, "at": 6}).json(), named)
        self.assertEqual(self.browser.get(path, params).json(), unnamed)
        original = WikiArtifactObservation.objects.filter(format_version=4).get()
        rows = []
        for index in range(101):
            body = deepcopy(original.snapshot)
            body["occurrences"] = [{"id": str(uuid4()), "name": f"Hidden {index}"}]
            rows.append(WikiArtifactObservation(observer_id=self.actor, temporal_evaluation_id=self.evaluation,
                format_version=4, snapshot=body, public_refs=[self.door], source_edit=self.edit, learned_at=0, author_only=True))
        WikiArtifactObservation.objects.bulk_create(rows)
        self.assertEqual(self.browser.get(path, {**params, "at": 6}).json(), named)

    def test_temporal_lesson_populated_archive_and_reupgrade_retain_the_exact_copy(self):
        self.native(constant_occurrence=True)
        definition_lesson = self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "definition_revision", "source_id": self.revision, "learned_at": 5})
        identity = self.teach(self.review())
        lesson = WikiArtifactObservation.objects.get(pk=identity)
        before = deepcopy(lesson.snapshot)
        public = self.actor_state(6)
        key = uuid4()
        request = {"kind": "actor_preview", "version": 2, "actor": self.actor, "definition_observation": definition_lesson,
            "learned_by": 6, "tick": 0, "bindings": {"subject": {"id": self.door, "kind": "place"}}}
        response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": str(key)})
        self.assertEqual(response.status_code, 200, response.json())
        ready = response.json()
        work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=str(key))
        payload, result = deepcopy(work.payload), deepcopy(work.result)
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0062_symbolic_finding_scope")])
            old_model = executor.loader.project_state([("worlds", "0062_symbolic_finding_scope")]).apps.get_model("worlds", "WikiArtifactObservation")
            self.assertFalse(old_model.objects.filter(pk=identity).exists())
            self.assertEqual(WikiRuleEvaluation.objects.get(pk=self.evaluation).snapshots, self.saved.snapshots)
            work.refresh_from_db()
            self.assertEqual((work.kind, work.state), ("actor_temporal_v4", "rejected"))
            self.assertEqual(work.result["error"]["code"], "COMPATIBLE_READER_REQUIRED")
            self.assertEqual(work.chunks.get().outputs["public"], ready)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        restored = WikiArtifactObservation.objects.get(pk=identity)
        self.assertEqual((restored.snapshot, restored.learned_at, restored.temporal_evaluation_id),
                         (before, 6, lesson.temporal_evaluation_id))
        self.assertEqual(self.actor_state(6), public)
        work.refresh_from_db()
        self.assertEqual((work.kind, work.state), ("preview_actor", "complete"))
        self.assertEqual((work.payload, work.result), (payload, result))
        from .wiki_preview_work import preview_result
        self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), ready)

    def test_review_digest_replay_and_changed_key_cannot_duplicate_or_change_a_lesson(self):
        self.native()
        review = self.review()
        command = {"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "temporal_assessment", "source_id": self.evaluation, "learned_at": 6,
            "temporal_snapshot_id": self.snapshot["id"], "temporal_question_id": self.question["id"], "disclosure_digest": review["digest"]}
        before = (WikiWorld.objects.get(pk=self.world).edit_counter, WikiArtifactObservation.objects.count())
        bad = self.post({**command, "disclosure_digest": "0" * 64})
        self.assertEqual(bad.status_code, 409, bad.json())
        self.assertEqual(bad.json()["code"], "DISCLOSURE_CHANGED")
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, WikiArtifactObservation.objects.count()), before)
        key, expected = uuid4(), self.edit
        saved = self.post(command, key=key, expected=expected)
        self.assertEqual(saved.status_code, 200, saved.json())
        replay = self.post(command, key=key, expected=expected)
        self.assertEqual(replay.status_code, 200, replay.json())
        self.assertEqual(replay.json(), saved.json())
        self.assertEqual(WikiArtifactObservation.objects.count(), before[1] + 1)
        changed = self.post({**command, "learned_at": 7}, key=key, expected=expected)
        self.assertEqual(changed.status_code, 409, changed.json())
        self.assertEqual(WikiArtifactObservation.objects.count(), before[1] + 1)

    def test_conflicting_native_lessons_stay_unknown_until_an_explicit_replacement_is_learned(self):
        from .wiki_temporal_source import proposed_temporal_source
        from .wiki_temporal_writes import write_event_order
        self.native(constant_occurrence=True)
        definition_lesson = self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "definition_revision", "source_id": self.revision, "learned_at": 5})
        opening_lesson = self.teach(self.review())
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            write_event_order(wiki, {"before_id": self.departure, "after_id": self.opening,
                "revision_id": str(self.order.pk), "basis": "world_authored_canon", "source_id": self.source})
            self.edit += 1
            wiki.edit_counter = self.edit
            wiki.save(update_fields=["edit_counter"])
        self.evaluation = self.apply({"op": "record_rule_evaluation", "revision_id": self.revision,
            "subject_id": self.door, "occurrence_id": self.departure,
            "bindings": {"subject": {"id": self.door, "kind": "place"}}, "policy": "flag"})
        self.saved = WikiRuleEvaluation.objects.get(pk=self.evaluation)
        self.snapshot = self.saved.snapshots[0]
        self.question = captured_questions(self.snapshot)[0]
        closed = self.review()
        self.assertEqual(closed["disclosure"]["assessment"]["value"], {"kind": "text", "value": "Closed"})
        self.teach(closed)
        def preview(learned):
            response = self.browser.post(self.path + "/actor-previews", {"kind": "actor_preview", "version": 2,
                "actor": self.actor, "definition_observation": definition_lesson, "learned_by": learned, "tick": 0,
                "bindings": {"subject": {"id": self.door, "kind": "place"}}}, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
            self.assertEqual(response.status_code, 200, response.json())
            return response.json()
        conflict = preview(6)
        self.assertEqual(conflict["outcome"]["value"]["kind"], "unknown")
        self.assertTrue(any(row["code"] == "TEMPORAL_KNOWLEDGE_CONFLICT" for row in conflict["reasons"]))
        self.teach(closed, learned_at=7, supersedes=opening_lesson)
        self.assertEqual(preview(6), conflict)
        self.assertEqual(preview(7)["outcome"]["value"], {"kind": "boolean", "value": False})

    def test_independent_conflicts_and_explicit_replacement_do_not_choose_a_latest_lesson(self):
        question = {"subject": {"id": str(uuid4()), "kind": "place"}, "field": "status", "qualifier_id": None,
                    "member_value": None, "query": {"kind": "occurrence", "id": str(uuid4()), "name": "Departure"}}
        first = {"id": str(uuid4()), "kind": "temporal_assessment", "profile": "cgs.captured-temporal-state-lesson.v1",
                 "assessment": {**question, "state": "value", "value": {"kind": "text", "value": "Open"}}}
        second = {**deepcopy(first), "id": str(uuid4())}
        second["assessment"]["value"]["value"] = "Closed"
        self.assertEqual(disclosed_temporal_state([first, second], question)["state"], "conflict")
        second["supersedes"] = first["id"]
        self.assertEqual(disclosed_temporal_state([first, second], question)["value"], {"kind": "text", "value": "Closed"})
        missing = {**deepcopy(first), "id": str(uuid4())}
        missing["assessment"].update(state="undetermined", value=None)
        self.assertEqual(disclosed_temporal_state([first, missing], question)["value"], {"kind": "text", "value": "Open"})
