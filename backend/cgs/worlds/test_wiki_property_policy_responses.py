from copy import deepcopy
import json
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki_temporal_responses as fixtures
from . import test_wiki_actor_responses as actor_fixtures
from .models import MutationReceipt, WikiArtifactObservation, WikiPropertyModifier, WikiPropertyValue, WikiResponseEvaluation, WikiRuleRevision, WikiWorld
from .test_wiki_expressions import literal
from .wiki_effective_property import assess_effective_property, replay_effective_property
from .wiki_preview_profiles import PROPERTY_RESPONSE_PROFILE
from .wiki_temporal_responses import replay_response_question
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"], WIKI_PROPERTY_POLICY_WRITES=True)
class PropertyPolicyResponseTests(TransactionTestCase):
    setUp = fixtures.TemporalResponseTests.setUp
    sign_in = fixtures.TemporalResponseTests.sign_in
    post = fixtures.TemporalResponseTests.post
    apply = fixtures.TemporalResponseTests.apply
    entry = fixtures.TemporalResponseTests.entry
    fact = fixtures.TemporalResponseTests.fact
    declare = fixtures.TemporalResponseTests.declare
    ref = fixtures.TemporalResponseTests.ref
    property = fixtures.TemporalResponseTests.property
    value = fixtures.TemporalResponseTests.value
    setup_response = fixtures.TemporalResponseTests.setup_response
    runtime = fixtures.TemporalResponseTests.runtime
    response_request = fixtures.TemporalResponseTests.response_request
    http_response = fixtures.TemporalResponseTests.http_response
    discover = actor_fixtures.ActorResponseTests.discover
    teach = actor_fixtures.ActorResponseTests.teach
    teach_reading = actor_fixtures.ActorResponseTests.teach_reading
    request = actor_fixtures.ActorResponseTests.request
    send_query = actor_fixtures.ActorResponseTests.send_query
    query = actor_fixtures.ActorResponseTests.query
    canonical = actor_fixtures.ActorResponseTests.canonical

    def correlated_species(self):
        self.setup_response()
        previous = WikiRuleRevision.objects.get(family__entry_id=self.sensitivity)
        declaration = deepcopy(previous.definition)
        declaration["format_version"] = 5
        bindings = declaration["expression"]["bindings"]
        bindings["kinds"]["value"]["members"].append({"kind": "text", "value": "species"})
        bindings.update(inheritance=literal("text", value="linked_sources_v1"),
            inheritance_fields=literal("collection", members=[{"kind": "text", "value": "species"}]),
            source_precedence=literal("text", value="own_then_peers"), modifiers=literal("text", value="none"))
        command = {"op": "save_definition_revision", "version": 1, "definition": declaration,
            "supersedes": str(previous.pk), "policy": "strict"}
        with override_settings(WIKI_PROPERTY_POLICY_WRITES=False):
            denied = self.post(command)
        self.assertEqual(denied.status_code, 503, denied.json())
        self.apply(command)
        subject = self.entry("New moss", "organism")
        earlier = self.entry("Sensitive species", "species")
        later = self.entry("Insulated species", "species")
        outside = self.entry("Outside courtyard")
        self.value(earlier, self.sensitivity, "2")
        zero = self.value(later, self.sensitivity, "0")
        self.value(subject, self.warmth, "0")
        species = self.fact(subject, "species", earlier)
        position = self.fact(subject, "located_in", outside)
        event = self.apply({"op": "record_event", "name": "Transformation and entry", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 8})
        basis = {"basis": "world_authored_canon", "source_id": self.source}
        for field, value, prior in (("species", later, species), ("located_in", self.zone, position)):
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": event,
                "entry_id": subject, "field": field, "qualifier_id": None, "value": value,
                "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": subject, "field": field, "qualifier_id": None,
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": event}, "through": {"kind": "tick", "tick": 10}})
        return subject, later, zero, event

    def test_saved_response_keeps_species_and_exposure_in_one_history(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            subject, later, zero, event = self.correlated_species()
            request = self.response_request()
            before = self.edit, MutationReceipt.objects.filter(world_id=self.world).count()
            preview = self.http_response(request)
            self.assertEqual(preview.status_code, 200, preview.json())
            resource = preview.json()
            self.assertEqual(resource["provider_profile"], PROPERTY_RESPONSE_PROFILE)
            self.assertEqual(resource["temporal_history"]["cases"], 2)
            self.assertEqual(resource["result"]["effects"], [])
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count()))
            path = self.path + "/response-preview-histories/" + resource["temporal_history"]["id"]
            read = self.browser.get(path)
            self.assertEqual(read.status_code, 200, read.json())
            self.assertEqual(read.json()["profile"], PROPERTY_RESPONSE_PROFILE)
            self.assertEqual({row["id"] for row in read.json()["events"]}, {event})
            packets = [case["resource"] for case in read.json()["cases"]]
            selected = [row for packet in packets for row in packet["receivers"] if row["subject"]["id"] == subject]
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["delta"]["decimal"], "0")
            coefficient = next(row for row in selected[0]["properties"] if row["property_id"] == self.sensitivity)
            self.assertEqual(coefficient["property_sources"][0]["parents"], [later])
            self.assertEqual([row["id"] for row in coefficient["evidence"]], [zero])
            assessment, capture = assess_effective_property(self.world, self.owner.pk, subject,
                self.sensitivity, 7, self.edit)
            self.assertEqual(assessment["assessment"]["state"], "undetermined")
            self.assertIsNone(assessment["assessment"]["value"])
            self.assertNotIn(zero, json.dumps(assessment))

            identity = self.apply({"op": "record_response_evidence", **request})
            evaluation = WikiResponseEvaluation.objects.get(pk=identity)
            proof = evaluation.temporal_proofs.get()
            saved = deepcopy(proof.snapshot)
            correction = {"op": "record_property_value", "subject_id": later, "property_id": self.sensitivity,
                "value": {"kind": "quantity", "decimal": "9", "unit": "scalar"}, "from_tick": 0,
                "source_id": self.source, "supersedes": zero}
            self.apply(correction)
            current = WikiResponseEvaluation.objects.filter(check_id=evaluation.check_id).latest("source_edit")
            self.assertNotEqual(current.pk, evaluation.pk)
            current_proof = current.temporal_proofs.get()
            self.assertEqual(current_proof.profile, PROPERTY_RESPONSE_PROFILE)
            current_cases = self.browser.get(self.path + "/response-temporal-proofs/" + str(current_proof.pk)).json()["cases"]
            increments = [row["delta"]["decimal"] for case in current_cases for row in case["resource"]["receivers"]
                if row["subject"]["id"] == subject]
            self.assertEqual(increments, ["36"])
            proof.refresh_from_db()
            self.assertEqual(proof.snapshot, saved)
            with patch.object(connection, "cursor", side_effect=AssertionError("Replay cannot query live canon.")):
                _, replayed = replay_response_question(saved)
                self.assertEqual(replay_effective_property(capture), {"state": "undetermined", "value": None})
            self.assertEqual(replayed, saved)
            history = self.browser.get(self.path + "/response-temporal-proofs/" + str(proof.pk))
            self.assertEqual(history.status_code, 200, history.json())
            expected = deepcopy(read.json()["cases"])
            for row in expected:
                row["resource"]["result"]["frame"]["source_edit"] = proof.source_edit
            self.assertEqual(history.json()["cases"], expected)

    def ordered_sensitivity(self):
        self.setup_response()
        previous = WikiRuleRevision.objects.get(family__entry_id=self.sensitivity)
        declaration = deepcopy(previous.definition)
        declaration["format_version"] = 5
        declaration["expression"]["bindings"].update(
            inheritance_fields=literal("collection", members=[]),
            source_precedence=literal("text", value="own_then_peers"), modifiers=literal("text", value="ordered_v1"))
        self.apply({"op": "save_definition_revision", "version": 1, "definition": declaration,
            "supersedes": str(previous.pk), "policy": "strict"})

    @override_settings(WIKI_MODIFIER_SUPPORT_WRITES=True)
    def test_overlapping_equipment_maintains_one_effect_with_separate_endings(self):
        self.ordered_sensitivity()
        status = self.entry("Charged", "status_def")
        first, second = [self.entry(name, "item") for name in ("First insulator", "Second insulator")]
        def support(item, start, end):
            self.fact(item, "equipped_by", self.tile, start=start, until_tick=end)
            self.fact(item, "assigned_status", status, start=start, until_tick=end)
            return self.apply({"op": "record_property_modifier", "subject_id": self.tile,
                "property_id": self.sensitivity, "operation": "multiply",
                "operand": {"kind": "quantity", "decimal": "0.5", "unit": "scalar"},
                "source_id": self.source, "position": 1, "from_tick": start, "until_tick": end,
                "author_only": True, "support": {"item": item, "relationship": "equipped_by",
                    "status": status, "combination": "any_active"}})
        a, b = support(first, 1, 4), support(second, 3, 6)
        for tick, expected, contributors in [(0, "1", set()), (3, "0.5", {a, b}), (4, "0.5", {b}), (6, "1", set())]:
            review, capture = assess_effective_property(self.world, self.owner.pk, self.tile, self.sensitivity, tick, self.edit)
            self.assertEqual(review["assessment"]["value"]["decimal"], expected)
            self.assertNotIn(first, json.dumps(review))
            self.assertNotIn(status, json.dumps(review))
            with self.assertNumQueries(0):
                replayed = replay_effective_property(json.loads(json.dumps(capture)))
            self.assertEqual({row["id"] for row in capture["inputs"]["entries"][self.tile]["modifiers"]}, contributors)
            self.assertEqual(replayed, {"state": "value", "value": review["assessment"]["value"]})

    @override_settings(WIKI_MODIFIER_SUPPORT_WRITES=True)
    def test_equipment_status_wakes_saved_response_without_changing_earlier_proof(self):
        self.ordered_sensitivity()
        item = self.entry("Insulating cover", "item")
        status = self.entry("Powered", "status_def")
        self.fact(item, "equipped_by", self.tile, until_tick=10)
        self.apply({"op": "record_property_modifier", "subject_id": self.tile, "property_id": self.sensitivity,
            "operation": "multiply", "operand": {"kind": "quantity", "decimal": "0.5", "unit": "scalar"},
            "position": 1, "from_tick": 0, "source_id": self.source, "author_only": True,
            "support": {"item": item, "relationship": "equipped_by", "status": status, "combination": "independent"}})
        original = WikiResponseEvaluation.objects.get(pk=self.apply({"op": "record_response_evidence", **self.response_request()}))
        def tile(result):
            return next(row for row in result["receivers"] if row["subject"]["id"] == self.tile)
        self.assertEqual(tile(original.result)["state"], "unresolved")
        proof = deepcopy(original.temporal_proofs.get().snapshot)
        self.fact(item, "assigned_status", status, start=3, until_tick=9)
        current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertNotEqual(current.pk, original.pk)
        self.assertEqual(tile(current.result)["delta"]["decimal"], "2.0")
        self.assertEqual(original.temporal_proofs.get().snapshot, proof)
        with self.assertNumQueries(0):
            earlier, unused = replay_response_question(proof)
        self.assertEqual(tile(earlier)["state"], "unresolved")

    def test_dated_modifier_order_and_collision_do_not_rewrite_raw_values(self):
        self.ordered_sensitivity()

        def modifier(operation, value, position, *, until=None, private=False):
            return self.apply({"op": "record_property_modifier", "subject_id": self.tile, "property_id": self.sensitivity,
                "operation": operation, "operand": {"kind": "quantity", "decimal": value, "unit": "scalar"},
                "position": position, "from_tick": 1, "until_tick": until, "source_id": self.source,
                "author_only": private})

        scale = modifier("multiply", "2", 20, private=True)
        added = modifier("add", "2", 10, until=8)

        def preview(tick):
            reply = self.http_response({**self.response_request(), "tick": tick})
            self.assertEqual(reply.status_code, 200, reply.json())
            return next(row for row in reply.json()["receivers"] if row["subject"]["id"] == self.tile)

        active = preview(7)
        self.assertEqual(active["delta"]["decimal"], "24")
        reading = next(row for row in active["properties"] if row["property_id"] == self.sensitivity)
        self.assertEqual(reading["property_sources"][0]["raw"]["value"]["decimal"], "1")
        self.assertEqual([row["id"] for row in reading["modifier_evidence"]], [added, scale])
        review, capture = assess_effective_property(self.world, self.owner.pk, self.tile, self.sensitivity, 7, self.edit)
        self.assertEqual(review["assessment"]["value"]["decimal"], "6")
        self.assertNotIn(scale, json.dumps(review))
        self.assertNotIn(self.source, json.dumps(review))
        self.assertIn(scale, json.dumps(capture))
        self.assertEqual(preview(8)["delta"]["decimal"], "8")
        self.assertEqual(preview(0)["delta"]["decimal"], "4")
        competing = modifier("replace", "3", 20)
        conflict = preview(7)
        self.assertEqual(conflict["state"], "conflict")
        reading = next(row for row in conflict["properties"] if row["property_id"] == self.sensitivity)
        self.assertEqual(reading["property_issue"], "PROPERTY_MODIFIER_ORDER_CONFLICT")
        self.assertEqual({row["id"] for row in reading["modifier_evidence"]}, {scale, added, competing})
        self.assertEqual(WikiPropertyModifier.objects.filter(subject_id=self.tile).count(), 3)

    def test_populated_modifier_archive_restores_under_intended_roles(self):
        self.assert_modifier_restore(conditional=False)

    @override_settings(WIKI_MODIFIER_SUPPORT_WRITES=True)
    def test_populated_equipment_support_restores_after_modifier_rollback(self):
        self.assert_modifier_restore(conditional=True)

    def assert_modifier_restore(self, *, conditional):
        from .models import WikiModifierSupport
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql

        schema_settings = dict(connection.settings_dict)
        table = WikiPropertyModifier._meta.db_table
        with self.runtime() as (admin, previous_role, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.setup_response()
            previous = WikiRuleRevision.objects.get(family__entry_id=self.sensitivity)
            definition = deepcopy(previous.definition)
            definition["format_version"] = 5
            definition["expression"]["bindings"].update(inheritance_fields=literal("collection", members=[]),
                source_precedence=literal("text", value="own_then_peers"), modifiers=literal("text", value="ordered_v1"))
            self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
                "supersedes": str(previous.pk), "policy": "strict"})
            command = {"op": "record_property_modifier", "subject_id": self.tile, "property_id": self.sensitivity,
                "operation": "multiply", "operand": {"kind": "quantity", "decimal": "2", "unit": "scalar"},
                "position": 0, "from_tick": 0, "source_id": self.source, "author_only": True}
            if conditional:
                item = self.entry("Insulator", "item")
                self.fact(item, "equipped_by", self.tile, until_tick=20)
                command["support"] = {"item": item, "relationship": "equipped_by", "combination": "independent"}
            identity = self.apply(command)
            self.apply({**command, "supersedes": identity, "operand": {**command["operand"], "decimal": "3"}, "author_only": False})
            original_rows = list(WikiPropertyModifier.objects.order_by("source_edit").values())
            original_support = list(WikiModifierSupport.objects.order_by("modifier_id").values())
            self.assertEqual(len(original_support), 2 if conditional else 0)
            self.assertTrue(all(row["author_only"] for row in original_rows))
            evaluation = WikiResponseEvaluation.objects.get(pk=self.apply({"op": "record_response_evidence", **self.response_request()}))
            saved = deepcopy(evaluation.temporal_proofs.get().snapshot)
            runtime_settings = dict(connection.settings_dict)
            connection.close()
            connection.settings_dict.update(schema_settings)
            latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
            try:
                MigrationExecutor(connection).migrate([("worlds", "0068_retention_repair_applications")])
                with connection.cursor() as cursor:
                    cursor.execute("SELECT to_regclass(%s), to_regclass(%s)", [table, table + "_archive_v1"])
                    live, archive = cursor.fetchone()
                    self.assertIsNone(live)
                    self.assertIsNotNone(archive)
                    support_table = WikiModifierSupport._meta.db_table
                    cursor.execute("SELECT to_regclass(%s), to_regclass(%s)", [support_table, support_table + "_archive_v1"])
                    self.assertEqual(cursor.fetchone(), (None, support_table + "_archive_v1"))
                    cursor.execute("SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user")
                    self.assertEqual(cursor.fetchone(), (schema_settings["USER"], True))
                self.assertEqual(evaluation.temporal_proofs.get().snapshot, saved)
            finally:
                try:
                    MigrationExecutor(connection).migrate(latest)
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime_settings)
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                sql.Identifier(runtime_settings["USER"])))
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, to_regclass(%s), to_regclass(%s)",
                    [WikiPropertyModifier._meta.indexes[0].name, table + "_archive_v1"])
                role, index, archive = cursor.fetchone()
                self.assertEqual(role, runtime_settings["USER"])
                self.assertIsNotNone(index)
                self.assertIsNone(archive)
            self.assertEqual(list(WikiPropertyModifier.objects.order_by("source_edit").values()), original_rows)
            self.assertEqual(list(WikiModifierSupport.objects.order_by("modifier_id").values()), original_support)
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regclass(%s), to_regclass(%s)", [support_table, support_table + "_archive_v1"])
                self.assertEqual(cursor.fetchone(), (support_table, None))
            self.assertEqual(evaluation.temporal_proofs.get().snapshot, saved)

    def test_actor_learns_exact_reviewed_effective_value_without_its_private_support(self):
        self.assert_effective_lesson(conditional=False)

    @override_settings(WIKI_MODIFIER_SUPPORT_WRITES=True)
    def test_actor_learns_effective_value_without_private_equipment_or_status(self):
        self.assert_effective_lesson(conditional=True)

    def assert_effective_lesson(self, *, conditional):
        self.setup_response()
        self.holder = self.entry("Mira", "person")
        self.discover(self.moss, self.holder, 5)
        former = WikiRuleRevision.objects.get(family__entry_id=self.sensitivity)
        property_law = deepcopy(former.definition)
        property_law["format_version"] = 5
        property_law["expression"]["bindings"].update(inheritance_fields=literal("collection", members=[]),
            source_precedence=literal("text", value="own_then_peers"), modifiers=literal("text", value="ordered_v1"))
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": property_law,
            "supersedes": str(former.pk), "policy": "strict"})
        self.teach(revision)
        self.teach(WikiRuleRevision.objects.get(family__entry_id=self.warmth).pk)
        self.lesson = self.teach(self.response_revision)
        self.teach_reading(WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.warmth).pk)
        raw = WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.sensitivity)
        self.teach_reading(raw.pk)
        missing = self.query()
        self.assertEqual(missing["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(missing["effects"], [])
        command = {"op": "record_property_modifier", "subject_id": self.moss, "property_id": self.sensitivity,
            "operation": "multiply", "operand": {"kind": "quantity", "decimal": "4", "unit": "scalar"},
            "position": 0, "from_tick": 0, "source_id": self.source, "author_only": True}
        if conditional:
            item = self.entry("Unseen support", "item")
            status = self.entry("Unseen power", "status_def")
            self.fact(item, "equipped_by", self.moss, until_tick=10, author_only=True)
            self.fact(item, "assigned_status", status, until_tick=8, author_only=True)
            command["support"] = {"item": item, "relationship": "equipped_by", "status": status,
                "combination": "independent"}
        private = self.apply(command)
        self.assertEqual(self.query(), missing)
        response = self.browser.post(self.path + "/artifact-disclosures", {"kind": "effective_property_assessment",
            "subject_id": self.moss, "property_id": self.sensitivity, "tick": 0, "expected_edit": self.edit},
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 200, response.json())
        review = response.json()
        self.assertEqual(review["assessment"]["value"]["decimal"], "2.0")
        self.assertNotIn(private, json.dumps(review))
        lesson = self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": "effective_property_assessment", "source_id": self.sensitivity, "property_subject_id": self.moss,
            "about_tick": 0, "learned_at": 6, "disclosure_digest": review["digest"]})
        artifact = WikiArtifactObservation.objects.get(pk=lesson)
        self.assertEqual(artifact.format_version, 6)
        original = deepcopy(artifact.snapshot)
        self.assertIn(private, json.dumps(original["_audit"]))
        self.assertEqual(self.query(), missing)
        before = self.canonical()
        with patch("cgs.worlds.wiki_responses.property_read", side_effect=AssertionError("Canonical properties read")), patch(
                "cgs.worlds.wiki_property_modifiers.active_property_modifiers", side_effect=AssertionError("Canonical modifiers read")):
            ready = self.query(6)
        self.assertEqual(before, self.canonical())
        self.assertEqual(ready["outcome"]["value"]["decimal"], "24.0")
        if conditional:
            for hidden in (item, status, private):
                self.assertNotIn(hidden, json.dumps([review, ready]))
        self.assertIn({"id": lesson, "kind": "artifact_observation"}, ready["visible_dependencies"])
        for identity in (private, self.source, str(raw.pk), "_audit", "source_edit"):
            self.assertNotIn(identity, json.dumps(ready))
        self.apply({**command, "supersedes": private, "operand": {**command["operand"], "decimal": "20"}})
        self.assertEqual(self.query(6), ready)
        artifact.refresh_from_db()
        self.assertEqual(artifact.snapshot, original)
        lessons = self.browser.get(self.path + "/entries/" + self.holder + "/artifact-knowledge",
            {"at": 6, "view_as": self.holder})
        self.assertEqual(lessons.status_code, 200, lessons.json())
        displayed = next(row for row in lessons.json()["lessons"] if row["id"] == lesson)
        self.assertEqual((displayed["kind"], displayed["value"]["decimal"]), ("effective_property_assessment", "2.0"))
        self.assertNotIn(private, json.dumps(displayed))
