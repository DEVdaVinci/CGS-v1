"""Saved-note promotion and non-propagating upstream comparison."""
from copy import deepcopy
import json
import os
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from cgs.api import CgsError
from cgs.worlds.models import WikiEntry, WikiEvent, WorldAccess
from cgs.worlds.services import create_world

from .analysis import claim_run, process_run
from .compact_output import compact_reading, compact_record
from .development import compare_reuse, promote_note
from .models import AuthoringConnection, AuthoringReceipt, AuthoringRecord, AuthoringRun, AuthoringWorkspace
from .services import (add_source, create_manual_record, create_session, edit_saved,
                       reuse_personal_records, review, save_selection, start_run)
from .test_contracts import content


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
class AuthoringDevelopmentTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user(username="development-owner", password="test-password")
        self.other = users.objects.create_user(username="development-other", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        _, world = create_world(self.owner.pk, uuid4(), "Development fixture world")
        self.world_id = world["world"]["id"]
        self.personal = AuthoringWorkspace.objects.create(owner=self.owner)

    @staticmethod
    def payload(title):
        output = content(title)
        del output["kind"]
        return output

    def manual(self, workspace, kind, title, *, links=()):
        workspace.refresh_from_db()
        payload = self.payload(title)
        payload["links"] = list(links)
        result = create_manual_record(self.owner, workspace.pk, uuid4(), {
            "kind": kind, "payload": payload, "expected_revision": workspace.revision})
        workspace.refresh_from_db()
        return AuthoringRecord.objects.get(pk=result["record"]["id"])

    def edit(self, record, **changes):
        result = edit_saved(self.owner, record.workspace_id, record.pk, uuid4(), {
            "operation": "edit", "expected_revision": record.revision, "payload": {**record.payload, **changes}})
        record.refresh_from_db()
        return result

    def promotion(self, note):
        note.refresh_from_db()
        return {"expected_revision": note.revision,
                "expected_workspace_revision": note.workspace.revision,
                "kind": "direction", "payload": self.payload("Shadow across the frame")}

    def assert_error(self, status_code, action, *args):
        with self.assertRaises(CgsError) as raised:
            action(*args)
        self.assertEqual(raised.exception.status_code, status_code)

    def source_note(self):
        """Save one source-grounded note through the ordinary worker and review services."""
        session = create_session(self.owner, uuid4(), "Original camera notes")
        sentence = "Perhaps the shadow crosses the frame before the door opens."
        source = add_source(self.owner, session["id"], uuid4(), {
            "kind": "transcript", "label": "Production thoughts", "text": sentence})
        connection = AuthoringConnection.objects.create(owner=self.owner, client_id="development-fixture",
            subject="fixture-subject", label="Synthetic connection", enabled=True, plan_enabled=True,
            spending_confirmed=True, catalog=[{"id": "test-model", "label": "Synthetic model"}])
        result = start_run(self.owner, session["id"], uuid4(), {
            "connection_id": str(connection.pk), "model": "test-model", "method": "selective",
            "source_ids": [source["id"]], "allow_provider": True})
        run_id = result["run_id"]

        def model(token, model_id, instructions, data, *, heartbeat=None):
            submitted = json.loads(data)
            payload = {**content("Possible camera direction", kind="note"), "description": sentence,
                       "commitment": "tentative"}
            if "original" in submitted:
                answer = {"readings": [compact_reading({"key": "camera", **payload,
                    "evidence": [{"quote": sentence, "relation": "supports"}]})],
                    "coverage": "checked", "unresolved": [], "limits": []}
            else:
                answer = {"records": [compact_record({"key": "camera", **payload, "operation": "create",
                    "reading_ids": [row["key"] for row in submitted["readings"]]})],
                    "feedback": [], "unresolved": [], "limitations": []}
            return json.dumps(answer), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        with patch.dict(os.environ, {"CGS_AUTHORING_SOURCE_WORKERS": "1"}), \
                patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            for _ in range(30):
                run = AuthoringRun.objects.get(pk=run_id)
                if run.state not in ("queued", "running"):
                    break
                claim = claim_run()
                self.assertIsNotNone(claim)
                process_run(*claim)
            else:
                self.fail("Source-note fixture did not finish its bounded worker stages.")
        self.assertEqual(run.state, "complete", run.error_code)
        proposal = run.proposals.get(kind="note")
        review(self.owner, session["id"], run.pk, proposal.pk, {"decision": "accept", "expected_revision": 0})
        proposal.refresh_from_db()
        save_selection(self.owner, session["id"], run.pk, uuid4(), {
            "selection": [{"id": str(proposal.pk), "revision": proposal.review_revision}]})
        return AuthoringRecord.objects.get(pk=proposal.record_id), source

    def test_promote_saved_source_note_keeps_exact_note_evidence_history_and_unrelated_record(self):
        note, source = self.source_note()
        remainder = self.manual(self.personal, "note", "Unresolved sound instruction")
        original_note = deepcopy(note.payload), deepcopy(note.evidence), note.revision
        history = note.history.get(revision=1)
        self.assertEqual(history.evidence[0]["source_id"], source["id"])
        data = self.promotion(note)
        data["payload"]["commitment"] = "desired"
        data["payload"]["links"] = [{"relation": "related_to", "target": str(note.pk), "role": "", "qualifier": ""}]
        key = uuid4()
        path = f"/api/v1/authoring/workspaces/{self.personal.pk}/records/{note.pk}/promote"
        response = self.client.post(path, data, format="json", HTTP_IDEMPOTENCY_KEY=str(key))
        self.assertEqual(response.status_code, 201, response.data)
        result = response.data
        replay = self.client.post(path, data, format="json", HTTP_IDEMPOTENCY_KEY=str(key))
        self.assertEqual(replay.status_code, 201, replay.data)
        self.assertEqual(replay.data, result)
        self.assert_error(409, promote_note, self.owner, self.personal.pk, note.pk, key,
                          {**data, "kind": "scene"})
        promoted = AuthoringRecord.objects.get(pk=result["record"]["id"])
        self.assertEqual(promoted.kind, "direction")
        self.assertEqual(promoted.payload, data["payload"])
        self.assertEqual(promoted.evidence[:-1], original_note[1])
        marker = promoted.evidence[-1]
        self.assertEqual(marker["relation"], "author_promotion")
        self.assertEqual(marker["origin_record_id"], str(note.pk))
        self.assertEqual(marker["origin_revision"], 1)
        self.assertEqual(marker["origin_receipt_id"], str(history.receipt_id))
        self.assertEqual(marker["origin_proposal_id"], str(history.proposal_id))
        self.assertEqual(promoted.history.get().evidence, promoted.evidence)
        self.assertIsNone(promoted.canonical_id)
        note.refresh_from_db()
        self.assertEqual((note.payload, note.evidence, note.revision), original_note)
        self.assertTrue(note.active)
        self.assertEqual(note.history.count(), 1)
        remainder.refresh_from_db()
        self.assertEqual(remainder.revision, 1)
        self.assertEqual(remainder.payload["title"], "Unresolved sound instruction")
        self.assertEqual(self.personal.records.count(), 3)
        self.assertEqual(AuthoringReceipt.objects.filter(operation="promote_note").count(), 1)
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world_id).exists())
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world_id).exists())

    def test_promotion_rejects_stale_foreign_invalid_graph_and_invalid_kind(self):
        note = self.manual(self.personal, "note", "Pending outline")
        data = self.promotion(note)
        self.assert_error(404, promote_note, self.other, self.personal.pk, note.pk, uuid4(), data)
        self.assert_error(400, promote_note, self.owner, self.personal.pk, note.pk, uuid4(), {**data, "kind": "note"})
        bad_payload = {**data["payload"], "links": [{"relation": "related_to", "target": str(uuid4()), "role": "", "qualifier": ""}]}
        self.assert_error(422, promote_note, self.owner, self.personal.pk, note.pk, uuid4(), {**data, "payload": bad_payload})
        self.edit(note, title="Amended outline")
        self.assert_error(409, promote_note, self.owner, self.personal.pk, note.pk, uuid4(), data)
        data = self.promotion(note)
        self.manual(self.personal, "note", "Independent note")
        self.assert_error(409, promote_note, self.owner, self.personal.pk, note.pk, uuid4(), data)
        self.assertFalse(AuthoringReceipt.objects.filter(operation="promote_note").exists())
        self.assertEqual(self.personal.records.count(), 2)

    def test_reuse_compares_pinned_upstream_and_local_changes_without_false_link_differences(self):
        event = self.manual(self.personal, "event", "Door opening")
        scene = self.manual(self.personal, "scene", "Shadow scene", links=[
            {"relation": "depicts", "target": str(event.pk), "role": "", "qualifier": ""}])
        result = reuse_personal_records(self.owner, self.personal.pk, uuid4(), {"world_id": self.world_id,
            "selection": [{"id": str(record.pk), "revision": record.revision} for record in (event, scene)]})
        copied = AuthoringRecord.objects.get(pk=next(row["id"] for row in result["effects"] if row["origin_id"] == str(scene.pk)))
        first = compare_reuse(self.owner, copied.workspace_id, copied.pk)
        self.assertEqual(first["origin"]["pinned"]["payload"], scene.payload)
        self.assertNotEqual(first["origin"]["pinned"]["payload"]["links"], first["local"]["initial"]["payload"]["links"])
        self.assertEqual(first["upstream_changed_fields"], [])
        self.assertEqual(first["local_changed_fields"], [])
        self.edit(scene, title="Upstream revised scene")
        self.edit(copied, description="Independent local camera direction")
        path = f"/api/v1/authoring/workspaces/{copied.workspace_id}/records/{copied.pk}/reuse-comparison"
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.data)
        comparison = response.data
        self.assertEqual(comparison["upstream_changed_fields"], ["title"])
        self.assertEqual(comparison["local_changed_fields"], ["description"])
        self.assertEqual(comparison["origin"]["pinned"]["revision"], 1)
        self.assertEqual(comparison["origin"]["current"]["revision"], 2)
        self.assertEqual(comparison["origin"]["current"]["payload"]["title"], "Upstream revised scene")
        self.assertEqual(comparison["local"]["current"]["payload"]["title"], "Shadow scene")
        self.assertEqual(comparison["local"]["current"]["payload"]["description"], "Independent local camera direction")
        self.assertEqual(comparison["local"]["current"]["revision"], 2)
        self.assertEqual(copied.history.count(), 2)
        self.assertEqual(scene.history.count(), 2)
        self.assertEqual(compare_reuse(self.owner, copied.workspace_id, copied.pk), comparison)

    def test_reuse_comparison_denies_foreign_and_unrelated_records_and_revoked_authority(self):
        note = self.manual(self.personal, "note", "Private source planning")
        result = reuse_personal_records(self.owner, self.personal.pk, uuid4(), {"world_id": self.world_id,
            "selection": [{"id": str(note.pk), "revision": 1}]})
        copied = AuthoringRecord.objects.get(pk=result["effects"][0]["id"])
        self.assert_error(404, compare_reuse, self.other, copied.workspace_id, copied.pk)
        self.assert_error(404, compare_reuse, self.owner, self.personal.pk, note.pk)
        self.assert_error(404, compare_reuse, self.owner, copied.workspace_id, note.pk)
        data = self.promotion(copied)
        WorldAccess.objects.filter(account=self.owner, world_id=self.world_id).update(enabled=False)
        self.assert_error(404, compare_reuse, self.owner, copied.workspace_id, copied.pk)
        self.assert_error(404, promote_note, self.owner, copied.workspace_id, copied.pk, uuid4(), data)
