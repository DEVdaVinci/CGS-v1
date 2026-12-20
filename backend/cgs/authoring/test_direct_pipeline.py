"""Run the real durable worker path with synthetic, capped inference responses."""
import json
from unittest.mock import patch

from django.db import transaction
from django.test import TestCase, override_settings

from .analysis import claim_run, process_run
from .direct_pipeline import GLOBAL_REVIEW_REQUIRED, plan_regions
from .models import AuthoringBudgetAttempt, AuthoringRun, AuthoringSource
from .test_contracts import content
from .test_inference_budget import BudgetFixture


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "2", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class DirectPipelineTests(BudgetFixture, TestCase):
    def prepare(self, *, assemble_global=False, transport="standard"):
        session, source_id = self.session(self.world_id)
        run = self.start_budget(session, [source_id], 200000)
        with transaction.atomic():
            run = AuthoringRun.objects.select_for_update().get(pk=run.pk)
            # Synthetic fixture only: replace the initial standard plan before
            # any provider claim or receipt exists. No public start option yet.
            run.regions.all().delete()
            source = AuthoringSource.objects.get(pk=source_id)
            run.report["synthesis_transport"] = transport
            plan_regions(run, [source], assemble_global=assemble_global)
        return run

    def synthetic_infer(self, stages, token, model, instructions, data, *, heartbeat=None, max_output_tokens=None):
        body = json.loads(data)
        if "tables" in body and "source_context" in body:
            self.assertEqual(set(body), {"key", "cells", "tables", "source_context"})
            self.assertEqual("".join(cell[1] for cell in body["cells"]), "Ada visits Jo. A scene depicts the visit.")
            flags = ["asserted", "expressed", "strong", "unknown"]
            if "never numeric enum codes" in instructions:
                stages.append(("compact_audit", max_output_tokens))
                output = [body["key"], [["supports", "Ada visits Jo."],
                           ["supports", "A scene depicts the visit."]],
                          [["visit", "event", "Visit", "Ada visits Jo.", flags, [0], {}],
                           ["scene", "scene", "Scene", "A scene depicts the visit.", flags, [1], {}]],
                          "checked", [], []]
            else:
                stages.append(("legacy_compact_audit", max_output_tokens))
                tables = body["tables"]
                index = lambda field, value: tables[field].index(value)
                legacy_flags = "".join(str(index(field, value)) for field, value in zip(
                    ("commitment", "basis", "confidence", "domain"), flags))
                output = [body["key"], [[index("evidence", "supports"), "Ada visits Jo."],
                           [index("evidence", "supports"), "A scene depicts the visit."]],
                          [["visit", index("kind", "event"), "Visit", "Ada visits Jo.", legacy_flags, [0], {}],
                           ["scene", index("kind", "scene"), "Scene", "A scene depicts the visit.", legacy_flags, [1], {}]],
                          index("coverage", "checked"), [], []]
        elif "cells" in body:
            stages.append(("draft", max_output_tokens))
            self.assertEqual("".join(cell[1] for cell in body["cells"]), "Ada visits Jo. A scene depicts the visit.")
            output = [body["key"], [["supports", "Ada visits Jo."]],
                      [["event", "Visit", "Ada visits Jo.", "", "00200", "current", [0], {}]], [], [], []]
        elif "original" in body:
            stages.append(("audit", max_output_tokens))
            self.assertNotIn("drafts", body)
            self.assertNotIn("key", body)
            output = {"readings": [
                {**content("Visit", kind="event"), "description": "Ada visits Jo.", "key": "visit",
                 "evidence": [{"quote": "Ada visits Jo.", "relation": "supports"}]},
                {**content("Scene", kind="scene"), "description": "A scene depicts the visit.", "key": "scene",
                 "evidence": [{"quote": "A scene depicts the visit.", "relation": "supports"}]}],
                "coverage": "checked", "limits": [], "unresolved": []}
        elif "proposals" in body:
            packed = isinstance(body.get("direct_review", {}).get("issues"), dict)
            if packed:
                from .compact_transport import unpack_partition_context
                body = unpack_partition_context(body)
            stages.append(("compact_reconcile" if packed else "reconcile", max_output_tokens))
            visit = next(row for row in body["proposals"] if row["kind"] == "event")
            scene = next(row for row in body["proposals"] if row["kind"] == "scene")
            self.assertIn("direct_review", body)
            output = {"identity_merges": [], "additional_links": [{"from": scene["key"], "link": {
                "relation": "depicts", "target": visit["key"], "role": "", "qualifier": "The source states the scene depicts the visit."}}],
                "joint_groups": [], "feedback": [], "unresolved": [], "limitations": [],
                "resynthesis_required": False, "resynthesis_reason": ""}
        else:
            compact = "proofs" in body
            stages.append(("compact_alignment" if compact else "alignment", max_output_tokens))
            self.assertEqual(len(body["drafts"]), 1)
            self.assertEqual(len(body["audits"]), 2)
            direct = body["drafts"][0][4]
            visit, scene = (row[1] for row in body["audits"])
            if compact:
                direct, visit, scene = (body["proofs"][ref] for ref in (direct, visit, scene))
            shared = sorted(set(direct + visit))
            output = [body["key"], [[0, "matched", [0], shared, "Same supported visit"]],
                      [[0, "matched", [0], shared, "Same supported visit"],
                       [1, "add", [], scene, "Additional scene"]],
                      [[[], [1], "omission", scene, "Draft did not represent the scene"]]]
        return json.dumps(output), {"input_tokens": 100, "output_tokens": 100, "total_tokens": 200}


    def steps(self, run, stages, count):
        for _ in range(count):
            with (patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"),
                  patch("cgs.authoring.analysis.provider.infer", side_effect=lambda *a, **kw: self.synthetic_infer(stages, *a, **kw))):
                claim = claim_run()
                self.assertIsNotNone(claim)
                self.assertEqual(claim[0], run.pk)
                process_run(*claim)
        run.refresh_from_db()

    def test_capped_worker_stages_independent_audit_and_alignment_without_approval(self):
        run = self.prepare()
        stages = []
        self.steps(run, stages, 3)
        self.assertEqual(stages, [("draft", 3072), ("audit", 4096), ("alignment", 3072)])
        self.assertEqual((run.state, run.error_code), ("paused", GLOBAL_REVIEW_REQUIRED))
        self.assertFalse(run.proposals.exists())
        self.assertEqual(run.report["direct_stage_progress"], {"direct_draft": 1, "audit": 1, "direct_alignment": 1})
        draft, audit, alignment = list(run.regions.order_by("ordinal"))
        self.assertEqual(draft.result["direct_packet"]["status"], "provisional")
        self.assertEqual(len(audit.result["readings"]), 2)
        paired = alignment.result["direct_alignment"]
        self.assertEqual(paired["status"], "held")
        self.assertEqual(paired["audit_decisions"][1]["action"], "add")
        self.assertEqual((paired["draft_ordinal"], paired["audit_ordinal"]), (draft.ordinal, audit.ordinal))
        self.assertEqual(paired["basis"]["packet_digest"], draft.result["direct_packet"]["packet_digest"])
        self.assertTrue(all(region.result["direct_raw_response"] for region in (draft, audit, alignment)))
        receipts = AuthoringBudgetAttempt.objects.filter(budget=run.budget).order_by("region__ordinal")
        self.assertEqual(list(receipts.values_list("state", "output_limit_tokens", "charged_tokens")),
                         [("settled", 3072, 200), ("settled", 4096, 200), ("settled", 3072, 200)])
        self.assertEqual(self.action(run, "resume").status_code, 400)

    def test_invalid_response_persists_exact_raw_and_cannot_repeat(self):
        run = self.prepare()
        raw = '["invalid stale key",[],[],[],[],[]]'
        mock = self.one_step(run, lambda *args, **kwargs: (raw, {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}))
        self.assertEqual(mock.call_count, 1)
        run.refresh_from_db()
        self.assertEqual(run.state, "paused")
        first = run.regions.order_by("ordinal").first()
        self.assertIsNone(first.completed_at)
        self.assertEqual(first.result["status"], "held_for_repair")
        self.assertEqual(first.result["raw_response"], raw)
        self.assertEqual(first.usage["retained_raw_output_tokens"], 10)
        self.assertNotIn("output_discarded_tokens", first.usage)
        self.assertEqual(self.action(run, "resume").status_code, 400)
        self.assertFalse(run.proposals.exists())
        self.assertEqual(AuthoringBudgetAttempt.objects.filter(budget=run.budget).count(), 1)

    def test_global_reconciliation_creates_reviewable_linked_records_without_full_mapping(self):
        run = self.prepare(assemble_global=True)
        stages = []
        self.steps(run, stages, 3)
        self.assertFalse(run.proposals.exists())
        self.steps(run, stages, 1)
        self.assertEqual(len(stages), 3)  # assembly is entirely local
        run.refresh_from_db()
        self.assertEqual(run.state, "queued", run.error_code)
        self.assertEqual(run.report["direct_inventory"]["candidate_count"], 2)
        self.steps(run, stages, 1)
        self.assertEqual(run.state, "complete", (run.error_code, run.report.get("failed_attempts")))
        self.assertEqual([stage for stage, cap in stages], ["draft", "audit", "alignment", "reconcile"])
        self.assertEqual(run.proposals.count(), 2)
        event, scene = run.proposals.get(kind="event"), run.proposals.get(kind="scene")
        self.assertEqual(scene.payload["links"][0]["target"], str(event.record_id))
        self.assertEqual(scene.payload["links"][0]["relation"], "depicts")
        self.assertTrue(any(anchor["quote"] == "Ada visits Jo." for anchor in event.evidence))
        self.assertTrue(any(anchor["quote"] == "A scene depicts the visit." for anchor in scene.evidence))
        self.assertFalse(run.session.workspace.records.exists())
        path = f"/sessions/{run.session_id}/runs/{run.pk}"
        findings = self.client.get("/api/v1/authoring" + path + "/direct-review")
        self.assertEqual(findings.status_code, 200, findings.data)
        omission = next(item for item in findings.data["issues"] if item["category"] == "audit_risk")
        self.assertEqual(omission["subtype"], "omission")
        self.assertTrue(any(anchor["quote"] == "A scene depicts the visit." for anchor in omission["evidence"]))
        self.assertTrue(any(row["id"] == str(scene.pk) for row in omission["proposals"]))
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get("/api/v1/authoring" + path + "/direct-review").status_code, 404)
        self.client.force_authenticate(self.owner)
        choices = []
        for proposal in (event, scene):
            reviewed = self.post(f"{path}/proposals/{proposal.pk}", {"decision": "accept", "expected_revision": 0})
            self.assertEqual(reviewed.status_code, 200, reviewed.data)
            choices.append({"id": str(proposal.pk), "revision": reviewed.data["review_revision"]})
        self.assertEqual(self.post(path + "/save", {"selection": [choices[1]]}).status_code, 409)
        saved = self.post(path + "/save", {"selection": choices})
        self.assertEqual(saved.status_code, 200, saved.data)
        records = run.session.workspace.records
        self.assertEqual(records.count(), 2)
        self.assertEqual(records.get(kind="scene").payload["links"][0]["target"], str(records.get(kind="event").pk))
        preview = self.post(f"/sessions/{run.session_id}/analysis-preflight",
            {"model":run.model, "method":run.method, "source_ids":run.source_ids, "reuse_completed_reads":True})
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data["reviews"][0]["id"], str(run.pk))
        self.assertIn("interpretation strategy", preview.data["reviews"][0]["differences"])
        self.assertIsNone(preview.data["base"])
        self.assertEqual(preview.data["eligible"]["audit"], 0)
        self.assertEqual(AuthoringBudgetAttempt.objects.filter(budget=run.budget).count(), 4)

    def test_public_experimental_start_requires_gate_preview_budget_and_explicit_consent(self):
        session, source = self.session(self.world_id)
        path = f"/sessions/{session}"
        options = {"source_ids": [source], "model": "test-model", "method": "direct_draft",
                   "include_workspace": True, "include_wiki": False, "synthesis_transport": "standard",
                   "reuse_completed_reads": False}
        start = {**options, "connection_id": str(self.connection.pk), "allow_provider": True}
        with patch.dict("os.environ", {"CGS_AUTHORING_DIRECT_DRAFT_ENABLED": "0"}):
            self.assertEqual(self.post(path + "/analysis-preflight", options).status_code, 409)
        with patch.dict("os.environ", {"CGS_AUTHORING_DIRECT_DRAFT_ENABLED": "1"}):
            preview = self.post(path + "/analysis-preflight", options)
            self.assertEqual(preview.status_code, 200, preview.data)
            self.assertEqual(preview.data["direct_plan"], {"windows": 1, "source_operations": 3, "initial_global_checks": 1})
            token = preview.data["token"]
            for change in ({"token_budget": 200000, "preflight_token": token},
                           {"approve_direct_draft": True, "preflight_token": token},
                           {"approve_direct_draft": True, "token_budget": 200000}):
                self.assertEqual(self.post(path + "/runs", {**start, **change}).status_code, 400)
            created = self.post(path + "/runs", {**start, "approve_direct_draft": True,
                                "token_budget": 1, "preflight_token": token})
            self.assertEqual(created.status_code, 202, created.data)
            run = AuthoringRun.objects.get(pk=created.data["run_id"])
            self.assertEqual(run.state, "paused")
            self.assertEqual(run.report["direct_draft_pipeline"]["admission"], "public")
            self.assertEqual(list(run.regions.values_list("stage", flat=True)),
                             ["direct_draft", "audit", "direct_alignment", "direct_assembly"])
            self.assertFalse(run.budget.attempts.exists())
            self.assertEqual(AuthoringRun.objects.count(), 1)
        with patch.dict("os.environ", {"CGS_AUTHORING_DIRECT_DRAFT_ENABLED": "0"}):
            self.assertEqual(self.action(run, "resume").status_code, 400)

    def test_compact_direct_is_separately_admitted_and_preserves_grounded_review(self):
        session, source = self.session(self.world_id)
        path = f"/sessions/{session}"
        options = {"source_ids": [source], "model": "test-model", "method": "direct_draft",
                   "include_workspace": True, "include_wiki": False, "synthesis_transport": "packed",
                   "reuse_completed_reads": False}
        start = {**options, "connection_id": str(self.connection.pk), "allow_provider": True,
                 "approve_direct_draft": True, "token_budget": 200000}
        with patch.dict("os.environ", {"CGS_AUTHORING_DIRECT_DRAFT_ENABLED": "1", "CGS_AUTHORING_DIRECT_COMPACT_ENABLED": "0"}):
            self.assertEqual(self.post(path + "/analysis-preflight", options).status_code, 409)
        with patch.dict("os.environ", {"CGS_AUTHORING_DIRECT_DRAFT_ENABLED": "1", "CGS_AUTHORING_DIRECT_COMPACT_ENABLED": "1"}):
            preview = self.post(path + "/analysis-preflight", options)
            self.assertEqual(preview.status_code, 200, preview.data)
            self.assertEqual(preview.data["direct_plan"]["protocol"], "compact")
            start["preflight_token"] = preview.data["token"]
            self.assertEqual(self.post(path + "/runs", start).status_code, 400)
            created = self.post(path + "/runs", {**start, "approve_direct_compact": True})
            self.assertEqual(created.status_code, 202, created.data)
            run = AuthoringRun.objects.get(pk=created.data["run_id"])
            self.assertEqual(run.report["direct_draft_pipeline"]["protocol"], "compact")
            self.assertEqual(run.report["direct_draft_pipeline"]["audit_wire_version"], 2)
            self.assertEqual(run.report["synthesis_transport"], "packed")
            stages = []
            self.steps(run, stages, 3)
            draft, audit, alignment, assembly = list(run.regions.order_by("ordinal"))
            self.assertIn("request_key", audit.result["direct_receipt"])
            receipt = alignment.result["direct_alignment"]
            self.assertNotEqual(receipt["transport"]["request_key"], receipt["request_key"])
            self.assertEqual(receipt["transport"]["response_digest"], alignment.result["direct_receipt"]["response_digest"])
            self.assertEqual(receipt["transport"]["legacy_response_digest"], receipt["response_digest"])
            self.assertFalse(run.proposals.exists())
            self.steps(run, stages, 2)
        self.assertEqual(run.state, "complete", (run.error_code, run.report.get("failed_attempts")))
        self.assertEqual([stage for stage, _ in stages], ["draft", "compact_audit", "compact_alignment", "compact_reconcile"])
        self.assertEqual(run.proposals.count(), 2)
        event, scene = run.proposals.get(kind="event"), run.proposals.get(kind="scene")
        self.assertEqual(scene.payload["links"][0]["target"], str(event.record_id))
        self.assertTrue(any(anchor["quote"] == "Ada visits Jo." for anchor in event.evidence))
        self.assertTrue(any(anchor["quote"] == "A scene depicts the visit." for anchor in scene.evidence))
        self.assertFalse(run.session.workspace.records.exists())
        self.assertEqual(run.budget.attempts.count(), 4)

    def test_legacy_compact_plan_resumes_with_original_audit_wire(self):
        run = self.prepare(transport="packed")
        with transaction.atomic():
            run = AuthoringRun.objects.select_for_update().get(pk=run.pk)
            run.report["direct_draft_pipeline"].pop("audit_wire_version")
            run.save(update_fields=["report"])
        stages = []
        self.steps(run, stages, 1)
        self.steps(run, stages, 2)
        self.assertEqual(stages, [("draft", 3072), ("legacy_compact_audit", 4096), ("compact_alignment", 3072)])
        self.assertEqual((run.state, run.error_code), ("paused", GLOBAL_REVIEW_REQUIRED))
        self.assertNotIn("audit_wire_version", run.report["direct_draft_pipeline"])
        audit = run.regions.get(stage="audit")
        self.assertEqual([row["kind"] for row in audit.result["readings"]], ["event", "scene"])
        self.assertEqual(run.budget.attempts.count(), 3)
