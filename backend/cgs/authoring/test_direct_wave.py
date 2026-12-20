"""Synthetic PostgreSQL transaction tests for opt-in Direct source concurrency."""
import json
from threading import Barrier, Event, Lock
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from . import provider
from .analysis import claim_run, ground_source, lock_current, perform_region_inference, process_run, region_request
from .direct_pipeline import can_resume, output_cap, plan_regions
from .direct_wave import ADMISSION_STOPPED, enabled, process_direct_wave, ready_pair
from .inference_budget import BUDGET_REVIEW_REQUIRED, request_reservation
from .models import AuthoringBudgetAttempt, AuthoringRun, AuthoringSession, AuthoringSource
from .pause_control import PAUSED_BY_AUTHOR, request_pause
from .source_wave import CLAIM_KEY
from .test_contracts import content
from .test_inference_budget import BudgetFixture


class DirectWaveConfigurationTests(SimpleTestCase):
    def test_opt_in_only(self):
        for setting in (None, "", "0", "2", "true", "1"):
            env = {} if setting is None else {"CGS_AUTHORING_DIRECT_DRAFT_CONCURRENT": setting}
            with self.subTest(setting=setting), patch.dict("os.environ", env, clear=True):
                self.assertEqual(enabled(), setting == "1")

    def test_selection_requires_untouched_exact_same_window(self):
        def row(ordinal, stage, **changes):
            return SimpleNamespace(**{"ordinal": ordinal, "stage": stage, "source_id": "s", "start": 0,
                "end": 8, "attempts": 0, "result": None, "completed_at": None, **changes})

        draft, audit = row(0, "direct_draft"), row(1, "audit")
        self.assertTrue(ready_pair([draft, audit]))
        for pair in ([draft], [audit, draft], [draft, row(2, "audit")],
                     [draft, row(1, "audit", source_id="other")], [draft, row(1, "audit", end=9)],
                     [draft, row(1, "audit", attempts=1)], [draft, row(1, "audit", result={})],
                     [draft, row(1, "audit", completed_at=True)], [draft, row(1, "direct_alignment")]):
            self.assertFalse(ready_pair(pair))


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_DIRECT_DRAFT_CONCURRENT": "1", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class DirectWaveTests(BudgetFixture, TransactionTestCase):
    def prepare(self):
        session, source_id = self.session(self.world_id)
        run = self.start_budget(session, [source_id], 200000)
        with transaction.atomic():
            locked = AuthoringRun.objects.select_for_update().get(pk=run.pk)
            locked.regions.all().delete()
            plan_regions(locked, [AuthoringSource.objects.get(pk=source_id)], assemble_global=True)
        run.refresh_from_db()
        return run

    def wave(self, run, infer, *, invoke=None):
        with (patch("cgs.authoring.direct_wave.provider.access_token", return_value="synthetic"),
              patch("cgs.authoring.analysis.provider.infer", side_effect=infer) as mock):
            claim = claim_run()
            self.assertIsNotNone(claim)
            self.assertEqual(claim[0], run.pk)
            if invoke is None:
                process_run(*claim)
            else:
                self.assertTrue(process_direct_wave(*claim, lock_current=lock_current,
                    perform_region_inference=invoke, ground_source=ground_source))
        run.refresh_from_db()
        return mock

    def valid_output(self, data, max_output_tokens):
        body = json.loads(data)
        if "cells" in body:
            self.assertEqual(max_output_tokens, 3072)
            self.assertEqual("".join(cell[1] for cell in body["cells"]), "Ada visits Jo. A scene depicts the visit.")
            value = [body["key"], [["supports", "Ada visits Jo."]],
                     [["event", "Visit", "Ada visits Jo.", "", "00200", "current", [0], {}]], [], [], []]
        else:
            self.assertEqual(max_output_tokens, 4096)
            self.assertEqual(body["original"], "Ada visits Jo. A scene depicts the visit.")
            self.assertNotIn("drafts", body)
            self.assertNotIn("key", body)
            value = {"readings": [{**content("Visit", kind="event"), "description": "Ada visits Jo.", "key": "visit",
                     "evidence": [{"quote": "Ada visits Jo.", "relation": "supports"}]}],
                     "coverage": "checked", "limits": [], "unresolved": []}
        return json.dumps(value), {"input_tokens": 100, "output_tokens": 100, "total_tokens": 200}

    def readback(self, run):
        return list(run.regions.order_by("ordinal"))

    def test_true_concurrency_and_durable_independent_caps(self):
        run = self.prepare()
        pair = Barrier(2, timeout=10)
        calls = []
        lock = Lock()

        def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
            with lock:
                calls.append(max_output_tokens)
            pair.wait()
            if max_output_tokens == 3072:
                active = AuthoringRun.objects.get(pk=run.pk)
                self.assertTrue(process_direct_wave(active.pk, active.generation, lock_current=lock_current,
                    perform_region_inference=lambda *a, **kw: self.fail("duplicate dispatch"), ground_source=ground_source))
            # Both exact caps must be reserved while both callbacks are alive.
            receipts = AuthoringBudgetAttempt.objects.filter(budget=run.budget, state="reserved")
            self.assertCountEqual(receipts.values_list("output_limit_tokens", flat=True), [3072, 4096])
            return self.valid_output(data, max_output_tokens)

        # A second barrier ensures both inspect the two live admissions before
        # either provider receipt can settle the budget row.
        inspected = Barrier(2, timeout=10)

        def synchronized_infer(*args, **kwargs):
            result = infer(*args, **kwargs)
            inspected.wait()
            return result

        mock = self.wave(run, synchronized_infer)
        self.assertEqual(mock.call_count, 2)
        self.assertCountEqual(calls, [3072, 4096])
        draft, audit, alignment, assembly = self.readback(run)
        self.assertEqual((run.state, run.error_code, run.lease_until), ("queued", "", None))
        self.assertNotIn(CLAIM_KEY, run.report)
        self.assertEqual(run.report["source_wave_metrics"]["peak_active_inference_callbacks"], 2)
        self.assertEqual(run.report["direct_stage_progress"], {"direct_draft": 1, "audit": 1, "direct_alignment": 0})
        self.assertTrue(draft.result["direct_raw_response"] and audit.result["direct_raw_response"])
        self.assertEqual([r.attempts for r in (draft, audit, alignment, assembly)], [1, 1, 0, 0])
        self.assertIsNone(alignment.result)
        self.assertIsNone(assembly.result)
        self.assertFalse(run.proposals.exists())
        self.assertCountEqual(AuthoringBudgetAttempt.objects.filter(budget=run.budget).values_list(
            "state", "output_limit_tokens", "charged_tokens"), [("settled", 3072, 200), ("settled", 4096, 200)])

    def test_budget_denied_sibling_restores_attempt_count(self):
        run = self.prepare()
        reservations = [request_reservation(run.model, *region_request(row, run), output_limit_tokens=output_cap(run, row))
                        for row in self.readback(run)[:2]]
        run.budget.limit_tokens = max(reservations)
        run.budget.save(update_fields=["limit_tokens"])
        denied = Event()

        def invoke(*args, **kwargs):
            try:
                return perform_region_inference(*args, **kwargs)
            except provider.ProviderError as error:
                if error.code == BUDGET_REVIEW_REQUIRED:
                    denied.set()
                raise

        def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
            self.assertTrue(denied.wait(10), "second operation did not reach admission")
            return self.valid_output(data, max_output_tokens)

        self.assertEqual(self.wave(run, infer, invoke=invoke).call_count, 1)
        self.assertEqual((run.state, run.error_code), ("paused", BUDGET_REVIEW_REQUIRED))
        first, second, alignment, assembly = self.readback(run)
        self.assertCountEqual([(row.attempts, row.completed_at is not None) for row in (first, second)], [(0, False), (1, True)])
        self.assertTrue(all(row.attempts == 0 and row.result is None for row in (alignment, assembly)))
        receipts = AuthoringBudgetAttempt.objects.filter(budget=run.budget)
        self.assertEqual(list(receipts.values_list("state", "charged_tokens")), [("settled", 200)])

    def test_malformed_draft_keeps_actual_receipt_and_successful_sibling(self):
        run = self.prepare()
        pair = Barrier(2, timeout=10)
        raw = '["stale key",[],[],[],[],[]]'

        def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
            pair.wait()
            if max_output_tokens == 3072:
                return raw, {"input_tokens": 100, "output_tokens": 100, "total_tokens": 200}
            return self.valid_output(data, max_output_tokens)

        self.assertEqual(self.wave(run, infer).call_count, 2)
        draft, audit, alignment, _ = self.readback(run)
        self.assertEqual(run.state, "paused")
        self.assertEqual(draft.result["raw_response"], raw)
        self.assertEqual(draft.usage["retained_raw_output_tokens"], 100)
        self.assertIsNone(draft.completed_at)
        self.assertIsNotNone(audit.completed_at)
        self.assertEqual(alignment.attempts, 0)
        self.assertEqual(run.report["direct_stage_progress"], {"direct_draft": 0, "audit": 1, "direct_alignment": 0})
        self.assertEqual(list(run.budget.attempts.values_list("state", "charged_tokens")), [("settled", 200), ("settled", 200)])
        self.assertEqual(self.action(run, "resume").status_code, 400)

    def test_unknown_provider_failure_preserves_sibling_and_holds_budget(self):
        run = self.prepare()
        pair = Barrier(2, timeout=10)

        def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
            pair.wait()
            if max_output_tokens == 3072:
                raise provider.ProviderError("synthetic_interrupted")
            return self.valid_output(data, max_output_tokens)

        self.assertEqual(self.wave(run, infer).call_count, 2)
        self.assertEqual((run.state, run.error_code), ("paused", "synthetic_interrupted"))
        draft, audit, alignment, _ = self.readback(run)
        self.assertIsNone(draft.result)
        self.assertIsNotNone(audit.completed_at)
        self.assertEqual(alignment.attempts, 0)
        unknown = run.budget.attempts.get(region=draft)
        self.assertEqual((unknown.state, unknown.charged_tokens), ("unknown", unknown.reservation_tokens))
        run.budget.refresh_from_db()
        self.assertTrue(run.budget.review_required)

    def test_cancelled_and_revised_sources_fence_late_receipts(self):
        for change in ("cancel", "source_revision"):
            with self.subTest(change=change):
                run = self.prepare()
                admitted = Barrier(2, timeout=10)
                changed = Barrier(2, timeout=10)
                replacement = uuid4()

                def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
                    admitted.wait()
                    if max_output_tokens == 3072:
                        if change == "cancel":
                            AuthoringRun.objects.filter(pk=run.pk).update(state="cancelled", generation=replacement, lease_until=None)
                        else:
                            AuthoringSession.objects.filter(pk=run.session_id).update(revision=run.source_revision + 1)
                    changed.wait()
                    return self.valid_output(data, max_output_tokens)

                self.assertEqual(self.wave(run, infer).call_count, 2)
                self.assertEqual(run.state, "cancelled" if change == "cancel" else "superseded")
                if change == "cancel":
                    self.assertEqual(run.generation, replacement)
                self.assertEqual([row.attempts for row in self.readback(run)], [1,1,0,0])
                self.assertTrue(all(row.result is None and row.completed_at is None for row in self.readback(run)))
                self.assertEqual(list(run.budget.attempts.values_list("state", "charged_tokens")), [("settled",200), ("settled",200)])

    def test_author_pause_drains_admitted_pair_without_alignment(self):
        run = self.prepare()
        admitted = Barrier(2, timeout=10)
        paused = Barrier(2, timeout=10)

        def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
            admitted.wait()
            if max_output_tokens == 3072:
                with transaction.atomic():
                    active = AuthoringRun.objects.select_for_update().get(pk=run.pk)
                    active.save(update_fields=request_pause(active))
            paused.wait()
            return self.valid_output(data, max_output_tokens)

        self.assertEqual(self.wave(run, infer).call_count, 2)
        self.assertEqual((run.state, run.error_code), ("paused", PAUSED_BY_AUTHOR))
        self.assertEqual([row.attempts for row in self.readback(run)], [1,1,0,0])
        self.assertTrue(all(row.completed_at is not None for row in self.readback(run)[:2]))

    def test_pause_during_request_preparation_prevents_late_admission(self):
        run = self.prepare()
        audit_preparing, release, skipped = Event(), Event(), Event()

        def invoke(current, region, *args, **kwargs):
            if region.stage == "audit":
                audit_preparing.set()
                self.assertTrue(release.wait(10))
            try:
                return perform_region_inference(current, region, *args, **kwargs)
            except provider.ProviderError as error:
                if error.code == ADMISSION_STOPPED:
                    skipped.set()
                raise

        def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
            self.assertEqual(max_output_tokens, 3072)
            self.assertTrue(audit_preparing.wait(10))
            with transaction.atomic():
                active = AuthoringRun.objects.select_for_update().get(pk=run.pk)
                active.save(update_fields=request_pause(active))
            release.set()
            self.assertTrue(skipped.wait(10))
            return self.valid_output(data, max_output_tokens)

        self.assertEqual(self.wave(run, infer, invoke=invoke).call_count, 1)
        self.assertEqual((run.state, run.error_code), ("paused", PAUSED_BY_AUTHOR))
        draft, audit, alignment, _ = self.readback(run)
        self.assertIsNotNone(draft.completed_at)
        self.assertEqual((audit.attempts,audit.result,audit.completed_at), (0,None,None))
        self.assertEqual(alignment.attempts, 0)
        self.assertEqual(run.budget.attempts.count(), 1)

    def test_resume_rejects_later_unresolved_sibling_and_completed_audit_hold(self):
        run = self.prepare()
        run.state, run.error_code = "paused", BUDGET_REVIEW_REQUIRED
        run.save(update_fields=["state", "error_code"])
        draft, audit, _, _ = self.readback(run)
        self.assertEqual((draft.attempts, draft.result), (0, None))
        self.assertTrue(can_resume(run))

        # The first pending draft remains pristine in every adverse case.
        audit.attempts = 1
        audit.save(update_fields=["attempts"])
        self.assertFalse(can_resume(run))
        self.assertEqual(self.action(run, "resume").status_code, 400)

        audit.attempts, audit.result = 0, {"status": "held_for_repair"}
        audit.save(update_fields=["attempts", "result"])
        self.assertFalse(can_resume(run))
        self.assertEqual(self.action(run, "resume").status_code, 400)

        audit.attempts, audit.completed_at, audit.result = 1, timezone.now(), {"quote_recovery": {"held": True}}
        audit.save(update_fields=["attempts", "completed_at", "result"])
        self.assertFalse(can_resume(run))
        self.assertEqual(self.action(run, "resume").status_code, 400)

        audit.result = {"coverage": "checked", "readings": []}
        audit.save(update_fields=["result"])
        self.assertTrue(can_resume(run))
