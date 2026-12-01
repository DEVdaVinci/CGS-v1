from unittest.mock import patch
from uuid import uuid4
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_analysis_indexes as index_fixtures
from .models import MutationReceipt, WikiAnalysisContext, WikiAnalysisDependency, WikiRuleEvaluation, WikiRuleWork, WikiWorld, WorldAccess
from .wiki_pending_saves import pending_result
from .wiki_rule_work import publish_rebuild_batch, run_claimed_rebuild
from .wiki_work_process import execute_claim
from .wiki_work_queue import claim_next_save


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class IndexProcessTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    declaration = index_fixtures.AnalysisIndexTests.declaration
    legacy_checks = index_fixtures.AnalysisIndexTests.legacy_checks

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.inline_work_adapter.stop()
        self.inline_index_adapter.stop()

    def reserve(self, **settings):
        captured = []
        def reserve_only(claim):
            captured.append(claim)
            return pending_result(WikiRuleWork.objects.get(pk=claim.work_id), MutationReceipt.objects.get(pk=claim.receipt_id))
        with override_settings(**settings), patch("cgs.worlds.wiki_work_process.resume_isolated_index", side_effect=reserve_only):
            key = uuid4()
            response = self.post({"op": "rebuild_analysis_indexes"}, key=key)
        self.assertEqual(response.status_code, 202, response.json())
        return captured[0], key

    def finish(self, work):
        for _ in range(32):
            work.refresh_from_db()
            if work.state == "complete":
                return
            response = self.post({"op": "rebuild_analysis_indexes", "work_id": str(work.pk),
                "lease_generation": work.lease_generation})
            self.assertIn(response.status_code, (200, 202), response.json())
        self.fail("The isolated audit did not finish.")

    def test_real_batches_preserve_receipts_and_hide_selectors_until_whole_audit_activation(self):
        self.legacy_checks(3)
        ids = set(WikiRuleEvaluation.objects.values_list("pk", flat=True))
        with override_settings(WIKI_WORK_CHECKS=1):
            key = uuid4()
            first = self.post({"op": "rebuild_analysis_indexes"}, key=key)
        self.assertEqual(first.status_code, 200, first.json())
        work = WikiRuleWork.objects.get(pk=first.json()["record_id"])
        self.assertEqual((work.state, work.processed), ("pending", 1))
        self.assertEqual(WikiAnalysisContext.objects.count(), 0)
        self.assertEqual(WikiAnalysisContext.all_objects.filter(publication=work).count(), 1)
        first_attempt = work.process_attempts.get()
        self.assertIsNotNone(first_attempt.pid)
        self.assertGreater(first_attempt.peak_memory_bytes, 0)
        self.assertEqual(str(first_attempt.receipt_id), first.json()["receipt_id"])
        self.assertEqual(self.post({"op": "rebuild_analysis_indexes"}, key=key).json(), first.json())
        self.assertEqual(work.process_attempts.count(), 1)
        self.finish(work)
        self.assertEqual(WikiAnalysisContext.objects.count(), 3)
        self.assertEqual(set(WikiRuleEvaluation.objects.values_list("pk", flat=True)), ids)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).analysis_index_version, 1)
        self.assertEqual(work.process_attempts.count(), 3)
        self.assertEqual(len(set(work.process_attempts.values_list("receipt_id", flat=True))), 3)
        self.assertEqual(self.post({"op": "rebuild_analysis_indexes"}, key=key).json(), first.json())

    def test_queue_continues_an_authorized_audit_without_rewriting_its_settled_batch(self):
        self.legacy_checks(3)
        with override_settings(WIKI_WORK_CHECKS=1):
            first = self.post({"op": "rebuild_analysis_indexes"})
        work = WikiRuleWork.objects.get(pk=first.json()["record_id"])
        receipt = MutationReceipt.objects.get(pk=first.json()["receipt_id"])
        before = receipt.input_digest, dict(receipt.result), receipt.response_status
        for _ in range(4):
            work.refresh_from_db()
            if work.state == "complete":
                break
            claim = claim_next_save(work.pk, manual=True)
            self.assertIsNotNone(claim)
            execute_claim(claim)
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual(work.state, "complete")
        self.assertEqual((receipt.input_digest, receipt.result, receipt.response_status), before)
        self.assertEqual(work.process_attempts.count(), 3)
        self.assertEqual(set(work.process_attempts.values_list("receipt_id", flat=True)), {receipt.pk})

    def test_newer_same_source_audit_remains_current_when_an_older_audit_finishes_later(self):
        self.legacy_checks(3)
        older, _ = self.reserve()
        newer, _ = self.reserve()
        execute_claim(newer)
        execute_claim(older)
        self.assertEqual(WikiAnalysisContext.objects.count(), 3)
        self.assertEqual(set(WikiAnalysisContext.objects.values_list("publication_id", flat=True)), {newer.work_id})
        self.assertEqual(WikiAnalysisContext.all_objects.count(), 6)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    def test_activation_is_constant_for_prepared_generations_and_clears_unfinished_status(self):
        self.legacy_checks(3)
        original_ids = set(WikiRuleEvaluation.objects.values_list("pk", flat=True))

        def activate():
            claim, _ = self.reserve()
            work = WikiRuleWork.objects.get(pk=claim.work_id)
            rows = list(WikiRuleEvaluation.objects.all())
            WikiAnalysisContext.all_objects.bulk_create([WikiAnalysisContext(
                wiki_id=self.world, consumer="operational", identity=row.check_id,
                source_edit=work.source_edit, index_generation=work.payload["index_generation"],
                publication=work, evaluation_id=row.pk) for row in rows])
            work.cursor = {"phase": 5, "after": None}
            work.processed = len(rows)
            work.result = {"outstanding": "An earlier batch reached its time limit."}
            work.save(update_fields=["cursor", "processed", "result"])
            with CaptureQueriesContext(connection) as queries:
                publish_rebuild_batch(work.pk, claim.generation, [], work.cursor, True, claim.receipt_id)
            work.refresh_from_db()
            self.assertEqual(work.state, "complete")
            self.assertNotIn("outstanding", work.result)
            self.assertEqual(WikiAnalysisContext.objects.count(), len(rows))
            self.assertEqual(set(WikiAnalysisContext.objects.values_list("publication_id", flat=True)), {work.pk})
            for query in queries:
                self.assertFalse(query["sql"].lstrip().upper().startswith(("INSERT", "DELETE")), query["sql"])
            return len(queries)

        small = activate()
        sample = WikiRuleEvaluation.objects.first()
        WikiRuleEvaluation.objects.bulk_create([WikiRuleEvaluation(
            revision_id=sample.revision_id, subject_id=sample.subject_id, tick=sample.tick,
            source_edit=sample.source_edit, result=sample.result, dependencies=sample.dependencies,
            snapshots=sample.snapshots) for _ in range(257)])
        large = activate()
        self.assertEqual(small, large)
        self.assertTrue(original_ids <= set(WikiRuleEvaluation.objects.values_list("pk", flat=True)))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        print(f"Index generation activation SQL: {small}/{large} at 3/260 prepared contexts")

    def test_source_and_principal_are_rechecked_by_the_index_child(self):
        self.legacy_checks(1)
        claim, key = self.reserve()
        self.entry("Intervening source", "source")
        execute_claim(claim)
        work = WikiRuleWork.objects.get(pk=claim.work_id)
        self.assertEqual(work.state, "stale")
        self.assertEqual(self.post({"op": "rebuild_analysis_indexes"}, key=key).status_code, 409)
        baseline = dict(WikiAnalysisContext.objects.values_list("pk", "evaluation_id"))
        claim, key = self.reserve()
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        execute_claim(claim)
        self.assertEqual(self.post({"op": "rebuild_analysis_indexes"}, key=key).status_code, 404)
        self.assertEqual(dict(WikiAnalysisContext.objects.values_list("pk", "evaluation_id")), baseline)
        self.assertEqual(WikiAnalysisContext.all_objects.filter(publication_id=claim.work_id).count(), 0)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        self.assertEqual(self.post({"op": "rebuild_analysis_indexes"}, key=key).status_code, 200)

    def test_real_memory_stop_retains_the_same_unsettled_index_receipt(self):
        self.legacy_checks(1)
        with override_settings(WIKI_RULE_WORK_MEMORY_BYTES=16 * 1024 * 1024):
            key = uuid4(); response = self.post({"op": "rebuild_analysis_indexes"}, key=key)
        self.assertEqual(response.status_code, 202, response.json())
        work = WikiRuleWork.objects.get(pk=response.json()["record_id"])
        self.assertEqual(work.process_attempts.get().outcome, "memory")
        self.assertEqual(MutationReceipt.objects.get(pk=response.json()["receipt_id"]).response_status, 202)
        self.assertFalse(response.json()["pending"]["validation_complete"])
        self.assertEqual(WikiWorld.objects.get(pk=self.world).analysis_index_version, 0)
        self.assertEqual(WikiAnalysisContext.all_objects.count(), 0)

    def test_crash_after_a_private_context_retains_its_prefix_and_batch_replay(self):
        self.legacy_checks(3)
        def interrupted(*args):
            publish_rebuild_batch(*args)
            raise RuntimeError("after index checkpoint")
        key = uuid4()
        with patch("cgs.worlds.wiki_work_process.resume_isolated_index", side_effect=run_claimed_rebuild), patch(
                "cgs.worlds.wiki_rule_work.publish_rebuild_batch", side_effect=interrupted):
            with self.assertRaisesMessage(RuntimeError, "after index checkpoint"):
                self.post({"op": "rebuild_analysis_indexes"}, key=key)
        work = WikiRuleWork.objects.get()
        self.assertEqual(work.processed, 1)
        saved = WikiAnalysisContext.all_objects.get(publication=work)
        deps = set(WikiAnalysisDependency.all_objects.filter(context=saved).values_list("pk", flat=True))
        self.assertEqual(WikiAnalysisContext.objects.count(), 0)
        recovered = self.post({"op": "rebuild_analysis_indexes"}, key=key)
        self.assertEqual(recovered.status_code, 200, recovered.json())
        self.finish(work)
        self.assertEqual(set(WikiAnalysisDependency.all_objects.filter(context=saved).values_list("pk", flat=True)), deps)

    def test_rollback_reupgrade_preserves_native_ids_batch_links_and_restarts_private_audit(self):
        self.legacy_checks(2)
        with override_settings(WIKI_WORK_CHECKS=1):
            first = self.post({"op": "rebuild_analysis_indexes"})
        completed = WikiRuleWork.objects.get(pk=first.json()["record_id"])
        self.finish(completed)
        links = dict(completed.process_attempts.values_list("pk", "receipt_id"))
        ids = set(WikiRuleEvaluation.objects.values_list("pk", flat=True))
        with override_settings(WIKI_WORK_CHECKS=1):
            partial = self.post({"op": "rebuild_analysis_indexes"})
        work = WikiRuleWork.objects.get(pk=partial.json()["record_id"])
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0048_isolated_save_processes")])
            state = executor.loader.project_state([("worlds", "0048_isolated_save_processes")]).apps
            self.assertEqual(set(state.get_model("worlds", "WikiRuleEvaluation").objects.values_list("pk", flat=True)), ids)
            self.assertEqual(state.get_model("worlds", "WikiRuleWork").objects.get(pk=work.pk).processed, 0)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0050_worker_cursor_digest_versions")])
        self.assertEqual(dict(completed.process_attempts.values_list("pk", "receipt_id")), links)
        self.assertFalse(any("_index_receipt_for_upgrade" in attempt.profile for attempt in completed.process_attempts.all()))
        self.finish(work)
        self.assertEqual(WikiAnalysisContext.objects.count(), 2)
