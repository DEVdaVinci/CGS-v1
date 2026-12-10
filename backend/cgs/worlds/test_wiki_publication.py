from copy import deepcopy
from datetime import timedelta
from time import monotonic
from unittest.mock import patch
from uuid import uuid4
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_pending_saves as pending_fixtures
from .models import (MutationReceipt, WikiAnalysisContext, WikiAnalysisDependency, WikiAssertion, WikiEntry,
    WikiGrantEvaluation, WikiLearnedAbility, WikiRuleEvaluation, WikiRuleFamily, WikiRuleRevision, WikiRuleWork, WikiWorld, WorldAccess)
from .wiki_publication import prepare_publication_batch
from .test_wiki_rule_eligibility import ward_step_expression
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, work_budget


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"], WIKI_VALIDATION_BATCH=2, WIKI_PUBLICATION_BATCH=2)
class PublicationTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    declaration = pending_fixtures.PendingSaveTests.declaration
    setup_checks = pending_fixtures.PendingSaveTests.setup_checks
    queue = pending_fixtures.PendingSaveTests.queue

    def ready(self, command, key, work):
        with patch("cgs.worlds.wiki_pending_saves.publish_pending_save", side_effect=RuntimeError("activation interrupted")):
            for _ in range(128):
                try:
                    response = self.post(command, key=key, expected=work.source_edit)
                except RuntimeError as error:
                    self.assertEqual(str(error), "activation interrupted")
                    work.refresh_from_db()
                    self.assertTrue(work.cursor["publication"]["complete"])
                    return
                self.assertEqual(response.status_code, 202, response.json())
        self.fail("Publication did not reach its durable activation boundary.")

    def partly_prepared(self, command, key, work):
        for _ in range(32):
            response = self.post(command, key=key, expected=work.source_edit)
            self.assertEqual(response.status_code, 202, response.json())
            if (response.json()["pending"].get("publication") or {}).get("prepared", 0):
                work.refresh_from_db()
                return response
        self.fail("No publication prefix was checkpointed.")

    def finish(self, command, key, work):
        for _ in range(128):
            response = self.post(command, key=key, expected=work.source_edit)
            if response.status_code != 202:
                self.assertEqual(response.status_code, 200, response.json())
                return response
        self.fail("Publication did not finish.")

    def test_generation_is_hidden_in_normal_history_and_indexes_until_atomic_activation(self):
        fact, _, _, original = self.setup_checks()
        subject = WikiAssertion.objects.get(pk=fact).entry_id
        pointers = dict(WikiAnalysisContext.objects.values_list("identity", "evaluation_id"))
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, receipt = self.queue(command)
        self.partly_prepared(command, key, work)
        self.assertTrue(WikiRuleEvaluation.all_objects.filter(publication=work).exists())
        self.assertEqual(WikiRuleEvaluation.objects.count(), 3)
        self.assertEqual(dict(WikiAnalysisContext.objects.values_list("identity", "evaluation_id")), pointers)
        article = self.browser.get(self.path + "/entries/" + str(subject), {"at": 0}).json()["article"]
        self.assertEqual({row["id"] for row in article["rule_evaluations"]}, set(original))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.ready(command, key, work)
        self.assertEqual(WikiAnalysisContext.objects.count(), 3)
        status = self.browser.get(self.path + "/rule-work/" + str(work.pk))
        self.assertEqual(status.status_code, 200, status.json())
        self.assertTrue(any("Validation is complete; saved-result publication remains unfinished" in item for item in status.json()["outstanding"]))
        self.assertFalse(any("Candidate validation remains unfinished" in item for item in status.json()["outstanding"]))
        with CaptureQueriesContext(connection) as activation:
            accepted = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(accepted.json()["receipt_id"], str(receipt.pk))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertEqual((WikiRuleEvaluation.objects.count(), WikiAnalysisContext.objects.count()), (6, 3))
        self.assertEqual(WikiAnalysisContext.all_objects.count(), 6)
        tables = ("worlds_wikiruleevaluation", "worlds_wikianalysiscontext", "worlds_wikianalysisdependency")
        self.assertFalse(any('INSERT INTO "' + table + '"' in query["sql"] for query in activation for table in tables))
        self.assertTrue(all(row.budget["nodes"] <= 2 for row in work.publication_batches.all()))
        self.assertEqual(self.post(command, key=key, expected=work.source_edit).json(), accepted.json())

    def test_source_change_leaves_prepared_rows_private(self):
        fact, _, _, original = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        self.partly_prepared(command, key, work)
        self.entry("Intervening ledger", "source")
        stale = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(stale.status_code, 409, stale.json())
        work.refresh_from_db(); self.assertEqual(work.state, "stale")
        self.assertTrue(WikiRuleEvaluation.all_objects.filter(publication=work).exists())
        self.assertEqual(set(map(str, WikiRuleEvaluation.objects.values_list("pk", flat=True))), set(original))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")

    def test_revocation_replaced_and_expired_leases_cannot_prepare_or_activate(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        self.partly_prepared(command, key, work)
        cursor, count = deepcopy(work.cursor), WikiRuleEvaluation.all_objects.count()
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.post(command, key=key).status_code, 404)
        work.refresh_from_db(); self.assertEqual(work.cursor, cursor)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        work.state = "running"; work.lease_generation += 2; work.lease_until = timezone.now() + timedelta(seconds=60)
        work.save(update_fields=["state", "lease_generation", "lease_until"])
        with self.assertRaises(CgsError):
            prepare_publication_batch(work.pk, work.lease_generation - 1)
        work.lease_until = timezone.now() - timedelta(seconds=1); work.save(update_fields=["lease_until"])
        with self.assertRaises(CgsError):
            prepare_publication_batch(work.pk, work.lease_generation)
        self.assertEqual(WikiRuleEvaluation.all_objects.count(), count)
        work.state = "pending"; work.lease_until = None; work.save(update_fields=["state", "lease_until"])
        refused = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()["code"], "PUBLICATION_AUTHORIZATION_CHANGED")
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiRuleEvaluation.all_objects.count(), count)

    def test_late_activation_rejection_never_exposes_its_prepared_generation(self):
        fact, _, _, original = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        self.ready(command, key, work)
        with patch("cgs.worlds.wiki_writes.finish_candidate", side_effect=CgsError(422, "CONFLICT", "Final conflict")):
            rejected = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(rejected.status_code, 422)
        work.refresh_from_db(); self.assertEqual(work.state, "rejected")
        self.assertTrue(WikiRuleEvaluation.all_objects.filter(publication=work).exists())
        self.assertEqual(set(map(str, WikiRuleEvaluation.objects.values_list("pk", flat=True))), set(original))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")

    def test_new_definition_parents_and_successor_stay_hidden_until_activation(self):
        _, previous, definition, _ = self.setup_checks()
        changed = deepcopy(definition)
        changed["expression"]["args"][1]["value"]["decimal"] = "80"
        command = {"op": "save_definition_revision", "version": 1, "supersedes": previous, "definition": changed, "policy": "strict"}
        key, work, _ = self.queue(command)
        self.ready(command, key, work)
        new_id = work.payload["publication_header"]["record_id"]
        self.assertFalse(WikiRuleRevision.objects.filter(pk=new_id).exists())
        self.assertEqual(WikiRuleRevision.objects.get(pk=previous).successors.count(), 0)
        self.assertTrue(WikiRuleRevision.all_objects.filter(pk=new_id, publication=work).exists())
        accepted = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        new = WikiRuleRevision.objects.get(pk=new_id)
        self.assertEqual(new.publication_id, None)
        self.assertEqual(WikiRuleRevision.objects.get(pk=previous).successor.pk, new.pk)
        self.assertEqual(WikiRuleEvaluation.objects.filter(revision=new).count(), 3)

    def test_new_entry_and_new_rule_family_keep_their_validated_ids(self):
        with override_settings(WIKI_INTERACTIVE_QUERIES=1):
            command = {"op": "create_entry", "kind": "requirement", "name": "Prepared law"}
            key, work, _ = self.queue(command)
        self.ready(command, key, work)
        entry_id = work.payload["publication_header"]["record_id"]
        self.assertFalse(WikiEntry.objects.filter(pk=entry_id).exists())
        self.assertTrue(WikiEntry.all_objects.filter(pk=entry_id, publication=work).exists())
        accepted = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.edit = accepted.json()["edit_counter"]
        family = str(uuid4())
        declaration = {"family": family, "entry": entry_id, "purpose": "feasibility", "result_domain": "feasibility",
            "roles": {"subject": "item"}, "registry": "00000000-0000-4000-8000-000000000019", "source": [],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": {"kind": "const", "value": {"kind": "boolean", "value": True}}}
        command = {"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": declaration, "policy": "strict"}
        with override_settings(WIKI_INTERACTIVE_QUERIES=1):
            key, work, _ = self.queue(command)
        self.ready(command, key, work)
        self.assertFalse(WikiRuleFamily.objects.filter(pk=family).exists())
        accepted = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(str(WikiRuleRevision.objects.get(pk=accepted.json()["record_id"]).family_id), family)
        self.assertEqual(WikiEntry.objects.get(pk=entry_id).name, "Prepared law")

    def test_competing_new_grants_preserve_one_canonical_learning_record(self):
        holder, ability = self.entry("Mira", "person"), self.entry("Access", "ability")
        a, b = self.entry("A", "trait"), self.entry("B", "trait")
        self.fact(holder, "actual_rating", "5", qualifier_id=a)
        self.fact(holder, "actual_rating", "10", qualifier_id=b)
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict", "definition": {
            "family": str(uuid4()), "entry": ability, "purpose": "acquisition", "result_domain": "eligibility",
            "roles": {"holder": "character"}, "source": [], "registry": "00000000-0000-4000-8000-000000000019",
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": ward_step_expression(a, b)}})
        command = {"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0}
        with override_settings(WIKI_INTERACTIVE_CHECKS=1):
            first_key, first, _ = self.queue(command)
        self.ready(command, first_key, first)
        with override_settings(WIKI_INTERACTIVE_CHECKS=1):
            second_key, second, _ = self.queue(command)
        self.ready(command, second_key, second)
        self.assertEqual(WikiLearnedAbility.objects.count(), 0)
        self.assertEqual(WikiLearnedAbility.all_objects.count(), 2)
        accepted = self.post(command, key=first_key, expected=first.source_edit)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(self.post(command, key=second_key, expected=second.source_edit).status_code, 409)
        self.assertEqual(WikiLearnedAbility.objects.count(), 1)
        self.assertEqual(str(WikiGrantEvaluation.objects.get().grant_id), accepted.json()["record_id"])

    def test_corrupt_chunk_cannot_activate_or_advance_the_canonical_source(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        self.post(command, key=key)
        chunk = work.chunks.get()
        chunk.outputs["records"] = []
        chunk.save(update_fields=["outputs"])
        with self.assertRaisesMessage(ValueError, "validated output checksum changed"):
            self.post(command, key=key)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, work.source_edit)

    def test_publication_budget_restores_the_prior_timeout_before_checkpoint_metadata(self):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('statement_timeout')")
            previous = cursor.fetchone()[0]
            with work_budget(WorkBudget({"nodes": 10, "queries": 10, "bytes": 1000, "seconds": 1})):
                cursor.execute("SELECT 1")
            cursor.execute("SELECT current_setting('statement_timeout')")
            self.assertEqual(cursor.fetchone()[0], previous)

    def test_native_sql_timeout_preserves_budget_error_and_recovers_after_rollback(self):
        limits = {"nodes": 10, "queries": 10, "bytes": 1000, "seconds": 0.1}
        with self.assertRaises(WorkBudgetExceeded):
            with transaction.atomic(), work_budget(WorkBudget(limits)), connection.cursor() as cursor:
                cursor.execute("SELECT pg_sleep(0.2)")
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('statement_timeout')")
            previous = cursor.fetchone()[0]
            with work_budget(WorkBudget(limits)):
                with self.assertRaises(WorkBudgetExceeded):
                    with transaction.atomic():
                        cursor.execute("SELECT pg_sleep(0.2)")
            cursor.execute("SELECT current_setting('statement_timeout')")
            self.assertEqual(cursor.fetchone()[0], previous)
            cursor.execute("SELECT 1")
            self.assertEqual(cursor.fetchone()[0], 1)

    def test_migration_rollback_preserves_published_history_and_resets_only_private_preparation(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        accepted = self.finish(command, key, work)
        self.edit = accepted.json()["edit_counter"]
        command = {"op": "correct_fact", "assertion_id": fact, "value": "30"}
        key, work, _ = self.queue(command)
        self.ready(command, key, work)
        canonical = set(WikiRuleEvaluation.objects.values_list("pk", flat=True))
        executor = MigrationExecutor(connection)
        try:
            executor.migrate([("worlds", "0045_pending_wiki_save_validation")])
            state = executor.loader.project_state([("worlds", "0045_pending_wiki_save_validation")]).apps
            self.assertEqual(set(state.get_model("worlds", "WikiRuleEvaluation").objects.values_list("pk", flat=True)), canonical)
            self.assertEqual(state.get_model("worlds", "WikiAnalysisContext").objects.count(), 3)
            self.assertEqual(state.get_model("worlds", "WikiAssertion").objects.get(pk=fact).value, "20")
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        work.refresh_from_db()
        self.assertNotIn("publication", work.cursor)
        self.assertEqual(self.finish(command, key, work).status_code, 200)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "30")
        self.assertTrue(canonical <= set(WikiRuleEvaluation.objects.values_list("pk", flat=True)))

    @override_settings(WIKI_VALIDATION_BATCH=256, WIKI_PUBLICATION_BATCH=256, WIKI_INTERACTIVE_CHECKS=1)
    def test_activation_query_count_does_not_grow_with_prepared_result_fanout(self):
        with override_settings(WIKI_INTERACTIVE_CHECKS=256):
            fact, revision, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        self.ready(command, key, work)
        with CaptureQueriesContext(connection) as small:
            started = monotonic(); accepted = self.post(command, key=key, expected=work.source_edit); small_seconds = monotonic() - started
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.edit = accepted.json()["edit_counter"]
        sample = WikiRuleEvaluation.objects.filter(source_edit=self.edit).first()
        added = WikiRuleEvaluation.objects.bulk_create([WikiRuleEvaluation(revision_id=revision, subject_id=sample.subject_id,
            source_edit=self.edit, tick=0, result=deepcopy(sample.result), snapshots=deepcopy(sample.snapshots), dependencies=deepcopy(sample.dependencies)) for _ in range(257)])
        template = WikiAnalysisContext.objects.filter(consumer="operational").first()
        deps = list(template.dependencies.values("key", "subject_id", "from_tick", "until_tick"))
        contexts = WikiAnalysisContext.all_objects.bulk_create([WikiAnalysisContext(wiki_id=self.world, consumer="operational",
            identity=row.check_id, evaluation_id=row.pk, source_edit=self.edit) for row in added])
        WikiAnalysisDependency.all_objects.bulk_create([WikiAnalysisDependency(wiki_id=self.world, context=context, **dependency) for context in contexts for dependency in deps])
        command = {"op": "correct_fact", "assertion_id": fact, "value": "30"}
        key, work, _ = self.queue(command)
        self.ready(command, key, work)
        with CaptureQueriesContext(connection) as large:
            started = monotonic(); accepted = self.post(command, key=key, expected=work.source_edit); large_seconds = monotonic() - started
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertLessEqual(len(large), len(small) + 2)
        self.assertEqual(WikiAnalysisContext.objects.count(), 260)
        print(f"Generation activation benchmark: Django SQL {len(small)}/{len(large)}; contexts 3/260; seconds {small_seconds:.6f}/{large_seconds:.6f}")
