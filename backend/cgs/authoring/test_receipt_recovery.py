from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from cgs.worlds.models import WorldAccess
from cgs.worlds.services import create_world
from .models import AuthoringSession


class AuthoringReceiptRecoveryTests(TestCase):
    def setUp(self):
        user = get_user_model()
        self.owner = user.objects.create_user(username="receipt-owner", password="fixture")
        self.editor = user.objects.create_user(username="receipt-editor", password="fixture")
        _, world = create_world(self.owner.pk, uuid4(), "Receipt recovery world")
        self.world = world["world"]["id"]
        self.grant = WorldAccess.objects.create(world_id=self.world, account=self.editor, enabled=True,
            role=WorldAccess.Role.EDITOR, capabilities=["edit_world", "read_source"])
        self.client = APIClient()
        self.client.force_authenticate(self.editor)

    def post(self, path, data, key):
        return self.client.post("/api/v1/authoring" + path, data, format="json", HTTP_IDEMPOTENCY_KEY=str(key))

    def recover(self, key):
        return self.client.get(f"/api/v1/authoring/receipts/{key}")

    def test_lost_source_response_exact_receipt_retry_and_current_access(self):
        session_key = uuid4()
        session = self.post("/sessions", {"world_id": self.world, "title": "Receipt fixture"}, session_key)
        self.assertEqual(session.status_code, 201, session.data)
        session_id = session.data["id"]
        self.assertEqual(self.recover(session_key).data["references"], {"session_id": session_id})
        source_key = uuid4()
        path = f"/sessions/{session_id}/sources"
        data = {"label": "Private text", "kind": "transcript", "text": "Private source content."}
        lost = self.post(path, data, source_key)
        self.assertEqual(lost.status_code, 201, lost.data)
        recovered = self.recover(source_key)
        self.assertEqual(recovered.status_code, 200, recovered.data)
        self.assertEqual(recovered.data["operation"], "add_source")
        self.assertEqual(recovered.data["state"], "committed")
        self.assertEqual(recovered.data["references"], {"source_id": lost.data["id"]})
        self.assertNotIn("Private", str(recovered.data))
        replay = self.post(path, data, source_key)
        self.assertEqual(replay.status_code, 201, replay.data)
        self.assertEqual(replay.data, lost.data)
        self.assertEqual(AuthoringSession.objects.get(pk=session_id).sources.count(), 1)
        self.assertEqual(self.post(path, {**data, "text": "Different"}, source_key).status_code, 409)
        self.assertEqual(self.recover(uuid4()).status_code, 404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.recover(source_key).status_code, 404)
        self.client.force_authenticate(self.editor)
        self.grant.capabilities = ["edit_world"]
        self.grant.save(update_fields=["capabilities"])
        self.assertEqual(self.recover(source_key).status_code, 404)
