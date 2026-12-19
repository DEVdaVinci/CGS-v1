from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from cgs.worlds.models import WikiEvent, WorldAccess
from cgs.worlds.services import create_world
from .models import AuthoringRecord, AuthoringWorkspace
from .test_contracts import content


class PartialReversalTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="partial-reversal-owner")
        _, created = create_world(self.owner.pk, uuid4(), "Partial reversal fixture")
        self.world = created["world"]["id"]
        self.workspace = AuthoringWorkspace.objects.create(owner=self.owner, world_id=self.world)
        self.path = f"/api/v1/authoring/workspaces/{self.workspace.pk}/records"
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def post(self, path, body, key=None):
        return self.client.post(path, body, format="json", HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))

    def create(self, title, kind, **changes):
        payload = content(title, kind=kind)
        payload.pop("kind")
        self.workspace.refresh_from_db()
        response = self.post(self.path, {"kind": kind, "payload": {**payload, **changes}, "expected_revision": self.workspace.revision})
        self.assertEqual(response.status_code, 201, response.data)
        return AuthoringRecord.objects.get(pk=response.data["record"]["id"])

    def edit(self, record, **changes):
        response = self.post(self.path + f"/{record.pk}", {"operation": "edit", "expected_revision": record.revision,
            "payload": {**record.payload, **changes}})
        self.assertEqual(response.status_code, 200, response.data)
        record.refresh_from_db()

    def test_reverse_earlier_manual_effect_preserves_later_disjoint_edit_and_linked_scene(self):
        event = self.create("Visit", "event", description="Original account")
        self.edit(event, title="Revised visit")
        scene = self.create("Later scene", "scene", links=[{"relation": "depicts", "target": str(event.pk), "role": "", "qualifier": ""}])
        scene_payload, scene_revision = scene.payload, scene.revision
        self.edit(event, description="Later editorial context retained")
        self.assertEqual(event.revision, 3)
        path = self.path + f"/{event.pk}"
        preview = self.client.get(path, {"reverse": 2})
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data["reversal"], {"payload": {**event.payload, "title": "Visit"}, "active": True, "conflicts": []})

        # The preview grants no new write authority; use a fresh authorized
        # submission after restoring the owner's access.
        grant = WorldAccess.objects.get(world_id=self.world, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=False)
        body = {"operation": "reverse", "target_revision": 2, "expected_revision": 3}
        denied = self.post(path, body)
        self.assertEqual(denied.status_code, 404)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=True)
        self.assertEqual(self.client.get(path, {"reverse": 2}).data["reversal"], preview.data["reversal"])

        key = uuid4()
        applied = self.post(path, body, key)
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(self.post(path, body, key).data, applied.data)
        event.refresh_from_db(); scene.refresh_from_db()
        self.assertEqual(event.revision, 4)
        self.assertEqual((event.payload["title"], event.payload["description"]), ("Visit", "Later editorial context retained"))
        self.assertEqual((scene.revision, scene.payload), (scene_revision, scene_payload))
        self.assertEqual(scene.payload["links"][0]["target"], str(event.pk))
        self.assertEqual([(r.revision, r.payload["title"], r.payload["description"]) for r in event.history.all()], [
            (1, "Visit", "Original account"), (2, "Revised visit", "Original account"),
            (3, "Revised visit", "Later editorial context retained"), (4, "Visit", "Later editorial context retained")])
        self.assertEqual(event.history.last().receipt_id, event.workspace.receipts.get(key=key).pk)
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world).exists())

    def test_later_same_field_edit_blocks_reversal_without_new_effect(self):
        event = self.create("Original", "event")
        self.edit(event, title="Earlier edit")
        self.edit(event, title="Later edit")
        path = self.path + f"/{event.pk}"
        before = self.workspace.receipts.count()
        preview = self.client.get(path, {"reverse": 2})
        self.assertEqual(preview.data["reversal"]["conflicts"], ["title"])
        response = self.post(path, {"operation": "reverse", "target_revision": 2, "expected_revision": 3})
        self.assertEqual(response.status_code, 409, response.data)
        event.refresh_from_db()
        self.assertEqual((event.revision, event.payload["title"]), (3, "Later edit"))
        self.assertEqual(self.workspace.receipts.count(), before)
