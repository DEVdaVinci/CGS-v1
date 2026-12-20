from datetime import timedelta
import json
from threading import Event, Lock
from unittest.mock import patch
from uuid import uuid4

from django.db import transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from . import provider, test_checkpoint_recovery, test_workflow
from .analysis import claim_run, lock_current, process_run, region_request
from .inference_budget import (BUDGET_REVIEW_REQUIRED, MAX_BUDGET_TOKENS, OUTPUT_LIMIT_TOKENS,
    PROVIDER_ENVELOPE_ALLOWANCE, budget_public, request_reservation, reserve_attempt, settle_attempt)
from .models import AuthoringBudget, AuthoringBudgetAttempt, AuthoringRun


class BudgetFixture:
    setUp = test_workflow.AuthoringWorkflowTests.setUp
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    drain = test_workflow.AuthoringWorkflowTests.drain
    synthetic_model = staticmethod(test_workflow.AuthoringWorkflowTests.synthetic_model)

    def start_request(self, session, sources, **extra):
        return self.post(f"/sessions/{session}/runs", {"connection_id": str(self.connection.pk),
            "model": "test-model", "method": "selective", "source_ids": sources, "allow_provider": True,
            "include_workspace": True, "include_wiki": False, **extra})

    def start_budget(self, session, sources, limit):
        response = self.start_request(session, sources, token_budget=limit)
        self.assertEqual(response.status_code, 202, response.data)
        return AuthoringRun.objects.get(pk=response.data["run_id"])

    def action(self, run, operation, **extra):
        return self.post(f"/sessions/{run.session_id}/runs/{run.pk}", {"operation": operation, **extra})

    def one_step(self, run, infer):
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=infer) as mocked:
            claim = claim_run()
            self.assertIsNotNone(claim)
            self.assertEqual(claim[0], run.pk)
            process_run(*claim)
        run.refresh_from_db()
        return mocked

    def complete_with(self, run, infer):
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=infer):
            completed = self.drain(run.pk)
        return completed

    def detail(self, run):
        response = self.client.get(f"/api/v1/authoring/sessions/{run.session_id}/runs/{run.pk}")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class InferenceBudgetWorkflowTests(BudgetFixture, TestCase):
    def test_invalid_budget_is_rejected_without_run_or_approval(self):
        session, source = self.session(self.world_id)
        for value in (None, False, True, 0, -1, 1.25, "100", MAX_BUDGET_TOKENS + 1):
            with self.subTest(value=value):
                response = self.start_request(session, [source], token_budget=value)
                self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(AuthoringRun.objects.exists())
        self.assertFalse(AuthoringBudget.objects.exists())
        self.assertFalse(AuthoringBudgetAttempt.objects.exists())

    def test_initial_denial_exact_admission_and_separate_owner_expansion_resume(self):
        session, source = self.session(self.world_id)
        run = self.start_budget(session, [source], 1_000)
        self.assertEqual((run.state, run.error_code), ("paused", BUDGET_REVIEW_REQUIRED))
        with patch("cgs.authoring.analysis.provider.access_token") as access, \
                patch("cgs.authoring.analysis.provider.infer") as denied:
            self.assertIsNone(claim_run())
            access.assert_not_called()
            denied.assert_not_called()
        original = run.regions.get(stage="extract")
        self.assertEqual((original.attempts, original.usage, original.result), (0, {}, None))
        self.assertFalse(run.budget.attempts.exists())
        budget = self.detail(run)["budget"]
        self.assertEqual((budget["charged_tokens"], budget["reserved_tokens"], budget["unknown_attempts"]), (0, 0, 0))
        exact = budget["next_reservation_tokens"]
        self.assertGreater(exact, 1_000)
        self.assertFalse(budget["can_resume"])
        self.assertEqual(self.action(run, "resume").status_code, 400)
        self.assertEqual(self.action(run, "expand_budget", expected_limit_tokens=999, limit_tokens=exact).status_code, 409)
        self.assertEqual(self.action(run, "expand_budget", expected_limit_tokens=1_000, limit_tokens=exact - 1).status_code, 400)
        expanded = self.action(run, "expand_budget", expected_limit_tokens=1_000, limit_tokens=exact)
        self.assertEqual(expanded.status_code, 200, expanded.data)
        self.assertEqual(expanded.data["state"], "paused")
        self.assertTrue(expanded.data["budget"]["can_resume"])
        self.assertFalse(run.budget.attempts.exists())
        self.assertEqual(self.action(run, "resume").status_code, 200)
        observed = []

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            receipt = run.budget.attempts.get()
            observed.append((max_output_tokens, receipt.reservation_tokens, receipt.state))
            self.assertEqual(request_reservation(name, instructions, data), exact)
            self.assertNotIn("A preceding attempt", instructions)
            return self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)

        mock = self.one_step(run, model)
        mock.assert_called_once()
        self.assertEqual(observed, [(OUTPUT_LIMIT_TOKENS, exact, "reserved")])
        receipt = run.budget.attempts.get()
        self.assertEqual((receipt.state, receipt.charged_tokens, receipt.output_limit_tokens), ("settled", 21, OUTPUT_LIMIT_TOKENS))
        original.refresh_from_db()
        self.assertEqual(original.attempts, 1)
        self.assertIsNotNone(original.completed_at)
        self.assertEqual(self.detail(run)["budget"]["charged_tokens"], 21)
        run.budget.refresh_from_db()
        self.assertEqual([entry["limit_tokens"] for entry in run.budget.approvals], [1_000, exact])

    def test_contract_retry_charges_actual_usage_for_every_discarded_and_successful_attempt(self):
        session, source = self.session(self.world_id)
        run = self.start_budget(session, [source], 1_000_000)
        observed = []
        first_usage = {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20,
                       "cached_input_tokens": 3, "reasoning_tokens": 2}

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            receipt = run.budget.attempts.filter(state="reserved").get()
            self.assertEqual(max_output_tokens, OUTPUT_LIMIT_TOKENS)
            self.assertEqual(receipt.reservation_tokens, request_reservation(name, instructions, data))
            if not observed:
                observed.append(first_usage)
                return "not JSON", first_usage
            output, usage = self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)
            observed.append(usage)
            return output, usage

        final = self.complete_with(run, model)
        self.assertEqual(final.state, "complete", final.error_code)
        extract = final.regions.get(stage="extract")
        attempts = list(final.budget.attempts.filter(region=extract).order_by("created_at"))
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0].generation, attempts[1].generation)
        self.assertEqual((attempts[0].state, attempts[0].charged_tokens, attempts[0].usage), ("settled", 20, first_usage))
        self.assertEqual((attempts[1].state, attempts[1].charged_tokens), ("settled", 21))
        self.assertEqual(extract.attempts, 2)
        self.assertEqual(extract.usage["total_tokens"], 41)
        self.assertEqual(extract.usage["contract_failure_attempts"], 1)
        self.assertEqual(final.report["failed_attempts"][0]["code"], "invalid_json_output")
        self.assertEqual(final.budget.attempts.count(), len(observed))
        total = sum(usage["total_tokens"] for usage in observed)
        public = self.detail(final)["budget"]
        self.assertEqual((public["charged_tokens"], public["reserved_tokens"], public["unknown_attempts"],
                          public["remaining_tokens"]), (total, 0, 0, 1_000_000 - total))

    def test_unknown_provider_consumption_requires_larger_approval_then_separate_resume(self):
        session, source = self.session(self.world_id)
        limit = 1_000_000
        run = self.start_budget(session, [source], limit)

        def interrupted(*args, **kwargs):
            raise provider.ProviderError("interrupted_provider_stream")

        self.one_step(run, interrupted).assert_called_once()
        self.assertEqual((run.state, run.error_code), ("paused", "interrupted_provider_stream"))
        attempt = run.budget.attempts.get()
        self.assertEqual(attempt.state, "unknown")
        self.assertEqual(attempt.charged_tokens, attempt.reservation_tokens)
        self.assertEqual(attempt.usage, {})
        public = self.detail(run)["budget"]
        self.assertEqual((public["unknown_attempts"], public["reserved_tokens"], public["charged_tokens"]),
                         (1, 0, attempt.reservation_tokens))
        self.assertFalse(public["can_resume"])
        self.assertEqual(self.action(run, "resume").status_code, 400)
        self.assertEqual(self.action(run, "expand_budget", expected_limit_tokens=limit, limit_tokens=limit).status_code, 400)
        increased = limit + attempt.reservation_tokens
        expanded = self.action(run, "expand_budget", expected_limit_tokens=limit, limit_tokens=increased)
        self.assertEqual(expanded.status_code, 200, expanded.data)
        self.assertEqual(expanded.data["state"], "paused")
        self.assertEqual(expanded.data["budget"]["charged_tokens"], attempt.reservation_tokens)
        self.assertTrue(expanded.data["budget"]["can_resume"])
        self.assertEqual(self.action(run, "resume").status_code, 200)

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            self.assertEqual(max_output_tokens, OUTPUT_LIMIT_TOKENS)
            return self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)

        final = self.complete_with(run, model)
        self.assertEqual(final.state, "complete", final.error_code)
        attempt.refresh_from_db()
        self.assertEqual((attempt.state, attempt.charged_tokens), ("unknown", attempt.reservation_tokens))
        budget = final.budget
        budget.refresh_from_db()
        known = sum(receipt.charged_tokens for receipt in budget.attempts.filter(state="settled"))
        self.assertGreater(known, 0)
        self.assertEqual(self.detail(final)["budget"]["charged_tokens"], attempt.reservation_tokens + known)
        self.assertEqual(budget.approvals[-1]["accounted_tokens"], attempt.reservation_tokens)

    def test_acknowledge_unknown_receipt_within_original_limit_then_resume_explicitly(self):
        session, source = self.session(self.world_id)
        limit = 1_000_000
        run = self.start_budget(session, [source], limit)

        def interrupted(*args, **kwargs):
            raise provider.ProviderError("interrupted_provider_stream")

        self.one_step(run, interrupted).assert_called_once()
        attempt = run.budget.attempts.get()
        charge = attempt.reservation_tokens
        before = self.detail(run)["budget"]
        self.assertEqual((before["limit_tokens"], before["charged_tokens"], before["unknown_attempts"]), (limit, charge, 1))
        self.assertTrue(before["can_acknowledge"])
        self.assertFalse(before["can_resume"])
        stale = self.action(run, "acknowledge_budget", expected_limit_tokens=limit - 1,
                            expected_review_token=before["review_token"])
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assertEqual(self.detail(run)["budget"], before)
        acknowledged = self.action(run, "acknowledge_budget", expected_limit_tokens=limit,
                                   expected_review_token=before["review_token"])
        self.assertEqual(acknowledged.status_code, 200, acknowledged.data)
        self.assertEqual(acknowledged.data["state"], "paused")
        after = acknowledged.data["budget"]
        for field in ("limit_tokens", "charged_tokens", "reserved_tokens", "remaining_tokens", "unknown_attempts"):
            self.assertEqual(after[field], before[field], field)
        self.assertFalse(after["can_acknowledge"])
        self.assertTrue(after["can_resume"])
        attempt.refresh_from_db()
        self.assertEqual((attempt.state, attempt.charged_tokens), ("unknown", charge))
        run.budget.refresh_from_db()
        self.assertEqual(len(run.budget.approvals), 2)
        approval = run.budget.approvals[-1]
        self.assertEqual((approval["operation"], approval["previous_limit_tokens"], approval["limit_tokens"],
                          approval["accounted_tokens"]), ("acknowledge_usage", limit, limit, charge))
        self.assertFalse(run.budget.review_required)
        self.assertEqual(self.action(run, "acknowledge_budget", expected_limit_tokens=limit,
                                    expected_review_token=after["review_token"]).status_code, 400)
        run.budget.refresh_from_db()
        self.assertEqual(len(run.budget.approvals), 2)
        with patch("cgs.authoring.analysis.provider.infer") as infer:
            self.assertIsNone(claim_run())
            infer.assert_not_called()
        self.assertEqual(self.action(run, "resume").status_code, 200)

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            return self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)

        self.one_step(run, model).assert_called_once()
        self.assertEqual(run.budget.attempts.count(), 2)
        self.assertEqual(self.detail(run)["budget"]["charged_tokens"], charge + 21)
        self.assertEqual(self.detail(run)["budget"]["limit_tokens"], limit)

    def test_acknowledge_is_denied_when_conservative_charge_exhausts_original_limit(self):
        session, source = self.session(self.world_id)
        run = self.start_budget(session, [source], 1_000)
        exact = self.detail(run)["budget"]["next_reservation_tokens"]
        self.assertEqual(self.action(run, "expand_budget", expected_limit_tokens=1_000, limit_tokens=exact).status_code, 200)
        self.assertEqual(self.action(run, "resume").status_code, 200)

        def interrupted(*args, **kwargs):
            raise provider.ProviderError("interrupted_provider_stream")

        self.one_step(run, interrupted).assert_called_once()
        public = self.detail(run)["budget"]
        self.assertEqual((public["limit_tokens"], public["charged_tokens"], public["remaining_tokens"]), (exact, exact, 0))
        self.assertFalse(public["can_acknowledge"])
        self.assertEqual(self.action(run, "acknowledge_budget", expected_limit_tokens=exact,
                                    expected_review_token=public["review_token"]).status_code, 400)
        self.assertEqual(self.detail(run)["budget"], public)
        self.assertEqual(self.action(run, "resume").status_code, 400)

    def test_acknowledge_rejects_stale_review_token_after_late_actual_receipt_changes_displayed_use(self):
        session, source = self.session(self.world_id)
        limit = 1_000_000
        run = self.start_budget(session, [source], limit)

        def interrupted(*args, **kwargs):
            raise provider.ProviderError("interrupted_provider_stream")

        self.one_step(run, interrupted).assert_called_once()
        receipt = run.budget.attempts.get()
        displayed = self.detail(run)["budget"]
        self.assertTrue(displayed["can_acknowledge"])
        self.assertEqual((displayed["unknown_attempts"], displayed["charged_tokens"]), (1, receipt.reservation_tokens))
        settle_attempt(receipt, {"input_tokens": 35, "output_tokens": 15, "total_tokens": 50})
        current = self.detail(run)["budget"]
        self.assertEqual(current["limit_tokens"], displayed["limit_tokens"])
        self.assertEqual((current["unknown_attempts"], current["charged_tokens"]), (0, 50))
        self.assertTrue(current["can_acknowledge"])
        self.assertNotEqual(current["review_token"], displayed["review_token"])
        denied = self.action(run, "acknowledge_budget", expected_limit_tokens=limit,
                             expected_review_token=displayed["review_token"])
        self.assertEqual(denied.status_code, 409, denied.data)
        run.budget.refresh_from_db()
        self.assertEqual(len(run.budget.approvals), 1)
        self.assertTrue(run.budget.review_required)
        self.assertEqual(self.detail(run)["budget"], current)
        reviewed = self.action(run, "acknowledge_budget", expected_limit_tokens=limit,
                               expected_review_token=current["review_token"])
        self.assertEqual(reviewed.status_code, 200, reviewed.data)
        self.assertEqual(reviewed.data["state"], "paused")
        self.assertEqual(reviewed.data["budget"]["charged_tokens"], 50)
        self.assertTrue(reviewed.data["budget"]["can_resume"])
        run.budget.refresh_from_db()
        self.assertEqual(run.budget.approvals[-1]["accounted_tokens"], 50)

    def test_usable_source_output_with_unknown_receipt_pauses_at_that_completed_boundary(self):
        session, source = self.session(self.world_id)
        run = self.start_budget(session, [source], 1_000_000)

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            output, _ = self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)
            return output, {"input_tokens": 11, "output_tokens": 10}

        self.one_step(run, model).assert_called_once()
        self.assertEqual((run.state, run.error_code), ("paused", BUDGET_REVIEW_REQUIRED))
        extract = run.regions.get(stage="extract")
        self.assertIsNotNone(extract.completed_at)
        self.assertTrue(extract.result["readings"])
        self.assertFalse(run.regions.exclude(stage="extract").filter(completed_at__isnull=False).exists())
        attempt = run.budget.attempts.get()
        self.assertEqual((attempt.state, attempt.charged_tokens), ("unknown", attempt.reservation_tokens))
        self.assertEqual(attempt.usage, {"input_tokens": 11, "output_tokens": 10})
        self.assertFalse(self.detail(run)["budget"]["can_resume"])
        with patch("cgs.authoring.analysis.provider.infer") as infer:
            self.assertIsNone(claim_run())
            infer.assert_not_called()

    def test_malformed_output_with_unknown_or_exhausted_budget_does_not_queue_contract_retry(self):
        session, source = self.session(self.world_id)
        cases = [(1_000_000, {"input_tokens": 11, "output_tokens": 10}, "unknown"),
                 (100_000, {"input_tokens": 99_990, "output_tokens": 10, "total_tokens": 100_000}, "settled")]
        for limit, usage, receipt_state in cases:
            with self.subTest(receipt_state=receipt_state):
                run = self.start_budget(session, [source], limit)
                self.one_step(run, lambda *args, **kwargs: ("invalid JSON", usage)).assert_called_once()
                self.assertEqual((run.state, run.error_code), ("paused", BUDGET_REVIEW_REQUIRED))
                extract = run.regions.get(stage="extract")
                self.assertEqual(extract.attempts, 1)
                self.assertIsNone(extract.completed_at)
                self.assertIsNone(extract.result)
                attempt = run.budget.attempts.get()
                self.assertEqual(attempt.state, receipt_state)
                self.assertEqual(attempt.charged_tokens, attempt.reservation_tokens if receipt_state == "unknown" else limit)
                failed = run.report["failed_attempts"][-1]
                self.assertEqual((failed["code"], failed["state"]), ("invalid_json_output", "paused"))
                self.assertFalse(self.detail(run)["budget"]["can_resume"])
                with patch("cgs.authoring.analysis.provider.infer") as infer:
                    self.assertIsNone(claim_run())
                    infer.assert_not_called()

    def test_late_cancelled_generation_receipt_still_charges_actual_use_without_applying_result(self):
        session, source = self.session(self.world_id)
        run = self.start_budget(session, [source], 1_000_000)
        observed = []

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            receipt = run.budget.attempts.get()
            observed.append(receipt.generation)
            cancelled = self.action(run, "cancel")
            self.assertEqual(cancelled.status_code, 200, cancelled.data)
            return self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)

        self.one_step(run, model).assert_called_once()
        self.assertEqual(run.state, "cancelled")
        self.assertNotEqual(run.generation, observed[0])
        extract = run.regions.get(stage="extract")
        self.assertIsNone(extract.completed_at)
        self.assertIsNone(extract.result)
        self.assertFalse(run.proposals.exists())
        receipt = run.budget.attempts.get()
        self.assertEqual((receipt.state, receipt.charged_tokens, receipt.generation), ("settled", 21, observed[0]))
        self.assertEqual(self.detail(run)["budget"]["charged_tokens"], 21)
        settle_attempt(receipt, {"input_tokens": 100, "output_tokens": 100, "total_tokens": 200})
        receipt.refresh_from_db()
        self.assertEqual(receipt.charged_tokens, 21)
        with patch("cgs.authoring.analysis.provider.infer") as infer:
            process_run(run.pk, observed[0])
            infer.assert_not_called()

    def test_legacy_uncapped_run_omits_provider_cap_and_budget_ledger(self):
        session, source = self.session(self.world_id)
        response = self.start_request(session, [source])
        self.assertEqual(response.status_code, 202)
        run = AuthoringRun.objects.get(pk=response.data["run_id"])
        self.assertIsNone(run.budget_id)
        observed = []

        def model(*args, **kwargs):
            self.assertNotIn("max_output_tokens", kwargs)
            observed.append(True)
            return self.synthetic_model(*args, **kwargs)

        final = self.complete_with(run, model)
        self.assertEqual(final.state, "complete", final.error_code)
        self.assertTrue(observed)
        self.assertIsNone(self.detail(final)["budget"])
        self.assertFalse(AuthoringBudget.objects.exists())
        self.assertFalse(AuthoringBudgetAttempt.objects.exists())

    def test_bounded_region_admission_pins_smaller_provider_cap(self):
        from .analysis import perform_region_inference

        session, source = self.session(self.world_id)
        run = self.start_budget(session, [source], 100_000)
        run_id, generation = claim_run()
        self.assertEqual(run_id, run.pk)
        region = run.regions.get(stage="extract")
        seen = []

        def infer(token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
            receipt = AuthoringBudgetAttempt.objects.get(region=region)
            seen.append((max_output_tokens, receipt.reservation_tokens, receipt.output_limit_tokens, receipt.state))
            self.assertEqual(receipt.reservation_tokens, request_reservation(model, instructions, data, output_limit_tokens=3072))
            return "synthetic", {"input_tokens": 60, "output_tokens": 20, "total_tokens": 80}

        with patch("cgs.authoring.analysis.provider.infer", side_effect=infer):
            result, usage = perform_region_inference(run, region, generation, "synthetic", output_limit_tokens=3072)
        self.assertEqual(result, "synthetic")
        self.assertEqual(len(seen), 1)
        self.assertEqual((seen[0][0], seen[0][2], seen[0][3]), (3072, 3072, "reserved"))
        receipt = AuthoringBudgetAttempt.objects.get(region=region)
        self.assertEqual((receipt.state, receipt.charged_tokens), ("settled", 80))
        self.assertEqual(usage["total_tokens"], 80)
        for invalid in (True, 0, OUTPUT_LIMIT_TOKENS + 1):
            with self.assertRaises(ValueError):
                request_reservation(run.model, "", "", output_limit_tokens=invalid)
        with patch("cgs.authoring.analysis.provider.infer", side_effect=AssertionError):
            with self.assertRaises(provider.ProviderError):
                perform_region_inference(run, region, generation, "synthetic", output_limit_tokens=0)

    def test_exact_provider_payload_cap_and_conservative_utf8_reservation(self):
        instructions, data = "Keep exact source references.", '{"text":"an invented cafÃ©"}'
        capped = provider.inference_payload("test-model", instructions, data, OUTPUT_LIMIT_TOKENS)
        legacy = provider.inference_payload("test-model", instructions, data)
        self.assertEqual(capped, {**legacy, "max_output_tokens": OUTPUT_LIMIT_TOKENS})
        self.assertEqual(legacy, {"model": "test-model", "input": [{"role": "developer", "content": instructions},
            {"role": "user", "content": data}], "store": False, "stream": True})
        self.assertEqual(request_reservation("test-model", instructions, data),
            sum(len(value.encode("utf-8")) for value in ("test-model", instructions, data)) +
            PROVIDER_ENVELOPE_ALLOWANCE + OUTPUT_LIMIT_TOKENS)


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class InferenceBudgetConcurrentTests(BudgetFixture, TransactionTestCase):
    def test_two_source_wave_callbacks_cannot_reserve_above_shared_cumulative_cap(self):
        session, source = self.session(self.world_id)
        other = self.post(f"/sessions/{session}/sources", {"label": "Second transcript", "kind": "transcript",
                          "text": "Ada visits Jo. A scene depicts the visit."})
        self.assertEqual(other.status_code, 201)
        limit = 70_000
        run = self.start_budget(session, [source, other.data["id"]], limit)
        extracts = list(run.regions.filter(stage="extract").order_by("ordinal"))
        reservations = [request_reservation(run.model, *region_request(region, run)) for region in extracts]
        self.assertLessEqual(max(reservations), limit)
        self.assertLess(limit, sum(reservations))
        denied = Event()
        lock = Lock()
        observations = []

        def reserve(*args, **kwargs):
            receipt = reserve_attempt(*args, **kwargs)
            if receipt is None:
                denied.set()
            return receipt

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            with lock:
                observations.append(max_output_tokens)
            self.assertTrue(denied.wait(timeout=10), "Sibling admission did not reach the serialized budget check.")
            return self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)

        # Keep the admission race regression independent of the newly added
        # predictive wave sizing. Even a stale optimistic scheduling result
        # cannot authorize a second request above the real cumulative cap.
        with patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "2"}), \
                patch("cgs.authoring.source_wave.affordable_source_regions", side_effect=lambda run, regions: regions), \
                patch("cgs.authoring.inference_budget.reserve_attempt", side_effect=reserve):
            self.one_step(run, model).assert_called_once()
        self.assertEqual(observations, [OUTPUT_LIMIT_TOKENS])
        self.assertEqual((run.state, run.error_code), ("paused", BUDGET_REVIEW_REQUIRED))
        only = run.budget.attempts.get()
        self.assertEqual((only.state, only.charged_tokens), ("settled", 21))
        self.assertIn(only.reservation_tokens, reservations)
        for region in extracts:
            region.refresh_from_db()
        self.assertEqual(sum(region.completed_at is not None for region in extracts), 1)
        self.assertEqual(sorted(region.attempts for region in extracts), [0, 1])
        public = self.detail(run)["budget"]
        self.assertEqual((public["charged_tokens"], public["reserved_tokens"]), (21, 0))
        self.assertGreater(public["next_reservation_tokens"], 0)

    def test_expired_generation_unknown_reservation_is_conservative_then_late_receipt_settles_once(self):
        session, source = self.session(self.world_id)
        run = self.start_budget(session, [source], 100_000)
        claim = claim_run()
        self.assertEqual(claim[0], run.pk)
        region = run.regions.get(stage="extract")
        with transaction.atomic():
            current = lock_current(*claim)
            attempt = reserve_attempt(current, region, claim[1], 60_000)
            self.assertIsNotNone(attempt)
            self.assertIsNone(reserve_attempt(current, region, claim[1], 60_000))
        AuthoringRun.objects.filter(pk=run.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(claim_run())
        run.refresh_from_db()
        self.assertEqual((run.state, run.error_code), ("paused", "attempt_interrupted"))
        self.assertNotEqual(run.generation, claim[1])
        public = budget_public(run)
        self.assertEqual((public["charged_tokens"], public["reserved_tokens"], public["unknown_attempts"]), (60_000, 0, 1))
        self.assertFalse(public["can_resume"])
        self.assertEqual(self.action(run, "resume").status_code, 400)
        expanded = self.action(run, "expand_budget", expected_limit_tokens=100_000, limit_tokens=130_000)
        self.assertEqual(expanded.status_code, 200, expanded.data)
        self.assertEqual(expanded.data["state"], "paused")
        attempt.refresh_from_db()
        self.assertEqual((attempt.state, attempt.charged_tokens), ("unknown", 60_000))
        approved_status = budget_public(run)
        run.budget.refresh_from_db()
        approvals = run.budget.approvals.copy()
        self.assertTrue(approved_status["can_resume"])
        # A stale receipt previously accounted and acknowledged does not
        # acquire a second review hold on an equally unreported late callback.
        settle_attempt(attempt, {})
        run.budget.refresh_from_db()
        self.assertFalse(run.budget.review_required)
        self.assertEqual(run.budget.approvals, approvals)
        self.assertEqual(budget_public(run), approved_status)
        # If a later trustworthy report actually exceeds the original reserve,
        # charge its real use and hold further admission again.
        settle_attempt(attempt, {"input_tokens": 69_990, "output_tokens": 10, "total_tokens": 70_000})
        settle_attempt(attempt, {"input_tokens": 80, "output_tokens": 20, "total_tokens": 100})
        attempt.refresh_from_db()
        self.assertEqual((attempt.state, attempt.charged_tokens), ("settled", 70_000))
        self.assertEqual(run.budget.attempts.count(), 1)
        self.assertEqual(budget_public(run)["charged_tokens"], 70_000)
        self.assertFalse(budget_public(run)["can_resume"])
        run.budget.refresh_from_db()
        self.assertTrue(run.budget.review_required)
        with patch("cgs.authoring.analysis.provider.infer") as infer:
            process_run(*claim)
            infer.assert_not_called()


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class InferenceBudgetRecoveryTests(BudgetFixture, TestCase):
    # The recovery fixture contains a real ordinary API source and immutable
    # grounded checkpoint. Admit its original run with an explicit cap.
    setUp = test_checkpoint_recovery.CheckpointRecoveryTests.setUp
    recover = test_checkpoint_recovery.CheckpointRecoveryTests.recover

    def post(self, path, value, key=None):
        if path.endswith("/runs"):
            value = {**value, "token_budget": 1_000_000}
        return test_workflow.AuthoringWorkflowTests.post(self, path, value, key)

    def test_active_recovery_lineage_blocks_original_budget_expansion_and_resume(self):
        original = self.original
        budget = original.budget
        limit = budget.limit_tokens
        original_approvals = budget.approvals.copy()
        recovered = AuthoringRun.objects.get(pk=self.recover()["run_id"])
        self.assertEqual(recovered.budget_id, original.budget_id)
        self.assertEqual(recovered.state, "queued")
        status = self.detail(original)["budget"]
        self.assertTrue(status["lineage_active"])
        self.assertFalse(status["can_resume"])

        expanded = self.action(original, "expand_budget", expected_limit_tokens=limit, limit_tokens=limit + 100_000)
        self.assertEqual(expanded.status_code, 409, expanded.data)
        budget.refresh_from_db()
        self.assertEqual(budget.limit_tokens, limit)
        self.assertEqual(budget.approvals, original_approvals)
        denied = self.action(original, "resume")
        self.assertIn(denied.status_code, (400, 409), denied.data)
        original.refresh_from_db()
        self.assertEqual(original.state, "paused")
        self.assertEqual(list(AuthoringRun.objects.filter(budget=budget, state="queued").values_list("pk", flat=True)),
                         [recovered.pk])

        cancelled = self.action(recovered, "cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        self.assertFalse(self.detail(original)["budget"]["lineage_active"])
        allowed = self.action(original, "expand_budget", expected_limit_tokens=limit, limit_tokens=limit + 100_000)
        self.assertEqual(allowed.status_code, 200, allowed.data)
        self.assertEqual(allowed.data["state"], "paused")
        self.assertEqual(allowed.data["budget"]["limit_tokens"], limit + 100_000)
        self.assertEqual(self.action(original, "resume").status_code, 200)
        original.refresh_from_db()
        recovered.refresh_from_db()
        self.assertEqual((original.state, recovered.state), ("queued", "cancelled"))
        self.assertFalse(budget.attempts.exists())

    def test_active_recovery_lineage_blocks_original_budget_acknowledgement(self):
        original = self.original
        budget = original.budget
        limit = budget.limit_tokens
        approvals = budget.approvals.copy()
        recovered = AuthoringRun.objects.get(pk=self.recover()["run_id"])
        # An accounted historical unknown receipt arrives while the sibling
        # recovery is queued. The paused original cannot grant new consent.
        attempt = AuthoringBudgetAttempt.objects.create(budget=budget, region=self.extract, generation=uuid4(),
            reservation_tokens=50_000, output_limit_tokens=OUTPUT_LIMIT_TOKENS)
        settle_attempt(attempt, {})
        status = self.detail(original)["budget"]
        self.assertTrue(status["lineage_active"])
        self.assertFalse(status["can_acknowledge"])
        denied = self.action(original, "acknowledge_budget", expected_limit_tokens=limit,
                             expected_review_token=status["review_token"])
        self.assertEqual(denied.status_code, 409, denied.data)
        budget.refresh_from_db()
        self.assertEqual((budget.limit_tokens, budget.approvals, budget.review_required), (limit, approvals, True))
        self.assertEqual(self.action(recovered, "cancel").status_code, 200)
        status = self.detail(original)["budget"]
        self.assertTrue(status["can_acknowledge"])
        acknowledged = self.action(original, "acknowledge_budget", expected_limit_tokens=limit,
                                   expected_review_token=status["review_token"])
        self.assertEqual(acknowledged.status_code, 200, acknowledged.data)
        self.assertEqual(acknowledged.data["state"], "paused")
        self.assertEqual(acknowledged.data["budget"]["charged_tokens"], 50_000)
        self.assertEqual(acknowledged.data["budget"]["limit_tokens"], limit)

    def test_recovered_run_uses_same_cumulative_budget_and_copied_source_work_is_not_charged_again(self):
        original = self.original
        budget = original.budget
        self.assertIsNotNone(budget)
        # The checkpoint fixture's historic source work is synthetic. Supply
        # its matching durable historical receipt rather than charging reuse.
        AuthoringBudgetAttempt.objects.create(budget=budget, region=self.extract, generation=uuid4(),
            reservation_tokens=50_000, output_limit_tokens=OUTPUT_LIMIT_TOKENS, charged_tokens=23,
            state="settled", usage={"input_tokens": 12, "output_tokens": 11, "total_tokens": 23})
        result = self.recover()
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        self.assertEqual(recovered.budget_id, original.budget_id)
        self.assertEqual(budget_public(recovered)["charged_tokens"], 23)
        self.assertEqual(budget.attempts.count(), 1)
        self.one_step(recovered, lambda *args, **kwargs: self.fail("planning does not infer")).assert_not_called()

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            self.assertEqual(max_output_tokens, OUTPUT_LIMIT_TOKENS)
            return json.dumps({"records": [], "augmentations": [], "revisions": [], "feedback": [],
                               "unresolved": [], "limitations": []}), {"input_tokens": 31, "output_tokens": 9, "total_tokens": 40}

        self.one_step(recovered, model).assert_called_once()
        self.assertEqual(recovered.state, "queued", recovered.error_code)
        self.assertEqual(budget.attempts.count(), 2)
        self.assertEqual(budget_public(original)["charged_tokens"], 63)
        self.assertEqual(budget_public(recovered)["charged_tokens"], 63)
        self.assertEqual(budget.attempts.filter(region__run=recovered, state="settled").get().charged_tokens, 40)
        original.refresh_from_db()
        self.assertEqual(original.state, "paused")
