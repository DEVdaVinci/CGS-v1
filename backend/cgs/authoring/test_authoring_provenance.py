"""Published Wiki origins reopen only the caller's authorized authoring records."""
import json
import os
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from cgs.worlds.models import WikiEntry, WikiEvent, WorldAccess
from cgs.worlds.services import create_world
from .analysis import claim_run, process_run
from .compact_output import compact_reading, compact_record
from .models import AuthoringConnection, AuthoringRecord, AuthoringRun, AuthoringSession
from .test_contracts import content


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
class AuthoringProvenanceTests(TestCase):
    def setUp(self):
        account = get_user_model()
        self.owner = account.objects.create_user(username="origin-owner", password="test-password")
        self.other = account.objects.create_user(username="origin-other", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        _, world = create_world(self.owner.pk, uuid4(), "Origin fixture world")
        self.world_id = world["world"]["id"]
        self.connection = AuthoringConnection.objects.create(
            owner=self.owner, client_id="origin-test", subject="test-subject", label="Synthetic connection",
            plan_enabled=True, enabled=True, spending_confirmed=True,
            catalog=[{"id": "test-model", "label": "Synthetic model"}],
        )

    def post(self, path, data):
        return self.client.post("/api/v1/authoring" + path, data, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))

    def session(self, world_id, title="Private source notes"):
        response = self.post("/sessions", {"title": title, "world_id": world_id})
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["id"]

    def source(self, session, text):
        response = self.post(f"/sessions/{session}/sources", {"label": "Private transcript", "kind": "transcript", "text": text})
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["id"]

    @staticmethod
    def model(facts):
        def infer(token, model, instructions, data, *, heartbeat=None):
            request = json.loads(data)
            if "original" in request:
                result = {"readings": [compact_reading({"key": key, **content(title, kind=kind), "description": text,
                          "evidence": [{"quote": text, "relation": "supports"}]}) for key, title, kind, text in facts],
                          "coverage": "checked", "unresolved": [], "limits": []}
            else:
                result = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
                for key, title, kind, text in facts:
                    related = [row for row in request["readings"] if row["title"] == title]
                    row = {"key": key, **content(title, kind=kind), "description": text, "operation": "create",
                           "reading_ids": [reading["key"] for reading in related]}
                    if kind == "event":
                        row["links"] = [{"relation": "participant", "target": facts[0][0], "role": "", "qualifier": ""}]
                    result["records"].append(compact_record(row))
            return json.dumps(result), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}
        return infer

    def save_source_records(self, session, facts):
        source_text = " ".join(fact[3] for fact in facts)
        source = self.source(session, source_text)
        submitted = self.post(f"/sessions/{session}/runs", {"connection_id": str(self.connection.pk), "model": "test-model",
            "method": "selective", "source_ids": [source], "allow_provider": True})
        self.assertEqual(submitted.status_code, 202, submitted.data)
        run_id = submitted.data["run_id"]
        with patch.dict(os.environ, {"CGS_AUTHORING_SOURCE_WORKERS": "1"}), \
                patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=self.model(facts)):
            for _ in range(20):
                run = AuthoringRun.objects.get(pk=run_id)
                if run.state not in ("queued", "running"):
                    break
                claim = claim_run()
                self.assertIsNotNone(claim)
                process_run(*claim)
            else:
                self.fail("Fixture analysis did not finish.")
        self.assertEqual(run.state, "complete", run.error_code)
        selections = []
        for proposal in run.proposals.all():
            reviewed = self.post(f"/sessions/{session}/runs/{run.pk}/proposals/{proposal.pk}",
                                 {"decision": "accept", "expected_revision": proposal.review_revision})
            self.assertEqual(reviewed.status_code, 200, reviewed.data)
            proposal.refresh_from_db()
            selections.append({"id": str(proposal.pk), "revision": proposal.review_revision})
        saved = self.post(f"/sessions/{session}/runs/{run.pk}/save", {"selection": selections})
        self.assertEqual(saved.status_code, 200, saved.data)
        return source, [AuthoringRecord.objects.get(pk=row["id"]) for row in saved.data["effects"]]

    def publish(self, records):
        path = f"/workspaces/{records[0].workspace_id}/publication"
        selection = [{"id": str(record.pk), "revision": record.revision} for record in records]
        preview = self.post(path, {"operation": "preview", "selection": selection})
        self.assertEqual(preview.status_code, 200, preview.data)
        publication = self.post(path, {"operation": "publish", "selection": selection,
                                      "reviewed_digest": preview.data["digest"]})
        self.assertEqual(publication.status_code, 200, publication.data)
        for record in records:
            record.refresh_from_db()
            self.assertIsNotNone(record.canonical_id)

    def origins(self, record=None, *, world=None, kind=None, canonical_id=None):
        return self.client.get("/api/v1/authoring/origins", {"world": world or self.world_id,
            "kind": kind or record.canonical_kind, "id": canonical_id or str(record.canonical_id)})

    def test_actual_published_entry_and_event_reopen_own_draft_and_exact_private_source(self):
        session = self.session(self.world_id)
        source, records = self.save_source_records(session, [
            ("ada", "Ada", "person", "Ada patrols the quiet courtyard."),
            ("patrol", "Night patrol", "event", "The night patrol passes the locked gate."),
        ])
        self.publish(records)
        person = next(record for record in records if record.kind == "person")
        event = next(record for record in records if record.kind == "event")
        self.assertTrue(WikiEntry.objects.filter(pk=person.canonical_id, wiki_id=self.world_id).exists())
        self.assertTrue(WikiEvent.objects.filter(pk=event.canonical_id, wiki_id=self.world_id).exists())
        for record in records:
            expected = {"id": str(record.pk), "title": record.payload["title"], "kind": record.kind,
                        "session_id": session, "revision": record.revision}
            response = self.origins(record)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data, {"records": [expected]})
            self.assertIn("no-store", response["Cache-Control"])
            detail = self.client.get(f"/api/v1/authoring/sessions/{response.data['records'][0]['session_id']}")
            reopened = next(row for row in detail.data["records"] if row["id"] == str(record.pk))
            self.assertEqual(reopened["revision"], record.revision)
            self.assertEqual(reopened["evidence"], record.evidence)
            self.assertTrue(all(anchor["source_id"] == source and anchor["source_session_id"] == session
                                for anchor in reopened["evidence"]))
        original = self.client.get(f"/api/v1/authoring/sessions/{session}/sources/{source}/original")
        self.assertEqual(original.content, b"Ada patrols the quiet courtyard. The night patrol passes the locked gate.")
        self.assertEqual(self.origins(event, kind="entry").status_code, 404)
        self.assertEqual(self.origins(person, canonical_id=str(uuid4())).status_code, 404)
        _, another = create_world(self.owner.pk, uuid4(), "Other world")
        self.assertEqual(self.origins(person, world=another["world"]["id"]).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/authoring/origins", {
            "world": self.world_id, "kind": "entry", "id": str(person.canonical_id), "view_as": str(person.canonical_id)
        }).status_code, 400)

        # A hidden or malformed matching draft cannot become an origin.
        AuthoringRecord.objects.create(workspace=person.workspace, kind="person", payload=person.payload,
            canonical_id=person.canonical_id, canonical_kind="entry", active=False, revision=1)
        AuthoringRecord.objects.create(workspace=person.workspace, kind="event", payload=event.payload,
            canonical_id=person.canonical_id, canonical_kind="entry", revision=1)
        self.assertEqual(len(self.origins(person).data["records"]), 1)

        self.client.force_authenticate(self.other)
        self.assertEqual(self.origins(person).status_code, 404)
        grant = WorldAccess.objects.create(world_id=self.world_id, account=self.other, enabled=True,
            role=WorldAccess.Role.EDITOR, capabilities=["edit_world", "read_source"])
        self.assertEqual(self.origins(person).data, {"records": []})
        self.assertEqual(self.client.get(f"/api/v1/authoring/sessions/{session}/sources/{source}/original").status_code, 404)
        # A second author may have their own draft association to the same
        # canonical identity. The lookup never combines the authors' workspaces.
        editor_session = self.session(self.world_id, "Editor's own draft")
        editor_workspace = AuthoringSession.objects.get(pk=editor_session).workspace
        editor_payload = content("Editor's draft")
        editor_payload.pop("kind")
        editor_record = AuthoringRecord.objects.create(
            workspace=editor_workspace, kind="person", payload=editor_payload, revision=1,
            canonical_id=person.canonical_id, canonical_kind="entry",
            evidence=[{"relation": "author_creation", "author_id": str(self.other.pk)}],
        )
        expected_editor = {"records": [{"id": str(editor_record.pk), "title": editor_payload["title"],
                                        "kind": "person", "session_id": editor_session, "revision": 1}]}
        self.assertEqual(self.origins(person).data, expected_editor)
        WikiEntry.objects.filter(pk=person.canonical_id).update(author_only=True)
        self.assertEqual(self.origins(person).data, expected_editor)
        grant.capabilities = ["edit_world"]
        grant.save(update_fields=["capabilities"])
        denied = self.origins(person)
        self.assertEqual(denied.status_code, 403, denied.data)
        grant.enabled = False
        grant.save(update_fields=["enabled"])
        self.assertEqual(self.origins(person).status_code, 404)

        # An author-only Wiki entry is still visible in the authorized author
        # view; the provenance route uses that same audience, never a character.
        self.client.force_authenticate(self.owner)
        self.assertEqual([row["id"] for row in self.origins(person).data["records"]], [str(person.pk)])

    def test_reused_personal_source_reopens_destination_session_not_inbox_or_unrelated_session(self):
        inbox = self.session(None, "Personal capture")
        source, records = self.save_source_records(inbox, [("keeper", "Keeper", "person", "The keeper carries a lantern.")])
        personal = records[0]
        reuse = self.post(f"/workspaces/{personal.workspace_id}/reuse", {"world_id": self.world_id,
                          "selection": [{"id": str(personal.pk), "revision": personal.revision}]})
        self.assertEqual(reuse.status_code, 201, reuse.data)
        destination = AuthoringRecord.objects.get(pk=reuse.data["effects"][0]["id"])
        destination_session = reuse.data["session_id"]
        later = self.session(self.world_id, "Later unrelated capture")
        self.publish([destination])
        response = self.origins(destination)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["records"][0]["session_id"], destination_session)
        self.assertNotIn(destination_session, (inbox, later))
        self.assertEqual(AuthoringSession.objects.get(pk=destination_session).workspace_id, destination.workspace_id)
        detail = self.client.get(f"/api/v1/authoring/sessions/{destination_session}")
        record = next(row for row in detail.data["records"] if row["id"] == str(destination.pk))
        evidence = next(anchor for anchor in record["evidence"] if anchor.get("source_id"))
        self.assertEqual(evidence["source_id"], source)
        self.assertEqual(evidence["source_session_id"], inbox)
        original = self.client.get(f"/api/v1/authoring/sessions/{inbox}/sources/{source}/original")
        self.assertEqual(original.content, b"The keeper carries a lantern.")

    def test_malformed_foreign_private_source_cannot_be_returned_as_an_origin(self):
        session = self.session(self.world_id)
        _, records = self.save_source_records(session, [("scout", "Scout", "person", "The scout watches the bridge.")])
        record = records[0]
        self.publish([record])
        self.assertEqual(len(self.origins(record).data["records"]), 1)
        self.client.force_authenticate(self.other)
        foreign_session = self.session(None, "Other private capture")
        foreign_source = self.source(foreign_session, "Foreign author's private text.")
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(f"/api/v1/authoring/sessions/{foreign_session}/sources/{foreign_source}/original").status_code,
                         404)
        # Simulate invalid retained locator metadata. Never route the caller to
        # an unauthorized author's evidence even when the canonical mapping is real.
        original = list(record.evidence)
        record.evidence = [*original, {"source_id": foreign_source, "source_session_id": foreign_session,
                                       "quote": "Foreign author's private text.", "relation": "supports"}]
        record.save(update_fields=["evidence"])
        self.assertEqual(self.origins(record).data, {"records": []})
        record.evidence = [{**anchor, "source_session_id": foreign_session} for anchor in original]
        record.save(update_fields=["evidence"])
        self.assertEqual(self.origins(record).data, {"records": []})
