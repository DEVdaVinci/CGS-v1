from copy import deepcopy
import json
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings
from django.utils import timezone

from cgs.api import CgsError
from cgs.worlds.models import WorldAccess
from . import test_workflow
from .access import authority
from .analysis import claim_run, process_run, source_read_basis
from .checkpoint_recovery import PACKED_RECOVERY_PINS, checkpoint_digest, recover_mapping_checkpoint
from .contracts import canonical, grounded_region
from .models import AuthoringConnection, AuthoringReceipt, AuthoringRecord, AuthoringRegion, AuthoringRun
from .test_contracts import content, feedback_action


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class CheckpointRecoveryTests(TestCase):
    post = test_workflow.AuthoringWorkflowTests.post
    drain = test_workflow.AuthoringWorkflowTests.drain

    def setUp(self):
        test_workflow.AuthoringWorkflowTests.setUp(self)
        session = self.post("/sessions", {"title": "Checkpoint fixture", "world_id": self.world_id})
        self.assertEqual(session.status_code, 201)
        self.session_id = session.data["id"]
        passages = [f"Invented subject {index} visits a distinct location." for index in range(6)]
        source = self.post(f"/sessions/{self.session_id}/sources", {"label": "Fixture transcript", "kind": "transcript",
                            "text": " ".join(passages)})
        self.assertEqual(source.status_code, 201)
        self.source_id = source.data["id"]
        saved = content("Visit 5", kind="event")
        saved.pop("kind")
        saved["description"] = passages[5]
        manual = self.post(f"/workspaces/{session.data['workspace_id']}/records", {"kind": "event", "payload": saved,
                          "expected_revision": 0})
        self.assertEqual(manual.status_code, 201, manual.data)
        self.saved_id = manual.data["record"]["id"]
        self.saved_snapshot = AuthoringRecord.objects.filter(pk=self.saved_id).values().get()
        response = self.post(f"/sessions/{self.session_id}/runs", {"connection_id": str(self.connection.pk),
            "model": "test-model", "method": "selective", "source_ids": [self.source_id], "allow_provider": True,
            "include_workspace": True, "include_wiki": False})
        self.assertEqual(response.status_code, 202)
        self.original = AuthoringRun.objects.get(pk=response.data["run_id"])
        extract = self.original.regions.get(stage="extract")
        readings = [{"key": f"local-{index}", **content(f"Visit {index}", kind="event"), "description": passage,
                     "evidence": [{"quote": passage, "relation": "supports"}]}
                    for index, passage in enumerate(passages)]
        extract.result = grounded_region(extract, canonical({"readings": readings, "coverage": "checked", "limits": [], "unresolved": []}))
        extract.result["read_basis"] = source_read_basis()
        extract.completed_at = timezone.now()
        extract.attempts = 1
        extract.usage = {"total_tokens": 23}
        extract.save()
        self.extract = extract
        self.original.regions.filter(stage="plan_audit").update(completed_at=timezone.now(), result={"audit_scope": []})
        keys = [row["key"] for row in extract.result["readings"]]
        self.keys = keys
        records = [{"key": f"candidate-{index}", **content(f"Visit {index}", kind="event"), "description": passages[index],
                    "reading_ids": [row["key"]], "evidence_ids": [anchor["id"] for anchor in row["evidence"]],
                    "operation": "create", "target": "", "group": "", "requires": []}
                   for index, row in enumerate(extract.result["readings"][:5])]
        # Leave the genuine sixth reading as an explicit residual. An
        # unapproved confirmation could otherwise hide that remaining work.
        unmapped = [keys[5]]
        self.checkpoint = {"records": records, "feedback": [], "unresolved": [], "limitations": [],
                           "reading_ids": keys, "confirmations": []}
        self.checkpoint_hash = checkpoint_digest(self.checkpoint)
        self.ordinal = 8
        for ordinal, stage in [(2, "audit"), (5, "recheck")]:
            AuthoringRegion.objects.create(run=self.original, ordinal=ordinal, stage=stage, source_id=extract.source_id,
                start=extract.start, end=extract.end, completed_at=timezone.now(), attempts=1,
                usage={"total_tokens": 17}, result={"readings": [], "coverage": "checked", "limits": [],
                                                 "unresolved": [], "read_basis": source_read_basis()})
        for ordinal, stage, result in [
            (3, "plan_synthesis", {"reading_count": 6, "selected_reading_count": 6, "planned_regions": 1}),
            (4, "synthesize", {"candidate_checkpoint": self.checkpoint, "unmapped_readings": unmapped}),
            (6, "plan_synthesis", {"reading_count": 6, "selected_reading_count": 2, "planned_regions": 2}),
            (8, "reconcile", {"candidate_checkpoint": self.checkpoint, "unmapped_readings": unmapped}),
        ]:
            AuthoringRegion.objects.create(run=self.original, ordinal=ordinal, stage=stage, result=result,
                                            completed_at=timezone.now(), attempts=1, usage={"total_tokens": 11})
        AuthoringRegion.objects.create(run=self.original, ordinal=9, stage="plan_synthesis")
        AuthoringRegion.objects.create(run=self.original, ordinal=10, stage="recheck", source_id=extract.source_id,
                                       start=extract.start, end=extract.end)
        self.requests = [
            {"reading_ids": [keys[1]], "origin_reading_ids": [keys[0]], "workspace_ids": [], "reason": "Compare visits one and two."},
            {"reading_ids": [keys[3]], "origin_reading_ids": [keys[2]], "workspace_ids": [], "reason": "Compare visits three and four."},
        ]
        self.pending = [checkpoint_digest(row) for row in self.requests]
        self.latest_partition = AuthoringRegion.objects.create(run=self.original, ordinal=7, stage="partition",
            result={"records": [], "augmentations": [], "revisions": [], "feedback": [], "limitations": [],
                    "unresolved": [], "context_requests": self.requests[:1]},
            completed_at=timezone.now(), attempts=1, usage={"total_tokens": 11})
        self.original.report.update({"context_requests": self.requests, "scope_history": [
            {"mode": "full", "reason": "initial_or_broader_mapping", "selected": 6, "total": 6},
            {"mode": "incremental", "reason": "targeted_existing_context", "selected": 2, "total": 6}],
            "broaden_context": True, "force_full_synthesis": True})
        self.original.save(update_fields=["report"])
        paused = self.post(f"/sessions/{self.session_id}/runs/{self.original.pk}", {"operation": "pause"})
        self.assertEqual(paused.status_code, 200)
        self.original.refresh_from_db()
        self.assertEqual((self.original.state, self.original.error_code), ("paused", "paused_by_author"))

    def recover(self, key=None, **overrides):
        return recover_mapping_checkpoint(self.owner, self.session_id, key or uuid4(), **{
            "source_run_id": str(self.original.pk), "ordinal": self.ordinal,
            "expected_checkpoint_digest": self.checkpoint_hash, "pending_request_digests": self.pending,
            "selected_request_digests": self.pending[:1], **overrides})

    def original_snapshot(self):
        return (AuthoringRun.objects.filter(pk=self.original.pk).values().get(),
                list(self.original.regions.order_by("ordinal").values()))

    def test_paused_reconciled_review_is_separate_recoverable_and_saveable(self):
        from .analysis_preflight import completed_candidates, select_readings
        path = f"/sessions/{self.session_id}/runs/{self.original.pk}"
        before = self.original_snapshot()
        original_records = AuthoringRecord.objects.count()
        info = self.client.get("/api/v1/authoring" + path).data["checkpoint_review_available"]
        self.assertEqual(info, {"ordinal": self.ordinal, "digest": self.checkpoint_hash})
        data = {"operation": "review_checkpoint", "ordinal": info["ordinal"],
                "expected_checkpoint_digest": info["digest"]}
        self.connection.enabled = False
        self.connection.save(update_fields=["enabled"])
        key = uuid4()
        result = self.post(path, data, key)
        self.assertEqual(result.status_code, 201, result.data)
        receipt = self.client.get(f"/api/v1/authoring/receipts/{key}")
        self.assertEqual(receipt.data["references"], result.data)
        self.assertEqual(self.post(path, data, key).data, result.data)
        self.assertEqual(self.post(path, data).data, result.data)
        copied = AuthoringRun.objects.get(pk=result.data["run_id"])
        self.assertEqual(copied.state, "complete")
        self.assertEqual(copied.report["coverage_status"], "reported_checked")
        self.assertEqual(copied.report["mapping_coverage_status"], "requires_review")
        self.assertEqual(len(copied.report["unmapped_readings"]), 1)
        self.assertEqual(copied.proposals.count(), 6)
        self.assertTrue(all(row["decision"] == "pending" for row in copied.proposals.values("decision")))
        self.assertIsNone(copied.budget_id)
        self.assertEqual(list(copied.regions.values_list("usage", flat=True)), [{}, {}, {}])
        self.assertEqual(completed_candidates(copied.session, set(copied.source_ids), compare_context=True), [])
        reusable, _ = select_readings(copied.session, list(copied.session.sources.all()), copied.model,
            copied.method, copied.context, copied.report["read_basis"], None)
        self.assertTrue(reusable)
        self.assertFalse(set(copied.regions.values_list("id", flat=True)) & {identifier for ids in reusable.values() for identifier in ids})
        self.assertEqual(self.original_snapshot(), before)
        self.assertEqual(AuthoringRecord.objects.count(), original_records)
        copy_path = f"/sessions/{self.session_id}/runs/{copied.pk}"
        reopened = self.client.get("/api/v1/authoring" + copy_path)
        self.assertEqual(len(reopened.data["proposals"]), 6)
        selected = copied.proposals.filter(payload__title="Visit 0").get()
        exact_evidence = selected.evidence
        self.assertEqual(self.post(copy_path + "/proposals/" + str(selected.pk),
            {"decision": "accept", "expected_revision": 0}).status_code, 200)
        saved = self.post(copy_path + "/save", {"selection": [{"id": str(selected.pk), "revision": 1}]})
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(AuthoringRecord.objects.get(pk=selected.record_id).evidence, exact_evidence)
        self.assertEqual(AuthoringRecord.objects.filter(pk=self.saved_id).values().get(), self.saved_snapshot)
        self.assertEqual(self.original_snapshot(), before)

    def test_paused_review_rejects_stale_checkpoint_and_completed_later_work(self):
        path = f"/sessions/{self.session_id}/runs/{self.original.pk}"
        data = {"operation": "review_checkpoint", "ordinal": self.ordinal,
                "expected_checkpoint_digest": "0" * 64}
        self.assertEqual(self.post(path, data).status_code, 409)
        self.original.regions.filter(ordinal=9).update(completed_at=timezone.now(), result={"reading_count": 6})
        self.assertIsNone(self.client.get("/api/v1/authoring" + path).data["checkpoint_review_available"])
        self.assertEqual(self.post(path, {**data, "expected_checkpoint_digest": self.checkpoint_hash}).status_code, 409)
        self.assertEqual(self.original.session.runs.count(), 1)

    def test_paused_review_rejects_revoked_authority_and_invalid_evidence(self):
        from .analysis import run_readings
        from .incremental import reading_basis
        path = f"/sessions/{self.session_id}/runs/{self.original.pk}"
        final = self.original.regions.get(ordinal=self.ordinal)
        final.result["candidate_checkpoint"]["reading_basis"] = reading_basis(run_readings(self.original))
        final.save(update_fields=["result"])
        data = {"operation": "review_checkpoint", "ordinal": self.ordinal,
                "expected_checkpoint_digest": checkpoint_digest(final.result["candidate_checkpoint"])}
        self.client.force_authenticate(self.other)
        self.assertIn(self.post(path, data).status_code, (403, 404))
        self.client.force_authenticate(self.owner)
        old = deepcopy(self.extract.result)
        self.extract.result["readings"][0]["evidence"][0]["quote"] = "Unsupported quotation"
        self.extract.save(update_fields=["result"])
        self.assertEqual(self.post(path, data).status_code, 409)
        self.extract.result = deepcopy(old)
        self.extract.result["readings"][0]["description"] = "Altered supported meaning"
        self.extract.save(update_fields=["result"])
        self.assertEqual(self.post(path, data).status_code, 409)
        self.extract.result = old
        self.extract.save(update_fields=["result"])
        grant = WorldAccess.objects.get(world_id=self.world_id, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=False)
        self.assertIn(self.post(path, data).status_code, (403, 404, 409))
        self.assertEqual(self.original.session.runs.count(), 1)

    def packed_fixture(self):
        from .analysis import run_readings
        from .incremental import reading_basis
        from .models import AuthoringBudget
        from .structural_reconciliation import structural_review_requests
        self.checkpoint["records"][0]["time"]["domain"] = "presentation"
        self.checkpoint["records"][1]["time"]["domain"] = "world"
        self.checkpoint["records"][0]["links"] = [{"relation": "before", "target": "candidate-1",
            "role": "presentation order", "qualifier": "Earlier in the telling."}]
        readings = run_readings(self.original)
        self.checkpoint["reading_basis"] = reading_basis(readings)
        self.checkpoint_hash = checkpoint_digest(self.checkpoint)
        final = self.original.regions.get(ordinal=self.ordinal)
        final.result["candidate_checkpoint"] = self.checkpoint
        final.save(update_fields=["result"])
        self.original.report.update(PACKED_RECOVERY_PINS)
        self.original.report.update(context_followup_rounds=2, upcoming_context_requests=self.requests[:1],
            context_followup_trace=[{"ordinal": self.ordinal, "decision": "targeted", "scheduled": self.requests[:1]}])
        self.original.budget = AuthoringBudget.objects.create(limit_tokens=650000, approvals=[])
        self.original.save(update_fields=["report", "budget"])
        roots, findings, issue = structural_review_requests(self.original, self.checkpoint["records"], readings,
                                                            other_requests=self.requests[:1])
        self.assertIsNone(issue)
        self.assertEqual(len(roots), 1)
        self.assertEqual(len(findings), 1)
        return [checkpoint_digest(item) for item in roots]

    def test_packed_recovery_requires_latest_verified_root_and_stays_paused(self):
        from .models import AuthoringBudgetAttempt
        roots = self.packed_fixture()
        self.assert_denied(pending_request_digests=self.pending[:1])
        self.assert_denied(pending_request_digests=self.pending[:1], structural_request_digests=["0" * 64])
        before = self.original_snapshot()
        key = uuid4()
        result = self.recover(key, pending_request_digests=self.pending[:1], structural_request_digests=roots)
        self.assertEqual(self.recover(key, pending_request_digests=self.pending[:1], structural_request_digests=roots), result)
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        self.assertEqual(recovered.state, "paused")
        self.assertEqual(recovered.budget_id, self.original.budget_id)
        self.assertEqual(recovered.report["synthesis_transport"], "packed")
        self.assertEqual(recovered.report["checkpoint_recovery"]["affected_targets"], ["candidate-0", "candidate-1"])
        self.assertEqual(recovered.report["checkpoint_recovery"]["packed_recovery"]["structural_request_digests"], roots)
        self.assertIsNone(claim_run())
        self.assertFalse(AuthoringBudgetAttempt.objects.exists())
        self.assertEqual(self.original_snapshot(), before)
        route = f"/sessions/{self.session_id}/runs/{recovered.pk}"
        self.assertEqual(self.post(route, {"operation": "resume"}).status_code, 200)
        process_run(*claim_run())
        recovered.refresh_from_db()
        self.assertEqual(recovered.state, "queued")
        self.assertEqual(list(recovered.regions.filter(completed_at__isnull=True).values_list("stage", flat=True)),
                         ["partition", "reconcile"])
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.inference_budget.request_reservation", return_value=150001), \
                patch("cgs.authoring.analysis.provider.infer") as infer:
            process_run(*claim_run())
        infer.assert_not_called()
        recovered.refresh_from_db()
        self.assertEqual(recovered.state, "paused")
        self.assertFalse(AuthoringBudgetAttempt.objects.exists())
        self.assertEqual(self.original_snapshot(), before)

    def test_packed_recovery_rejects_changed_pin_and_checkpoint_basis(self):
        roots = self.packed_fixture()
        self.original.report["support_aware_batching"] = False
        self.original.save(update_fields=["report"])
        self.assert_denied(pending_request_digests=self.pending[:1], structural_request_digests=roots)
        self.original.report.update(PACKED_RECOVERY_PINS)
        self.original.save(update_fields=["report"])
        self.checkpoint["reading_basis"] = {}
        self.checkpoint_hash = checkpoint_digest(self.checkpoint)
        final = self.original.regions.get(ordinal=self.ordinal)
        final.result["candidate_checkpoint"] = self.checkpoint
        final.save(update_fields=["result"])
        self.assert_denied(pending_request_digests=self.pending[:1], structural_request_digests=roots)

    def test_packed_recovery_does_not_repeat_invalid_paid_response(self):
        from .models import AuthoringBudgetAttempt
        roots = self.packed_fixture()
        result = self.recover(pending_request_digests=self.pending[:1], structural_request_digests=roots)
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        route = f"/sessions/{self.session_id}/runs/{recovered.pk}"
        before = self.original_snapshot()
        self.assertEqual(self.post(route, {"operation": "resume"}).status_code, 200)
        process_run(*claim_run())
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", return_value=("invalid-json",
                      {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21})) as infer:
            process_run(*claim_run())
            recovered.refresh_from_db()
            self.assertEqual(recovered.state, "paused")
            self.assertEqual(infer.call_count, 1)
            self.assertEqual(self.post(route, {"operation": "resume"}).status_code, 200)
            process_run(*claim_run())
            self.assertEqual(infer.call_count, 1)
        receipt = AuthoringBudgetAttempt.objects.get(region__run=recovered)
        self.assertEqual((receipt.state, receipt.charged_tokens), ("settled", 21))
        self.assertEqual(self.original_snapshot(), before)

    def assert_denied(self, code="AUTHORING_CHANGED", **overrides):
        before = AuthoringRun.objects.count()
        with self.assertRaises(CgsError) as error:
            self.recover(**overrides)
        self.assertEqual(error.exception.envelope["code"], code)
        self.assertEqual(AuthoringRun.objects.count(), before)
        self.assertFalse(AuthoringReceipt.objects.filter(operation="checkpoint_recovery").exists())

    def test_recover_exact_checkpoint_then_ordinary_worker_plans_only_selected_readings(self):
        before = self.original_snapshot()
        key = uuid4()
        route = f"/sessions/{self.session_id}/recover-checkpoint"
        payload = {"source_run_id": str(self.original.pk), "ordinal": self.ordinal,
                   "expected_checkpoint_digest": self.checkpoint_hash, "pending_request_digests": self.pending,
                   "selected_request_digests": self.pending[:1], "allow_provider": False}
        denied = self.post(route, payload, key)
        self.assertEqual(denied.status_code, 400, denied.data)
        self.assertEqual(AuthoringRun.objects.count(), 1)
        response = self.post(route, {**payload, "allow_provider": True}, key)
        self.assertEqual(response.status_code, 202, response.data)
        result = response.data
        self.assertEqual(self.recover(key), result)
        self.assertEqual(AuthoringRun.objects.count(), 2)
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        receipt = self.client.get(f"/api/v1/authoring/receipts/{key}")
        self.assertEqual(receipt.status_code, 200, receipt.data)
        self.assertEqual(receipt.data["operation"], "checkpoint_recovery")
        self.assertEqual(receipt.data["references"], {"run_id": str(recovered.pk), "session_id": self.session_id})
        self.assertEqual(recovered.state, "queued")
        self.assertFalse(recovered.proposals.exists())
        self.assertEqual(recovered.source_ids, self.original.source_ids)
        self.assertEqual(recovered.context, self.original.context)
        self.assertEqual(recovered.connection_generation, self.original.connection_generation)
        self.assertEqual(recovered.authority, self.original.authority)
        self.assertEqual(recovered.report["incremental_base"], {"run_id": str(self.original.pk), "ordinal": self.ordinal})
        self.assertEqual(recovered.report["previous_candidate_basis"], recovered.report["incremental_base"])
        self.assertEqual(recovered.report["context_followup_rounds"], 2)
        self.assertTrue(recovered.report["context_global_exhausted"])
        self.assertEqual(recovered.report["synthesis_transport"], "standard")
        self.assertEqual(recovered.report["checkpoint_recovery"]["held_requests"],
                         [{"status": "recovery_unselected", "request": self.requests[1]}])
        recovery = recovered.report["checkpoint_recovery"]
        self.assertEqual(recovery["selected_reading_ids"], self.keys[:2])
        self.assertEqual(recovery["affected_targets"], ["candidate-0", "candidate-1"])
        self.assertEqual(recovery["scope_digest"], checkpoint_digest({"reading_ids": self.keys[:2],
                                                                  "affected_targets": ["candidate-0", "candidate-1"]}))
        self.assertEqual(recovery["latest_partition_request_digests"], self.pending[:1])
        self.assertEqual(recovery["source_plan_ordinal"], 6)
        trace = recovered.report["context_followup_trace"][0]
        self.assertEqual((trace["run_id"], trace["ordinal"]), (str(recovered.pk), self.ordinal + 1))
        reused = recovered.regions.get(stage="extract")
        self.assertEqual(reused.ordinal, self.extract.ordinal)
        self.assertEqual(reused.result, {**self.extract.result, "reused_from": {"run_id": str(self.original.pk), "ordinal": reused.ordinal}})
        self.assertEqual((reused.attempts, reused.usage), (0, {}))
        self.assertEqual(list(recovered.regions.values_list("stage", flat=True)), ["extract", "audit", "recheck", "plan_synthesis"])
        for part in recovered.regions.filter(stage__in=("audit", "recheck")):
            original = self.original.regions.get(ordinal=part.ordinal)
            self.assertEqual(part.result, {**original.result, "reused_from": {"run_id": str(self.original.pk), "ordinal": original.ordinal}})
            self.assertEqual((part.attempts, part.usage), (0, {}))
        self.assertFalse(recovered.regions.filter(ordinal=10).exists())
        self.assertEqual(result["selected_reading_count"], 2)
        self.assertEqual(result["total_readings"], 6)
        with patch("cgs.authoring.analysis.provider.access_token") as access, \
                patch("cgs.authoring.analysis.provider.infer") as infer:
            claim = claim_run()
            self.assertEqual(claim[0], recovered.pk)
            process_run(*claim)
            access.assert_not_called()
            infer.assert_not_called()
        recovered.refresh_from_db()
        self.assertEqual(recovered.state, "queued")
        self.assertEqual(recovered.report["synthesis_scope_ids"], self.keys[:2])
        self.assertTrue(recovered.report["context_only_mapping"])
        self.assertEqual(recovered.regions.filter(stage="partition").count(), 1)
        self.assertEqual(recovered.regions.filter(stage="reconcile").count(), 1)
        self.assertEqual(self.recover(key), result)
        self.assertEqual(self.original_snapshot(), before)

        calls = []
        global_reason = "A global comparison might need further author review."
        novel_reason = "Compare additional grounded visits beyond this recovery's authorized scope."
        corrected_title = "Invented subject zero visits a location"
        unrelated_reason = "Compare unrelated candidates outside this recovery scope."

        def model(token, name, instructions, data, **kwargs):
            context = json.loads(data)
            if "earlier_proposals" in context:
                calls.append("partition")
                reading = next(row for row in context["readings"] if row["title"] == "Visit 0")
                output = {"records": [], "augmentations": [], "feedback": [], "unresolved": [], "limitations": [],
                    "revisions": [{"target": "candidate-0", "kind": "event", "reading_ids": [reading["key"]],
                                   "reason": "Use clearer wording for the exact supported visit.", "changes": {"title": corrected_title}}]}
            elif "proposals" in context:
                calls.append("reconcile")
                index = context["reading_index"]
                handles = {dict(zip(index["columns"], cells))["title"]: dict(zip(index["columns"], cells))["key"] for cells in index["rows"]}
                feedback = feedback_action("source_reread", reading_ids=[handles["Visit 0"]], reread_reading_ids=[handles["Visit 0"]])
                output = {"identity_merges": [{"from": "candidate-2", "to": "candidate-3", "reason": unrelated_reason}],
                    "additional_links": [{"from": "candidate-4", "link": {"relation": "related_to", "target": "candidate-3",
                                          "role": "", "qualifier": unrelated_reason}}],
                    "joint_groups": [{"members": ["candidate-3", "candidate-4"], "reason": unrelated_reason}],
                    "confirmations": [{"target": self.saved_id, "kind": "event", "reading_ids": [handles["Visit 5"]],
                                       "reason": "This matches the saved visit numbered five."}], "feedback": [feedback],
                    "unresolved": [], "limitations": [], "resynthesis_required": True, "resynthesis_reason": global_reason,
                    "context_requests": [{"reading_ids": [handles["Visit 5"]], "origin_reading_ids": [handles["Visit 4"]],
                                          "reason": novel_reason}]}
            else:
                raise AssertionError("A checkpoint recovery must not dispatch another source read or full mapping.")
            return canonical(output), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            completed = self.drain(recovered.pk)
        self.assertEqual(completed.state, "complete", completed.error_code)
        self.assertEqual(calls, ["partition", "reconcile"])
        self.assertEqual(completed.proposals.count(), 6)
        self.assertTrue(all(row.evidence for row in completed.proposals.all()))
        self.assertTrue(completed.proposals.filter(payload__title=corrected_title).exists())
        final = completed.regions.get(stage="reconcile").result["candidate_checkpoint"]
        by_key = {row["key"]: row for row in final["records"]}
        self.assertEqual(by_key["candidate-0"]["title"], corrected_title)
        for original in self.checkpoint["records"][1:]:
            self.assertEqual(by_key[original["key"]], original)
        held = {item["code"]: item for item in completed.report["recovery_reconciliation_held"]}
        self.assertEqual(set(held), {"checkpoint_merge_outside_scope", "checkpoint_link_outside_scope",
                                    "checkpoint_group_outside_scope", "checkpoint_confirmation_outside_scope"})
        self.assertEqual(held["checkpoint_merge_outside_scope"]["request"],
                         {"from": "candidate-2", "to": "candidate-3", "reason": unrelated_reason})
        self.assertEqual(held["checkpoint_link_outside_scope"]["request"]["from"], "candidate-4")
        self.assertEqual(held["checkpoint_group_outside_scope"]["request"]["members"], ["candidate-3", "candidate-4"])
        confirmation = held["checkpoint_confirmation_outside_scope"]
        self.assertEqual(confirmation["operation"], "confirmation")
        self.assertEqual(confirmation["request"], {"target": self.saved_id, "kind": "event", "reading_ids": [self.keys[5]],
            "evidence_ids": [self.extract.result["readings"][5]["evidence"][0]["id"]], "reason": "This matches the saved visit numbered five."})
        self.assertFalse(final["confirmations"])
        self.assertFalse(completed.report.get("existing_confirmations"))
        self.assertEqual(completed.report["unmapped_readings"], [self.keys[5]])
        residual = completed.proposals.get(payload__title="Visit 5")
        self.assertEqual(residual.payload["commitment"], "open")
        self.assertEqual(residual.evidence, self.extract.result["readings"][5]["evidence"])
        self.assertNotEqual(str(residual.record_id), self.saved_id)
        self.assertEqual(AuthoringRecord.objects.filter(pk=self.saved_id).values().get(), self.saved_snapshot)
        self.assertEqual(completed.regions.filter(stage="plan_synthesis").count(), 1)
        self.assertEqual(completed.regions.filter(stage="recheck").count(), 1)
        self.assertEqual(completed.regions.get(stage="recheck").attempts, 0)
        self.assertEqual([item["mode"] for item in completed.report["scope_history"]], ["incremental"])
        self.assertEqual(completed.report["mapping_coverage_status"], "requires_review")
        self.assertIn(self.requests[1], completed.report["remaining_context_requests"])
        novel = next(item for item in completed.report["remaining_context_requests"] if item["reason"] == novel_reason)
        self.assertEqual(novel["reading_ids"], [self.keys[5]])
        self.assertEqual(novel["origin_reading_ids"], [self.keys[4]])
        self.assertEqual(completed.report["recovery_reread_held"][0]["reading_ids"], [self.keys[0]])
        self.assertEqual(completed.report["recovery_global_mapping_requested"], global_reason)
        self.assertEqual(completed.report["checkpoint_recovery"]["checkpoint_digest"], self.checkpoint_hash)
        self.assertEqual(self.original_snapshot(), before)

    def test_digest_request_or_broad_scope_mismatch_creates_no_run(self):
        self.assert_denied(expected_checkpoint_digest="0" * 64)
        self.assert_denied(selected_request_digests=["1" * 64])
        self.assert_denied(pending_request_digests=[*self.pending, "2" * 64])
        self.assert_denied(selected_request_digests=self.pending)

    def test_pending_inventory_cannot_omit_latest_partition_request(self):
        self.assert_denied(pending_request_digests=self.pending[1:], selected_request_digests=self.pending[1:])
        result = self.recover(pending_request_digests=self.pending[:1])
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        historical = recovered.report["checkpoint_recovery"]["historical_context_requests"]
        self.assertEqual(historical, [{"status": "historical_review_required", "request_digest": self.pending[1],
                                       "request": self.requests[1]}])
        self.assertFalse(recovered.report["checkpoint_recovery"]["held_requests"])

    def test_missing_latest_partition_requests_requires_all_historical_requests_pending(self):
        self.latest_partition.result["context_requests"] = []
        self.latest_partition.save(update_fields=["result"])
        self.assert_denied(pending_request_digests=self.pending[:1])
        result = self.recover()
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        self.assertFalse(recovered.report["checkpoint_recovery"]["historical_context_requests"])
        self.assertEqual(recovered.report["checkpoint_recovery"]["held_requests"],
                         [{"status": "recovery_unselected", "request": self.requests[1]}])

    def test_original_reading_anchor_must_still_be_exact(self):
        data = deepcopy(self.extract.result)
        data["readings"][0]["evidence"][0]["quote"] = "A fabricated replacement quote"
        self.extract.result = data
        self.extract.save(update_fields=["result"])
        self.assert_denied()

    def test_source_revision_or_connection_generation_change_blocks_recovery(self):
        self.connection.generation = uuid4()
        self.connection.save(update_fields=["generation"])
        self.assert_denied()
        self.connection.generation = self.original.connection_generation
        self.connection.save(update_fields=["generation"])
        source = self.post(f"/sessions/{self.session_id}/sources", {"label": "Additional material", "kind": "writing", "text": "New scope."})
        self.assertEqual(source.status_code, 201)
        self.assert_denied()

    def test_other_owner_or_stale_write_authority_is_rejected(self):
        with self.assertRaises(CgsError) as error:
            recover_mapping_checkpoint(self.other, self.session_id, uuid4(), source_run_id=str(self.original.pk),
                ordinal=self.ordinal, expected_checkpoint_digest=self.checkpoint_hash,
                pending_request_digests=self.pending, selected_request_digests=self.pending[:1])
        self.assertEqual(error.exception.envelope["code"], "RESOURCE_UNAVAILABLE")
        grant = WorldAccess.objects.get(world_id=self.world_id, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=False)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=True)
        self.assertNotEqual(authority(self.owner.pk, self.world_id, capability={"delegate_draft", "read_source"}),
                            self.original.authority)
        self.assert_denied()

    def test_plan_limit_and_active_job_in_same_lane_block_recovery(self):
        other = AuthoringRun.objects.create(session=self.original.session, connection=self.connection,
            connection_generation=self.original.connection_generation, model=self.original.model, source_revision=0,
            workspace_revision=0, state="paused", error_code="usage_limit")
        self.assert_denied("PLAN_USAGE_LIMIT")
        other.state, other.error_code = "queued", ""
        other.save(update_fields=["state", "error_code"])
        self.assert_denied()

    def test_another_owners_active_job_does_not_block_or_disclose_recovery(self):
        connection = AuthoringConnection.objects.create(owner=self.other, client_id="unrelated-registration",
            subject="unrelated-subject", label="Unrelated connection", plan_enabled=True, enabled=True,
            spending_confirmed=True, catalog=[{"id": "test-model", "label": "Synthetic model"}])
        self.client.force_authenticate(self.other)
        session = self.post("/sessions", {"title": "Unrelated private fixture", "world_id": None})
        self.assertEqual(session.status_code, 201)
        source = self.post(f"/sessions/{session.data['id']}/sources", {"label": "Unrelated private source", "kind": "transcript",
                           "text": "Unrelated material."})
        self.assertEqual(source.status_code, 201)
        active = self.post(f"/sessions/{session.data['id']}/runs", {"connection_id": str(connection.pk),
            "model": "test-model", "method": "selective", "source_ids": [source.data["id"]], "allow_provider": True})
        self.assertEqual(active.status_code, 202)
        other_run = AuthoringRun.objects.get(pk=active.data["run_id"])
        self.client.force_authenticate(self.owner)
        result = self.recover()
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        self.assertEqual(recovered.connection_id, self.connection.pk)
        other_run.refresh_from_db()
        self.assertEqual(other_run.state, "queued")
        self.assertNotIn(str(other_run.pk), canonical(result))
        self.assertNotIn(str(other_run.pk), canonical(recovered.report))

    def test_source_must_be_author_paused_with_verified_historical_context_pass(self):
        self.original.error_code = "attempt_interrupted"
        self.original.save(update_fields=["error_code"])
        self.assert_denied()
        self.original.error_code = "paused_by_author"
        self.original.report["scope_history"][-1]["reason"] = "initial_or_broader_mapping"
        self.original.save(update_fields=["error_code", "report"])
        self.assert_denied()

    def test_cancelled_source_requires_exact_explicit_generation_and_preserves_later_work(self):
        # Simulate completed, unreviewed work from a later mapping pass. Its
        # original result and recorded usage must remain on the cancelled run.
        plan = self.original.regions.get(ordinal=self.ordinal + 1)
        plan.result = {"reading_count": 6, "selected_reading_count": 6, "planned_regions": 2}
        plan.completed_at = timezone.now()
        plan.attempts = 1
        plan.save(update_fields=["result", "completed_at", "attempts"])
        later = self.original.regions.get(ordinal=self.ordinal + 2)
        later.stage = "partition"
        later.source_id = None
        later.start = 0
        later.end = 6
        later.result = {"records": [], "feedback": [], "unresolved": [], "limitations": ["Unreviewed later result."],
                        "augmentations": [], "revisions": []}
        later.completed_at = timezone.now()
        later.attempts = 1
        later.usage = {"input_tokens": 40, "output_tokens": 17, "total_tokens": 57}
        later.save()
        AuthoringRegion.objects.create(run=self.original, ordinal=self.ordinal + 3, stage="partition",
                                       start=6, end=6, attempts=1, usage={"total_tokens": 13})
        previous_generation = self.original.generation
        cancelled = self.post(f"/sessions/{self.session_id}/runs/{self.original.pk}", {"operation": "cancel"})
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        self.original.refresh_from_db()
        self.assertEqual(self.original.state, "cancelled")
        self.assertIsNone(self.original.lease_until)
        self.assertNotEqual(self.original.generation, previous_generation)
        before = self.original_snapshot()
        self.assert_denied()
        self.assert_denied(cancelled_generation=str(previous_generation))
        key = uuid4()
        result = self.recover(key, cancelled_generation=str(self.original.generation))
        recovered = AuthoringRun.objects.get(pk=result["run_id"])
        self.assertEqual(recovered.state, "queued")
        self.assertEqual([row.stage for row in recovered.regions.order_by("ordinal")],
                         ["extract", "audit", "recheck", "plan_synthesis"])
        self.assertFalse(recovered.proposals.exists())
        provenance = recovered.report["checkpoint_recovery"]
        self.assertEqual(provenance["source_state"], "cancelled")
        self.assertEqual(provenance["source_generation"], str(self.original.generation))
        self.assertEqual(provenance["later_completed_regions"], [{"ordinal": part.ordinal, "stage": part.stage,
            "result_digest": checkpoint_digest(part.result), "attempts": part.attempts, "usage": part.usage,
            "completed_at": part.completed_at.isoformat()} for part in (plan, later)])
        self.assertEqual(provenance["later_incomplete_region_usage"], [{"ordinal": self.ordinal + 3,
            "stage": "partition", "attempts": 1, "usage": {"total_tokens": 13}}])
        self.assertEqual(self.recover(key, cancelled_generation=str(self.original.generation)), result)
        with self.assertRaises(CgsError) as error:
            self.recover(key)
        self.assertEqual(error.exception.envelope["code"], "KEY_REUSED")
        self.assertEqual(self.original_snapshot(), before)

    def test_recovery_receipt_conflicts_and_second_key_cannot_duplicate_cancelled_recovery(self):
        key = uuid4()
        result = self.recover(key)
        with self.assertRaises(CgsError) as error:
            self.recover(key, selected_request_digests=self.pending[1:])
        self.assertEqual(error.exception.envelope["code"], "KEY_REUSED")
        cancelled = self.post(f"/sessions/{self.session_id}/runs/{result['run_id']}", {"operation": "cancel"})
        self.assertEqual(cancelled.status_code, 200)
        with self.assertRaises(CgsError) as error:
            self.recover()
        self.assertEqual(error.exception.envelope["code"], "AUTHORING_CHANGED")
        self.assertEqual(AuthoringRun.objects.count(), 2)
        self.assertEqual(self.recover(key), result)
