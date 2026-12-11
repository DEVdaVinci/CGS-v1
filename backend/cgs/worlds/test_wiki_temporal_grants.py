from copy import deepcopy
from decimal import Decimal
import json
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_authoring as authoring_fixtures
from .test_wiki_expressions import call, literal
from .models import MutationReceipt, WikiLearnedAbility, WikiGrantEvaluation, WikiGrantTemporalProof, WikiWorld
from .wiki_temporal_grants import capture_grant_question, compute_grant_question, grant_answer_intervals
from .wiki_temporal_intervals import project_region_intervals
from .wiki_temporal_inventory import prepare_captured_temporal_slot, read_author_inherited_temporal_slot
from .wiki_temporal_reads import QUERY
from .wiki_temporal_regions import RegionalValue, evaluate_regions
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalGrantTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    runtime = authoring_fixtures.TemporalAuthoringTests.runtime

    def definition(self, purpose, traits=None, mode="O04"):
        expression = call(mode, *[call("O03.GE", call("O02", subject={"kind": "role", "name": "holder"},
            field=literal("text", value="actual_rating"), qualifier=literal("ref", ref={"id": trait, "kind": "trait"})),
            literal("quantity", decimal="10", unit="rating_level")) for trait in (traits or [self.trait])])
        return {"family": str(uuid4()), "entry": self.ability, "purpose": purpose, "roles": {"holder": "character"},
            "registry": "00000000-0000-4000-8000-000000000019", "source": [],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}, "expression": expression}

    def grant(self, definition, tick):
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
        identity = self.apply({"op": "record_learned_ability", "character_id": self.holder, "ability_id": self.ability,
            "learned_at": tick, "policy": "flag"})
        return WikiLearnedAbility.objects.select_related("character").get(pk=identity)

    def corpus(self, history=True):
        self.holder = self.entry("Mira", "person")
        self.ability = self.entry("Ward Step", "ability")
        self.trait = self.entry("Focus", "trait")
        self.source = self.entry("Canonical training account", "source")
        prior = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "actual_rating", "qualifier_id": self.trait,
            "value": "5", "from_tick": 0})
        self.opening = self.apply({"op": "record_event", "name": "Training completion", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 8})
        self.basis = {"basis": "world_authored_canon", "source_id": self.source}
        self.declaration = {**self.basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": self.opening,
            "entry_id": self.holder, "field": "actual_rating", "qualifier_id": self.trait, "value": "10",
            "declaration": "value", "persistence": "standing", "end_assertion_id": prior}
        self.coverage = {**self.basis, "op": "record_history_coverage", "entry_id": self.holder, "field": "actual_rating",
            "qualifier_id": self.trait, "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
            "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}}
        if history:
            self.apply(self.declaration)
            self.apply(self.coverage)

    def test_free_query_native_inventory_proves_every_retention_segment_and_replays_original_history(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            head = self.edit
            _, capture = read_author_inherited_temporal_slot(self.world, self.owner.pk, self.holder, "actual_rating",
                source_edit=self.edit, qualifier_id=self.trait, _unbound_query=True)
            saved = deepcopy(capture)
            self.assertEqual((capture["version"], capture["query"]), (3, {"kind": "range"}))
            self.assertTrue(all(row["version"] == 2 for row in capture["captures"]))
            def replay(snapshot):
                graph, read = prepare_captured_temporal_slot(snapshot)
                def assess(frame):
                    value = read(frame)
                    if value.state != "value":
                        return RegionalValue(value.state, evidence=value.evidence)
                    actual = Decimal(json.loads(value.value_json)["value"])
                    return RegionalValue.known("passed" if actual >= 10 else "failed", value.evidence)
                resolution = evaluate_regions(graph, assess)
                return project_region_intervals(graph, resolution, QUERY,
                    lambda row: json.loads(row.value_json) if row.state == "value" else row.state)
            intervals = replay(capture)
            def answers(tick):
                return next(set(row["conclusions"]) for row in intervals if row["from_tick"] <= tick and
                    (row["until_tick"] is None or tick < row["until_tick"]))
            self.assertEqual(answers(3), {"failed"})
            self.assertEqual(answers(4), {"passed", "failed"})
            self.assertEqual(answers(7), {"passed", "failed"})
            self.assertEqual(answers(8), {"passed"})
            self.assertEqual(answers(11), {"undetermined"})
            from .models import WikiWorld
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 9, "start_tick": None, "end_tick": None})
            self.assertEqual(replay(saved), intervals)

    def test_complete_grant_question_resolves_the_exact_training_reproducer_without_rewriting_old_evidence(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus(history=False)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 2, "start_tick": None, "end_tick": None})
            grant = self.grant(self.definition("acquisition"), 7)
            original = WikiGrantEvaluation.objects.get(grant=grant)
            self.assertEqual(original.status, "failed")
            self.apply(self.declaration)
            self.apply(self.coverage)
            current = grant.evaluations.order_by("-source_edit").first()
            self.assertEqual(current.status, "passed")
            self.assertIsNotNone(current.temporal_proof_id)
            capture = capture_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
            intervals, proof = grant_answer_intervals(capture)
            self.assertEqual(intervals[0]["conclusions"], ["passed"])
            actuals = [json.loads(row["value_json"])["rules"][0]["checks"][0]["actual"] for row in proof["regions"]]
            self.assertEqual(actuals, ["10"])
            original.refresh_from_db()
            self.assertEqual((original.status, original.rules[0]["checks"][0]["actual"]), ("failed", "5"))

    def test_complete_retention_question_proves_bounded_answers_instead_of_sampling_one_tick(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            grant = self.grant(self.definition("retention"), 0)
            capture = capture_grant_question(grant, "retention", self.owner.pk, self.edit)
            intervals, proof = grant_answer_intervals(capture)
            def answers(tick):
                return next(set(row["conclusions"]) for row in intervals if row["from_tick"] <= tick and
                    (row["until_tick"] is None or tick < row["until_tick"]))
            for tick, expected in ((3, {"failed"}), (4, {"passed", "failed"}), (7, {"passed", "failed"}),
                    (8, {"passed"}), (10, {"passed"}), (11, {"unresolved"})):
                self.assertEqual(answers(tick), expected)
            from .wiki_retention import retention_assessment
            for tick, expected in ((3, "failed"), (4, "unresolved"), (7, "unresolved"), (8, "passed"), (11, "unresolved")):
                row, status = retention_assessment(grant, tick)
                self.assertEqual(status, expected)
                self.assertIsNotNone(row.temporal_proof_id)
            self.assertEqual(proof["grant"]["id"], str(grant.pk))

    def test_shared_rating_exchange_passes_jointly_but_incomparable_occurrences_expose_a_failing_case(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            for shared in (True, False):
                self.corpus()
                other = self.entry("Ward control", "trait")
                prior = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "actual_rating", "qualifier_id": other,
                    "value": "10", "from_tick": 0})
                occurrence = self.opening if shared else self.apply({"op": "record_event", "name": "Separate loss",
                    "date_precision": "bounded", "tick": None, "start_tick": 4, "end_tick": 8})
                self.apply({**self.basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": occurrence,
                    "entry_id": self.holder, "field": "actual_rating", "qualifier_id": other, "value": "5",
                    "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
                self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.holder, "field": "actual_rating",
                    "qualifier_id": other, "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                    "from": {"kind": "event", "event_id": occurrence}, "through": {"kind": "tick", "tick": 10}})
                grant = self.grant(self.definition("acquisition", [self.trait, other], "O05"), 7)
                capture = capture_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
                intervals, proof = grant_answer_intervals(capture)
                self.assertEqual(intervals[0]["conclusions"], ["passed"] if shared else ["failed", "passed"])
                self.assertGreater(len(proof["regions"]), 1)

    def test_real_queued_grant_and_retention_recheck_publish_one_complete_generation(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                "definition": self.definition("retention"), "policy": "flag"})
            grant = self.grant(self.definition("acquisition"), 7)
            originals = {str(row.pk): deepcopy(row.snapshot) for row in grant.temporal_proofs.all()}
            acquisition_count = grant.evaluations.count()
            retention_count = grant.retention_evaluations.count()
            self.inline_work_adapter.stop()
            head, key = self.edit, uuid4()
            change = {"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 2, "start_tick": None, "end_tick": None}
            with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=1):
                response = self.post(change, key=key, expected=head)
                self.assertEqual(response.status_code, 202, response.json())
                for _ in range(32):
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                    self.assertEqual(grant.evaluations.count(), acquisition_count)
                    self.assertEqual(grant.retention_evaluations.count(), retention_count)
                    self.assertEqual(grant.temporal_proofs.count(), len(originals))
                    response = self.post(change, key=key, expected=head)
                    if response.status_code == 200:
                        break
                    self.assertEqual(response.status_code, 202, response.json())
                else:
                    self.fail("The complete grant history generation did not publish.")
            self.assertEqual(grant.evaluations.order_by("-source_edit").first().status, "passed")
            from .wiki_retention import retention_assessment
            self.assertEqual(retention_assessment(grant, 8)[1], "passed")
            self.assertEqual(retention_assessment(grant, 11)[1], "unresolved")
            self.assertEqual({str(row.pk): row.snapshot for row in grant.temporal_proofs.filter(pk__in=originals)}, originals)
            self.assertEqual(self.post(change, key=key, expected=head).json(), response.json())

    def test_strict_completed_history_keeps_an_absent_independent_rating(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            other = self.entry("Balance", "trait")
            retention = self.definition("retention", [self.trait, other])
            retention["effective"]["terms"].append({"kind": "upper", "tick": 11, "inclusive": False})
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                        "definition": retention, "policy": "strict"})
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                        "definition": self.definition("acquisition", [self.trait, other]), "policy": "strict"})
            mixed = self.post({"op": "record_learned_ability", "character_id": self.holder,
                "ability_id": self.ability, "learned_at": 6, "policy": "strict"})
            self.assertEqual(mixed.status_code, 422, mixed.json())
            self.assertEqual(mixed.json()["field_errors"][0]["code"], "GRANT_REQUIREMENT_UNRESOLVED")
            self.apply({"op": "set_rule_policy", "policy": "strict"})
            identity = self.apply({"op": "record_learned_ability", "character_id": self.holder,
                "ability_id": self.ability, "learned_at": 9, "policy": "strict"})
            grant = WikiLearnedAbility.objects.get(pk=identity)
            original = grant.evaluations.get()
            self.assertEqual(original.status, "unresolved")
            self.assertIsNotNone(original.temporal_proof_id)
            self.assertEqual([c["status"] for c in original.rules[0]["checks"]], ["passed", "unresolved"])
            old = grant.retention_evaluations.get(from_tick=9)
            self.assertEqual((old.status, old.until_tick), ("unresolved", 11))
            self.fact(self.holder, "actual_rating", "10", start=9, qualifier_id=other)
            self.assertEqual(grant.evaluations.latest("source_edit").status, "passed")
            self.assertEqual(grant.retention_evaluations.get(from_tick=9, source_edit=self.edit).status, "passed")
            self.assertEqual(grant.retention_evaluations.get(pk=old.pk).status, "unresolved")
            self.assertEqual(grant.evaluations.get(pk=original.pk).rules, original.rules)

    def test_strict_failed_grant_correction_preserves_the_entire_prior_generation(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 2, "start_tick": None, "end_tick": None})
            grant = self.grant(self.definition("acquisition"), 7)
            self.apply({"op": "set_rule_policy", "policy": "strict"})
            before = self.edit, grant.evaluations.count(), grant.temporal_proofs.count(), MutationReceipt.objects.count()
            response = self.post({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact", "tick": 9})
            self.assertEqual(response.status_code, 422, response.json())
            self.assertEqual(response.json()["field_errors"][0]["code"], "GRANT_REQUIREMENT_FAILED")
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, grant.evaluations.count(),
                grant.temporal_proofs.count(), MutationReceipt.objects.count()), before)
            self.assertEqual(grant.evaluations.order_by("-source_edit").first().status, "passed")

    def test_private_grant_history_stays_undisclosed_until_the_exact_assessment_is_explicitly_taught(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 2, "start_tick": None, "end_tick": None})
            grant = self.grant(self.definition("acquisition"), 7)
            resource = self.entry("Focus reserve", "resource")
            balance = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "resource_amount", "qualifier_id": resource,
                "value": "12", "from_tick": 0})
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion", "source_id": balance,
                "about_tick": 7, "learned_at": 8})
            use = {**self.definition("use"), "family": str(uuid4()), "result_domain": "proposed_effects",
                "expression": call("O16", resource=literal("ref", ref={"id": resource, "kind": "resource"}),
                    amount=literal("quantity", decimal="4", unit=resource))}
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": use, "policy": "flag"})
            lesson = self.apply({"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "definition_revision",
                "source_id": revision, "learned_at": 8})
            self.inline_preview_adapter.stop()
            def preview(learned):
                before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
                response = self.browser.post(self.path + "/actor-previews", {"kind": "actor_preview", "version": 2,
                    "actor": self.holder, "definition_observation": lesson, "learned_by": learned, "tick": 7,
                    "bindings": {"holder": {"id": self.holder, "kind": "character"}}}, content_type="application/json",
                    headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
                self.assertEqual(response.status_code, 200, response.json())
                self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
                for private in ("source_edit", "_audit", self.opening, self.source,
                        *map(str, grant.temporal_proofs.values_list("pk", flat=True))):
                    self.assertNotIn(private, json.dumps(response.json()))
                if learned < 9:
                    self.assertNotIn(str(grant.pk), json.dumps(response.json()))
                return response.json()
            unknown = preview(8)
            self.assertEqual(unknown["reasons"][0]["code"], "GRANT_KNOWLEDGE_REQUIRED")
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "source": "Private corrected account"})
            self.assertEqual(preview(8), unknown)
            disclosure = self.browser.post(self.path + "/artifact-disclosures", {"kind": "grant_assessment", "grant": str(grant.pk), "tick": 7},
                content_type="application/json", headers={"X-CSRFToken": self.token})
            self.assertEqual(disclosure.status_code, 200, disclosure.json())
            self.assertEqual(disclosure.json()["disclosure"]["status"], "passed")
            self.apply({"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "grant_assessment",
                "source_id": str(grant.pk), "assessment_tick": 7, "learned_at": 9, "disclosure_digest": disclosure.json()["digest"]})
            self.assertEqual(preview(8), unknown)
            permitted = preview(9)
            self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": True})
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact", "tick": 9})
            self.assertEqual(grant.evaluations.order_by("-source_edit").first().status, "failed")
            self.assertEqual(preview(9), permitted)
            self.assertEqual(preview(8), unknown)

    def test_proof_read_reopens_the_original_under_current_authority_and_uniform_reader_version(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            grant = self.grant(self.definition("retention"), 0)
            proof = grant.temporal_proofs.get(phase="retention")
            endpoint = self.path + "/grant-temporal-proofs/" + str(proof.pk)
            before = self.edit, MutationReceipt.objects.count()
            response = self.browser.get(endpoint)
            self.assertEqual(response.status_code, 200, response.json())
            captured = response.json()
            self.assertEqual(captured["snapshot"], proof.snapshot)
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
            for suffix in (str(proof.pk), str(uuid4())):
                outdated = self.browser.get(self.path + "/grant-temporal-proofs/" + suffix, headers={"X-CGS-Wiki-Read-Version": "6"})
                self.assertEqual(outdated.status_code, 426, outdated.json())
            for suffix in ("/grants/" + str(grant.pk) + "/history", "/entries/" + self.holder + "/operational-history"):
                outdated = self.browser.get(self.path + suffix, {"base_edit": self.edit}, headers={"X-CGS-Wiki-Read-Version": "6"})
                self.assertEqual(outdated.status_code, 426, outdated.json())
            self.assertEqual(self.browser.get(endpoint, {"view_as": self.holder}).status_code, 400)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 9, "start_tick": None, "end_tick": None})
            with override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False):
                self.assertEqual(self.browser.get(endpoint).json(), captured)
            stranger, _ = self.sign_in(fixtures.provision("grant-proof-stranger"))
            self.assertEqual(stranger.get(endpoint).status_code, 404)

    def test_retention_disclosure_distinguishes_missing_and_unsupported_temporal_proof(self):
        from .models import WikiRetentionEvaluation
        from .wiki_grant_evidence import current_grant_phase
        from .wiki_grant_knowledge import capture_grant_assessment

        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            grant = self.grant(self.definition("retention"), 0)
            wiki = WikiWorld.objects.get(pk=self.world)
            phase = current_grant_phase(wiki, grant, "retention", 8)
            self.assertEqual((phase.status, phase.availability), ("passed", "verified"))
            def current_article():
                article = fixtures.WikiTests.article(self, self.holder, 8)
                return next(row for row in article["learned_abilities"] if row["id"] == str(grant.pk))
            self.assertEqual(current_article()["current_retention"]["evaluation_id"], str(phase.evaluation.pk))
            proof = phase.evaluation.temporal_proof
            self.assertIsNotNone(proof)

            WikiRetentionEvaluation.objects.filter(pk=phase.evaluation.pk).update(temporal_proof=None)
            unavailable = current_grant_phase(wiki, grant, "retention", 8)
            self.assertEqual((unavailable.status, unavailable.availability), ("unresolved", "proof_unavailable"))
            self.assertEqual(current_article()["current_retention"]["evidence_state"], "proof_unavailable")

            WikiRetentionEvaluation.objects.filter(pk=phase.evaluation.pk).update(temporal_proof=proof)
            type(proof).objects.filter(pk=proof.pk).update(profile="unsupported-fixture-profile")
            unknown_profile = current_grant_phase(wiki, grant, "retention", 8)
            self.assertEqual((unknown_profile.status, unknown_profile.availability), ("unresolved", "unsupported"))
            current = current_article()
            self.assertEqual((current["current_retention"]["status"], current["current_retention"]["evaluation_id"]), ("unresolved", None))
            self.assertEqual(next(row for row in current["retention_evaluations"] if row["id"] == str(phase.evaluation.pk))["status"], "passed")
            _, disclosure = capture_grant_assessment(wiki, grant.pk, 8)
            self.assertEqual((disclosure["retention"], disclosure["status"]), ("unresolved", "unresolved"))

    def test_a_gap_in_the_selected_retention_generation_never_falls_through_to_an_earlier_pass(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            grant = self.grant(self.definition("retention"), 0)
            from .models import WikiRetentionEvaluation
            from .wiki_grant_knowledge import capture_grant_assessment
            from .wiki_retention import retention_assessment
            self.assertEqual(retention_assessment(grant, 8)[1], "passed")
            # Deliberately model a malformed legacy generation to exercise the
            # reader independently of the atomic writer, which cannot emit it.
            WikiRetentionEvaluation.objects.create(grant=grant, source_edit=self.edit + 1, from_tick=9, until_tick=10,
                status="passed", rules=[])
            WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit + 1)
            self.assertEqual(retention_assessment(grant, 8), (None, "unresolved"))
            self.assertEqual(retention_assessment(grant, 10), (None, "unresolved"))
            _, disclosed = capture_grant_assessment(WikiWorld.objects.get(pk=self.world), grant.pk, 8)
            self.assertEqual((disclosed["retention"], disclosed["status"]), ("unresolved", "unresolved"))
            article = self.browser.get(self.path + "/entries/" + self.holder, {"at": 8})
            self.assertEqual(article.status_code, 200, article.json())
            current = article.json()["article"]["learned_abilities"][0]["current_retention"]
            self.assertEqual((current["status"], current["evaluation_id"]), ("unresolved", None))

    def test_populated_proof_downgrade_is_blocked_before_losing_any_foreign_key_or_capture(self):
        schema_settings = dict(connection.settings_dict)
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            grant = self.grant(self.definition("retention"), 0)
            from django.db.migrations.executor import MigrationExecutor
            proof = grant.temporal_proofs.get(phase="retention")
            snapshot = deepcopy(proof.snapshot)
            runtime_settings = dict(connection.settings_dict)
            connection.close()
            connection.settings_dict.update(schema_settings)
            latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
            try:
                with self.assertRaisesRegex(RuntimeError, "Grant temporal proofs are populated"):
                    MigrationExecutor(connection).migrate([("worlds", "0064_applied_transition_ends")])
            finally:
                try:
                    MigrationExecutor(connection).migrate(latest)
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime_settings)
            # Empty newer migrations may be reversed before the populated
            # guard. Restore their schema and the compatible reader's grants.
            from psycopg import sql
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                sql.Identifier(runtime_settings["USER"])))
            proof.refresh_from_db()
            self.assertEqual(proof.snapshot, snapshot)
            self.assertTrue(grant.retention_evaluations.filter(temporal_proof=proof).exists())

    def test_interrupted_native_input_capture_resumes_after_its_completed_field_and_never_evaluates_a_prefix(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            other = self.entry("Ward control", "trait")
            self.apply({"op": "record_fact", "entry_id": self.holder, "field": "actual_rating", "qualifier_id": other,
                "value": "10", "from_tick": 0})
            grant = self.grant(self.definition("acquisition", [self.trait, other], "O05"), 7)
            from .wiki_retention_work import continuing_grant
            from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
            continuation = SimpleNamespace(identity=str(grant.pk), state={}, budget=WorkBudget(profile(worker=True)))
            first_calls = []
            def interrupted(*args, **kwargs):
                first_calls.append(kwargs["qualifier_id"])
                if len(first_calls) == 2:
                    raise WorkBudgetExceeded("nodes")
                return read_author_inherited_temporal_slot(*args, **kwargs)
            with continuing_grant(continuation), work_budget(continuation.budget), patch(
                    "cgs.worlds.wiki_temporal_grants.read_author_inherited_temporal_slot", side_effect=interrupted):
                with self.assertRaises(WorkBudgetExceeded):
                    compute_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
            prefix = deepcopy(continuation.state["temporal_acquisition"]["grant_inputs"])
            self.assertEqual(len(prefix["reads"]), 1)
            with self.assertRaisesRegex(ValueError, "prefix is not a complete"):
                grant_answer_intervals(prefix)
            continuation.budget = WorkBudget(profile(worker=True))
            resumed_calls = []
            def resumed(*args, **kwargs):
                resumed_calls.append(kwargs["qualifier_id"])
                return read_author_inherited_temporal_slot(*args, **kwargs)
            with continuing_grant(continuation), work_budget(continuation.budget), patch(
                    "cgs.worlds.wiki_temporal_grants.read_author_inherited_temporal_slot", side_effect=resumed):
                intervals, proof = compute_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
            self.assertEqual(resumed_calls, first_calls[1:])
            self.assertEqual(intervals[0]["conclusions"], ["passed"])
            self.assertEqual(len(proof["reads"]), 2)
            self.assertNotIn("grant_inputs", continuation.state["temporal_acquisition"])
