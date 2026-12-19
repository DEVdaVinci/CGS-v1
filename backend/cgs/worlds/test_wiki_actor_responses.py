from uuid import uuid4
from unittest.mock import patch
from copy import deepcopy
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from . import test_wiki_shared_responses as shared
from .models import MutationReceipt, WikiArtifactObservation, WikiPropertyValue, WikiRuleRevision, WikiRuleWork, WikiWorld, WorldAccess
from .wiki_rule_wire import actor_validator


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ActorResponseTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    discover = fixtures.WikiTests.discover
    article = fixtures.WikiTests.article
    declare = shared.SharedResponseTests.declare
    ref = shared.SharedResponseTests.ref
    property = shared.SharedResponseTests.property
    value = shared.SharedResponseTests.value
    setup_response = shared.SharedResponseTests.setup_response

    @override_settings(WIKI_RESPONSE_MODEL_WRITES=True, WIKI_PROPERTY_POLICY_WRITES=True)
    def test_private_detailed_model_does_not_rewrite_a_taught_prediction(self):
        self.setup_known()
        before = self.query()
        self.assertEqual(before["outcome"]["value"]["decimal"], "6.0")
        detailed = shared.SharedResponseTests.model_pair(self)
        self.assertEqual(self.query(), before)
        self.assertNotIn(detailed, str(before))
        lesson = self.teach(detailed, learned=6)
        after = self.query(learned=6, definition_observation=lesson)
        self.assertEqual(after["computation"], "complete", after["outstanding"])
        self.assertEqual(after["outcome"]["value"]["decimal"], "12.0")
        self.assertIn(detailed, after["revisions"])
        self.assertNotIn(self.response_revision, after["revisions"])
        self.assertNotIn("source_edit", str(after))
        self.assertEqual(self.query(), before)

    def teach(self, revision, learned=5):
        return self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": "definition_revision", "source_id": str(revision), "learned_at": learned})

    def teach_reading(self, identity, learned=5):
        response = self.browser.post(self.path + "/artifact-disclosures", {"kind": "property_reading", "property_value": str(identity), "tick": 0},
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 200, response.json())
        actor_validator("PropertyReadingDisclosure").validate(response.json())
        return self.apply({"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "property_value",
            "source_id": str(identity), "about_tick": 0, "learned_at": learned, "disclosure_digest": response.json()["digest"]})

    def request(self, learned=5, **changes):
        request = {"kind": "actor_preview", "version": 2, "query_mode": "response", "actor": self.holder,
            "definition_observation": self.lesson, "tick": 0, "learned_by": learned,
            "bindings": {"receiver": {"id": self.moss, "kind": "organism"}},
            "inputs": {"delivered": {"kind": "quantity", "decimal": "12", "unit": self.stimulus}}, **changes}
        if request.get("query_mode") is None:
            request.pop("query_mode", None)
        return request

    def send_query(self, request, key=None, browser=None, token=None):
        return (browser or self.browser).post(self.path + "/actor-previews", request, content_type="application/json",
            headers={"X-CSRFToken": token or self.token, "Idempotency-Key": str(key or uuid4())})

    def query(self, learned=5, **changes):
        response = self.send_query(self.request(learned, **changes))
        self.assertEqual(response.status_code, 200, response.json())
        actor_validator("ActorResult").validate(response.json())
        return response.json()

    def canonical(self):
        return (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiPropertyValue.objects.filter(subject__wiki_id=self.world).order_by("pk").values_list("pk", "value", "supersedes_id")))

    def setup_known(self, coefficient=True):
        self.setup_response()
        self.holder = self.entry("Mira", "person")
        self.discover(self.moss, self.holder, 5)
        self.profiles = {}
        for identity in (self.sensitivity, self.warmth):
            self.profiles[identity] = self.teach(WikiRuleRevision.objects.get(family__entry_id=identity, definition__purpose="property").pk)
        self.lesson = self.teach(self.response_revision)
        self.output_lesson = self.teach_reading(WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.warmth).pk)
        if coefficient:
            self.coefficient = WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.sensitivity)
            self.coefficient_lesson = self.teach_reading(self.coefficient.pk)

    def disclosure(self, identity, tick=0):
        return self.browser.post(self.path + "/artifact-disclosures", {"kind": "property_reading", "property_value": str(identity), "tick": tick},
            content_type="application/json", headers={"X-CSRFToken": self.token})

    def test_conflicting_point_readings_and_property_profiles_capture_all_permitted_evidence(self):
        self.setup_known()
        self.assertEqual(self.query()["outcome"]["value"]["decimal"], "6.0")
        changed = self.value(self.moss, self.sensitivity, "1", supersedes=str(self.coefficient.pk))
        other = self.teach_reading(changed, 6)
        conflict = self.query(6)
        self.assertEqual(conflict["reasons"][0]["code"], "PROPERTY_READING_CONFLICT")
        self.assertEqual(conflict["effects"], [])
        self.assertTrue({self.coefficient_lesson, other} <= {item["id"] for item in conflict["visible_dependencies"]})
        old = WikiRuleRevision.objects.get(family__entry_id=self.sensitivity, definition__purpose="property")
        body = deepcopy(old.definition)
        body["expression"]["bindings"]["unit_label"]["value"]["value"] = "coefficient marks"
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": body, "supersedes": str(old.pk), "policy": "flag"})
        taught = self.teach(revision, 7)
        ambiguous = self.query(7)
        self.assertEqual(ambiguous["reasons"][0]["code"], "PROPERTY_PROFILE_CONFLICT")
        self.assertTrue({self.profiles[self.sensitivity], taught} <= {item["id"] for item in ambiguous["visible_dependencies"]})
        self.assertEqual(ambiguous["effects"], [])

    def test_zero_is_known_and_point_readings_do_not_imply_persistence(self):
        self.setup_known()
        zero = self.query(inputs={"delivered": {"kind": "quantity", "decimal": "0", "unit": self.stimulus}})
        self.assertEqual(zero["outcome"]["value"]["decimal"], "0.0")
        self.assertEqual(zero["effects"][0]["arguments"]["after"]["decimal"], "0.0")
        missing = self.query(tick=1)
        self.assertEqual(missing["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(missing["effects"], [])
        unknown = self.query(inputs={"delivered": {"kind": "unknown", "reason": "Arrival is unmeasured."}})
        self.assertEqual(unknown["reasons"][0]["code"], "DELIVERY_INPUT_UNRESOLVED")

    def test_protected_readings_cannot_be_disclosed_and_revocation_hides_cached_results(self):
        self.setup_known()
        self.query()
        work = WikiRuleWork.objects.latest("created_at")
        self.coefficient.author_only = True
        self.coefficient.save(update_fields=["author_only"])
        review = self.disclosure(self.coefficient.pk)
        self.assertTrue(review.json()["requires_author_only"])
        command = {"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "property_value",
            "source_id": str(self.coefficient.pk), "about_tick": 0, "learned_at": 6, "disclosure_digest": review.json()["digest"]}
        denied = self.post(command)
        self.assertEqual(denied.status_code, 422, denied.json())
        self.assertEqual(denied.json()["code"], "VALIDATION_FAILED")
        self.assertEqual(denied.json()["field_errors"][0]["code"], "PRIVATE_EVIDENCE")
        private = self.apply({**command, "author_only": True})
        cached = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(cached.status_code, 404)
        projected = self.article(self.holder, 6, self.holder)["artifact_knowledge"]
        self.assertNotIn(private, str(projected))
        self.assertNotIn(self.coefficient_lesson, str(projected))
        missing = self.query(6)
        self.assertEqual(missing["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(missing["effects"], [])

    def test_disclosure_review_requires_exact_digest_and_valid_reading_learning_times(self):
        self.setup_known(False)
        row = WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.sensitivity)
        before = self.canonical()
        review = self.disclosure(row.pk)
        self.assertEqual(review.status_code, 200, review.json())
        self.assertEqual(self.canonical(), before)
        self.assertNotIn("_audit", str(review.json()))
        command = {"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "property_value",
            "source_id": str(row.pk), "about_tick": 0, "learned_at": 6, "disclosure_digest": "0" * 64}
        response = self.post(command)
        self.assertEqual(response.status_code, 409, response.json())
        response = self.post({**command, "about_tick": 7, "disclosure_digest": review.json()["digest"]})
        self.assertEqual(response.status_code, 400, response.json())
        row.until_tick = 2; row.save(update_fields=["until_tick"])
        self.assertEqual(self.disclosure(row.pk, 2).status_code, 422)
        self.assertEqual(self.disclosure(uuid4()).status_code, 404)
        override = self.browser.get(self.path + "/artifact-disclosures", {"subject": self.moss, "view_as": self.holder})
        self.assertEqual(override.status_code, 400)

    def test_future_response_and_property_semantics_are_explicitly_unsupported(self):
        self.setup_known()
        for identity in (self.lesson, self.profiles[self.sensitivity]):
            row = WikiArtifactObservation.objects.get(pk=identity)
            original = deepcopy(row.snapshot)
            row.snapshot["definition"]["format_version"] = 99
            row.save(update_fields=["snapshot"])
            unsupported = self.query()
            self.assertEqual(unsupported["computation"], "unsupported")
            self.assertIsNone(unsupported["outcome"])
            self.assertEqual(unsupported["effects"], [])
            row.snapshot = original; row.save(update_fields=["snapshot"])
        row = WikiArtifactObservation.objects.get(pk=self.lesson)
        row.snapshot["definition"]["outputs"] = {"extra": {"kind": "role", "name": "delivered"}}
        row.save(update_fields=["snapshot"])
        self.assertEqual(self.query()["computation"], "unsupported")

    def test_unmarked_legacy_queries_keep_the_old_unsupported_profile(self):
        self.setup_known()
        legacy = self.query(query_mode=None)
        self.assertEqual(legacy["computation"], "unsupported")
        work = WikiRuleWork.objects.latest("created_at")
        self.assertEqual(work.kind, "preview_actor")
        self.assertNotEqual(work.payload["request"]["_actor_profile"], "actor-response-v2.4")

    def test_replay_pins_knowledge_before_backdated_lessons_and_rejects_key_reuse(self):
        self.setup_known()
        request, key = self.request(), uuid4()
        ready = self.send_query(request, key)
        self.assertEqual(ready.status_code, 200, ready.json())
        work = WikiRuleWork.objects.latest("created_at")
        changed = self.value(self.moss, self.sensitivity, "2", supersedes=str(self.coefficient.pk))
        self.teach_reading(changed, 5)
        self.assertEqual(self.send_query(request, key).json(), ready.json())
        self.assertEqual(self.query()["reasons"][0]["code"], "PROPERTY_READING_CONFLICT")
        reused = self.send_query(self.request(tick=1), key)
        self.assertEqual(reused.status_code, 409, reused.json())
        self.assertEqual(reused.json()["code"], "KEY_REUSED")
        self.assertIsNone(work.original_receipt_id)

    def test_read_only_account_can_query_with_no_write_or_other_principals_work_access(self):
        self.setup_known()
        account = fixtures.provision("actor-response-reader")
        WorldAccess.objects.create(world_id=self.world, account=account, role="editor", capabilities=[], enabled=True)
        browser, token = self.sign_in(account)
        before = self.canonical()
        response = self.send_query(self.request(), browser=browser, token=token)
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["outcome"]["value"]["decimal"], "6.0")
        work = WikiRuleWork.objects.latest("created_at")
        self.assertEqual(self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview").status_code, 404)
        denied = self.post({"op": "create_entry", "name": "Denied", "kind": "item"}, browser=browser, token=token)
        self.assertEqual(denied.status_code, 403, denied.json())
        self.assertEqual(self.canonical(), before)

    def test_invalid_delivery_and_unknown_receiver_cannot_produce_effects(self):
        self.setup_known()
        before = self.canonical()
        for amount, unit in (("-1", self.stimulus), ("12", self.warmth)):
            response = self.send_query(self.request(inputs={"delivered": {"kind": "quantity", "decimal": amount, "unit": unit}}))
            self.assertEqual(response.status_code, 422, response.json())
        unseen = self.send_query(self.request(bindings={"receiver": {"id": self.tile, "kind": "item"}}))
        absent = self.send_query(self.request(bindings={"receiver": {"id": str(uuid4()), "kind": "item"}}))
        self.assertEqual((unseen.status_code, unseen.json()), (absent.status_code, absent.json()))
        self.assertEqual(unseen.status_code, 404)
        self.assertEqual(self.canonical(), before)

    def test_hidden_property_sources_are_filtered_before_actor_metadata_paging(self):
        from .wiki_artifact_knowledge import artifact_metadata
        self.setup_known()
        row = WikiArtifactObservation.objects.get(pk=self.coefficient_lesson)
        self.coefficient.author_only = True
        self.coefficient.save(update_fields=["author_only"])
        hidden = [WikiArtifactObservation(observer_id=self.holder, property_value=self.coefficient, format_version=3,
            snapshot=deepcopy(row.snapshot), public_refs=row.public_refs, source_edit=row.source_edit, learned_at=5) for _ in range(101)]
        WikiArtifactObservation.objects.bulk_create(hidden)
        page, more = artifact_metadata(WikiArtifactObservation.objects.filter(observer_id=self.holder).order_by("learned_at", "id"))
        self.assertEqual(len(page), 4)
        self.assertFalse(more)
        self.assertNotIn(self.coefficient_lesson, str(page))

    def test_rollback_restores_property_lessons_and_the_same_response_artifact(self):
        from .wiki_preview_work import preview_result
        self.setup_known()
        ready = self.query()
        work = WikiRuleWork.objects.latest("created_at")
        snapshot = deepcopy(WikiArtifactObservation.objects.get(pk=self.coefficient_lesson).snapshot)
        payload, result = deepcopy(work.payload), deepcopy(work.result)
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0055_discovery_typed_inputs")])
            old = executor.loader.project_state([("worlds", "0055_discovery_typed_inputs")]).apps.get_model("worlds", "WikiArtifactObservation")
            self.assertFalse(old.objects.filter(pk=self.coefficient_lesson).exists())
            work.refresh_from_db()
            self.assertEqual((work.kind, work.state), ("actor_response_v3", "rejected"))
            self.assertEqual(work.result["error"]["code"], "COMPATIBLE_READER_REQUIRED")
            self.assertEqual(work.chunks.get().outputs["public"], ready)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        work.refresh_from_db()
        self.assertEqual((work.kind, work.state), ("preview_actor_response", "complete"))
        self.assertEqual((work.payload, work.result), (payload, result))
        self.assertEqual(WikiArtifactObservation.objects.get(pk=self.coefficient_lesson).snapshot, snapshot)
        self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), ready)

    def test_early_shared_response_requires_disclosed_point_values_and_ignores_private_corrections(self):
        self.setup_response()
        self.holder = self.entry("Mira", "person")
        self.discover(self.moss, self.holder, 5)
        coefficient = WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.sensitivity)
        coefficient.author_only = True; coefficient.save(update_fields=["author_only"])
        for identity in (self.sensitivity, self.warmth):
            self.teach(WikiRuleRevision.objects.get(family__entry_id=identity, definition__purpose="property").pk)
        self.lesson = self.teach(self.response_revision)
        self.teach_reading(WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.warmth).pk)
        missing = self.query()
        self.assertEqual(missing["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(missing["effects"], [])
        private = self.apply({"op": "record_property_value", "subject_id": self.moss, "property_id": self.sensitivity,
            "value": {"kind": "quantity", "decimal": "9", "unit": "scalar"}, "from_tick": 0, "source_id": self.source,
            "supersedes": str(coefficient.pk), "author_only": True})
        self.assertEqual(self.query(), missing)
        public = self.value(self.moss, self.sensitivity, "0.5", supersedes=private)
        observation = self.teach_reading(public, 6)
        self.assertEqual(self.query(), missing)
        before = self.canonical()
        with patch("cgs.worlds.wiki_responses.property_read", side_effect=AssertionError("Canonical properties read")), patch(
                "cgs.worlds.wiki_responses.property_definition", side_effect=AssertionError("Canonical property body read")), patch(
                "cgs.worlds.wiki_responses.heads", side_effect=AssertionError("Canonical library read")):
            ready = self.query(6)
        self.assertEqual(self.canonical(), before)
        self.assertEqual(ready["outcome"]["value"], {"kind": "quantity", "decimal": "6.0", "unit": self.warmth})
        self.assertEqual(ready["effects"][0]["arguments"]["before"]["decimal"], "0")
        self.assertEqual(ready["effects"][0]["arguments"]["after"]["decimal"], "6.0")
        self.assertIn({"id": observation, "kind": "artifact_observation"}, ready["visible_dependencies"])
        for identity in (str(coefficient.pk), private, public):
            self.assertNotIn(identity, str(ready))
        self.apply({"op": "record_property_value", "subject_id": self.moss, "property_id": self.sensitivity,
            "value": {"kind": "quantity", "decimal": "100", "unit": "scalar"}, "from_tick": 0, "source_id": self.source,
            "supersedes": public, "author_only": True})
        self.assertEqual(self.query(6), ready)
        self.assertEqual(self.query(), missing)
        self.assertEqual(WikiArtifactObservation.objects.get(pk=observation).snapshot["value"]["decimal"], "0.5")
