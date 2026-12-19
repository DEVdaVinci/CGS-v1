import os
from pathlib import Path
import subprocess
import sys
from datetime import timedelta
from queue import Queue
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_pending_saves as pending
from .models import MutationReceipt, WikiAssertion, WikiLayoutFrame, WikiRuleEvaluation, WikiRuleWork, WikiWorld, World, WorldAccess
from .wiki_pending_saves import _fail
from .wiki_work_child import rss_high_water_bytes
from .wiki_work_process import execute_claim, receipt_result
from .wiki_work_queue import claim_next_save, claim_save_receipt
from .wiki_work_slots import process_slot


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WorkProcessTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    declaration = pending.PendingSaveTests.declaration
    setup_checks = pending.PendingSaveTests.setup_checks
    queue = pending.PendingSaveTests.queue

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.inline_work_adapter.stop()

    def job(self, **settings):
        fact, _, _, original = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        with override_settings(WIKI_INTERACTIVE_CHECKS=1, **settings):
            key, work, receipt = self.queue(command)
        return fact, command, key, work, receipt, original

    def wait_for(self, predicate, seconds=10):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            if predicate():
                return
            sleep(0.025)
        self.fail("The expected native process boundary was not reached.")

    def blocked_child(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid() AND wait_event_type='Lock')",
                [connection.settings_dict["NAME"]])
            return cursor.fetchone()[0]

    def child_dead(self, pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().split()[2] == "Z"
        except (FileNotFoundError, ProcessLookupError):
            return True

    def test_http_continuations_use_real_children_and_keep_one_receipt_and_profile(self):
        fact, command, key, work, receipt, original = self.job(WIKI_WORK_CHECKS=1)
        pinned = work.payload["process_profile"]
        for _ in range(8):
            response = self.post(command, key=key, expected=work.source_edit)
            self.assertEqual(response.json()["receipt_id"], str(receipt.pk))
            if response.status_code == 200:
                break
            self.assertEqual(response.status_code, 202, response.json())
            self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
            self.assertEqual(set(map(str, WikiRuleEvaluation.objects.values_list("pk", flat=True))), set(original))
        else:
            self.fail("The native child continuations did not finish.")
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status), ("complete", 200))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, work.source_edit + 1)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertEqual(WikiRuleEvaluation.objects.count(), 6)
        attempts = list(work.process_attempts.order_by("generation"))
        self.assertGreaterEqual(len(attempts), 3)
        for attempt in attempts:
            self.assertNotEqual(attempt.pid, os.getpid())
            self.assertGreater(attempt.peak_memory_bytes, 0)
            self.assertLess(attempt.peak_memory_bytes, pinned["memory_bytes"])
            self.assertEqual(attempt.profile, pinned)
            self.assertEqual(attempt.return_code, 0)
        self.assertEqual(self.post(command, key=key, expected=work.source_edit).json(), response.json())
        self.assertEqual(work.process_attempts.count(), len(attempts))

    def test_queue_claim_releases_its_lock_before_a_real_child_computes(self):
        fact, command, key, work, receipt, _ = self.job()
        claim = claim_next_save(work.pk)
        self.assertFalse(connection.in_atomic_block)
        with transaction.atomic():
            WikiRuleWork.objects.select_for_update(nowait=True).get(pk=work.pk)
        self.assertIsNone(claim_next_save(work.pk))
        execute_claim(claim)
        self.assertEqual(receipt_result(receipt.pk)["record_id"], fact)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertIsNone(claim_next_save(work.pk))

    def test_queued_waypoint_keeps_its_identity_through_real_child_publication(self):
        place = self.entry("Harbor", "place")
        self.apply({"op": "save_layout", "place_id": place, "name": "Pier", "from_tick": 0,
            "left_cm": 0, "top_cm": 0, "width_cm": 200, "height_cm": 100})
        command = {"op": "save_waypoint", "place_id": place, "name": "Door", "from_tick": 0, "x_cm": 25, "y_cm": 30}
        with override_settings(WIKI_INTERACTIVE_QUERIES=1):
            key, work, receipt = self.queue(command)
        self.assertEqual(WikiLayoutFrame.objects.get(layout__place_id=place).points, [])
        execute_claim(claim_next_save(work.pk, manual=True))
        receipt.refresh_from_db()
        self.assertEqual(receipt.response_status, 200, work.process_attempts.values("outcome"))
        identity = receipt.result["record_id"]
        self.assertEqual(WikiLayoutFrame.objects.get(layout__place_id=place).points,
            [{"id": identity, "name": "Door", "x_cm": 25, "y_cm": 30}])
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, work.source_edit + 1)
        replay = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), {"receipt_id": str(receipt.pk), **receipt.result})
        self.assertEqual(work.process_attempts.count(), 1)

    def test_skip_locked_claims_another_job_without_waiting_or_double_claiming(self):
        _, command, _, first, _, _ = self.job()
        with override_settings(WIKI_INTERACTIVE_CHECKS=1):
            _, second, _ = self.queue({**command, "value": "30"})
        entered, release, errors = Event(), Event(), Queue()
        def lock_first():
            try:
                with transaction.atomic():
                    WikiRuleWork.objects.select_for_update().get(pk=first.pk)
                    entered.set(); release.wait(10)
            except Exception as error:
                errors.put(error)
            finally:
                connections.close_all()
        thread = Thread(target=lock_first)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            selected = claim_next_save()
            self.assertEqual(selected.work_id, second.pk)
            self.assertIsNone(claim_next_save())
        finally:
            release.set(); thread.join(10)
        self.assertTrue(errors.empty())
        self.assertEqual(claim_next_save().work_id, first.pk)

    def test_worker_peak_excludes_a_warmed_supervisor(self):
        fact, command, key, work, _, _ = self.job()
        ballast = bytearray(192 * 1024 * 1024)
        ballast[::4096] = b"\x01" * (len(ballast) // 4096)
        del ballast
        self.assertGreaterEqual(rss_high_water_bytes(), 192 * 1024 * 1024)

        with (patch("cgs.worlds.wiki_work_process.enabled", return_value=True),
              patch("cgs.worlds.wiki_work_process.record") as events):
            response = self.post(command, key=key)
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        attempt = work.process_attempts.get()
        memory = events.call_args.kwargs
        self.assertEqual(memory["peak_memory_bytes"], attempt.peak_memory_bytes)
        self.assertEqual(memory["worker_peak_rss_measurement"], "measured")
        self.assertEqual(memory["worker_peak_rss_scope"], "post_exec_process")
        self.assertEqual(memory["worker_peak_rss_source"], "proc_self_status_vmhwm")
        self.assertLess(attempt.peak_memory_bytes, memory["supervisor_peak_rss_bytes"])
        self.assertEqual(memory["wait4_peak_rss_scope"], "includes_pre_exec")
        self.assertEqual(memory["memory_limit_bytes"], attempt.profile["memory_bytes"])
        self.assertEqual(memory["memory_limit_scope"], "process_virtual_address_space")

    def test_missing_worker_memory_report_keeps_save_bound_and_peak_unknown(self):
        fact, command, key, work, _, _ = self.job()
        with (patch("cgs.worlds.wiki_work_process.enabled", return_value=True),
              patch("cgs.worlds.wiki_work_process._memory_report_pipe", return_value=(None, None)),
              patch("cgs.worlds.wiki_work_process.record") as events):
            response = self.post(command, key=key)
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertEqual(work.process_attempts.get().peak_memory_bytes, 0)
        memory = events.call_args.kwargs
        self.assertIsNone(memory["peak_memory_bytes"])
        self.assertIsNone(memory["worker_peak_rss_source"])
        self.assertGreater(memory["wait4_peak_rss_bytes"], 0)
        if memory["worker_rss_lower_bound_bytes"] is None:
            self.assertEqual(memory["worker_peak_rss_measurement"], "unavailable")
            self.assertIsNone(memory["worker_rss_lower_bound_source"])
        else:
            self.assertGreater(memory["worker_rss_lower_bound_bytes"], 0)
            self.assertEqual(memory["worker_peak_rss_measurement"], "sampled_lower_bound")
            self.assertEqual(memory["worker_rss_lower_bound_source"], "proc_pid_status_vmhwm")

    def test_hard_memory_limit_preserves_pending_canon_and_pinned_profile(self):
        fact, command, key, work, receipt, _ = self.job(WIKI_RULE_WORK_MEMORY_BYTES=16 * 1024 * 1024)
        response = self.post(command, key=key)
        self.assertEqual(response.status_code, 202, response.json())
        work.refresh_from_db(); receipt.refresh_from_db()
        attempt = work.process_attempts.get()
        self.assertEqual((attempt.outcome, attempt.return_code), ("memory", 2))
        self.assertEqual(work.payload["process_profile"], attempt.profile)
        self.assertEqual((work.state, receipt.response_status), ("pending", 202))
        self.assertIn("memory limit", work.result["outstanding"])
        self.assertGreater(work.available_at, timezone.now())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertIsNone(claim_next_save(work.pk))

        # An independently submitted retry may run with its own profile. The
        # bounded request retains its pending receipt and original limit.
        with override_settings(WIKI_INTERACTIVE_CHECKS=1):
            retry_key, _, retry_receipt = self.queue(command)
        accepted = self.post(command, key=retry_key, expected=work.source_edit)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(accepted.json()["receipt_id"], str(retry_receipt.pk))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        attempt.refresh_from_db()
        receipt.refresh_from_db()
        self.assertEqual((attempt.outcome, attempt.profile["memory_bytes"], receipt.response_status),
                         ("memory", 16 * 1024 * 1024, 202))

    def test_supervisor_wall_deadline_includes_startup_and_leaves_no_partial_canon(self):
        fact, command, key, work, receipt, _ = self.job(WIKI_RULE_WORK_PROCESS_SECONDS=0.05)
        response = self.post(command, key=key)
        self.assertEqual(response.status_code, 202, response.json())
        work.refresh_from_db()
        attempt = work.process_attempts.get()
        self.assertEqual(attempt.outcome, "timeout")
        self.assertLess(attempt.elapsed_seconds, 5)
        self.assertIn("time limit", work.result["outstanding"])
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, work.source_edit)

    def test_stale_source_and_revocation_are_rechecked_in_the_child_and_on_return(self):
        fact, command, key, work, receipt, _ = self.job()
        claim = claim_next_save(work.pk)
        self.entry("Intervening source", "source")
        execute_claim(claim)
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status), ("stale", 409))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        with override_settings(WIKI_INTERACTIVE_CHECKS=1):
            key, work, receipt = self.queue(command)
        claim = claim_next_save(work.pk)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        execute_claim(claim)
        self.assertEqual(self.post(command, key=key).status_code, 404)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        refused = self.post(command, key=key, expected=work.source_edit)
        self.assertEqual(refused.status_code, 409, refused.json())
        self.assertEqual(refused.json()["code"], "PUBLICATION_AUTHORIZATION_CHANGED")
        receipt.refresh_from_db()
        self.assertEqual(receipt.result["error"], refused.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        with override_settings(WIKI_INTERACTIVE_CHECKS=1):
            new_key, _, new_receipt = self.queue(command)
        accepted = self.post(command, key=new_key, expected=work.source_edit)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(accepted.json()["receipt_id"], str(new_receipt.pk))

    def test_replaced_generation_during_computation_cannot_publish_or_release_new_lease(self):
        fact, _, _, work, _, _ = self.job()
        claim = claim_next_save(work.pk)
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
                WikiAssertion.objects.select_for_update().get(pk=fact)
                thread.start()
                self.wait_for(self.blocked_child)
                expires = timezone.now() + timedelta(seconds=60)
                WikiRuleWork.objects.filter(pk=work.pk).update(lease_generation=claim.generation + 1, state="running", lease_until=expires)
        finally:
            if thread.ident is not None:
                thread.join(50)
        self.assertFalse(thread.is_alive())
        self.assertTrue(errors.empty())
        work.refresh_from_db()
        self.assertEqual((work.state, work.lease_generation, work.lease_until), ("running", claim.generation + 1, expires))
        self.assertEqual(work.process_attempts.get().outcome, "lost_lease")
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")

    def test_parent_death_kills_its_child_and_same_key_recovers_after_real_lease_expiry(self):
        # Give the cold child time to reach the database lock in this test.
        # The shortened fixture fence still expires on the real clock.
        fact, command, key, work, receipt, _ = self.job(WIKI_RULE_WORK_PROCESS_SECONDS=30, WIKI_RULE_WORK_LEASE_SECONDS=35)
        env = os.environ.copy()
        for name in ("NAME", "HOST", "PORT", "USER", "PASSWORD"):
            env["CGS_DB_" + name] = str(connection.settings_dict.get(name) or "")
        process = None
        try:
            with transaction.atomic():
                WikiAssertion.objects.select_for_update().get(pk=fact)
                process = subprocess.Popen([sys.executable, "manage.py", "process_rule_work", str(work.pk), "--queue"],
                    cwd=Path(__file__).resolve().parents[2], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.wait_for(self.blocked_child, seconds=25)
                attempt = work.process_attempts.get()
                self.assertIsNotNone(attempt.pid)
                process.kill(); process.wait(timeout=5)
                self.wait_for(lambda: self.child_dead(attempt.pid))
            work.refresh_from_db()
            self.assertEqual(work.state, "running")
            self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
            self.wait_for(lambda: timezone.now() >= work.lease_until, seconds=40)
            accepted = self.post(command, key=key, expected=work.source_edit)
            self.assertEqual(accepted.status_code, 200, accepted.json())
            self.assertEqual(accepted.json()["receipt_id"], str(receipt.pk))
            self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
            attempt.refresh_from_db()
            self.assertEqual(attempt.outcome, "superseded")
            self.assertEqual(work.process_attempts.count(), 2)
        finally:
            if process is not None and process.poll() is None:
                process.kill(); process.wait(timeout=5)

    def test_failure_finalization_uses_the_world_lock_before_the_job_lock(self):
        fact, _, _, work, receipt, _ = self.job()
        claim = claim_next_save(work.pk)
        errors = Queue()
        def fail():
            try:
                _fail(work.pk, claim.generation, receipt.pk, CgsError(422, "CONFLICT", "Late conflict"))
            except Exception as error:
                errors.put(error)
            finally:
                connections.close_all()
        thread = Thread(target=fail)
        try:
            with transaction.atomic():
                World.objects.select_for_update().get(pk=self.world)
                MutationReceipt.objects.select_for_update().get(pk=receipt.pk)
                thread.start()
                self.wait_for(self.blocked_child)
                WikiRuleWork.objects.select_for_update(nowait=True).get(pk=work.pk)
        finally:
            if thread.ident is not None:
                thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertTrue(errors.empty())
        receipt.refresh_from_db()
        self.assertEqual(receipt.response_status, 422)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")

    def test_a_late_failure_cannot_unpublish_a_completed_generation(self):
        fact, command, key, work, receipt, _ = self.job()
        accepted = self.post(command, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        work.refresh_from_db()
        _fail(work.pk, work.lease_generation, receipt.pk, CgsError(422, "CONFLICT", "Late conflict"))
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status), ("complete", 200))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertEqual(WikiRuleEvaluation.objects.count(), 6)

    @override_settings(WIKI_RULE_WORK_CONCURRENCY=1)
    def test_capacity_is_shared_between_supervisors_and_retry_keeps_original_receipt(self):
        fact, command, key, work, receipt, _ = self.job()
        claim = claim_next_save(work.pk)
        errors = Queue()
        def run():
            try:
                execute_claim(claim)
            except Exception as error:
                errors.put(error)
            finally:
                connections.close_all()
        with process_slot() as held:
            self.assertEqual(held, 0)
            thread = Thread(target=run)
            thread.start(); thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertTrue(errors.empty())
            attempt = work.process_attempts.get()
            self.assertEqual(attempt.outcome, "capacity")
            self.assertIsNone(attempt.pid)
            self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
            receipt.refresh_from_db(); self.assertEqual(receipt.response_status, 202)
        accepted = self.post(command, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(accepted.json()["receipt_id"], str(receipt.pk))

    @override_settings(WIKI_RULE_WORK_CONCURRENCY=1)
    def test_process_slot_is_released_after_a_hard_timeout(self):
        _, command, key, work, _, _ = self.job(WIKI_RULE_WORK_PROCESS_SECONDS=0.05)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        seen = Queue()
        def acquire():
            try:
                with process_slot() as slot:
                    seen.put(slot)
            finally:
                connections.close_all()
        thread = Thread(target=acquire)
        thread.start(); thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(seen.get(timeout=1), 0)

    def test_expired_failure_cannot_settle_the_receipt_and_retry_recovers(self):
        fact, command, key, work, receipt, _ = self.job()
        claim = claim_next_save(work.pk)
        WikiRuleWork.objects.filter(pk=work.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
        _fail(work.pk, claim.generation, receipt.pk, CgsError(422, "CONFLICT", "Expired failure"))
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status), ("running", 202))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        accepted = self.post(command, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(accepted.json()["receipt_id"], str(receipt.pk))
