from datetime import timedelta
from threading import Barrier, Event, Lock
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from . import provider
from .access import authority
from .analysis import claim_run, lock_current, region_request
from .contracts import ContractError
from .inference_budget import OUTPUT_LIMIT_TOKENS, budget_public, request_reservation
from .models import AuthoringConnection, AuthoringRegion, AuthoringRun, AuthoringSession, AuthoringSource, AuthoringWorkspace
from .source_wave import CLAIM_KEY, configured_source_workers, process_source_wave
from .test_inference_budget import BudgetFixture


class SourceWorkerConfigurationTests(SimpleTestCase):
    def test_default_or_invalid_value_keeps_serial_processing(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(configured_source_workers(), 1)
        for value in ("", "0", "-2", "5", "two", "2.0"):
            with self.subTest(value=value), patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": value}):
                self.assertEqual(configured_source_workers(), 1)
        with patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "2"}):
            self.assertEqual(configured_source_workers(), 2)


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "2", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class SourceWaveBudgetTests(BudgetFixture, TransactionTestCase):
    def test_explicit_compact_source_profile_grounds_exact_selected_repeat_in_extract_and_audit(self):
        import json
        from .analysis import compact_source_read_basis, source_read_basis
        from .source_compact_transport import SourceExtent, encode_response, prepare_request
        from .test_contracts import content

        session, _ = self.session(self.world_id)
        text = "Bell rang. " + " ".join(f"word{number}" for number in range(20)) + " Bell rang."
        source = self.post(f"/sessions/{session}/sources", {"kind": "transcript", "label": "Repeat fixture", "text": text})
        self.assertEqual(source.status_code, 201)
        options = {"model": "test-model", "method": "selective", "source_ids": [source.data["id"]],
                   "include_workspace": True, "include_wiki": False, "synthesis_transport": "packed",
                   "experimental_optimizations": True, "compact_source_responses": True}
        path = f"/sessions/{session}"
        with patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1"}):
            denied = self.post(path + "/analysis-preflight", {**options, "experimental_optimizations": False})
            self.assertEqual(denied.status_code, 400)
            preview = self.post(path + "/analysis-preflight", options)
            self.assertEqual(preview.status_code, 200, preview.data)
            response = self.post(path + "/runs", {**options, "connection_id": str(self.connection.pk),
                "allow_provider": True, "preflight_token": preview.data["token"], "token_budget": 200000})
        self.assertEqual(response.status_code, 202, response.data)
        run = AuthoringRun.objects.get(pk=response.data["run_id"])
        self.assertEqual(run.report["compact_source_protocol"], 2)
        self.assertEqual(run.report["read_basis"], compact_source_read_basis(2))
        self.assertNotEqual(run.report["read_basis"], compact_source_read_basis())
        self.assertNotEqual(run.report["read_basis"], source_read_basis())
        stages = []

        def compact_model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            body = json.loads(data)
            self.assertNotIn("original", body["source_metadata"])
            self.assertNotIn("original", body)
            self.assertNotIn("earlier_proposals", body)
            stage = "audit" if "Independently inventory" in instructions else "extract"
            stages.append(stage)
            extent = SourceExtent.from_source(body["source_id"], text, body["start"], body["end"])
            request = prepare_request(extent, context_basis=body["context_basis"], protocol=2)
            self.assertEqual(request.key, body["key"])
            self.assertEqual("".join(cell[1] for cell in body["cells"]), text)
            quote = "Bell rang."
            start = text.rfind(quote) if stage == "extract" else text.find(quote)
            reading = {"key": "bell", **content("Bell", kind="event"),
                       "evidence": [{"quote": quote, "relation": "supports"}]}
            output = {"readings": [reading], "coverage": "partial", "limits": ["Open sequence."], "unresolved": []}
            wire = encode_response(request, output, {"bell": [(start, start + len(quote), "supports")]})
            if stage == "extract":
                envelope = json.loads(wire)
                row = json.dumps(envelope.pop("readings")[0], separators=(",", ":"))
                wire = json.dumps(envelope)[:-1] + ',\n"readings": [\n' + row[:-1] + '\n]\n}'
            else:
                envelope = json.loads(wire)
                envelope["readings"][0][-1].append([7, [["unknown_relation", "bell", "Open", ""]]])
                wire = json.dumps(envelope)
            return wire, {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        self.one_step(run, compact_model).assert_called_once()
        self.one_step(run, compact_model).assert_not_called()
        self.one_step(run, compact_model).assert_called_once()
        self.assertEqual(stages, ["extract", "audit"])
        for stage, offset in (("extract", text.rfind("Bell rang.")), ("audit", 0)):
            result = run.regions.get(stage=stage).result
            anchors = result["readings"][0]["evidence"]
            self.assertEqual(len(anchors), 1)
            self.assertEqual((anchors[0]["start"], anchors[0]["end"], anchors[0]["quote"]),
                             (offset, offset + len("Bell rang."), "Bell rang."))
            self.assertEqual(result["read_basis"], compact_source_read_basis(2))
            if stage == "extract":
                recovery = result["source_wire_recovery"]
                self.assertEqual(len(recovery["syntax"]["inserted_closing_array_offsets"]), 1)
                self.assertNotIn("locators", recovery)
                with self.assertRaises(json.JSONDecodeError):
                    json.loads(recovery["original"])
            else:
                self.assertEqual(result["coverage"], "partial")
                self.assertEqual(result["readings"][0]["links"], [])
                self.assertEqual(len(result["source_wire_recovery"]["structure"]["held_links"]), 1)
                self.assertNotIn("syntax", result["source_wire_recovery"])
        self.assertEqual(run.budget.attempts.filter(state="settled").count(), 2)

    def test_pinned_profile_workers_override_serial_environment_and_commit_independent_sources(self):
        session, source = self.session(self.world_id)
        other = self.post(f"/sessions/{session}/sources", {"label": "Second transcript", "kind": "transcript",
                          "text": "Ada visits Jo. A scene depicts the visit."})
        self.assertEqual(other.status_code, 201)
        run = self.start_budget(session, [source, other.data["id"]], 200000)
        barrier = Barrier(2, timeout=15)

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            barrier.wait()
            output, _ = self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)
            return output, {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        with patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1"}):
            self.assertEqual(configured_source_workers(run.pk), 1)
            run.report["source_worker_limit"] = 2
            run.save(update_fields=["report"])
            self.assertEqual(configured_source_workers(run.pk), 2)
            infer = self.one_step(run, model)
        self.assertEqual(infer.call_count, 2)
        self.assertEqual(run.regions.filter(stage="extract", completed_at__isnull=False).count(), 2)
        self.assertEqual(run.report["source_wave_metrics"]["peak_active_inference_callbacks"], 2)
        self.assertEqual(run.budget.attempts.filter(state="settled").count(), 2)
        self.assertEqual(run.report["source_worker_limit"], 2)

    def test_explicit_three_worker_profile_reserves_and_finishes_three_sources(self):
        session, source = self.session(self.world_id)
        ids = [source]
        for name in ("Second", "Third"):
            response = self.post(f"/sessions/{session}/sources", {"label": name, "kind": "transcript",
                "text": "Ada visits Jo. A scene depicts the visit."})
            self.assertEqual(response.status_code, 201)
            ids.append(response.data["id"])
        path = f"/sessions/{session}"
        options = {"model": "test-model", "method": "selective", "source_ids": ids, "include_workspace": False,
                   "include_wiki": False, "synthesis_transport": "packed", "experimental_optimizations": True,
                   "parallel_workers": 3}
        with patch.dict("os.environ", {"CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1", "CGS_AUTHORING_SOURCE_WORKERS": "1"}):
            for invalid in (0, 4, True, "3"):
                self.assertEqual(self.post(path + "/analysis-preflight", {**options, "parallel_workers": invalid}).status_code, 400)
            preview = self.post(path + "/analysis-preflight", options)
            self.assertEqual(preview.status_code, 200, preview.data)
            response = self.post(path + "/runs", {**options, "connection_id": str(self.connection.pk),
                "allow_provider": True, "preflight_token": preview.data["token"], "token_budget": 250000})
            self.assertEqual(response.status_code, 202, response.data)
            run = AuthoringRun.objects.get(pk=response.data["run_id"])
            self.assertEqual(run.report["source_worker_limit"], 3)
            self.assertEqual(run.report["source_schedule"], "work-conserving-v1")
            self.assertEqual(configured_source_workers(run.pk), 3)
            barrier = Barrier(3, timeout=15)
            def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
                barrier.wait()
                return self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)
            self.assertEqual(self.one_step(run, model).call_count, 3)
        self.assertEqual(run.regions.filter(stage="extract", completed_at__isnull=False).count(), 3)
        self.assertEqual(run.report["source_wave_metrics"]["peak_active_inference_callbacks"], 3)
        self.assertEqual(run.budget.attempts.filter(state="settled").count(), 3)

    def test_two_sources_with_serial_budget_complete_without_unnecessary_pause(self):
        session, source = self.session(self.world_id)
        other = self.post(f"/sessions/{session}/sources", {"label": "Second transcript", "kind": "transcript",
                          "text": "Ada visits Jo. A scene depicts the visit."})
        self.assertEqual(other.status_code, 201)
        limit, charge = 90000, 5728
        run = self.start_budget(session, [source, other.data["id"]], limit)
        extracts = list(run.regions.filter(stage="extract").order_by("ordinal"))
        self.assertEqual(len(extracts), 2)
        reservations = [request_reservation(run.model, *region_request(region, run)) for region in extracts]
        self.assertLess(limit, sum(reservations))
        self.assertLessEqual(max(reservations) + charge, limit)
        observed = []

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            receipt = run.budget.attempts.filter(state="reserved").get()
            self.assertEqual(max_output_tokens, OUTPUT_LIMIT_TOKENS)
            self.assertEqual(receipt.reservation_tokens, request_reservation(name, instructions, data))
            self.assertEqual(receipt.output_limit_tokens, OUTPUT_LIMIT_TOKENS)
            self.assertNotIn("A preceding attempt", instructions)
            observed.append((receipt.region_id, receipt.reservation_tokens))
            output, _ = self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)
            return output, {"input_tokens": 5000, "output_tokens": 728, "total_tokens": charge}

        for index in range(2):
            self.one_step(run, model).assert_called_once()
            self.assertEqual((run.state, run.error_code), ("queued", ""))
            self.assertIsNone(run.lease_until)
            self.assertNotIn(CLAIM_KEY, run.report)
            self.assertFalse(run.report.get("failed_attempts"))
            for region in extracts:
                region.refresh_from_db()
            self.assertEqual([region.attempts for region in extracts], [1, index])
            self.assertEqual([region.completed_at is not None for region in extracts], [True, index == 1])
            receipts = list(run.budget.attempts.order_by("region__ordinal"))
            self.assertEqual([(receipt.region_id, receipt.state, receipt.reservation_tokens, receipt.charged_tokens)
                              for receipt in receipts],
                             [(region.pk, "settled", reservations[i], charge) for i, region in enumerate(extracts[:index + 1])])
            public = budget_public(run)
            self.assertEqual((public["charged_tokens"], public["reserved_tokens"], public["unknown_attempts"]),
                             (charge * (index + 1), 0, 0))
        self.assertEqual(observed, [(region.pk, reservation) for region, reservation in zip(extracts, reservations)])
        run.budget.refresh_from_db()
        self.assertEqual([entry["limit_tokens"] for entry in run.budget.approvals], [limit])
        self.assertFalse(run.proposals.exists())

    def test_pinned_source_queue_refills_after_a_settlement_with_same_cap(self):
        session, source = self.session(self.world_id)
        ids = [source]
        for index in range(2):
            added = self.post(f"/sessions/{session}/sources", {"label": f"Source {index}", "kind": "transcript",
                "text": "Ada visits Jo. A scene depicts the visit."})
            self.assertEqual(added.status_code, 201)
            ids.append(added.data["id"])
        run = self.start_budget(session, ids, 300000)
        run.report.update(source_worker_limit=2, source_schedule="work-conserving-v1")
        run.save(update_fields=["report"])
        first_pair = Barrier(2, timeout=15)
        third_started = Event()
        lock = Lock()
        claims = []

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            with lock:
                index = len(claims)
                claims.append(index)
            if index < 2:
                first_pair.wait()
            if index == 0:
                self.assertTrue(third_started.wait(15))
            if index == 2:
                self.assertEqual(run.budget.attempts.filter(state="settled").count(), 1)
                self.assertLessEqual(run.budget.attempts.filter(state="reserved").count(), 2)
                third_started.set()
            output, _ = self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)
            return output, {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        self.assertEqual(self.one_step(run, model).call_count, 3)
        self.assertEqual(run.regions.filter(stage="extract", completed_at__isnull=False).count(), 3)
        self.assertEqual(run.budget.attempts.filter(state="settled").count(), 3)
        self.assertEqual(budget_public(run)["charged_tokens"], 63)
        self.assertEqual(run.report["source_wave_metrics"]["peak_active_inference_callbacks"], 2)
        self.assertEqual(run.regions.filter(stage="plan_audit", completed_at__isnull=True).count(), 1)


class SourceWaveTests(TransactionTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="source-wave-owner")
        self.connection = AuthoringConnection.objects.create(owner=self.owner, client_id="source-wave-registration",
            subject="source-wave-subject", label="Synthetic connection", enabled=True, plan_enabled=True,
            spending_confirmed=True, catalog=[{"id": "fake", "label": "Fake"}])
        workspace = AuthoringWorkspace.objects.create(owner=self.owner)
        session = AuthoringSession.objects.create(workspace=workspace, title="Source wave")
        source = AuthoringSource.objects.create(session=session, kind="transcript", label="Synthetic", text="Ada visits Jo.",
                                               digest="test", ordinal=0)
        self.run = AuthoringRun.objects.create(session=session, connection=self.connection,
            connection_generation=self.connection.generation, model="fake", method="selective",
            source_revision=session.revision, workspace_revision=workspace.revision,
            authority=authority(self.owner.pk, None), source_ids=[str(source.pk)],
            state="running", lease_until=timezone.now() + timedelta(minutes=10), report={"synthesis_contract": 5})
        self.regions = [AuthoringRegion.objects.create(run=self.run, ordinal=ordinal, stage=stage,
                        source=source if stage in ("extract", "audit") else None, start=0,
                        end=len(source.text) if stage in ("extract", "audit") else 0)
                        for ordinal, stage in enumerate(("extract", "audit", "extract", "plan_synthesis"))]

    @staticmethod
    def ground(run, region, output):
        return {"region": region.ordinal, "reading": output}

    def wave(self, infer, *, ground=None, max_workers=2):
        with patch("cgs.authoring.source_wave.provider.access_token", return_value="synthetic") as access_token:
            handled = process_source_wave(self.run.pk, self.run.generation, max_workers=max_workers, lock_current=lock_current,
                                          perform_region_inference=infer, ground_source=ground or self.ground)
        return handled, access_token.call_count

    def readback(self):
        self.run.refresh_from_db()
        for region in self.regions:
            region.refresh_from_db()

    def test_wave_checkpoints_exact_siblings_and_same_generation_cannot_dispatch_again(self):
        pair = Barrier(2, timeout=10)
        calls = []
        calls_lock = Lock()

        def infer(run, region, generation, token):
            with calls_lock:
                calls.append(region.ordinal)
            self.assertEqual(region.attempts, 0)
            self.assertEqual(AuthoringRegion.objects.get(pk=region.pk).attempts, 1)
            pair.wait()
            if region.ordinal == 0:
                # Duplicate invocation while its sibling is in flight observes
                # the same durable wave marker and must not reserve work again.
                self.assertTrue(process_source_wave(run.pk, generation, max_workers=2, lock_current=lock_current,
                    perform_region_inference=lambda *args: self.fail("duplicate provider request"), ground_source=self.ground))
            return f"reading-{region.ordinal}", {"provider_attempts": 1, "input_tokens": 10 + region.ordinal}

        self.assertEqual(self.wave(infer), (True, 2))
        self.readback()
        self.assertCountEqual(calls, [0, 1])
        self.assertEqual(self.run.state, "queued")
        self.assertIsNone(self.run.lease_until)
        self.assertNotIn(CLAIM_KEY, self.run.report)
        wave_metrics = self.run.report["source_wave_metrics"]
        self.assertEqual({key: value for key, value in wave_metrics.items() if key != "elapsed_ms"}, {
            "waves": 1, "scheduled_regions": 2, "started_inference_callbacks": 2, "peak_active_inference_callbacks": 2,
        })
        self.assertGreaterEqual(wave_metrics["elapsed_ms"], 0)
        for region in self.regions[:2]:
            self.assertIsNotNone(region.completed_at)
            self.assertEqual(region.attempts, 1)
            self.assertEqual(region.result, {"region": region.ordinal, "reading": f"reading-{region.ordinal}"})
            self.assertEqual(region.usage, {"provider_attempts": 1, "input_tokens": 10 + region.ordinal,
                                            "completed_provider_attempts": 1})
        self.assertTrue(all(region.completed_at is None and region.attempts == 0 for region in self.regions[2:]))

    def test_terminal_provider_error_pauses_without_discarding_successful_sibling(self):
        pair = Barrier(2, timeout=10)

        def infer(run, region, generation, token):
            pair.wait()
            if region.ordinal == 0:
                failure = provider.ProviderError("subscription_sharing_usage_limit_exceeded")
                failure.usage = {"provider_attempts": 1, "input_bytes": 50}
                raise failure
            return "valid audit", {"provider_attempts": 1, "input_tokens": 11}

        self.assertEqual(self.wave(infer), (True, 2))
        self.readback()
        self.assertEqual((self.run.state, self.run.error_code), ("paused", "subscription_sharing_usage_limit_exceeded"))
        self.assertIsNone(self.regions[0].completed_at)
        self.assertEqual(self.regions[0].usage, {"provider_attempts": 1, "input_bytes": 50})
        self.assertEqual(self.regions[1].result, {"region": 1, "reading": "valid audit"})
        self.assertEqual([region.attempts for region in self.regions], [1, 1, 0, 0])
        failure = self.run.report["failed_attempts"][0]
        self.assertEqual((failure["ordinal"], failure["attempt"], failure["code"], failure["state"]),
                         (0, 1, "subscription_sharing_usage_limit_exceeded", "paused"))
        self.assertEqual(failure["usage"], {"provider_attempts": 1, "input_bytes": 50})

    def test_author_pause_lets_admitted_wave_siblings_settle_without_admitting_another_wave(self):
        self.run.report["source_schedule"] = "work-conserving-v1"
        self.run.save(update_fields=["report"])
        pair = Barrier(2, timeout=10)

        def infer(run, region, generation, token):
            pair.wait()
            if region.ordinal == 0:
                client = APIClient()
                client.force_authenticate(self.owner)
                response = client.post(f"/api/v1/authoring/sessions/{self.run.session_id}/runs/{self.run.pk}",
                                       {"operation": "pause"}, format="json")
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.data["state"], "running")
                self.assertTrue(response.data["report"]["pause_requested"])
                self.assertTrue(process_source_wave(run.pk, generation, max_workers=2, lock_current=lock_current,
                    perform_region_inference=lambda *args: self.fail("duplicate provider request"), ground_source=self.ground))
                self.assertEqual(AuthoringRun.objects.get(pk=run.pk).state, "running")
            pair.wait()
            return f"reading-{region.ordinal}", {"provider_attempts": 1, "input_tokens": 11}

        self.assertEqual(self.wave(infer), (True, 2))
        self.readback()
        self.assertEqual((self.run.state, self.run.error_code), ("paused", "paused_by_author"))
        self.assertNotIn("pause_requested", self.run.report)
        self.assertIsNone(claim_run())
        for region in self.regions[:2]:
            self.assertEqual(region.result, {"region": region.ordinal, "reading": f"reading-{region.ordinal}"})
            self.assertEqual(region.attempts, 1)
            self.assertEqual(region.usage["completed_provider_attempts"], 1)
        self.assertTrue(all(region.completed_at is None and region.attempts == 0 for region in self.regions[2:]))

    def test_expired_connection_is_disabled_after_admitted_sibling_settles(self):
        pair = Barrier(2, timeout=10)
        previous_generation = self.connection.generation

        def infer(run, region, generation, token):
            pair.wait()
            if region.ordinal == 0:
                raise provider.ProviderError("connection_expired")
            return "valid audit", {"provider_attempts": 1}

        self.assertEqual(self.wave(infer), (True, 2))
        self.readback()
        self.connection.refresh_from_db()
        self.assertEqual((self.run.state, self.run.error_code), ("paused", "connection_expired"))
        self.assertEqual(self.regions[1].result, {"region": 1, "reading": "valid audit"})
        self.assertFalse(self.connection.enabled)
        self.assertFalse(self.connection.spending_confirmed)
        self.assertNotEqual(self.connection.generation, previous_generation)

    def test_first_grounding_failure_remains_repairable(self):
        pair = Barrier(2, timeout=10)

        def infer(run, region, generation, token):
            pair.wait()
            return "synthetic output", {"provider_attempts": 1, "input_tokens": 18, "output_tokens": 8}

        def ground(run, region, output):
            if region.ordinal == 0:
                raise ContractError("unverified_source_evidence")
            return self.ground(run, region, output)

        self.assertEqual(self.wave(infer, ground=ground), (True, 2))
        self.readback()
        self.assertEqual((self.run.state, self.run.error_code), ("queued", "unverified_source_evidence"))
        self.assertEqual(self.regions[0].usage, {"provider_attempts": 1, "input_tokens": 18, "output_tokens": 8,
                                                "contract_failure_attempts": 1, "output_discarded_tokens": 8})
        self.assertIsNone(self.regions[0].completed_at)
        self.assertIsNotNone(self.regions[1].completed_at)
        failure = self.run.report["failed_attempts"][0]
        self.assertEqual((failure["ordinal"], failure["attempt"], failure["code"], failure["state"]),
                         (0, 1, "unverified_source_evidence", "queued"))

    def test_unexpected_failure_pauses_and_preserves_successful_sibling(self):
        pair = Barrier(2, timeout=10)

        def infer(run, region, generation, token):
            pair.wait()
            if region.ordinal == 0:
                raise RuntimeError("synthetic unexpected failure")
            return "valid audit", {"provider_attempts": 1}

        self.assertEqual(self.wave(infer), (True, 2))
        self.readback()
        self.assertEqual((self.run.state, self.run.error_code), ("paused", "analysis_worker_failed"))
        self.assertIsNone(self.regions[0].completed_at)
        self.assertEqual(self.regions[1].result, {"region": 1, "reading": "valid audit"})
        self.assertEqual([region.attempts for region in self.regions], [1, 1, 0, 0])

    def test_contract_failure_without_reported_output_tokens_leaves_discarded_tokens_unavailable(self):
        pair = Barrier(2, timeout=10)

        def infer(run, region, generation, token):
            pair.wait()
            return "invalid output", {"provider_attempts": 1}

        def ground(run, region, output):
            raise ContractError("unverified_source_evidence")

        self.assertEqual(self.wave(infer, ground=ground), (True, 2))
        self.readback()
        self.assertEqual(self.run.state, "queued")
        for region in self.regions[:2]:
            self.assertEqual(region.usage, {"provider_attempts": 1, "contract_failure_attempts": 1})
            self.assertIsNone(region.completed_at)

    def test_cancellation_during_wave_fences_all_late_results(self):
        pair = Barrier(2, timeout=10)
        cancelled = Barrier(2, timeout=10)
        replacement = uuid4()

        def infer(run, region, generation, token):
            pair.wait()
            if region.ordinal == 0:
                AuthoringRun.objects.filter(pk=run.pk, generation=generation).update(
                    state="cancelled", generation=replacement, lease_until=None)
            cancelled.wait()
            return "late reading", {"provider_attempts": 1, "input_tokens": 10}

        self.assertEqual(self.wave(infer), (True, 2))
        self.readback()
        self.assertEqual((self.run.state, self.run.generation), ("cancelled", replacement))
        self.assertTrue(all(region.completed_at is None and region.result is None for region in self.regions))
        self.assertEqual([region.attempts for region in self.regions], [1, 1, 0, 0])

    def test_source_revision_change_supersedes_wave_without_late_results(self):
        pair = Barrier(2, timeout=10)
        changed = Barrier(2, timeout=10)

        def infer(run, region, generation, token):
            pair.wait()
            if region.ordinal == 0:
                AuthoringSession.objects.filter(pk=run.session_id).update(revision=run.source_revision + 1)
            changed.wait()
            return "stale reading", {"provider_attempts": 1, "input_tokens": 10}

        self.assertEqual(self.wave(infer), (True, 2))
        self.readback()
        self.assertEqual((self.run.state, self.run.error_code), ("superseded", "AUTHORING_CHANGED"))
        self.assertTrue(all(region.completed_at is None and region.result is None for region in self.regions))
        self.assertEqual([region.attempts for region in self.regions], [1, 1, 0, 0])

    def test_default_older_contract_and_dependency_barrier_keep_serial_processing(self):
        def unexpected(*args):
            self.fail("unexpected provider call")

        self.assertEqual(self.wave(unexpected, max_workers=1), (False, 0))
        self.run.report["synthesis_contract"] = 4
        self.run.save(update_fields=["report"])
        self.assertEqual(self.wave(unexpected), (False, 0))
        self.run.report["synthesis_contract"] = 5
        self.run.save(update_fields=["report"])
        self.run.regions.filter(stage__in=("extract", "audit")).update(completed_at=timezone.now())
        self.assertEqual(self.wave(unexpected), (False, 0))


    def test_same_connection_has_one_run_lease_and_quota_hold_blocks_new_claims(self):
        from .source_wave import pause_queued_on_plan_limit
        other = AuthoringRun.objects.create(session=self.run.session, connection=self.connection,
            connection_generation=self.connection.generation, model=self.run.model, method=self.run.method,
            source_revision=self.run.source_revision, workspace_revision=self.run.workspace_revision,
            authority=self.run.authority, source_ids=self.run.source_ids, state="queued")
        self.assertIsNone(claim_run())
        self.run.state = "paused"
        self.run.error_code = "subscription_sharing_usage_limit_exceeded"
        self.run.lease_until = None
        self.run.save(update_fields=["state", "error_code", "lease_until"])
        self.assertIsNone(claim_run())
        pause_queued_on_plan_limit(self.connection.pk)
        other.refresh_from_db()
        self.assertEqual((other.state, other.error_code), ("paused", "account_usage_limit"))
        self.run.state, self.run.error_code = "queued", ""
        self.run.save(update_fields=["state", "error_code"])
        self.assertEqual(claim_run()[0], self.run.pk)
