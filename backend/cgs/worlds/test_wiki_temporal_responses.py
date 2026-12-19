import json
from types import SimpleNamespace
from uuid import uuid4
from copy import deepcopy
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki_shared_responses as fixtures
from . import test_wiki_temporal_grants as temporal_fixtures
from . import test_wiki_preview_work as preview_fixtures
from .models import WikiAssertion, WikiEntry, WikiRuleRevision, WikiWorld
from .models import WikiResponseEvaluation, WikiResponseTemporalProof, WikiRuleWork, MutationReceipt, WikiPropertyValue
from .wiki_responses import heads, property_read, preview_shared_response_numeric, reference, selected
from .wiki_response_steps import compiled_profile
from .test_wiki_expressions import call, quantity, literal
from .wiki_temporal_responses import compute_response_question, replay_response_question
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalResponseTests(TransactionTestCase):
    setUp = fixtures.SharedResponseTests.setUp
    sign_in = fixtures.SharedResponseTests.sign_in
    post = fixtures.SharedResponseTests.post
    apply = fixtures.SharedResponseTests.apply
    entry = fixtures.SharedResponseTests.entry
    fact = fixtures.SharedResponseTests.fact
    article = fixtures.SharedResponseTests.article
    declare = fixtures.SharedResponseTests.declare
    ref = fixtures.SharedResponseTests.ref
    property = fixtures.SharedResponseTests.property
    value = fixtures.SharedResponseTests.value
    setup_response = fixtures.SharedResponseTests.setup_response
    runtime = temporal_fixtures.TemporalGrantTests.runtime
    finish = preview_fixtures.PreviewWorkTests.finish
    preview = preview_fixtures.PreviewWorkTests.preview
    inputs = lambda self: self.response_request()

    def departure(self, exact=True):
        self.setup_response()
        self.outside = self.entry("Outside hall")
        prior = str(WikiAssertion.objects.get(entry_id=self.tile, field="located_in").pk)
        self.departed = self.apply({"op": "record_event", "name": "Tile departure", "date_precision": "exact" if exact else "bounded",
            "tick": 2 if exact else None, "start_tick": None if exact else 4, "end_tick": None if exact else 8})
        basis = {"basis": "world_authored_canon", "source_id": self.source}
        self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": self.departed,
            "entry_id": self.tile, "field": "located_in", "qualifier_id": None, "value": self.outside,
            "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
        self.apply({**basis, "op": "record_history_coverage", "entry_id": self.tile, "field": "located_in", "qualifier_id": None,
            "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
            "from": {"kind": "event", "event_id": self.departed}, "through": {"kind": "tick", "tick": 10}})

    def compute(self, ability=None):
        return compute_response_question(self.world, self.owner.pk, self.emissions[ability or self.fireball][0], [self.tile], 7, self.edit, str(uuid4()))

    def response_request(self):
        return {"emission_revision": self.emissions[self.fireball][0], "targets": [self.tile], "tick": 7,
            "expected_edit": self.edit, "invocation_id": str(uuid4())}

    def http_response(self, request, key=None):
        return self.browser.post(self.path + "/responses/preview", request, content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": key or str(uuid4())})

    def test_one_check_batches_keep_case_scoped_completed_pieces_and_finish_without_canon(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure(exact=False)
            self.inline_preview_adapter.stop()
            before = self.edit, MutationReceipt.objects.count(), WikiResponseEvaluation.objects.count()
            request, key = self.response_request(), uuid4()
            with override_settings(WIKI_WORK_CHECKS=1):
                first = self.http_response(request, str(key))
            self.assertEqual(first.status_code, 202, first.json())
            work = WikiRuleWork.objects.get(pk=first.json()["id"])
            self.assertEqual(work.processed, 1)
            prefix = deepcopy(work.cursor["temporal"]["response_pieces"])
            self.assertTrue(prefix["leaves"])
            from .wiki_preview_work import preview_result
            preview_result(self.world, self.owner.pk, work.pk)
            work.refresh_from_db()
            self.assertEqual(work.cursor["temporal"]["response_pieces"], prefix)
            result = self.finish(work)
            self.assertEqual(result, self.http_response(request, str(key)).json())
            self.assertEqual(result["temporal_history"]["cases"], 2)
            self.assertEqual(result["result"]["effects"], [])
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.count(), WikiResponseEvaluation.objects.count()))

    def test_killed_temporal_child_retains_case_prefix_for_same_request_recovery(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure(exact=False)
            self.inline_preview_adapter.stop()
            # Exercise the established real-process kill/reclaim workflow with
            # this bounded two-history question instead of its numeric fixture.
            self.setup_response = lambda: None
            preview_fixtures.PreviewWorkTests.test_killed_child_preserves_the_previous_cache_frontier_for_same_request_recovery(self)

    def test_exact_departure_removes_direct_contact_and_keeps_saved_pure_replay(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure()
            resource, captured = self.compute()
            self.assertNotIn(self.tile, {row["receiver"]["id"] for row in resource["contacts"]})
            self.assertNotIn(self.tile, {row["subject"]["id"] for row in resource["receivers"]})
            self.assertEqual(resource["result"]["outcome"]["value"], {"kind": "boolean", "value": True})
            self.apply({"op": "edit_event", "event_id": self.departed, "name": "Tile departure", "date_precision": "exact",
                "tick": 9, "start_tick": None, "end_tick": None})
            with self.assertNumQueries(0):
                self.assertEqual(replay_response_question(captured), (resource, captured))
            current, unused = self.compute()
            self.assertIn(self.tile, {row["receiver"]["id"] for row in current["contacts"]})

    def test_bounded_departure_keeps_whole_conditional_ledgers_and_no_unconditional_bundle(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure(exact=False)
            resource, captured = self.compute()
            self.assertEqual(resource["result"]["coverage"], "complete")
            self.assertEqual(resource["result"]["outcome"]["value"]["kind"], "unknown")
            self.assertEqual(resource["result"]["effects"], [])
            self.assertEqual(len(captured["regions"]), 2)
            self.assertEqual({row["contact"]["receiver"]["id"] for row in resource["possible_contacts"]}, {self.tile})
            with self.assertNumQueries(0):
                self.assertEqual(replay_response_question(captured), (resource, captured))

    @override_settings(WIKI_RESPONSE_MODEL_WRITES=True)
    def test_model_choice_stays_with_the_history_where_contact_occurs(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure(exact=False)
            detailed = fixtures.SharedResponseTests.model_pair(self)
            resource, captured = self.compute()
            possible = [row for row in resource["receivers"] if row["subject"]["id"] == self.tile]
            self.assertEqual(len(possible), 2)
            self.assertTrue(all(row["state"] == "conditional" and "model" not in row for row in possible))
            self.assertEqual(resource["result"]["effects"], [])
            cases = [[row for row in json.loads(region["value_json"])["receivers"]
                      if row["subject"]["id"] == self.tile] for region in captured["regions"]]
            self.assertEqual(sorted(map(len, cases)), [0, 2])
            self.assertEqual({row["model"]["selected_revision"] for case in cases for row in case}, {detailed})
            with self.assertNumQueries(0):
                self.assertEqual(replay_response_question(captured), (resource, captured))

    def test_explicit_contacts_need_no_location_and_unchecked_coverage_stays_partial(self):
        self.setup_response()
        expression = deepcopy(self.emissions[self.fireball][1]["expression"])
        expression["bindings"]["distribution"] = literal("text", value="contacts")
        expression["bindings"]["contacts"] = literal("collection", members=[{"kind": "ref", "ref": {"id": self.screen, "kind": "item"}}])
        revision, unused = self.declare(self.fireball, "emission", expression,
            previous=self.emissions[self.fireball][0], family=self.emissions[self.fireball][1]["family"])
        self.emissions[self.fireball] = revision, unused
        resource, capture = self.compute()
        self.assertEqual([row["receiver"]["id"] for row in resource["contacts"]], [self.screen])
        self.assertEqual(resource["result"]["coverage"], "complete")
        expression["bindings"]["coverage"] = literal("boolean", value=False)
        revision, definition = self.declare(self.fireball, "emission", expression, previous=revision, family=unused["family"])
        self.emissions[self.fireball] = revision, definition
        resource, capture = self.compute()
        self.assertEqual(resource["result"]["coverage"], "partial")
        self.assertEqual(resource["result"]["effects"], [])
        self.assertEqual(resource["result"]["outcome"]["value"]["kind"], "unknown")

    def test_independently_named_route_receiver_with_missing_position_stays_unknown(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.setup_response()
            self.declare(self.tile, "interception", call("O24", emitter=self.ref(self.fireball, "ability"),
                stimulus=self.ref(self.stimulus, "stimulus"), receiver=self.ref(self.screen, "item"),
                amount=quantity("2", self.stimulus), order=quantity("0", "scalar"), profile=literal("text", value="one_hop")))
            resource, capture = self.compute()
            position = next(row for row in resource["position_assessments"] if row["subject"]["id"] == self.screen)
            self.assertNotIn(position["state"], ("present", "absent"))
            self.assertEqual(resource["result"]["coverage"], "partial")
            self.assertEqual(resource["result"]["effects"], [])

    def test_earlier_numeric_provider_reopens_by_owned_key_without_relabeling_or_computing(self):
        from .wiki_preview_profiles import LEGACY_AUTHOR_RESPONSE_PROFILE
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure()
            self.inline_preview_adapter.stop()
            key = str(uuid4())
            with patch("cgs.worlds.wiki_preview_work.author_preview_provider", return_value=LEGACY_AUTHOR_RESPONSE_PROFILE):
                original = self.http_response(self.response_request(), key)
            self.assertEqual(original.status_code, 200, original.json())
            self.assertIn(self.tile, {row["receiver"]["id"] for row in original.json()["contacts"]})
            work = WikiRuleWork.objects.get(kind="preview_response")
            attempts = work.process_attempts.count()
            normal = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
            self.assertEqual(normal.json()["code"], "PREVIEW_PROVIDER_CHANGED")
            endpoint = self.path + "/response-preview-keys/" + key
            self.assertEqual(self.browser.get(endpoint).json(), original.json())
            self.entry("Later private edit")
            self.assertEqual(self.browser.get(endpoint).json(), original.json())
            self.assertEqual(work.process_attempts.count(), attempts)

    def test_populated_response_proof_downgrade_preserves_capture_and_evaluation(self):
        from django.db.migrations.executor import MigrationExecutor
        schema_settings = dict(connection.settings_dict)
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure()
            identity = self.apply({"op": "record_response_evidence", **self.response_request()})
            evaluation = WikiResponseEvaluation.objects.get(pk=identity)
            proof = evaluation.temporal_proofs.get()
            artifact, snapshot = deepcopy(evaluation.result), deepcopy(proof.snapshot)
            runtime_settings = dict(connection.settings_dict)
            connection.close()
            connection.settings_dict.update(schema_settings)
            latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
            try:
                with self.assertRaisesRegex(RuntimeError, "Response temporal proofs are populated"):
                    MigrationExecutor(connection).migrate([("worlds", "0065_grant_temporal_proofs")])
            finally:
                try:
                    MigrationExecutor(connection).migrate(latest)
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime_settings)
            from psycopg import sql
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                sql.Identifier(runtime_settings["USER"])))
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user")
                self.assertEqual(cursor.fetchone()[0], runtime_settings["USER"])
                for index in WikiRuleRevision._meta.indexes:
                    cursor.execute("SELECT to_regclass(%s)", [index.name])
                    self.assertIsNotNone(cursor.fetchone()[0])
            evaluation.refresh_from_db(); proof.refresh_from_db()
            self.assertEqual((evaluation.result, proof.snapshot), (artifact, snapshot))

    def test_unknown_earlier_cursor_is_preserved_and_cannot_claim_current_execution(self):
        from .wiki_preview_profiles import LEGACY_AUTHOR_RESPONSE_PROFILE
        from .wiki_work_control import work_summaries
        self.setup_response()
        self.inline_preview_adapter.stop()
        captured = []
        with patch("cgs.worlds.wiki_work_process.resume_isolated_preview", side_effect=lambda claim: captured.append(claim) or {}):
            self.http_response(self.response_request())
        work = WikiRuleWork.objects.get(pk=captured[0].work_id)
        work.payload["provider_profile"] = LEGACY_AUTHOR_RESPONSE_PROFILE
        work.cursor = {"checks": 0, "unknown_future": {"preserve": "exact"}}
        work.save(update_fields=["payload", "cursor"])
        summary = work_summaries().get(pk=work.pk)
        self.assertFalse(summary.control_legacy_response_cursor)
        from .wiki_preview_work import _execution_provider
        with self.assertRaises(Exception) as caught:
            _execution_provider(summary)
        self.assertEqual(caught.exception.envelope["code"], "PREVIEW_PROVIDER_UNAVAILABLE")
        work.refresh_from_db()
        self.assertEqual(work.cursor, {"checks": 0, "unknown_future": {"preserve": "exact"}})

    def test_unversioned_numeric_cache_adopts_compatible_executor_and_finishes_original_request(self):
        from .wiki_preview_profiles import LEGACY_AUTHOR_RESPONSE_PROFILE
        from .wiki_preview_work import preview_result
        from .wiki_work_process import execute_claim
        from .wiki_work_queue import claim_next_save
        self.setup_response()
        self.inline_preview_adapter.stop()
        request, key = self.response_request(), str(uuid4())
        with override_settings(WIKI_WORK_CHECKS=1), patch(
                "cgs.worlds.wiki_preview_work.author_preview_provider", return_value=None):
            first = self.http_response(request, key)
        self.assertEqual(first.status_code, 202, first.json())
        work = WikiRuleWork.objects.get(pk=first.json()["id"])
        self.assertEqual(work.payload["provider_profile"], LEGACY_AUTHOR_RESPONSE_PROFILE)
        self.assertEqual(work.payload["legacy_provider_adoption"], 1)
        prefix = deepcopy(work.cursor["cache"]["pieces"]["invocations"])
        self.assertEqual(len(prefix), 1)
        for unused in range(8):
            work.refresh_from_db()
            if work.state == "complete":
                break
            execute_claim(claim_next_save(work.pk, manual=True))
        self.assertEqual(work.state, "complete")
        resource = preview_result(self.world, self.owner.pk, work.pk, historical=True)
        self.assertEqual(len(resource["receivers"]), 3)
        self.assertNotIn("provider_profile", resource)
        for piece in prefix.values():
            self.assertIn(piece["row"], resource["receivers"])
            self.assertIn(piece["stage"], resource["resolved_stages"])
        self.assertEqual(work.payload["preview_key"], key)

    def test_proven_outside_receiver_can_still_receive_an_independent_redirected_contribution(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure()
            self.declare(self.tile, "interception", call("O24", emitter=self.ref(self.fireball, "ability"),
                stimulus=self.ref(self.stimulus, "stimulus"), receiver=self.ref(self.moss, "organism"),
                amount=quantity("2", self.stimulus), order=quantity("0", "scalar"), profile=literal("text", value="one_hop")))
            resource, unused = self.compute()
            contacts = [row for row in resource["contacts"] if row["receiver"]["id"] == self.tile]
            self.assertEqual([row["kind"] for row in contacts], ["redirected"])
            self.assertEqual(contacts[0]["delivered"]["decimal"], "2")
            row = next(row for row in resource["receivers"] if row["subject"]["id"] == self.tile)
            self.assertEqual(row["delta"]["decimal"], "2")

    def test_real_child_and_published_proof_reopen_original_departure_after_a_canonical_correction(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure()
            request = self.response_request()
            before = self.edit, MutationReceipt.objects.count(), list(WikiPropertyValue.objects.order_by("pk").values_list("pk", "value"))
            self.inline_preview_adapter.stop()
            response = self.http_response(request)
            self.assertEqual(response.status_code, 200, response.json())
            result = response.json()
            self.assertNotIn(self.tile, {row["receiver"]["id"] for row in result["contacts"]})
            work = WikiRuleWork.objects.get(kind="preview_response")
            self.assertEqual(work.process_attempts.order_by("generation").last().return_code, 0)
            capture = work.cursor["temporal"]["capture"]
            path = self.path + "/response-preview-histories/" + capture["id"]
            evidence = self.browser.get(path)
            self.assertEqual(evidence.status_code, 200, evidence.json())
            self.assertEqual(evidence.json()["total_cases"], 1)
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(),
                list(WikiPropertyValue.objects.order_by("pk").values_list("pk", "value"))))
            identity = self.apply({"op": "record_response_evidence", **request})
            original = WikiResponseEvaluation.objects.get(pk=identity)
            proof = original.temporal_proofs.get()
            snapshot, artifact = deepcopy(proof.snapshot), deepcopy(original.result)
            self.assertEqual((proof.source_edit, snapshot["source_edit"]), (self.edit, self.edit))
            self.assertEqual(original.result["temporal_history"]["kind"], "response_temporal_proof")
            proof_path = self.path + "/response-temporal-proofs/" + str(proof.pk)
            self.assertEqual(self.browser.get(proof_path).status_code, 200)
            self.apply({"op": "edit_event", "event_id": self.departed, "name": "Tile departure", "date_precision": "exact",
                "tick": 9, "start_tick": None, "end_tick": None})
            current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).order_by("-source_edit").first()
            self.assertNotEqual(current.pk, original.pk)
            self.assertIn(self.tile, {row["receiver"]["id"] for row in current.result["contacts"]})
            original.refresh_from_db(); proof.refresh_from_db()
            self.assertEqual((original.result, proof.snapshot), (artifact, snapshot))
            reopened = self.browser.get(proof_path).json()
            self.assertTrue(reopened["historical"])
            self.assertNotIn(self.tile, {row["receiver"]["id"] for row in reopened["cases"][0]["resource"]["contacts"]})
            self.assertEqual(self.browser.get(path).json()["code"], "STALE_WIKI")
            self.assertEqual(self.browser.get(path, {"historical": "true"}).json()["cases"], evidence.json()["cases"])

    def test_strict_ambiguous_recheck_rolls_back_and_flagging_preserves_complete_conditional_history(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.departure()
            identity = self.apply({"op": "record_response_evidence", **self.response_request()})
            original = WikiResponseEvaluation.objects.get(pk=identity)
            artifact = deepcopy(original.result)
            self.apply({"op": "set_rule_policy", "policy": "strict"})
            before = self.edit, WikiResponseEvaluation.objects.count(), WikiResponseTemporalProof.objects.count()
            change = {"op": "edit_event", "event_id": self.departed, "name": "Tile departure", "date_precision": "bounded",
                "tick": None, "start_tick": 4, "end_tick": 8}
            rejected = self.post(change)
            self.assertEqual(rejected.status_code, 422, rejected.json())
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, WikiResponseEvaluation.objects.count(), WikiResponseTemporalProof.objects.count()))
            self.apply({"op": "set_rule_policy", "policy": "flag"})
            self.apply(change)
            current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).order_by("-source_edit").first()
            self.assertEqual(current.result["result"]["outcome"]["value"]["kind"], "unknown")
            self.assertEqual(current.result["result"]["effects"], [])
            self.assertEqual(len(current.temporal_proofs.get().snapshot["regions"]), 2)
            original.refresh_from_db()
            self.assertEqual(original.result, artifact)

    def test_captured_complete_response_pipeline_has_no_live_reads_and_matches_numeric_behavior(self):
        self.setup_response()
        wiki = WikiWorld.objects.get(pk=self.world)
        emission = WikiRuleRevision.objects.select_related("family__entry").get(pk=self.emissions[self.fireball][0])
        stimulus = selected(self.world, self.stimulus, "stimulus", 0)
        responses = [row for row in heads(self.world, "response", 0) if reference(row.definition, "stimulus", "stimulus") == self.stimulus]
        profiles = {str(row.pk): compiled_profile(wiki, row, 0) for row in responses}
        entries = {str(row.pk): row for row in WikiEntry.objects.filter(wiki=wiki)}
        properties = {(identity, property_id): property_read(self.world, entries[identity], property_id, 0)
            for identity in (self.tile, self.moss, self.caster) for property_id in (self.warmth, self.sensitivity)}
        evidence = {identity: [str(row.pk) for row in WikiAssertion.objects.filter(entry_id=identity, field="located_in")]
            for identity in (self.tile, self.moss, self.caster)}
        captured = SimpleNamespace(wiki=wiki, emission=emission, stimulus=stimulus, responses=responses, profiles=profiles,
            direct=[self.tile, self.moss, self.caster], location_evidence=evidence, interceptions=[], entry_for=entries.__getitem__,
            property_read=lambda world, subject, property_id, tick: properties[str(subject.pk), property_id])
        invocation = str(uuid4())
        expected = preview_shared_response_numeric(self.world, self.owner.pk, str(emission.pk), [self.tile], 0, self.edit, invocation)
        with self.assertNumQueries(0):
            result = preview_shared_response_numeric(self.world, self.owner.pk, str(emission.pk), [self.tile], 0, self.edit, invocation, _captured=captured)
        self.assertEqual(result, expected)
