import json
from threading import Barrier
from unittest.mock import patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from .compact_transport import pack_output, unpack_partition_context
from .compact_output import compact_record
from .contracts import ContractError
from .models import AuthoringRecord, AuthoringRun, AuthoringSession
from .seeded_pipeline import PARTITION, ASSEMBLY, check_dispositions
from .test_contracts import content
from .test_inference_budget import BudgetFixture


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1", "CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED": "1"})
class SeededWorkflowTests(BudgetFixture, TransactionTestCase):
    def admit(self, *, with_saved_record=False, protocol=2):
        session, source = self.session()
        options = {"model": "test-model", "method": "selective", "source_ids": [source],
                   "include_workspace": False, "include_wiki": False, "synthesis_transport": "packed",
                   "experimental_optimizations": True, "seeded_parallel_mapping": True}
        path = f"/sessions/{session}"
        if with_saved_record:
            row = content("Unrelated previously saved place", kind="place")
            self.prior = AuthoringRecord.objects.create(workspace=AuthoringSession.objects.get(pk=session).workspace,
                kind=row.pop("kind"), payload=row)
            disallowed = self.post(path + "/analysis-preflight", {**options, "include_workspace": True})
            self.assertEqual(disallowed.status_code, 400, disallowed.data)
        preview = self.post(path + "/analysis-preflight", options)
        self.assertEqual(preview.status_code, 200, preview.data)
        response = self.post(path + "/runs", {**options, "connection_id": str(self.connection.pk), "allow_provider": True,
                            "preflight_token": preview.data["token"], "token_budget": 1_000_000})
        self.assertEqual(response.status_code, 202, response.data)
        run = AuthoringRun.objects.get(pk=response.data["run_id"])
        self.assertEqual(run.report["seeded_mapping_protocol"], 2)
        if protocol == 1:
            # Previously admitted runs have no version-two request pin.
            run.report.pop("seeded_mapping_protocol")
            run.save(update_fields=["report"])
        return run

    def advance_to_partitions(self, run):
        def source_model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            output, _ = self.synthetic_model(token, name, instructions, data, heartbeat=heartbeat)
            return output, {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}
        for _ in range(8):
            if run.regions.filter(stage=PARTITION).exists():
                return
            self.one_step(run, source_model)
            self.assertEqual(run.state, "queued", run.error_code)
        self.fail("Seeded mapping plan was not created")

    def test_two_parallel_batches_and_independent_global_reconciliation(self):
        run = self.admit(with_saved_record=True, protocol=1)
        prior_payload = self.prior.payload
        self.assertFalse(run.context["records"])
        self.advance_to_partitions(run)
        self.assertEqual(run.regions.filter(stage=PARTITION).count(), 2)
        barrier = Barrier(2, timeout=15)

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            context = json.loads(data)
            self.assertEqual(max_output_tokens, 16384)
            if "details" in context:
                barrier.wait()
                self.assertTrue(context["directory"])
                output = {"scope_digest": context["scope_digest"], "decisions": [
                    {"reading_id": detail["reading_id"], "action": "retain"} for detail in context["details"]]}
            else:
                context = unpack_partition_context(context)
                self.assertIn("seeded_review", context)
                dispositions = [{"hold_id": hold["hold_id"], "status": "open", "reason": "Keep open for author review.",
                                 "reading_ids": hold["reading_ids"]} for hold in context["seeded_review"]["holds"]]
                output = pack_output({"identity_merges": [], "additional_links": [], "joint_groups": [], "feedback": [],
                    "unresolved": [], "limitations": [], "context_requests": [], "confirmations": [],
                    "resynthesis_required": False, "resynthesis_reason": "",
                    "resynthesis_scope": {"mode": "none", "origin_reading_ids": [], "reading_ids": [], "candidate_ids": []},
                    "seed_dispositions": dispositions})
            return json.dumps(output), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        self.assertEqual(self.one_step(run, model).call_count, 2)
        self.assertEqual(run.report["seed_mapping_wave_metrics"]["peak_active_inference_callbacks"], 2)
        self.assertEqual(run.regions.filter(stage=PARTITION, completed_at__isnull=False).count(), 2)
        self.one_step(run, model).assert_not_called()
        self.assertTrue(run.regions.filter(stage=ASSEMBLY, completed_at__isnull=False).exists())
        self.one_step(run, model).assert_called_once()
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertEqual(run.regions.filter(stage="reconcile", completed_at__isnull=False).count(), 1)
        self.assertEqual(run.report["seeded_mapping_pipeline"]["phase"], "reviewed")
        self.assertTrue(run.proposals.exists())
        self.assertTrue(all(row.evidence for row in run.proposals.all()))
        self.prior.refresh_from_db()
        self.assertEqual(self.prior.payload, prior_payload)
        self.assertEqual(run.session.workspace.records.count(), 1)
        self.assertTrue(all(row.decision == "pending" for row in run.proposals.all()))

    def test_invalid_batch_preserves_sibling_and_stops_before_global(self):
        run = self.admit(protocol=1)
        self.advance_to_partitions(run)
        barrier = Barrier(2, timeout=15)
        starts = []

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            context = json.loads(data)
            starts.append(context["scope_digest"])
            barrier.wait()
            output = json.dumps({"scope_digest": context["scope_digest"], "decisions": [
                {"reading_id": row["reading_id"], "action": "retain"} for row in context["details"]]})
            return ("invalid-json" if context["scope_digest"] == starts[0] else output), {
                "input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        self.assertEqual(self.one_step(run, model).call_count, 2)
        self.assertEqual(run.state, "paused")
        self.assertEqual(run.regions.filter(stage=PARTITION, completed_at__isnull=False).count(), 1)
        self.assertFalse(run.regions.filter(stage=ASSEMBLY, completed_at__isnull=False).exists())
        self.assertFalse(run.proposals.exists())
        self.assertEqual(run.budget.attempts.filter(region__stage=PARTITION, state="settled").count(), 2)

    def test_grouped_mapping_covers_scope_and_preserves_saved_record(self):
        run = self.admit(with_saved_record=True)
        prior_payload = self.prior.payload
        self.advance_to_partitions(run)
        self.assertEqual(run.report["seeded_mapping_pipeline"]["version"], 2)
        self.assertEqual(run.regions.filter(stage=PARTITION).count(), 2)
        barrier = Barrier(2, timeout=15)

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            context = unpack_partition_context(json.loads(data))
            self.assertEqual(max_output_tokens, 16384)
            if "proposals" in context:
                result = {"identity_merges": [], "additional_links": [], "joint_groups": [], "feedback": [],
                          "unresolved": [], "limitations": [], "context_requests": [], "confirmations": [],
                          "resynthesis_required": False, "resynthesis_reason": "",
                          "resynthesis_scope": {"mode": "none", "origin_reading_ids": [], "reading_ids": [], "candidate_ids": []},
                          "seed_dispositions": []}
            else:
                barrier.wait()
                self.assertIn("open_readings", instructions)
                groups = {}
                for row in context["readings"]:
                    groups.setdefault(row["kind"], []).append(row)
                records = []
                for number, (kind, rows) in enumerate(groups.items()):
                    records.append(compact_record({"key": f"draft{number}", **content(rows[0]["title"], kind=kind),
                        "description": rows[0]["description"], "reading_ids": [row["key"] for row in rows],
                        "evidence_ids": [], "operation": "create", "target": "", "group": "", "requires": []}))
                result = {"records": records, "feedback": [],
                          "unresolved": [], "limitations": [], "context_requests": [{
                              "reading_ids": [context["readings"][0]["key"]],
                              "origin_reading_ids": [context["readings"][0]["key"]], "workspace_ids": [],
                              "reason": "Reconsider the already supplied reading."}], "open_readings": []}
            return json.dumps(pack_output(result)), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        self.assertEqual(self.one_step(run, model).call_count, 2)
        self.assertEqual(run.state, "queued", run.error_code)
        for region in run.regions.filter(stage=PARTITION):
            self.assertEqual(set(region.result["context_delivery"]["origin_reading_ids"]), set(region.result["reading_ids"]))
        self.one_step(run, model).assert_not_called()
        self.assertEqual(run.report["grouped_mapping_coverage"], {"mapped": 4, "open": 0})
        self.one_step(run, model).assert_called_once()
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertTrue(run.proposals.exists())
        self.assertEqual(run.report["grouped_mapping_coverage"], {"mapped": 4, "open": 0})
        self.prior.refresh_from_db()
        self.assertEqual(self.prior.payload, prior_payload)
        self.assertEqual(run.report["context_followup_metrics"]["context_followup_already_supplied"], 2)

    def test_grouped_mapping_rejects_omitted_reading_and_preserves_valid_sibling(self):
        run = self.admit()
        self.advance_to_partitions(run)
        barrier = Barrier(2, timeout=15)
        calls = []

        def model(token, name, instructions, data, *, heartbeat=None, max_output_tokens=None):
            context = unpack_partition_context(json.loads(data))
            first = context["readings"][0]["key"]
            calls.append(first)
            barrier.wait()
            opened = [] if first == calls[0] else [
                {"reading_id": row["key"], "reason": "Author decision remains open."} for row in context["readings"]]
            result = {"records": [], "feedback": [],
                      "unresolved": [], "limitations": [], "context_requests": [], "open_readings": opened}
            return json.dumps(pack_output(result)), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        self.assertEqual(self.one_step(run, model).call_count, 2)
        self.assertEqual(run.state, "paused")
        self.assertEqual(run.error_code, "grouped_mapping_incomplete_coverage")
        self.assertEqual(run.regions.filter(stage=PARTITION, completed_at__isnull=False).count(), 1)
        self.assertEqual(run.budget.attempts.filter(region__stage=PARTITION, state="settled").count(), 2)


class SeededGlobalReviewTests(SimpleTestCase):
    def test_an_asserted_merge_without_applied_identity_merge_remains_held(self):
        a = {"key": "a", "title": "A", "reading_ids": ["r1"], "links": []}
        b = {"key": "b", "title": "B", "reading_ids": ["r2"], "links": []}
        hold = {"hold_id": "H1", "candidate_ids": ["a", "b"], "reading_ids": ["r1", "r2"],
                "issue": {"code": "merge_requires_global_adjudication", "candidate_id": "a", "target": "b"}}
        assembly = {"part": {"records": [a, b]}, "holds": [hold], "context_requests": []}
        decision = {"hold_id": "H1", "status": "supported", "reading_ids": ["r1"], "reason": "Proposed identity."}
        readings = [{"key": "r1"}, {"key": "r2"}]
        with patch("cgs.authoring.seeded_pipeline.assembly_result", return_value=assembly):
            result = check_dispositions(None, [decision], readings, {"identity_merges": []}, [a, b])
            self.assertEqual(result["remaining"], 1)
            result = check_dispositions(None, [decision], readings, {"identity_merges": [{"from": "a", "to": "b"}]}, [b])
            self.assertEqual(result["remaining"], 0)
            with self.assertRaises(ContractError):
                check_dispositions(None, [], readings, {}, [a, b])
