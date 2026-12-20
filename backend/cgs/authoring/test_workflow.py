import json
import re
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from cgs.worlds.models import WikiEntry, WikiEvent, WorldAccess
from cgs.worlds.services import create_world
from .analysis import claim_run, legacy_source_read_basis, process_run, source_read_basis
from .compact_output import compact_reading, compact_record
from .models import AuthoringConnection, AuthoringRun, AuthoringRecord, AuthoringReceipt
from .test_contracts import content


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1"})
class AuthoringWorkflowTests(TestCase):
    def setUp(self):
        account_model = get_user_model()
        self.owner = account_model.objects.create_user(username="authoring-owner", password="test-password")
        self.other = account_model.objects.create_user(username="authoring-other", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        _, created = create_world(self.owner.pk, uuid4(), "Test authoring world")
        self.world_id = created["world"]["id"]
        self.connection = AuthoringConnection.objects.create(owner=self.owner, client_id="test-registration",
            subject="test-subject", label="Test connection", plan_enabled=True, enabled=True, spending_confirmed=True,
            catalog=[{"id": "test-model", "label": "Synthetic model"}])

    def post(self, path, value, key=None):
        return self.client.post("/api/v1/authoring" + path, value, format="json",
                                HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))

    def session(self, world_id=None):
        response = self.post("/sessions", {"title": "Unstructured notes", "world_id": world_id})
        self.assertEqual(response.status_code, 201, response.data)
        session = response.data["id"]
        response = self.post(f"/sessions/{session}/sources", {"label": "Transcript", "kind": "transcript",
                                                              "text": "Ada visits Jo. A scene depicts the visit."})
        self.assertEqual(response.status_code, 201, response.data)
        return session, response.data["id"]

    def start(self, session, source):
        response = self.post(f"/sessions/{session}/runs", {
            "connection_id": str(self.connection.pk), "model": "test-model", "method": "selective",
            "source_ids": [source], "allow_provider": True, "include_workspace": True, "include_wiki": True,
        })
        self.assertEqual(response.status_code, 202, response.data)
        return response.data["run_id"]

    @staticmethod
    def evidence_handles(readings, submitted):
        handles = list(dict.fromkeys(anchor if isinstance(anchor, str) else anchor["id"]
                                     for reading in readings for anchor in reading["evidence"]))
        if "evidence_table" in submitted:
            assert all(handle in submitted["evidence_table"] for handle in handles)
        return handles

    @staticmethod
    def earlier_rows(submitted):
        earlier = submitted.get("earlier_proposals", [])
        if isinstance(earlier, dict):
            index = earlier["index"]
            return [dict(zip(index["columns"], row)) for row in index["rows"]]
        return earlier

    @staticmethod
    def synthetic_model(token, model, instructions, data, *, heartbeat=None):
        data = json.loads(data)
        compact = "For each reading or proposed record" in instructions
        if "original" in data:
            response = {"readings": [
                {"key": "visit", **content("Visit", kind="event"), "description": "Ada visits Jo.",
                 "evidence": [{"quote": "Ada visits Jo.", "relation": "supports"}]},
                {"key": "scene", **content("Visit scene", kind="scene"), "description": "A scene depicts the visit.",
                 "links": [{"relation": "depicts", "target": "visit", "role": "", "qualifier": ""}],
                 "evidence": [{"quote": "A scene depicts the visit.", "relation": "supports"}]},
            ], "coverage": "checked", "unresolved": [], "limits": []}
            if compact:
                response["readings"] = [compact_reading(row) for row in response["readings"]]
        elif "proposals" in data:
            response = {"identity_merges": [], "additional_links": [], "joint_groups": [],
                        "feedback": [], "unresolved": [], "limitations": []}
            if "resynthesis_required" in instructions:
                response.update(resynthesis_required=False, resynthesis_reason="")
        elif instructions.startswith("Derive ideas and context"):
            response = {"connections": [], "feedback": [], "unresolved": [], "limitations": []}
        else:
            readings = data["readings"]
            response = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
            earlier = {row["title"]: row for row in AuthoringWorkflowTests.earlier_rows(data)}
            partition = "earlier_proposals" in data
            if partition:
                response["augmentations"] = []
                if compact:
                    response["revisions"] = []
            for kind, key in (("event", "visit"), ("scene", "scene")):
                relevant = [r for r in readings if r["kind"] == kind]
                if not relevant:
                    continue
                reading = relevant[0]
                support = {"reading_ids": [r["key"] for r in relevant],
                           "evidence_ids": AuthoringWorkflowTests.evidence_handles(relevant, data)}
                if reading["title"] in earlier:
                    response["augmentations"].append({"target": earlier[reading["title"]]["key"], "kind": kind,
                                                       "reason": "Same supported identity", **support})
                    continue
                record = {"key": key, **content(reading["title"], kind=kind),
                          "description": reading["description"], **support,
                          "operation": "create", "target": "", "group": "visit", "requires": []}
                if kind == "scene":
                    record["links"] = [{"relation": "depicts", "target": earlier.get("Visit", {}).get("key", "visit"),
                                        "role": "", "qualifier": ""}]
                response["records"].append(compact_record(record) if compact else record)
        return json.dumps(response), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

    def drain(self, run_id):
        # The optimized planner can append audits, targeted rereads, partitions
        # and reconciliation dynamically. Work the ordinary claim path to terminal.
        for _ in range(160):
            run = AuthoringRun.objects.get(pk=run_id)
            if run.state in ("complete", "paused", "failed", "superseded", "cancelled"):
                return run
            claim = claim_run()
            self.assertIsNotNone(claim, run.state)
            process_run(*claim)
        self.fail("Worker did not reach a terminal state within the fixture bound.")

    def complete(self, run_id, model=None):
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model or self.synthetic_model):
            run = self.drain(run_id)
        self.assertEqual(run.state, "complete", run.error_code)
        return run

    def approve(self, session, run, proposal):
        response = self.post(f"/sessions/{session}/runs/{run.id}/proposals/{proposal.id}",
                             {"decision": "accept", "expected_revision": proposal.review_revision})
        self.assertEqual(response.status_code, 200, response.data)
        proposal.refresh_from_db()
        return {"id": str(proposal.id), "revision": proposal.review_revision}

    def test_pause_queued_and_running_before_reservation_without_provider_work(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)
        path = f"/sessions/{session}/runs/{run_id}"
        run = AuthoringRun.objects.get(pk=run_id)
        previous = run.generation
        paused = self.post(path, {"operation": "pause"})
        self.assertEqual(paused.status_code, 200, paused.data)
        run.refresh_from_db()
        self.assertEqual((run.state, run.error_code), ("paused", "paused_by_author"))
        self.assertNotEqual(run.generation, previous)
        generation = run.generation
        self.assertEqual(self.post(path, {"operation": "pause"}).status_code, 200)
        run.refresh_from_db()
        self.assertEqual(run.generation, generation)
        self.assertIsNone(claim_run())
        self.assertEqual(self.post(path, {"operation": "resume"}).status_code, 200)
        claim = claim_run()
        self.assertEqual(self.post(path, {"operation": "pause"}).status_code, 200)
        run.refresh_from_db()
        self.assertEqual((run.state, run.generation), ("running", claim[1]))
        self.assertTrue(run.report["pause_requested"])
        with patch("cgs.authoring.analysis.provider.access_token") as token, \
                patch("cgs.authoring.analysis.provider.infer") as infer:
            process_run(*claim)
        token.assert_not_called()
        infer.assert_not_called()
        run.refresh_from_db()
        self.assertEqual((run.state, run.error_code), ("paused", "paused_by_author"))
        self.assertNotIn("pause_requested", run.report)
        self.assertFalse(run.regions.filter(attempts__gt=0).exists())
        self.assertEqual(self.post(path, {"operation": "resume"}).status_code, 200)
        self.complete(run_id)

    def test_pause_during_serial_inference_retains_exact_completed_region_and_resumes(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)
        path = f"/sessions/{session}/runs/{run_id}"
        claim = claim_run()

        def model(*args, **kwargs):
            response = self.post(path, {"operation": "pause"})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data["state"], "running")
            self.assertTrue(response.data["report"]["pause_requested"])
            return self.synthetic_model(*args, **kwargs)

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model) as infer:
            process_run(*claim)
        self.assertEqual(infer.call_count, 1)
        run = AuthoringRun.objects.get(pk=run_id)
        self.assertEqual((run.state, run.error_code), ("paused", "paused_by_author"))
        self.assertIsNone(claim_run())
        self.assertNotIn("pause_requested", run.report)
        first = run.regions.get(ordinal=0)
        self.assertIsNotNone(first.completed_at)
        self.assertEqual(first.attempts, 1)
        self.assertEqual(first.usage["total_tokens"], 21)
        result, usage, completed = first.result, first.usage, first.completed_at
        self.assertEqual(self.post(path, {"operation": "resume"}).status_code, 200)
        self.complete(run_id)
        first.refresh_from_db()
        self.assertEqual((first.result, first.usage, first.completed_at, first.attempts), (result, usage, completed, 1))

    def test_run_controls_cannot_disclose_source_report_after_source_permission_revoked(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)
        grant = WorldAccess.objects.get(world_id=self.world_id, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(role="editor", capabilities=["edit_world"])
        path = f"/sessions/{session}/runs/{run_id}"
        self.assertEqual(self.client.get("/api/v1/authoring" + path).status_code, 403)
        for operation in ("pause", "cancel", "resume"):
            response = self.post(path, {"operation": operation})
            self.assertEqual(response.status_code, 403, response.data)
            self.assertNotIn("report", response.data)
        self.assertEqual(AuthoringRun.objects.get(pk=run_id).state, "queued")

    def test_failed_attempt_origin_survives_resolved_run_and_saved_revision(self):
        session, source = self.session(self.world_id)
        attempts = 0

        def model(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return "invalid structured response", {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20}
            return self.synthetic_model(*args, **kwargs)

        run = self.complete(self.start(session, source), model)
        history = run.report["failed_attempts"]
        self.assertEqual(len(history), 1)
        failed = history[0]
        self.assertEqual((failed["ordinal"], failed["stage"], failed["attempt"], failed["code"], failed["state"]),
                         (0, "extract", 1, "invalid_json_output", "queued"))
        self.assertEqual(failed["usage"]["output_discarded_tokens"], 7)
        self.assertEqual(run.error_code, "")
        selection = [self.approve(session, run, proposal) for proposal in run.proposals.all()]
        saved = self.post(f"/sessions/{session}/runs/{run.pk}/save", {"selection": selection})
        self.assertEqual(saved.status_code, 200, saved.data)
        record_id = saved.data["effects"][0]["id"]
        record = AuthoringRecord.objects.get(pk=record_id)
        detail = self.client.get(f"/api/v1/authoring/workspaces/{record.workspace_id}/records/{record_id}")
        self.assertEqual(detail.status_code, 200, detail.data)
        revision = detail.data["history"][0]
        self.assertEqual(revision["proposal_run_id"], str(run.pk))
        self.assertEqual(revision["proposal_session_id"], session)
        self.assertTrue(revision["proposal_id"])
        reopened = self.client.get(f"/api/v1/authoring/sessions/{session}/runs/{run.pk}")
        self.assertEqual(reopened.data["report"]["failed_attempts"], history)

    def test_optional_invalid_context_request_does_not_repeat_grounded_partition(self):
        session, source = self.session(self.world_id)
        injected = False

        def model(token, name, instructions, data, **kwargs):
            nonlocal injected
            response, usage = self.synthetic_model(token, name, instructions, data, **kwargs)
            submitted = json.loads(data)
            if "earlier_proposals" in submitted and not injected:
                injected = True
                output = json.loads(response)
                output["context_requests"] = [{"reading_ids": ["R999999"], "origin_reading_ids": ["R999998"],
                    "reason": "An additional comparison is uncertain."}]
                response = json.dumps(output)
            return response, usage

        def split(readings, source_manifest, **kwargs):
            middle = len(readings) // 2
            return [(0, middle), (middle, len(readings))]

        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=split):
            run = self.complete(self.start(session, source), model)
        self.assertTrue(injected)
        partitions = list(run.regions.filter(stage="partition").order_by("ordinal"))
        self.assertEqual(len(partitions), 2)
        self.assertTrue(all(part.attempts == 1 for part in partitions))
        self.assertEqual(run.proposals.count(), 2)
        diagnostics = partitions[0].result["context_request_recovery"]["diagnostics"][0]
        self.assertEqual(diagnostics["origin_basis"], "partition_fallback")
        self.assertFalse(diagnostics["routable"])
        self.assertEqual(diagnostics["removed_handles"], {"reading_ids": 1, "workspace_ids": 0, "origin_reading_ids": 1})
        self.assertTrue(diagnostics["origin_reading_ids"])
        self.assertEqual(run.report["mapping_coverage_status"], "requires_review")
        self.assertEqual(run.report["context_request_recovery_metrics"]["context_requests_unroutable"], 1)
        self.assertTrue(any("An additional comparison is uncertain." in value for value in run.report["limitations"]))
        self.assertFalse(run.report.get("remaining_context_requests"))

    def test_conflicting_revision_group_is_held_without_repeating_independent_partition(self):
        session, source = self.session(self.world_id)
        injected = False

        def model(token, name, instructions, data, **kwargs):
            nonlocal injected
            response, usage = self.synthetic_model(token, name, instructions, data, **kwargs)
            submitted = json.loads(data)
            earlier = self.earlier_rows(submitted)
            event = next((row for row in earlier if row["kind"] == "event"), None)
            detailed = [row for row in submitted.get("readings", []) if row["kind"] == "event"]
            if event and detailed and not injected and "earlier_proposals" in submitted:
                injected = True
                output = json.loads(response)
                origin = [row["key"] for row in detailed]
                output["revisions"] = [{"target": event["key"], "kind": "event", "reading_ids": origin,
                    "reason": reason, "changes": {"description": proposed}}
                    for reason, proposed in (("Possible change A", "Proposed alternative A."),
                                             ("Possible change B", "Proposed alternative B."))]
                response = json.dumps(output)
            return response, usage

        def split(readings, source_manifest, **kwargs):
            middle = len(readings) // 2
            return [(0, middle), (middle, len(readings))]

        with patch("cgs.authoring.analysis.plan_compact_batches", side_effect=split):
            run = self.complete(self.start(session, source), model)
        self.assertTrue(injected)
        self.assertTrue(all(row.attempts == 1 for row in run.regions.filter(stage="partition")))
        original = run.proposals.get(kind="event", payload__commitment="asserted")
        self.assertEqual(original.payload["description"], "Ada visits Jo.")
        self.assertTrue(run.proposals.filter(kind="scene", payload__commitment="asserted").exists())
        self.assertEqual(run.report["mapping_coverage_status"], "requires_review")
        self.assertEqual(run.report["revision_recovery_metrics"]["revision_groups_held"], 1)
        held = run.report["revision_recovery"][0]["diagnostics"][0]
        self.assertEqual(held["prior_title"], "Visit")
        self.assertEqual(held["status"], "held")
        self.assertTrue({"Possible change A", "Possible change B"} <= set(held["reasons"]))
        self.assertEqual({row["changes"]["description"] for row in held["revisions"]},
                         {"Proposed alternative A.", "Proposed alternative B."})
        self.assertTrue(held["origin_reading_ids"])
        self.assertTrue(held["evidence"] and all(anchor["quote"] == "Ada visits Jo." for anchor in held["evidence"]))

    def test_dependent_save_retry_and_later_edit(self):
        session, source = self.session(self.world_id)
        run = self.complete(self.start(session, source))
        event = run.proposals.get(kind="event")
        scene = run.proposals.get(kind="scene")
        self.assertFalse(AuthoringRecord.objects.exists())
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world_id).exists())

        event_choice = self.approve(session, run, event)
        response = self.post(f"/sessions/{session}/runs/{run.id}/save", {"selection": [event_choice]})
        self.assertEqual(response.status_code, 409, response.data)
        self.assertFalse(AuthoringRecord.objects.exists())
        scene_choice = self.approve(session, run, scene)
        key = uuid4()
        body = {"selection": [scene_choice, event_choice]}
        path = f"/sessions/{session}/runs/{run.id}/save"
        response = self.post(path, body, key)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.post(path, body, key).data, response.data)
        self.assertEqual(AuthoringRecord.objects.count(), 2)
        event_record = AuthoringRecord.objects.get(kind="event")
        scene_record = AuthoringRecord.objects.get(kind="scene")
        self.assertEqual(scene_record.payload["links"][0]["target"], str(event_record.pk))
        edit = dict(event_record.payload, title="Revised visit")
        path = f"/workspaces/{event_record.workspace_id}/records/{event_record.pk}"
        result = self.post(path, {"operation": "edit", "expected_revision": 1, "payload": edit})
        self.assertEqual(result.status_code, 200, result.data)
        response = self.post(path, {"operation": "reverse", "expected_revision": 2, "target_revision": 2})
        self.assertEqual(response.status_code, 200, response.data)
        event_record.refresh_from_db()
        self.assertEqual(event_record.payload["title"], "Visit")
        self.assertEqual(event_record.history.count(), 3)
        scene_record.refresh_from_db()
        self.assertEqual(scene_record.revision, 1)
        self.assertEqual(scene_record.payload["links"][0]["target"], str(event_record.pk))
        response = self.post(path, {"operation": "reverse", "expected_revision": 3, "target_revision": 1})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world_id).exists())

    def test_ambiguous_legacy_polarity_requires_individual_confirmation(self):
        session, source = self.session(self.world_id)
        run = self.complete(self.start(session, source))
        event = run.proposals.get(kind="event")
        scene = run.proposals.get(kind="scene")
        ambiguous = {"field": "Visit occurs", "value_kind": "boolean", "value": False, "unit": "",
                     "polarity": "denied", "commitment": "asserted", "holder": "", "qualifier": "",
                     "time": event.payload["time"]}
        event.payload["attributes"] = [ambiguous]
        event.save(update_fields=["payload"])
        path = f"/sessions/{session}/runs/{run.id}"
        detail = self.client.get("/api/v1/authoring" + path).data
        visible = next(p for p in detail["proposals"] if p["id"] == str(event.pk))
        self.assertTrue(visible["polarity_review_required"])
        self.assertFalse(visible["routine_eligible"])
        rejected = self.post(path + "/proposals/" + str(event.pk), {"decision": "accept", "expected_revision": 0})
        self.assertEqual(rejected.status_code, 400, rejected.data)
        scene_choice = self.approve(session, run, scene)

        # An existing approval recorded before the polarity contract cannot bypass review.
        event.decision = "accept"
        event.review_revision = 1
        event.save(update_fields=["decision", "review_revision"])
        selection = [scene_choice, {"id": str(event.pk), "revision": 1}]
        self.assertEqual(self.post(path + "/save", {"selection": selection}).status_code, 409)
        confirmed = self.post(path + "/proposals/" + str(event.pk), {"decision": "accept", "expected_revision": 1,
                                                                  "confirm_polarity": True})
        self.assertEqual(confirmed.status_code, 200, confirmed.data)
        selection[1]["revision"] = confirmed.data["review_revision"]
        saved = self.post(path + "/save", {"selection": selection})
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(AuthoringRecord.objects.get(kind="event").payload["attributes"], [ambiguous])

    def test_author_can_revise_explicit_requirements_and_split_group_without_losing_links(self):
        session, source = self.session(self.world_id)
        run = self.complete(self.start(session, source))
        event = run.proposals.get(kind="event")
        scene = run.proposals.get(kind="scene")
        # A model can propose an unnecessary reciprocal requirement in addition
        # to the legitimate scene-to-event depiction and joint group.
        event.explicit_dependencies = [str(scene.record_id)]
        event.dependencies = [str(scene.record_id)]
        event.save(update_fields=["explicit_dependencies", "dependencies"])
        self.approve(session, run, scene)
        self.approve(session, run, event)
        response = self.post(f"/sessions/{session}/runs/{run.id}/proposals/{event.id}",
                             {"decision": "pending", "expected_revision": event.review_revision,
                              "group": "", "explicit_dependencies": []})
        self.assertEqual(response.status_code, 200, response.data)
        event.refresh_from_db()
        scene.refresh_from_db()
        self.assertEqual(event.dependencies, [])
        self.assertEqual(event.group, "")
        self.assertEqual(scene.decision, "pending")
        self.assertEqual(scene.dependencies, [str(event.record_id)])
        self.assertEqual(event.decisions.first().explicit_dependencies, [str(scene.record_id)])
        self.assertEqual(event.decisions.last().explicit_dependencies, [])
        self.assertEqual(event.decisions.first().group, "visit")
        self.assertEqual(event.decisions.last().group, "")
        choice = self.approve(session, run, event)
        response = self.post(f"/sessions/{session}/runs/{run.id}/save", {"selection": [choice]})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(AuthoringRecord.objects.count(), 1)

    def test_other_account_and_stale_grant(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get("/api/v1/authoring/sessions/" + session).status_code, 404)
        self.client.force_authenticate(self.owner)
        grant = WorldAccess.objects.get(world_id=self.world_id, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=False)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=True)
        with patch("cgs.authoring.analysis.provider.infer") as inference:
            process_run(*claim_run())
            inference.assert_not_called()
        self.assertEqual(AuthoringRun.objects.get(pk=run_id).state, "superseded")

    def test_active_provider_stream_renews_only_its_current_lease(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)
        claim = claim_run()
        initial = AuthoringRun.objects.get(pk=run_id).lease_until

        def model(token, name, instructions, data, *, heartbeat):
            heartbeat()
            self.assertGreater(AuthoringRun.objects.get(pk=run_id).lease_until, initial)
            return self.synthetic_model(token, name, instructions, data)

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model), \
                patch("cgs.authoring.analysis.monotonic", side_effect=[0, 0, 0, 60, 60]):
            process_run(*claim)
        run = AuthoringRun.objects.get(pk=run_id)
        self.assertEqual(run.state, "queued")
        self.assertIsNone(run.lease_until)
        self.assertTrue(run.regions.filter(stage="extract", completed_at__isnull=False).exists())

    def test_comparison_context_retains_author_removed_field_without_prior_value(self):
        session, source = self.session(self.world_id)
        run = self.complete(self.start(session, source))
        event = run.proposals.get(kind="event")
        original = {**event.payload, "attributes": [{"field": "Order", "value_kind": "decimal", "value": "2", "unit": "",
                    "polarity": "affirmed", "commitment": "tentative", "holder": "", "qualifier": "", "time": event.payload["time"]}]}
        event.original = original
        event.payload = original
        event.save(update_fields=["original", "payload"])
        correction = {**original, "attributes": []}
        corrected = self.post(f"/sessions/{session}/runs/{run.pk}/proposals/{event.pk}",
                              {"decision": "pending", "expected_revision": 0, "payload": correction})
        self.assertEqual(corrected.status_code, 200, corrected.data)
        choices = [self.approve(session, run, proposal) for proposal in run.proposals.all()]
        self.assertEqual(self.post(f"/sessions/{session}/runs/{run.pk}/save", {"selection": choices}).status_code, 200)
        later = AuthoringRun.objects.get(pk=self.start(session, source))
        current = next(item for item in later.context["records"] if item["id"] == str(event.record_id))
        self.assertEqual(current["payload"]["attributes"], [])
        self.assertEqual(current["reviewed_changes"]["removed_attributes"], ["Order"])
        self.assertNotIn("2", json.dumps(current["reviewed_changes"]))
        self.assertFalse(next(item for item in later.context["records"] if item["kind"] == "scene").get("reviewed_changes"))

    def test_source_and_run_retry_after_inbox_assignment(self):
        session, _ = self.session()
        source_key, run_key = uuid4(), uuid4()
        path = f"/sessions/{session}/sources"
        source_body = {"label": "Retried notes", "kind": "writing", "text": "The visit is uncertain."}
        source = self.post(path, source_body, source_key)
        run_path = f"/sessions/{session}/runs"
        run_body = {"connection_id": str(self.connection.pk), "model": "test-model", "method": "direct",
                    "source_ids": [source.data["id"]], "allow_provider": True}
        queued = self.post(run_path, run_body, run_key)
        self.assertEqual(queued.status_code, 202, queued.data)
        self.assertEqual(self.post(f"/sessions/{session}", {"world_id": self.world_id}).status_code, 200)
        self.assertEqual(self.post(path, source_body, source_key).data, source.data)
        self.assertEqual(self.post(run_path, run_body, run_key).data, queued.data)
        self.assertEqual(AuthoringRun.objects.filter(session_id=session).count(), 1)
        self.assertEqual(AuthoringRun.objects.get(pk=queued.data["run_id"]).state, "superseded")

    def test_feedback_returns_to_original_passage_before_finalizing(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)
        challenged = False

        def model(token, name, instructions, data, *, heartbeat=None):
            nonlocal challenged
            response, usage = self.synthetic_model(token, name, instructions, data)
            submitted = json.loads(data)
            if "readings" in submitted and not challenged:
                challenged = True
                result = json.loads(response)
                result["feedback"] = [{"route": "P4→P2", "trigger": "Check the visit's occurrence",
                                       "reading_ids": [reading["key"] for reading in submitted["readings"]], "resolution": "Requires source reread",
                                       "requires_recheck": True, "action": "source_reread", "reread_reason": "recoverable_evidence",
                                       "reread_reading_ids": [submitted["readings"][0]["key"]], "reread_question": "Verify explicit occurrence wording."}]
                response = json.dumps(result)
            return response, usage

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            run = self.drain(run_id)
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertTrue(run.regions.filter(stage="recheck", source_id=source, completed_at__isnull=False).exists())
        self.assertEqual(run.report["feedback_requested"][0]["route"], "P4→P2")
        self.assertEqual(list(map(len, run.report["rechecks"].values())), [1])
        self.assertEqual(run.proposals.count(), 2)

    def test_resolved_feedback_stays_visible_without_repeating_provider_read(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)

        def model(token, name, instructions, data, *, heartbeat=None):
            response, usage = self.synthetic_model(token, name, instructions, data)
            submitted = json.loads(data)
            if "readings" in submitted:
                result = json.loads(response)
                result["feedback"] = [{"route": "P5→P3", "trigger": "Resolve linked identity",
                                       "reading_ids": [submitted["readings"][0]["key"]],
                                       "resolution": "Established by the grounded reading", "requires_recheck": False,
                                       "action": "resolved", "reread_reason": "none", "reread_reading_ids": [], "reread_question": ""}]
                for route, action in (("P3→P1", "context_review"), ("P4→P2", "author_clarification"), ("P6→P4", "outside_source")):
                    result["feedback"].append({"route": route, "trigger": "Reconsider unresolved context",
                                               "reading_ids": [submitted["readings"][0]["key"]], "resolution": "Unanswered, retained",
                                               "requires_recheck": False, "action": action, "reread_reason": "none",
                                               "reread_reading_ids": [], "reread_question": ""})
                response = json.dumps(result)
            return response, usage

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            run = self.drain(run_id)
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertFalse(run.regions.filter(stage="recheck").exists())
        self.assertEqual(run.report["feedback"][0]["route"], "P5→P3")
        self.assertFalse(run.report["feedback"][0]["requires_recheck"])
        self.assertEqual({item["route"] for item in run.report["feedback"]}, {"P3→P1", "P4→P2", "P5→P3", "P6→P4"})

    def test_feedback_targets_only_requested_source_span_and_exposes_prior_reread(self):
        session, source = self.session(self.world_id)
        neighbor = self.post(f"/sessions/{session}/sources", {"label": "Companion evidence", "kind": "transcript",
                                                               "text": "Ada visits Jo. A scene depicts the visit."})
        self.assertEqual(neighbor.status_code, 201, neighbor.data)
        submitted = self.post(f"/sessions/{session}/runs", {"connection_id": str(self.connection.pk), "model": "test-model",
                              "source_ids": [source, neighbor.data["id"]], "allow_provider": True, "method": "selective"})
        self.assertEqual(submitted.status_code, 202, submitted.data)
        challenged = False

        def model(token, name, instructions, data, *, heartbeat=None):
            nonlocal challenged
            response, usage = self.synthetic_model(token, name, instructions, data)
            parsed = json.loads(data)
            if "challenges" in parsed:
                result = json.loads(response)
                result["readings"][0]["evidence"].append({"quote": "An absent reread quotation", "relation": "supports"})
                response = json.dumps(result)
            if "readings" in parsed:
                result = json.loads(response)
                if not challenged:
                    challenged = True
                    first = parsed["readings"][0]["key"]
                    other = next(r["key"] for r in parsed["readings"] if r["source_region"] == 1)
                    result["feedback"] = [{"route": "P4→P2", "trigger": "Check the first wording against the companion",
                                           "reading_ids": [first, other], "resolution": "The first wording needs exact verification",
                                           "requires_recheck": True, "action": "source_reread", "reread_reason": "new_context",
                                           "reread_reading_ids": [first], "reread_question": "Verify the verb in the first transcript."}]
                else:
                    self.assertTrue(any(r["prior_recheck"] is not None for r in parsed["readings"] if r["source_region"] == 0))
                    self.assertTrue(all(r["prior_recheck"] is None for r in parsed["readings"] if r["source_region"] == 1))
                response = json.dumps(result)
            return response, usage

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            run = self.drain(submitted.data["run_id"])
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertEqual([str(value) for value in run.regions.filter(stage="recheck").values_list("source_id", flat=True)], [source])
        reread = run.regions.get(stage="recheck")
        self.assertEqual(reread.attempts, 1)
        self.assertEqual(reread.result["quote_recovery"]["rejected_quotes"], 1)
        self.assertEqual(run.report["recovered_quote_regions"], [reread.ordinal])
        self.assertEqual(run.report["feedback_requested"][0]["action"], "source_reread")

    def test_v5_first_extraction_retains_independently_verified_reading(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)

        def partly_unlocated(token, name, instructions, data, *, heartbeat=None):
            response, usage = self.synthetic_model(token, name, instructions, data)
            value = json.loads(response)
            value["readings"][0]["evidence"][0]["quote"] = "Unlocated quotation"
            return json.dumps(value), usage

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=partly_unlocated):
            process_run(*claim_run())
        run = AuthoringRun.objects.get(pk=run_id)
        extract = run.regions.get(stage="extract")
        self.assertEqual(run.state, "queued")
        self.assertEqual(extract.attempts, 1)
        self.assertIsNotNone(extract.completed_at)
        self.assertEqual(extract.result["coverage"], "partial")
        self.assertEqual(extract.result["quote_recovery"]["omitted_readings"], 1)
        self.assertEqual(extract.result["readings"][0]["evidence"][0]["quote"], "A scene depicts the visit.")
        self.assertEqual(extract.result["readings"][0]["links"], [])
        self.complete(run_id)
        run.refresh_from_db()
        self.assertTrue(run.regions.filter(stage="audit", completed_at__isnull=False).exists())
        self.assertTrue(run.regions.filter(stage="recheck", completed_at__isnull=False).exists())
        self.assertEqual(run.report["coverage_status"], "partial")

    def test_manual_resume_retries_source_with_verbatim_quote_guidance(self):
        session, source = self.session(self.world_id)
        run_id = self.start(session, source)

        def invalid_quote(token, name, instructions, data, *, heartbeat=None):
            response, usage = self.synthetic_model(token, name, instructions, data)
            result = json.loads(response)
            for reading in result["readings"]:
                reading["evidence"][0]["quote"] = "An absent quotation"
            return json.dumps(result), usage

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=invalid_quote):
            process_run(*claim_run())
            process_run(*claim_run())
        run = AuthoringRun.objects.get(pk=run_id)
        self.assertEqual(run.state, "paused")
        self.assertEqual(run.error_code, "unverified_evidence_locator")
        self.assertFalse(run.regions.filter(completed_at__isnull=False).exists())
        resumed = self.post(f"/sessions/{session}/runs/{run_id}", {"operation": "resume"})
        self.assertEqual(resumed.status_code, 200, resumed.data)

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=self.synthetic_model) as infer:
            process_run(*claim_run())
        self.assertIn("short, distinctive, contiguous", infer.call_args.args[2])
        self.assertEqual(run.regions.get(ordinal=0).attempts, 3)
        self.assertTrue(run.regions.filter(ordinal=0, completed_at__isnull=False).exists())

    def test_prior_rejection_of_linked_material_survives_new_run_ids(self):
        session, source = self.session(self.world_id)
        first = self.complete(self.start(session, source))
        proposal = first.proposals.get(kind="scene")
        response = self.post(f"/sessions/{session}/runs/{first.pk}/proposals/{proposal.pk}",
                             {"decision": "reject", "expected_revision": proposal.review_revision})
        self.assertEqual(response.status_code, 200, response.data)
        second = self.complete(self.start(session, source))
        candidate = second.proposals.get(kind="scene")
        self.assertNotEqual(candidate.record_id, proposal.record_id)
        self.assertEqual(candidate.decision, "reject")
        self.assertIn(str(proposal.pk), second.report["retained_rejections"])
        new_source = self.post(f"/sessions/{session}/sources", {"label": "Independent clarification", "kind": "clarification",
                                                                 "text": "Only this new material is selected."})
        self.assertEqual(new_source.status_code, 201, new_source.data)
        next_run = AuthoringRun.objects.get(pk=self.start(session, new_source.data["id"]))
        self.assertEqual(next_run.source_ids, [new_source.data["id"]])
        self.assertEqual(next_run.context["rejected"], [])

    def test_explicit_reuse_skips_checked_source_reads_and_preserves_provenance(self):
        session, source = self.session(self.world_id)

        def model_with_known_unknown(token, name, instructions, data, *, heartbeat=None):
            response, usage = self.synthetic_model(token, name, instructions, data)
            if "original" in json.loads(data):
                self.assertIn("Mark partial coverage if anything could not be interpreted.", instructions)
                result = json.loads(response)
                result["limits"] = ["The source does not establish the visit date."]
                response = json.dumps(result)
            return response, usage

        first_id = self.start(session, source)
        legacy = AuthoringRun.objects.get(pk=first_id)
        legacy.report["read_basis"] = legacy_source_read_basis()
        legacy.save(update_fields=["report"])
        first = self.complete(first_id, model_with_known_unknown)
        self.assertFalse(first.regions.filter(stage="recheck").exists())
        clarification = self.post(f"/sessions/{session}/sources", {"label": "Clarification", "kind": "clarification",
                                                                    "text": "Ada visits Jo. A scene depicts the visit."})
        self.assertEqual(clarification.status_code, 201)
        body = {"connection_id": str(self.connection.pk), "model": "test-model", "method": "selective",
                "source_ids": [source, clarification.data["id"]], "allow_provider": True,
                "include_workspace": True, "include_wiki": True, "reuse_completed_reads": True}
        submitted = self.post(f"/sessions/{session}/runs", body)
        self.assertEqual(submitted.status_code, 202, submitted.data)
        second = AuthoringRun.objects.get(pk=submitted.data["run_id"])
        reused = list(second.regions.filter(completed_at__isnull=False))
        self.assertEqual(len(reused), 2)
        self.assertEqual({str(row.source_id) for row in reused}, {source})
        self.assertTrue(all(row.result["reused_from"]["run_id"] == str(first.pk) and row.attempts == 0 and not row.usage for row in reused))
        self.assertTrue(all(row.result["limits"] == ["The source does not establish the visit date."] for row in reused))
        self.assertTrue(all(row.result["read_basis"] == legacy_source_read_basis() for row in reused))
        self.assertEqual(second.report["read_basis"], source_read_basis())
        def current_model(token, name, instructions, data, *, heartbeat=None):
            submitted = json.loads(data)
            if "original" in submitted:
                self.assertIn("Use checked when the entire supplied extent was examined", instructions)
                self.assertNotIn("Mark partial coverage if anything could not be interpreted.", instructions)
            elif "readings" in submitted:
                self.assertTrue(any(reading["legacy_polarity"] for reading in submitted["readings"]))
                self.assertTrue(any(not reading["legacy_polarity"] for reading in submitted["readings"]))
                self.assertIn("Polarity affirms or denies the proposition", instructions)
            return self.synthetic_model(token, name, instructions, data)

        second = self.complete(second.id, current_model)
        self.assertEqual(sum(bool(row["reused_from"]) for row in second.report["regions"]), 2)
        self.assertEqual(second.proposals.count(), 2)

    def test_analysis_preflight_distinguishes_exact_review_reads_and_checkpoint_without_writes(self):
        session, source = self.session(self.world_id)
        path = f"/sessions/{session}"
        first = self.complete(self.start(session, source))
        options = {"model": "test-model", "method": "selective", "source_ids": [source],
                   "include_workspace": True, "include_wiki": True}
        def preview(**changes):
            result = self.post(path + "/analysis-preflight", {**options, **changes})
            self.assertEqual(result.status_code, 200, result.data)
            self.assertIn("no-store", result["Cache-Control"])
            return result.data

        def counts():
            return (AuthoringRun.objects.count(), AuthoringReceipt.objects.count(), first.regions.count())

        before = counts()
        with patch("cgs.authoring.analysis.provider.infer", side_effect=AssertionError):
            same = preview()
            self.assertEqual(same["base"]["run_id"], str(first.pk))
            self.assertEqual(same["eligible"]["extract"], same["windows"])
            self.assertEqual(same["reviews"][0]["differences"], [])
            self.assertFalse(same["reviews"][0]["reviewed"])
            self.assertEqual(preview(model=""), {"reviews": same["reviews"]})
            for change in ({"model": "other"}, {"method": "direct"}, {"synthesis_transport": "packed"}):
                different = preview(**change)
                self.assertIsNone(different["base"])
                self.assertEqual(different["eligible"]["extract"], int("synthesis_transport" in change))
                self.assertEqual(different["reviews"][0]["id"], str(first.pk))
                self.assertEqual(different["reviews"][0]["differences"], [next(iter(change)).replace("synthesis_", "")])
            content_row = content("New reference", kind="event")
            AuthoringRecord.objects.create(workspace=first.session.workspace, kind=content_row.pop("kind"), payload=content_row)
            changed = preview()
            self.assertEqual(changed["reviews"][0]["differences"], ["context"])
            self.assertIsNone(changed["base"])
            self.assertEqual(changed["eligible"]["extract"], 1)
            self.assertEqual(counts(), before)
        start = {**options, "allow_provider": True, "connection_id": str(self.connection.pk)}
        self.assertEqual(self.post(path + "/runs", {**start, "preflight_token": same["token"]}).status_code, 409)
        self.assertEqual(counts(), before)
        requested = preview(reuse_completed_reads=True)
        result = self.post(path + "/runs", {**start, "reuse_completed_reads": True, "preflight_token": requested["token"]})
        self.assertEqual(result.status_code, 202, result.data)
        run = AuthoringRun.objects.get(pk=result.data["run_id"])
        self.assertNotIn("incremental_base", run.report)
        self.assertEqual(run.regions.filter(completed_at__isnull=False).count(), sum(requested["eligible"].values()))

    def test_analysis_preflight_pins_review_and_checks_selection_and_authority(self):
        session, source = self.session(self.world_id)
        path = f"/sessions/{session}"
        first = self.complete(self.start(session, source))
        options = {"model": "test-model", "method": "selective", "source_ids": [source],
                   "include_workspace": True, "include_wiki": True}
        url = path + "/analysis-preflight"
        token = self.post(url, options).data["token"]
        proposal = first.proposals.first()
        from .services import review
        review(self.owner, session, first.pk, proposal.pk, {"decision": "defer", "expected_revision": 0})
        fresh = self.post(url, options).data
        self.assertTrue(fresh["reviews"][0]["reviewed"])
        self.assertTrue(fresh["base_reviewed"])
        start = {**options, "allow_provider": True, "connection_id": str(self.connection.pk)}
        stale = self.post(path + "/runs", {**start, "preflight_token": token})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "ANALYSIS_PREFLIGHT_CHANGED")
        self.assertEqual(AuthoringRun.objects.count(), 1)
        result = self.post(path + "/runs", {**start, "preflight_token": fresh["token"]})
        self.assertEqual(result.status_code, 202, result.data)
        run = AuthoringRun.objects.get(pk=result.data["run_id"])
        self.assertNotIn("incremental_base", run.report)
        self.assertFalse(run.regions.filter(completed_at__isnull=False).exists())
        extra = self.post(path + "/sources", {"label": "More", "kind": "transcript", "text": "Later."}).data["id"]
        extended = self.post(url, {**options, "source_ids": [extra, source]}).data
        self.assertEqual(extended["reviews"], [])
        self.assertEqual(extended["base"]["run_id"], str(first.pk))
        self.assertEqual((extended["windows"], extended["eligible"]["extract"]), (2, 1))
        self.assertIsNone(self.post(url, {**options, "source_ids": [extra]}).data["base"])
        self.assertEqual(self.post(url, {**options, "source_ids": [str(uuid4())]}).status_code, 404)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.post(url, options).status_code, 404)
        self.client.force_authenticate(self.owner)
        WorldAccess.objects.filter(account_id=self.owner.pk, world_id=self.world_id).update(enabled=False)
        self.assertEqual(self.post(url, options).status_code, 404)
        self.assertEqual(self.post(url, {"source_ids": [source]}).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/authoring" + path + "/runs/" + str(first.pk)).status_code, 404)

    def test_unchanged_candidate_inventory_reuses_mapping_and_original_support(self):
        session, source = self.session(self.world_id)
        first = self.complete(self.start(session, source))
        response = self.post(f"/sessions/{session}/runs", {"connection_id": str(self.connection.pk), "model": "test-model",
                             "method": "selective", "source_ids": [source], "allow_provider": True, "include_workspace": True,
                             "include_wiki": True, "reuse_completed_reads": True})
        self.assertEqual(response.status_code, 202, response.data)
        second_id = response.data["run_id"]
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=self.synthetic_model) as infer:
            second = self.drain(second_id)
        self.assertEqual(second.state, "complete", second.error_code)
        self.assertEqual(infer.call_count, 1)
        self.assertIn("proposals", json.loads(infer.call_args.args[3]))
        self.assertFalse(second.regions.filter(stage="partition").exists())
        self.assertEqual(second.report["scope_history"][-1]["mode"], "incremental")
        self.assertEqual(second.report["scope_history"][-1]["selected"], 0)
        previous = first.regions.filter(stage="synthesize").get().result["candidate_checkpoint"]
        current = second.regions.filter(stage="reconcile").get().result["candidate_checkpoint"]
        self.assertEqual(current["records"], previous["records"])
        for kind in ("scene", "event"):
            old, new = first.proposals.get(kind=kind), second.proposals.get(kind=kind)
            self.assertEqual(old.evidence, new.evidence)
            if kind == "scene":
                self.assertEqual(new.payload["links"][0]["target"], str(second.proposals.get(kind="event").record_id))
                self.assertEqual(new.dependencies, [str(second.proposals.get(kind="event").record_id)])
            else:
                self.assertEqual(old.payload, new.payload)

    def test_compatible_candidate_prefers_its_exact_readings_over_newer_incompatible_run(self):
        session, source = self.session(self.world_id)
        first = self.complete(self.start(session, source))
        workspace = first.session.workspace
        payload = content("Neighboring manual note", kind="note")
        payload.pop("kind")
        created = self.post(f"/workspaces/{workspace.pk}/records", {"kind": "note", "payload": payload,
                            "expected_revision": workspace.revision})
        self.assertEqual(created.status_code, 201, created.data)
        second = self.complete(self.start(session, source))
        self.assertNotEqual(first.context, second.context)
        response = self.post(f"/sessions/{session}/runs", {"connection_id": str(self.connection.pk), "model": "test-model",
                             "method": "selective", "source_ids": [source], "allow_provider": True, "include_workspace": False,
                             "include_wiki": True, "reuse_completed_reads": True})
        self.assertEqual(response.status_code, 202, response.data)
        third = AuthoringRun.objects.get(pk=response.data["run_id"])
        self.assertEqual(third.report["incremental_base"]["run_id"], str(first.pk))
        self.assertTrue(all(region.result["reused_from"]["run_id"] == str(first.pk)
                            for region in third.regions.filter(completed_at__isnull=False)))
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=self.synthetic_model) as infer:
            third = self.drain(third.pk)
        self.assertEqual(third.state, "complete", third.error_code)
        self.assertEqual(infer.call_count, 1)
        self.assertEqual(third.report["scope_history"][-1]["selected"], 0)

    def localized_candidate_fixture(self, *, broaden=False, context_request=False, context_chain=False, material_hold=False):
        session, _ = self.session(self.world_id)
        observations = {"Dock bell": "The Dock bell sounded.", "Golden lamp": "The Golden lamp burned.",
                        "Cedar gate": "The Cedar gate opened.", "River boat": "The River boat arrived.",
                        "Iron bridge": "The Iron bridge shook.", "Marble hall": "The Marble hall emptied.",
                        "Blue tower": "The Blue tower closed.", "Silver clock": "The Silver clock stopped."}
        correction = "The Dock bell sounded twice."
        base_source = self.post(f"/sessions/{session}/sources", {"label": "Independent observations",
            "kind": "transcript", "text": " ".join(observations.values())})
        self.assertEqual(base_source.status_code, 201, base_source.data)
        source = base_source.data["id"]
        context_questions = 0

        def model(token, name, instructions, data, *, heartbeat=None):
            nonlocal context_questions
            request = json.loads(data)
            if "original" in request:
                observations_in_region = {title: text for title, text in observations.items() if text in request["original"]}
                if correction in request["original"]:
                    observations_in_region["Dock bell"] = correction
                result = {"readings": [compact_reading({"key": str(index), **content(title, kind="event"),
                           "description": text, "evidence": [{"quote": text, "relation": "supports"}]})
                           for index, (title, text) in enumerate(observations_in_region.items())],
                          "coverage": "checked", "unresolved": [], "limits": []}
            elif "proposals" in request:
                broad = broaden and request["incremental_scope"]["active"]
                result = {"identity_merges": [], "additional_links": [], "joint_groups": [],
                          "feedback": [], "unresolved": [], "limitations": [],
                          "resynthesis_required": broad,
                          "resynthesis_reason": "Verify unrelated material in the complete candidate inventory." if broad else ""}
                if context_request and request["incremental_scope"]["active"] and context_questions < (3 if context_chain else 1):
                    index = request["reading_index"]
                    readings_by_title = {dict(zip(index["columns"], row))["title"]:
                                         dict(zip(index["columns"], row))["key"] for row in index["rows"]}
                    topics = (["Blue tower"], ["Silver clock"], ["Blue tower", "Iron bridge"])[context_questions]
                    result["context_requests"] = [{"reading_ids": [readings_by_title[title]],
                        "reason": f"Review the full already-grounded {title.split()[-1]} context."} for title in topics]
                    context_questions += 1
            else:
                grouped = {}
                for reading in request["readings"]:
                    grouped.setdefault(reading["title"], []).append(reading)
                earlier = {row["title"]: row for row in self.earlier_rows(request)}
                result = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
                if "earlier_proposals" in request:
                    result.update(augmentations=[], revisions=[])
                for index, (title, rows) in enumerate(grouped.items()):
                    latest = correction if any(row["description"] == correction for row in rows) else rows[0]["description"]
                    support = {"reading_ids": [row["key"] for row in rows],
                               "evidence_ids": self.evidence_handles(rows, request)}
                    if title in earlier:
                        if title in ("Blue tower", "Silver clock") and context_request:
                            self.assertTrue(request["prior_open_questions"])
                            self.assertIn(f"Review the full already-grounded {title.split()[-1]}", request["prior_open_questions"][0]["reason"])
                            result["augmentations"].append({"target": earlier[title]["key"], "kind": "event", **support,
                                                            "reason": "The grounded context is already supported."})
                        else:
                            self.assertEqual(title, "Dock bell")
                            result["revisions"].append({"target": earlier[title]["key"], "kind": "event", **support,
                                                        "reason": "Clarification specifies the occurrence count.",
                                                        "changes": {"description": latest}})
                    else:
                        result["records"].append(compact_record({"key": f"candidate-{index}", **content(title, kind="event"),
                            "description": latest, "operation": "create", **support}))
            return json.dumps(result), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        first = self.complete(self.start(session, source), model)
        before = first.regions.get(stage="synthesize").result["candidate_checkpoint"]
        self.assertEqual(first.proposals.count(), len(observations))
        new_source = self.post(f"/sessions/{session}/sources", {"label": "New clarification", "kind": "clarification",
                               "text": correction})
        self.assertEqual(new_source.status_code, 201, new_source.data)
        response = self.post(f"/sessions/{session}/runs", {"connection_id": str(self.connection.pk), "model": "test-model",
                             "method": "selective", "source_ids": [source, new_source.data["id"]], "allow_provider": True,
                             "include_workspace": True, "include_wiki": True, "reuse_completed_reads": True})
        self.assertEqual(response.status_code, 202, response.data)
        second_id = response.data["run_id"]
        if material_hold:
            with patch("cgs.authoring.broader_mapping.MIN_MATERIAL_PARTITIONS", 1), \
                    patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                    patch("cgs.authoring.analysis.provider.infer", side_effect=model) as infer:
                second = self.drain(second_id)
                self.assertEqual((second.state, second.error_code), ("paused", "broader_mapping_review_required"))
                hold = second.report["broader_mapping_hold"]
                self.assertEqual(hold["status"], "pending")
                self.assertGreater(hold["selected_readings"], 0)
                self.assertEqual(hold["selected_readings"], hold["total_readings"])
                self.assertEqual(hold["planned_mapping_regions"], 1)
                self.assertTrue(second.regions.filter(stage="reconcile", completed_at__isnull=False).exists())
                pending = list(second.regions.filter(completed_at__isnull=True).values_list("pk", "attempts"))
                self.assertEqual(len(pending), 1)
                self.assertEqual(pending[0][1], 0)
                calls = infer.call_count
                self.assertIsNone(claim_run())
                self.assertEqual(infer.call_count, calls)
                resumed = self.post(f"/sessions/{session}/runs/{second_id}", {"operation": "resume"})
                self.assertEqual(resumed.status_code, 200, resumed.data)
                self.assertEqual(resumed.data["report"]["broader_mapping_hold"]["status"], "released")
                self.assertEqual(list(second.regions.filter(completed_at__isnull=True).values_list("pk", "attempts")), pending)
                second = self.drain(second_id)
                self.assertEqual(second.state, "complete", second.error_code)
                self.assertEqual(infer.call_count, calls + 1)
                self.assertEqual(second.report["broader_mapping_hold"]["status"], "released")
        else:
            second = self.complete(second_id, model)
        self.assertEqual(second.proposals.count(), len(observations))
        self.assertEqual(second.report["unmapped_readings"], [])
        self.assertFalse(second.regions.filter(stage="recheck").exists())
        self.assertEqual(first.regions.get(stage="synthesize").result["candidate_checkpoint"], before)
        updated = second.proposals.get(payload__title="Dock bell")
        self.assertEqual(updated.payload["description"], correction)
        self.assertEqual({anchor["source_id"] for anchor in updated.evidence}, {source, new_source.data["id"]})
        old_titles = {row["title"]: row for row in before["records"]}
        final = second.regions.filter(stage__in=("synthesize", "reconcile")).order_by("-ordinal").first()
        new_titles = {row["title"]: row for row in final.result["candidate_checkpoint"]["records"]}
        self.assertEqual(set(old_titles), set(new_titles))
        if not broaden:
            for title in observations.keys() - {"Dock bell"}:
                self.assertEqual(new_titles[title], old_titles[title])
            self.assertEqual(new_titles["Dock bell"]["key"], old_titles["Dock bell"]["key"])
            self.assertTrue(set(old_titles["Dock bell"]["evidence_ids"]) <= set(new_titles["Dock bell"]["evidence_ids"]))
        return second

    def test_localized_source_followup_revises_the_candidate_and_keeps_unaffected_rows(self):
        run = self.localized_candidate_fixture()
        scope = run.report["scope_history"][-1]
        self.assertEqual(scope["mode"], "incremental")
        self.assertGreater(scope["selected"], 0)
        self.assertLess(scope["selected"], scope["total"])
        self.assertEqual(len(run.report["candidate_revisions"]), 1)
        self.assertEqual(run.report["candidate_revisions"][0]["fields"], ["description"])

    def test_global_reconciliation_can_request_a_bounded_full_mapping_after_incremental(self):
        run = self.localized_candidate_fixture(broaden=True)
        self.assertEqual([item["mode"] for item in run.report["scope_history"]], ["incremental", "full"])
        self.assertEqual(run.report["scope_history"][-1]["selected"], run.report["scope_history"][-1]["total"])
        self.assertTrue(run.report["broader_mapping_reason"])
        self.assertTrue(run.regions.filter(stage="reconcile", completed_at__isnull=False).exists())
        self.assertTrue(run.regions.filter(stage="synthesize", completed_at__isnull=False).exists())

    def test_material_global_followup_holds_exact_plan_before_provider_dispatch_and_resumes(self):
        run = self.localized_candidate_fixture(broaden=True, material_hold=True)
        self.assertEqual([item["mode"] for item in run.report["scope_history"]], ["incremental", "full"])
        self.assertEqual(run.report["broader_mapping_hold"]["status"], "released")

    def test_context_request_adds_one_targeted_mapping_without_source_reread(self):
        run = self.localized_candidate_fixture(context_request=True)
        self.assertEqual([item["mode"] for item in run.report["scope_history"]], ["incremental", "incremental"])
        self.assertTrue(all(item["selected"] < item["total"] for item in run.report["scope_history"]))
        self.assertEqual(run.regions.filter(stage="partition", completed_at__isnull=False).count(), 2)
        self.assertEqual(run.regions.filter(stage="reconcile", completed_at__isnull=False).count(), 2)
        self.assertEqual(len(run.report["context_requests"]), 1)
        self.assertFalse(run.report.get("remaining_context_requests"))
        self.assertFalse(run.regions.filter(stage="recheck").exists())

    def test_novel_context_adds_second_local_mapping_then_holds_exhausted_requests(self):
        run = self.localized_candidate_fixture(context_request=True, context_chain=True)
        self.assertEqual([item["mode"] for item in run.report["scope_history"]], ["incremental"] * 3)
        self.assertTrue(all(item["selected"] < item["total"] for item in run.report["scope_history"]))
        self.assertEqual(run.report["context_followup_rounds"], 2)
        self.assertEqual([entry["decision"] for entry in run.report["context_followup_trace"]], ["targeted", "targeted", "held"])
        held = run.report["context_followup_trace"][-1]["held"]
        self.assertEqual({item["status"] for item in held}, {"already_supplied", "budget_exhausted"})
        self.assertEqual(len(run.report["remaining_context_requests"]), 2)
        self.assertEqual(run.report["mapping_coverage_status"], "requires_review")
        self.assertFalse(run.regions.filter(stage="recheck").exists())
        self.assertTrue(all(region.result.get("context_delivery") for region in run.regions.filter(stage="partition")))

    def test_held_context_questions_survive_unchanged_candidate_reuse_without_claiming_resolution(self):
        prior = self.localized_candidate_fixture(context_request=True, context_chain=True)
        questions = prior.report["remaining_context_requests"]
        self.assertEqual(len(questions), 2)
        response = self.post(f"/sessions/{prior.session_id}/runs", {"connection_id": str(self.connection.pk),
            "model": "test-model", "method": "selective", "source_ids": prior.source_ids, "allow_provider": True,
            "include_workspace": True, "include_wiki": True, "reuse_completed_reads": True})
        self.assertEqual(response.status_code, 202, response.data)
        run = self.complete(response.data["run_id"])
        self.assertEqual(run.report["remaining_context_requests"], questions)
        self.assertEqual(run.report["mapping_coverage_status"], "requires_review")
        self.assertEqual(run.report["context_followup_rounds"], 0)
        self.assertEqual(run.report["context_followup_trace"], prior.report["context_followup_trace"])
        self.assertEqual(run.report["scope_history"][-1]["reason"], "unchanged_grounded_inventory")

    def reused_context_run(self):
        prior = self.localized_candidate_fixture(context_request=True, context_chain=True)
        held = prior.report["context_followup_trace"][-1]["held"]
        question = next(item["request"] for item in held if item["status"] == "already_supplied")
        response = self.post(f"/sessions/{prior.session_id}/runs", {"connection_id": str(self.connection.pk),
            "model": "test-model", "method": "selective", "source_ids": prior.source_ids, "allow_provider": True,
            "include_workspace": True, "include_wiki": True, "reuse_completed_reads": True})
        self.assertEqual(response.status_code, 202, response.data)
        return prior, question, AuthoringRun.objects.get(pk=response.data["run_id"])

    def test_prior_delivery_cannot_cross_changed_basis_or_changed_read_with_same_key(self):
        from .analysis import unchanged_context_proof

        prior, question, run = self.reused_context_run()
        run.report["scope_history"] = [{"reason": "unchanged_grounded_inventory"}]
        self.assertEqual(unchanged_context_proof(run, [question])[0], [question])
        for field, changed in (("source_ids", prior.source_ids[:-1]), ("source_revision", prior.source_revision + 1),
                               ("context", {}), ("authority", {}), ("model", "different")):
            with self.subTest(field=field), patch.object(run, field, changed):
                self.assertEqual(unchanged_context_proof(run, [question]), ((), ()))
        with patch.dict(run.report, {"synthesis_transport": "packed"}):
            self.assertEqual(unchanged_context_proof(run, [question]), ((), ()))
        part = run.regions.filter(stage="extract").first()
        part.result["readings"][0]["description"] = "Changed interpretation of the same evidence."
        part.save(update_fields=["result"])
        self.assertEqual(unchanged_context_proof(run, [question]), ((), ()))

    def test_repeated_delivered_question_on_unchanged_reconciliation_stays_held_without_remapping(self):
        prior, question, pending = self.reused_context_run()
        calls = []

        def repeat_question(token, model, instructions, data, *, heartbeat=None):
            request = json.loads(data)
            self.assertIn("proposals", request)
            calls.append("reconcile")
            index = request["reading_index"]
            rows = [dict(zip(index["columns"], row)) for row in index["rows"]]
            target = next(row["key"] for row in reversed(rows) if row["title"] == "Blue tower")
            output, usage = self.synthetic_model(token, model, instructions, data)
            return json.dumps({**json.loads(output), "context_requests": [
                {"reading_ids": [target], "reason": question["reason"]}]}), usage

        run = self.complete(pending.pk, repeat_question)
        self.assertEqual(calls, ["reconcile"])
        self.assertFalse(run.regions.filter(stage="partition").exists())
        self.assertEqual(run.report["context_followup_rounds"], 0)
        self.assertEqual(run.report["context_followup_trace"][-1]["held"],
                         [{"status": "already_supplied", "request": question}])
        self.assertEqual(run.report["remaining_context_requests"], prior.report["remaining_context_requests"])
        self.assertEqual(run.report["mapping_coverage_status"], "requires_review")

    def test_method_entry_points_include_expected_audit_and_interpretation_stages(self):
        for method in ("direct", "staged", "selective"):
            with self.subTest(method=method):
                session, source = self.session(self.world_id)
                response = self.post(f"/sessions/{session}/runs", {"connection_id": str(self.connection.pk),
                    "model": "test-model", "method": method, "source_ids": [source], "allow_provider": True})
                self.assertEqual(response.status_code, 202, response.data)
                run = self.complete(response.data["run_id"])
                self.assertEqual(run.regions.filter(stage="extract", completed_at__isnull=False).count(), 1)
                self.assertEqual(run.regions.filter(stage="audit", completed_at__isnull=False).count(), 1)
                self.assertEqual(run.regions.filter(stage="plan_audit", completed_at__isnull=False).exists(), method == "selective")
                self.assertEqual(run.regions.filter(stage="interpret", completed_at__isnull=False).exists(), method == "staged")
                self.assertEqual(run.proposals.count(), 2)
                if method == "selective":
                    self.assertEqual(run.report["audit_scope"][0]["audit"], "selected")

    def test_partial_source_readings_reuse_completed_source_only_recheck(self):
        session, source = self.session()
        first_id = self.start(session, source)

        def partial_model(token, name, instructions, data, *, heartbeat=None):
            response, usage = self.synthetic_model(token, name, instructions, data)
            submitted = json.loads(data)
            if "original" in submitted:
                result = json.loads(response)
                result.update(coverage="partial", limits=["Some words are missing from the transcript."])
                response = json.dumps(result)
            elif "readings" in submitted:
                self.assertTrue(any(limit["coverage"] == "partial" for limit in submitted["source_read_limits"]))
            return response, usage

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=partial_model):
            first = self.drain(first_id)
        self.assertEqual(first.state, "complete", first.error_code)
        self.assertEqual(first.regions.filter(stage="recheck", completed_at__isnull=False).count(), 1)

        body = {"connection_id": str(self.connection.pk), "model": "test-model", "method": "selective",
                "source_ids": [source], "allow_provider": True, "reuse_completed_reads": True}
        submitted = self.post(f"/sessions/{session}/runs", body)
        self.assertEqual(submitted.status_code, 202, submitted.data)
        second = AuthoringRun.objects.get(pk=submitted.data["run_id"])
        self.assertEqual(second.regions.filter(completed_at__isnull=False).count(), 3)
        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=partial_model) as infer:
            second = self.drain(second.pk)
        self.assertEqual(second.state, "complete", second.error_code)
        self.assertEqual(infer.call_count, 1)
        self.assertEqual(second.report["coverage_status"], "partial")
        self.assertEqual(sum(bool(row["reused_from"]) for row in second.report["regions"]), 3)

    def test_long_source_partitions_reconcile_without_losing_occurrences(self):
        session, _ = self.session(self.world_id)
        text = "\n".join(f"Observation-{i:03d} occurred. " + "Context filler. " * 65 for i in range(60))
        source = self.post(f"/sessions/{session}/sources", {"label": "Long synthetic transcript", "kind": "transcript", "text": text})
        self.assertEqual(source.status_code, 201, source.data)
        run_id = self.start(session, source.data["id"])

        def model(token, name, instructions, data, *, heartbeat=None):
            submitted = json.loads(data)
            if "original" in submitted:
                readings = [{"key": match[0], **content(match[0], kind="event"), "description": match[0],
                             "evidence": [{"quote": match[0], "relation": "supports"}]}
                            for match in re.finditer(r"Observation-\d{3} occurred\.", submitted["original"])]
                result = {"readings": readings, "coverage": "checked", "unresolved": [], "limits": []}
            elif "earlier_proposals" in submitted:
                groups = {}
                for reading in submitted["readings"]:
                    groups.setdefault(reading["title"], []).append(reading)
                earlier = {row["title"]: row for row in self.earlier_rows(submitted)}
                result = {"records": [], "augmentations": [], "revisions": [], "feedback": [], "unresolved": [], "limitations": []}
                for index, (title, related) in enumerate(groups.items()):
                    support = {"reading_ids": [r["key"] for r in related],
                               "evidence_ids": self.evidence_handles(related, submitted)}
                    if title in earlier:
                        result["augmentations"].append({"target": earlier[title]["key"], "kind": "event",
                                                        "reason": "Same exact occurrence", **support})
                    else:
                        result["records"].append({"key": f"record-{index}", **content(title, kind="event"), "description": title,
                                                  "operation": "create", "target": "", "group": "", "requires": [], **support})
            else:
                first, merges = {}, []
                for proposed in submitted["proposals"]:
                    if proposed["title"] in first:
                        merges.append({"from": proposed["key"], "to": first[proposed["title"]], "reason": "Same exact occurrence"})
                    else:
                        first[proposed["title"]] = proposed["key"]
                result = {"identity_merges": merges, "additional_links": [], "joint_groups": [],
                          "feedback": [], "unresolved": [], "limitations": [],
                          "resynthesis_required": False, "resynthesis_reason": ""}
            return json.dumps(result), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        with patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            run = self.drain(run_id)
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertGreater(run.regions.filter(stage="partition", completed_at__isnull=False).count(), 1)
        self.assertTrue(run.regions.filter(stage="reconcile", completed_at__isnull=False).exists())
        self.assertEqual(set(run.proposals.values_list("payload__title", flat=True)), {f"Observation-{i:03d} occurred." for i in range(60)})
        self.assertEqual(run.proposals.count(), 60)
        self.assertEqual(run.report["unmapped_readings"], [])
        self.assertTrue(any(region.result.get("augmentations") for region in run.regions.filter(stage="partition")))

    def test_personal_reuse_preserves_links_original_evidence_and_manual_creation(self):
        session, source = self.session()
        run = self.complete(self.start(session, source))
        choices = [self.approve(session, run, p) for p in run.proposals.all()]
        response = self.post(f"/sessions/{session}/runs/{run.id}/save", {"selection": choices})
        self.assertEqual(response.status_code, 200, response.data)
        event = AuthoringRecord.objects.get(kind="event")
        scene = AuthoringRecord.objects.get(kind="scene")
        workspace = event.workspace
        path = f"/workspaces/{workspace.pk}/reuse"
        selection = [{"id": str(scene.pk), "revision": 1}]
        self.assertEqual(self.post(path, {"world_id": self.world_id, "selection": selection}).status_code, 409)
        selection.append({"id": str(event.pk), "revision": 1})
        key = uuid4()
        body = {"world_id": self.world_id, "selection": selection}
        response = self.post(path, body, key)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.post(path, body, key).data, response.data)
        destination = AuthoringRecord.objects.get(workspace__world_id=self.world_id, kind="scene")
        new_event = AuthoringRecord.objects.get(workspace__world_id=self.world_id, kind="event")
        self.assertEqual(destination.payload["links"][0]["target"], str(new_event.pk))
        self.assertEqual(destination.evidence[-1]["origin_record_id"], str(scene.pk))
        self.assertEqual(destination.evidence[0]["source_session_id"], session)
        self.assertEqual(destination.evidence[0]["source_id"], source)
        self.assertEqual(scene.payload["links"][0]["target"], str(event.pk))
        payload = content("Manual outline note", kind="note")
        payload.pop("kind")
        path = f"/workspaces/{destination.workspace_id}/records"
        response = self.post(path, {"kind": "note", "payload": payload, "expected_revision": 1})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["record"]["evidence"][0]["relation"], "author_creation")
        self.assertEqual(self.client.get(f"/api/v1/authoring/sessions/{session}/sources/{source}/original").content,
                         b"Ada visits Jo. A scene depicts the visit.")

    def test_world_publication_requires_separate_exact_review_and_is_attributable(self):
        session, source = self.session(self.world_id)
        run = self.complete(self.start(session, source))
        choices = [self.approve(session, run, p) for p in run.proposals.all()]
        response = self.post(f"/sessions/{session}/runs/{run.id}/save", {"selection": choices})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world_id).exists())
        record = AuthoringRecord.objects.get(kind="event")
        workspace = record.workspace
        path = f"/workspaces/{workspace.id}/publication"
        selection = [{"id": str(record.id), "revision": record.revision}]
        preview = self.post(path, {"operation": "preview", "selection": selection})
        self.assertEqual(preview.status_code, 200, preview.data)
        bad = self.post(path, {"operation": "publish", "selection": selection, "reviewed_digest": "wrong"})
        self.assertEqual(bad.status_code, 409, bad.data)
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world_id).exists())
        key = uuid4()
        body = {"operation": "publish", "selection": selection, "reviewed_digest": preview.data["digest"]}
        response = self.post(path, body, key)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.post(path, body, key).data, response.data)
        record.refresh_from_db()
        event = WikiEvent.objects.get(pk=record.canonical_id, wiki_id=self.world_id)
        self.assertEqual(event.name, "Visit")
        self.assertIsNone(event.tick)
        self.assertEqual(event.date_precision, "unknown")
        self.assertEqual(WikiEvent.objects.filter(wiki_id=self.world_id).count(), 1)
        self.assertIsNone(AuthoringRecord.objects.get(kind="scene").canonical_id)

    def test_publication_group_rolls_back_prior_member_and_stale_authority(self):
        from .models import AuthoringWorkspace
        workspace = AuthoringWorkspace.objects.create(owner=self.owner, world_id=self.world_id)
        place_payload = content("Place", kind="place")
        place_payload.pop("kind")
        place = AuthoringRecord.objects.create(workspace=workspace, kind="place", revision=1, payload=place_payload)
        event_payload = content("Invalid participant", kind="event")
        event_payload.pop("kind")
        event_payload["links"] = [{"relation": "participant", "target": str(place.pk), "role": "", "qualifier": ""}]
        event = AuthoringRecord.objects.create(workspace=workspace, kind="event", revision=1, payload=event_payload)
        selection = [{"id": str(r.pk), "revision": 1} for r in (place, event)]
        path = f"/workspaces/{workspace.pk}/publication"
        preview = self.post(path, {"operation": "preview", "selection": selection})
        self.assertEqual(preview.status_code, 200, preview.data)
        body = {"operation": "publish", "selection": selection, "reviewed_digest": preview.data["digest"]}
        grant = WorldAccess.objects.get(world_id=self.world_id, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=False)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=True)
        self.assertEqual(self.post(path, body).status_code, 409)
        preview = self.post(path, {"operation": "preview", "selection": selection})
        body["reviewed_digest"] = preview.data["digest"]
        response = self.post(path, body)
        self.assertEqual(response.status_code, 422, response.data)
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world_id).exists())
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world_id).exists())
        self.assertFalse(AuthoringRecord.objects.filter(workspace=workspace).exclude(canonical_id=None).exists())
