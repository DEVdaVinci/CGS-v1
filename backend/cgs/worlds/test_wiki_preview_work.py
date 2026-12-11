import os
import signal
from copy import deepcopy
from datetime import timedelta
from queue import Queue
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4
from django.db import connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_shared_responses as responses
from .models import (MutationReceipt, WikiAssertion, WikiGrantEvaluation, WikiResponseEvaluation,
    WikiRuleEvaluation, WikiRuleWork, WikiWorld, World, WorldAccess)
from .services import digest_json
from .tests import provision
from .test_wiki_expressions import call, literal, quantity
from .wiki_preview_work import preview_result, run_claimed_preview
from .wiki_work_process import execute_claim
from .wiki_work_queue import claim_next_save
from .test_wiki import repair_preview_post


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class PreviewWorkTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    _repair_fixture = fixtures.WikiTests._repair_fixture
    declare = responses.SharedResponseTests.declare
    ref = responses.SharedResponseTests.ref
    property = responses.SharedResponseTests.property
    value = responses.SharedResponseTests.value
    setup_response = responses.SharedResponseTests.setup_response

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.inline_preview_adapter.stop()

    def inputs(self):
        return {"emission_revision": self.emissions[self.fireball][0], "targets": [self.tile],
            "tick": 0, "expected_edit": self.edit, "invocation_id": str(uuid4())}

    def preview(self, request, key, browser=None, token=None):
        return (browser or self.browser).post(self.path + "/responses/preview", request, content_type="application/json",
            headers={"X-CSRFToken": token or self.token, "Idempotency-Key": str(key)})

    def canon(self):
        return (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(),
            WikiAssertion.objects.count(), WikiGrantEvaluation.objects.count(), WikiRuleEvaluation.objects.count(),
            WikiResponseEvaluation.objects.count())

    def finish(self, work):
        for _ in range(12):
            work.refresh_from_db()
            if work.state == "complete":
                return preview_result(self.world, work.principal_id, work.pk)
            claim = claim_next_save(work.pk, manual=True)
            self.assertIsNotNone(claim)
            execute_claim(claim)
        self.fail("The captured preview did not complete.")

    def reserve(self, request, key=None):
        captured = []
        def hold(claim):
            captured.append(claim)
            return preview_result(self.world, self.owner.pk, claim.work_id)
        with patch("cgs.worlds.wiki_work_process.resume_isolated_preview", side_effect=hold):
            response = self.preview(request, key or uuid4())
        self.assertEqual(response.status_code, 202, response.json())
        return captured[0]

    def test_real_response_prefix_gets_do_not_compute_and_queue_finishes_without_canon(self):
        self.setup_response()
        before, request, key = self.canon(), self.inputs(), uuid4()
        with override_settings(WIKI_WORK_CHECKS=1):
            first = self.preview(request, key)
        self.assertEqual(first.status_code, 202, first.json())
        work = WikiRuleWork.objects.get(pk=first.json()["id"])
        self.assertEqual(work.processed, 1)
        self.assertIsNone(work.original_receipt_id)
        prefix = deepcopy(work.cursor["cache"]["pieces"]["invocations"])
        self.assertEqual(len(prefix), 1)
        count = work.process_attempts.count()
        for suffix in ("", "/preview"):
            read = self.browser.get(self.path + "/rule-work/" + str(work.pk) + suffix)
            self.assertIn(read.status_code, (200, 202))
            self.assertIsNone(read.json()["receipt"])
        self.assertEqual(work.process_attempts.count(), count)
        resource = self.finish(work)
        self.assertEqual(resource["emitted_known"]["decimal"], "12")
        self.assertEqual(resource["result"]["frame"]["source_edit"], self.edit)
        self.assertEqual(self.canon(), before)
        self.assertEqual(self.preview(request, key).json(), resource)
        self.assertEqual(work.process_attempts.count(), 3)
        self.assertTrue(all(a.pid and a.return_code == 0 and a.receipt_id is None for a in work.process_attempts.all()))
        self.assertEqual(WikiRuleWork.objects.filter(payload__preview_key=str(key)).count(), 1)

    def test_read_only_editor_can_preview_but_cannot_write_or_read_another_principals_task(self):
        self.setup_response()
        reader = provision("preview-read-editor")
        WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", capabilities=[], enabled=True)
        browser, token = self.sign_in(reader)
        before = self.canon()
        response = self.preview(self.inputs(), uuid4(), browser, token)
        self.assertEqual(response.status_code, 200, response.json())
        work = WikiRuleWork.objects.get(kind="preview_response")
        path = self.path + "/rule-work/" + str(work.pk)
        self.assertEqual(browser.get(path).json()["state"], "computed")
        self.assertEqual(self.browser.get(path + "/preview").status_code, 404)
        self.assertEqual(self.post({"op": "create_entry", "name": "Forbidden", "kind": "source"}, browser=browser, token=token).status_code, 403)
        self.assertEqual(self.canon(), before)
        WorldAccess.objects.filter(world_id=self.world, account=reader).update(enabled=False)
        self.assertEqual(browser.get(path + "/preview").json(), browser.get(self.path + "/rule-work/" + str(uuid4()) + "/preview").json())

    def test_explicit_key_conflict_and_same_key_resource_stop_keep_original_profile(self):
        self.setup_response()
        before, request, key = self.canon(), self.inputs(), uuid4()
        with override_settings(WIKI_RULE_WORK_MEMORY_BYTES=16 * 1024 * 1024):
            response = self.preview(request, key)
        self.assertEqual(response.status_code, 202, response.json())
        work = WikiRuleWork.objects.get(pk=response.json()["id"])
        pinned = deepcopy(work.payload)
        self.assertEqual(work.process_attempts.get().outcome, "memory")
        self.assertEqual(self.preview(request, key).status_code, 202)
        changed = self.preview({**request, "tick": 1}, key)
        self.assertEqual((changed.status_code, changed.json()["code"]), (409, "KEY_REUSED"))
        work.refresh_from_db()
        self.assertEqual(work.payload, pinned)
        self.assertEqual(self.canon(), before)
        self.assertFalse(work.chunks.exists())

    def test_source_and_revocation_fence_a_real_held_preview_child(self):
        self.setup_response()
        claim = self.reserve(self.inputs())
        self.entry("Intervening source", "source")
        before = self.canon()
        execute_claim(claim)
        work = WikiRuleWork.objects.get(pk=claim.work_id)
        self.assertEqual(work.state, "stale")
        self.assertFalse(work.chunks.exists())
        other = self.reserve(self.inputs())
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        execute_claim(other)
        denied = self.browser.get(self.path + "/rule-work/" + str(other.work_id) + "/preview")
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(self.canon(), before)
        self.assertFalse(WikiRuleWork.objects.get(pk=other.work_id).chunks.exists())

    def test_expired_or_replaced_preview_cannot_finalize_or_release_its_successor(self):
        self.setup_response()
        claim = self.reserve(self.inputs())
        work = WikiRuleWork.objects.get(pk=claim.work_id)
        work.lease_generation += 1
        work.save(update_fields=["lease_generation"])
        with self.assertRaises(CgsError):
            run_claimed_preview(claim)
        work.refresh_from_db()
        self.assertEqual((work.state, work.lease_generation), ("running", claim.generation + 1))
        self.assertFalse(work.chunks.exists())
        work.lease_generation = claim.generation
        work.lease_until = timezone.now() - timedelta(seconds=1)
        work.save(update_fields=["lease_generation", "lease_until"])
        with self.assertRaises(CgsError):
            run_claimed_preview(claim)
        self.assertFalse(work.chunks.exists())

    def test_killed_child_preserves_the_previous_cache_frontier_for_same_request_recovery(self):
        self.setup_response()
        request, key = self.inputs(), uuid4()
        with override_settings(WIKI_WORK_CHECKS=1):
            first = self.preview(request, key)
        work = WikiRuleWork.objects.get(pk=first.json()["id"])
        cursor = deepcopy(work.cursor)
        claim = claim_next_save(work.pk, manual=True)
        errors = Queue()
        def run():
            try:
                execute_claim(claim)
            except Exception as error:
                errors.put(error)
            finally:
                connections.close_all()
        thread = Thread(target=run)
        try:
            with transaction.atomic():
                World.objects.select_for_update().get(pk=self.world)
                thread.start()
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    with connection.cursor() as db:
                        db.execute("SELECT pg_stat_clear_snapshot()")
                        db.execute("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid() AND wait_event_type='Lock')", [connection.settings_dict["NAME"]])
                        if db.fetchone()[0]:
                            break
                    sleep(0.025)
                else:
                    self.fail("The preview child did not reach its fenced checkpoint.")
                attempt = work.process_attempts.get(pk=claim.attempt_id)
                os.kill(attempt.pid, signal.SIGKILL)
        finally:
            if thread.ident is not None:
                thread.join(50)
        self.assertFalse(thread.is_alive())
        self.assertTrue(errors.empty())
        work.refresh_from_db()
        self.assertEqual(work.cursor, cursor)
        self.assertEqual(self.finish(work), self.preview(request, key).json())

    def test_real_rule_and_repair_children_return_typed_resources_without_applying_edits(self):
        _, holder, _, _, _, _, evaluation, _ = self._repair_fixture()
        before = self.canon()
        repairs = repair_preview_post(self.browser, self.path + "/grant-evaluations/" + evaluation["id"] + "/repairs",
            {"base_edit": self.edit, "from_tick": 2, "keep_access": "true"})
        self.assertEqual(repairs.status_code, 200, repairs.json())
        self.assertTrue(repairs.json()["options"])
        family = self.entry("Pure comparison", "requirement")
        revision, _ = self.declare(family, "compliance", literal("boolean", value=True), roles={"subject": "character"})
        subject = {"id": holder, "kind": "character"}
        request = {"kind": "preview", "version": 1, "purpose": "compliance", "definition": {"kind": "saved", "revision": revision},
            "subject": subject, "bindings": {"subject": subject}, "overlay": [], "frame": {"world": self.world,
                "branch": self.world, "source_edit": self.edit, "perspective": {"kind": "canon"},
                "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 2}]}}}
        current = self.canon()
        response = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(self.canon(), current)
        self.assertEqual(current[1], before[1] + 2)
        self.assertTrue(all(a.pid and a.return_code == 0 for w in WikiRuleWork.objects.filter(kind__startswith="preview_") for a in w.process_attempts.all()))

    def test_rollback_preserves_pending_cache_completed_artifact_and_request_pins(self):
        self.setup_response()
        with override_settings(WIKI_WORK_CHECKS=1):
            response = self.preview(self.inputs(), uuid4())
        pending = WikiRuleWork.objects.get(pk=response.json()["id"])
        finished = self.preview(self.inputs(), uuid4()).json()
        completed = WikiRuleWork.objects.get(kind="preview_response", state="complete")
        cursor, payload = deepcopy(pending.cursor), deepcopy(pending.payload)
        before = self.canon()
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0050_worker_cursor_digest_versions")])
            apps = executor.loader.project_state([("worlds", "0050_worker_cursor_digest_versions")]).apps
            Work = apps.get_model("worlds", "WikiRuleWork")
            self.assertEqual(Work.objects.get(pk=pending.pk).state, "archived")
            self.assertEqual(Work.objects.get(pk=completed.pk).state, "archived")
            self.assertIn("compatible", Work.objects.get(pk=pending.pk).result["outstanding"])
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        pending.refresh_from_db()
        self.assertEqual((pending.cursor, pending.payload), (cursor, payload))
        self.assertEqual(preview_result(self.world, self.owner.pk, completed.pk), finished)
        self.finish(pending)
        self.assertEqual(self.canon(), before)

    def test_unknown_world_work_and_new_continuation_inputs_are_rejected_without_work(self):
        self.entry("Baseline")
        before = self.canon()
        for path in (self.path, f"/api/v1/worlds/{uuid4()}/wiki"):
            endpoint = path + "/rule-work/" + str(uuid4()) + "/preview"
            self.assertEqual(self.browser.get(endpoint).status_code, 404)
            self.assertEqual(self.browser.post(endpoint, {}, content_type="application/json",
                headers={"X-CSRFToken": self.token}).status_code, 404)
        self.assertEqual(self.browser.post(self.path + "/rule-work/" + str(uuid4()) + "/preview",
            {"new_input": True}, content_type="application/json", headers={"X-CSRFToken": self.token}).status_code, 422)
        self.assertFalse(WikiRuleWork.objects.exists())
        self.assertEqual(self.browser.post(self.path + "/responses/preview", " " * (256 * 1024 + 1),
            content_type="application/json", headers={"X-CSRFToken": self.token}).status_code, 413)
        self.assertEqual(self.canon(), before)

    def test_completed_source_pins_have_an_explicit_reauthorized_historical_read(self):
        self.setup_response()
        original = self.preview(self.inputs(), uuid4()).json()
        work = WikiRuleWork.objects.get(kind="preview_response")
        pinned = deepcopy(original)
        self.entry("Later source", "source")
        endpoint = self.path + "/rule-work/" + str(work.pk)
        self.assertEqual(self.browser.get(endpoint).json()["state"], "historical")
        self.assertEqual(self.browser.get(endpoint + "/preview").status_code, 409)
        self.assertEqual(self.browser.get(endpoint + "/preview", {"historical": "true"}).json(), pinned)
        self.assertEqual(self.browser.get(endpoint + "/preview", {"unrecognized": "true"}).status_code, 400)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.browser.get(endpoint + "/preview", {"historical": "true"}).status_code, 404)
