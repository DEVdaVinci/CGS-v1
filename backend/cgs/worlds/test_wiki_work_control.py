from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import JSONField
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_pending_saves as pending
from . import test_wiki_work_process as processes
from .models import MutationReceipt, WikiAssertion, WikiRuleEvaluation, WikiRuleWork, WikiWorld, WorldAccess
from .services import digest_json
from .wiki_pending_saves import read_rule_work
from .wiki_work_control import attempt_progressed, work_summaries
from .wiki_work_process import _execute_claim, receipt_result
from .wiki_work_queue import claim_next_save, claim_save_receipt


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WorkControlTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    declaration = pending.PendingSaveTests.declaration
    setup_checks = pending.PendingSaveTests.setup_checks
    queue = pending.PendingSaveTests.queue
    job = processes.WorkProcessTests.job
    marker = "large-private-control-cache:"

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.inline_work_adapter.stop()

    def pad(self, work, *, payload=False):
        # Size probe only; the native response fixture supplies the real cache.
        work.cursor["opaque_cache"] = self.marker + "x" * (1024 * 1024)
        work.cursor["checks"] = 11
        if payload:
            work.payload["opaque_cache"] = self.marker + "y" * (1024 * 1024)
        work.save(update_fields=["cursor", "payload"])

    @contextmanager
    def no_cache_deserialization(self):
        original = JSONField.from_db_value
        def inspect(field, value, expression, db):
            if isinstance(value, str) and self.marker in value:
                self.fail("A control caller transferred the complete private cache from PostgreSQL.")
            return original(field, value, expression, db)
        with patch.object(JSONField, "from_db_value", inspect):
            yield

    def test_status_and_pending_receipt_read_only_the_required_metadata(self):
        _, _, _, work, receipt, _ = self.job()
        self.pad(work, payload=True)
        with self.no_cache_deserialization():
            state = read_rule_work(self.world, self.owner.pk, work.pk)
            response = receipt_result(receipt.pk)
        self.assertEqual(state["state"], "queued")
        self.assertEqual(state["receipt"], str(receipt.pk))
        self.assertIn("11 checking steps", state["outstanding"][0])
        self.assertEqual(response["pending"]["checks"], 11)
        self.assertFalse(response["pending"]["validation_complete"])
        self.assertEqual(response["edit_counter"], work.source_edit)
        work.refresh_from_db()
        self.assertEqual(work.cursor["opaque_cache"], self.marker + "x" * (1024 * 1024))

    def test_queue_and_http_claim_and_capacity_finalization_do_not_load_cache(self):
        _, _, _, work, receipt, _ = self.job()
        self.pad(work, payload=True)
        with self.no_cache_deserialization():
            claim = claim_next_save(work.pk, manual=True)
            attempt = work.process_attempts.get(pk=claim.attempt_id)
            self.assertEqual(attempt.cursor_digest_version, 2)
            self.assertEqual(len(attempt.cursor_digest), 64)
            _execute_claim(claim, None)
            next_claim = claim_save_receipt(receipt.pk, isolated=True)
            _execute_claim(next_claim, None)
            self.assertEqual(receipt_result(receipt.pk)["pending"]["checks"], 11)
        receipt.refresh_from_db(); work.refresh_from_db()
        self.assertEqual(receipt.response_status, 202)
        self.assertEqual(work.cursor["opaque_cache"], self.marker + "x" * (1024 * 1024))
        self.assertEqual(work.payload["opaque_cache"], self.marker + "y" * (1024 * 1024))
        self.assertEqual(work.process_attempts.count(), 2)

    def test_fingerprint_detects_deep_changes_without_progress_counter_changes(self):
        _, _, _, work, _, _ = self.job()
        self.pad(work)
        claim = claim_next_save(work.pk, manual=True)
        attempt = work.process_attempts.get(pk=claim.attempt_id)
        with self.no_cache_deserialization():
            self.assertFalse(attempt_progressed(work_summaries(claim=True).get(pk=work.pk), attempt))
        work.cursor["opaque_cache"] += "changed"
        work.save(update_fields=["cursor"])
        with self.no_cache_deserialization():
            self.assertTrue(attempt_progressed(work_summaries(claim=True).get(pk=work.pk), attempt))
        # Existing attempt evidence retains its original Python-JSON meaning.
        attempt.cursor_digest_version = 1
        attempt.cursor_digest = digest_json(work.cursor)
        self.assertFalse(attempt_progressed(work_summaries().get(pk=work.pk), attempt))
        work.cursor["opaque_cache"] += "again"
        work.save(update_fields=["cursor"])
        self.assertTrue(attempt_progressed(work_summaries().get(pk=work.pk), attempt))

    def test_missing_legacy_process_profile_is_added_without_replacing_other_payload(self):
        _, _, _, work, _, _ = self.job()
        self.pad(work, payload=True)
        del work.payload["process_profile"]
        work.save(update_fields=["payload"])
        with self.no_cache_deserialization():
            claim = claim_next_save(work.pk, manual=True)
            _execute_claim(claim, None)
        work.refresh_from_db()
        attempt = work.process_attempts.get(pk=claim.attempt_id)
        self.assertEqual(work.payload["process_profile"], attempt.profile)
        self.assertEqual(work.payload["opaque_cache"], self.marker + "y" * (1024 * 1024))

    def test_scoped_status_retains_expiry_source_and_revocation_guards(self):
        _, _, _, work, _, _ = self.job()
        self.pad(work)
        WikiRuleWork.objects.filter(pk=work.pk).update(state="running", lease_until=timezone.now() + timedelta(seconds=60))
        with self.no_cache_deserialization():
            self.assertEqual(read_rule_work(self.world, self.owner.pk, work.pk)["state"], "leased")
            WikiRuleWork.objects.filter(pk=work.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
            self.assertEqual(read_rule_work(self.world, self.owner.pk, work.pk)["state"], "expired")
            WikiWorld.objects.filter(pk=self.world).update(edit_counter=work.source_edit + 1)
            self.assertEqual(read_rule_work(self.world, self.owner.pk, work.pk)["state"], "stale")
            WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
            with self.assertRaises(CgsError) as denied:
                read_rule_work(self.world, self.owner.pk, work.pk)
            self.assertEqual(denied.exception.status_code, 404)

    def test_real_child_continuations_keep_the_original_receipt_and_native_history(self):
        fact, command, key, work, receipt, original = self.job(WIKI_WORK_CHECKS=1)
        digest = receipt.input_digest
        for _ in range(8):
            response = self.post(command, key=key, expected=work.source_edit)
            self.assertEqual(response.json()["receipt_id"], str(receipt.pk))
            if response.status_code == 200:
                break
            self.assertEqual(response.status_code, 202, response.json())
        else:
            self.fail("The metadata-only claims did not complete the native save.")
        receipt.refresh_from_db()
        self.assertEqual(receipt.input_digest, digest)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertTrue(set(original) <= set(map(str, WikiRuleEvaluation.objects.values_list("pk", flat=True))))
        self.assertEqual(set(work.process_attempts.values_list("cursor_digest_version", flat=True)), {2})
        self.assertTrue(all(a.pid and a.return_code == 0 for a in work.process_attempts.all()))

    def test_rollback_reupgrade_preserves_each_attempt_hash_version_and_receipt(self):
        _, _, _, work, receipt, _ = self.job()
        first = claim_next_save(work.pk, manual=True)
        _execute_claim(first, None)
        second = claim_next_save(work.pk, manual=True)
        legacy = work.process_attempts.get(pk=second.attempt_id)
        legacy.cursor_digest_version = 1
        legacy.cursor_digest = digest_json(work.cursor)
        legacy.save(update_fields=["cursor_digest_version", "cursor_digest"])
        _execute_claim(second, None)
        def evidence():
            return list(work.process_attempts.order_by("generation").values_list(
                "pk", "cursor_digest", "cursor_digest_version", "profile", "receipt_id"))
        before = evidence()
        original_receipt = receipt.input_digest, receipt.result, receipt.response_status
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0049_index_audit_generations")])
            apps = executor.loader.project_state([("worlds", "0049_index_audit_generations")]).apps
            Attempt = apps.get_model("worlds", "WikiWorkProcessAttempt")
            self.assertEqual(Attempt.objects.get(pk=first.attempt_id).profile["_cursor_digest_version_for_upgrade"], 2)
            self.assertNotIn("_cursor_digest_version_for_upgrade", Attempt.objects.get(pk=second.attempt_id).profile)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        self.assertEqual(evidence(), before)
        receipt.refresh_from_db()
        self.assertEqual((receipt.input_digest, receipt.result, receipt.response_status), original_receipt)

    def test_pre_upgrade_writer_gets_the_legacy_digest_version_from_the_database(self):
        _, _, _, work, receipt, _ = self.job()
        apps = MigrationExecutor(connection).loader.project_state([("worlds", "0049_index_audit_generations")]).apps
        digest = digest_json(work.cursor)
        old_attempt = apps.get_model("worlds", "WikiWorkProcessAttempt").objects.create(
            work_id=work.pk, receipt_id=receipt.pk, generation=work.lease_generation + 1,
            source_edit=work.source_edit, profile=work.payload["process_profile"], cursor_digest=digest)
        current = work.process_attempts.get(pk=old_attempt.pk)
        self.assertEqual(current.cursor_digest_version, 1)
        self.assertEqual(current.cursor_digest, digest)
        self.assertFalse(attempt_progressed(work, current))
