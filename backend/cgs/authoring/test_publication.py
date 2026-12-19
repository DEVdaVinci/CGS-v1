from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from cgs.worlds.models import MutationReceipt, WikiEntry, WikiEvent, WikiEventLink, WikiWorld
from cgs.worlds.services import create_world
from cgs.worlds.wiki_pending_saves import NeedsValidation
from cgs.worlds.wiki_work_budget import WorkBudgetExceeded
from cgs.worlds.wiki_writes import _save_immediate
from .models import AuthoringReceipt, AuthoringRecord, AuthoringWorkspace
from .test_contracts import content


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
class PublicationTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="publication-owner", password="test-password")
        _, result = create_world(self.owner.pk, uuid4(), "Publication fixture")
        self.world_id = result["world"]["id"]
        self.wiki = WikiWorld.objects.create(world_id=self.world_id)
        self.workspace = AuthoringWorkspace.objects.create(owner=self.owner, world_id=self.world_id)
        self.path = f"/api/v1/authoring/workspaces/{self.workspace.pk}/publication"
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def draft(self, title, kind, canonical=None, **fields):
        payload = content(title, kind=kind)
        payload.pop("kind")
        payload.update(fields)
        return AuthoringRecord.objects.create(workspace=self.workspace, kind=kind, revision=1, payload=payload,
            canonical_id=canonical.pk if canonical else None,
            canonical_kind=("event" if kind == "event" else "entry") if canonical else "")

    def post(self, body, key=None):
        return self.client.post(self.path, body, format="json", HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))

    def reviewed(self, *records):
        selection = [{"id": str(record.pk), "revision": record.revision} for record in records]
        preview = self.post({"operation": "preview", "selection": selection})
        self.assertEqual(preview.status_code, 200, preview.data)
        return preview.data, {"operation": "publish", "selection": selection, "reviewed_digest": preview.data["digest"]}

    def wiki_receipts(self):
        return MutationReceipt.objects.filter(world_id=self.world_id, operation="wiki_change")

    def test_interactive_group_failure_rolls_back_and_exact_request_can_retry(self):
        person = self.draft("Participant", "person")
        event = self.draft("Occurrence", "event", links=[{"relation": "participant", "target": str(person.pk),
                                                            "role": "", "qualifier": ""}])
        _, body = self.reviewed(event, person)
        key = uuid4()

        for failure in (NeedsValidation(), WorkBudgetExceeded("checks")):
            with self.subTest(boundary=type(failure).__name__):
                def fail_event(*args, **kwargs):
                    if args[3]["command"]["op"] == "record_event":
                        self.assertTrue(WikiEntry.objects.filter(wiki=self.wiki, name="Participant").exists())
                        raise failure
                    return _save_immediate(*args, **kwargs)

                with patch("cgs.authoring.publication._save_immediate", side_effect=fail_event):
                    refused = self.post(body, key)
                self.assertEqual(refused.status_code, 422, refused.data)
                self.assertEqual(refused.data["code"], "PUBLICATION_REQUIRES_VALIDATION")
                self.assertFalse(WikiEntry.objects.filter(wiki=self.wiki).exists())
                self.assertFalse(WikiEvent.objects.filter(wiki=self.wiki).exists())
                self.assertFalse(self.wiki_receipts().exists())
                self.assertFalse(self.workspace.receipts.exists())
                self.assertFalse(self.workspace.records.exclude(canonical_id=None).exists())
                self.workspace.refresh_from_db()
                self.wiki.refresh_from_db()
                self.assertEqual((self.workspace.revision, self.wiki.edit_counter), (0, 0))

        published = self.post(body, key)
        self.assertEqual(published.status_code, 200, published.data)
        self.assertEqual(self.post(body, key).data, published.data)
        self.assertEqual([item["status"] for item in published.data["readback"]], ["current_confirmed"] * 2)
        person.refresh_from_db()
        event.refresh_from_db()
        self.assertTrue(WikiEventLink.objects.filter(event_id=event.canonical_id, entry_id=person.canonical_id,
                                                    role="participant").exists())
        self.assertEqual(self.wiki_receipts().count(), 2)
        self.assertEqual(self.workspace.receipts.count(), 1)
        self.assertEqual(self.post({**body, "reviewed_digest": "another-review"}, key).status_code, 409)

    def test_exact_update_preserves_duration_existing_roles_and_unmapped_detail(self):
        existing_person = WikiEntry.objects.create(wiki=self.wiki, kind="person", name="Existing participant")
        item = WikiEntry.objects.create(wiki=self.wiki, kind="item", name="Existing item")
        existing = WikiEvent.objects.create(wiki=self.wiki, name="Occurrence", description="Old description", tick=7,
                                            start_tick=5, end_tick=9, summary="Independent summary", method="Existing method")
        WikiEventLink.objects.create(event=existing, entry=existing_person, role="participant")
        WikiEventLink.objects.create(event=existing, entry=item, role="item")
        person = self.draft("New participant", "person")
        event = self.draft("Occurrence", "event", existing, description="New description",
            time={"domain": "world", "description": "", "exact": 7, "lower": None, "upper": None},
            links=[{"relation": "participant", "target": str(person.pk), "role": "", "qualifier": ""}])
        preview, body = self.reviewed(event, person)
        event_preview = next(entry for entry in preview["items"] if entry["kind"] == "event")
        self.assertEqual(event_preview["mapped"]["start_tick"], 5)
        self.assertEqual(event_preview["mapped"]["end_tick"], 9)
        self.assertEqual(event_preview["prior"]["roles"]["item_ids"], [str(item.pk)])
        key = uuid4()

        def lose_unmapped_role(*args, **kwargs):
            outcome = _save_immediate(*args, **kwargs)
            if args[3]["command"]["op"] == "edit_event":
                WikiEventLink.objects.filter(event=existing, role="item").delete()
            return outcome

        with patch("cgs.authoring.publication._save_immediate", side_effect=lose_unmapped_role):
            failed = self.post(body, key)
        self.assertEqual(failed.status_code, 409, failed.data)
        existing.refresh_from_db()
        self.assertEqual(existing.description, "Old description")
        self.assertTrue(existing.links.filter(entry=item, role="item").exists())
        self.assertFalse(WikiEntry.objects.filter(wiki=self.wiki, name="New participant").exists())
        self.assertFalse(self.wiki_receipts().exists())

        published = self.post(body, key)
        self.assertEqual(published.status_code, 200, published.data)
        existing.refresh_from_db()
        person.refresh_from_db()
        self.assertEqual((existing.tick, existing.start_tick, existing.end_tick), (7, 5, 9))
        self.assertEqual((existing.description, existing.summary, existing.method),
                         ("New description", "Independent summary", "Existing method"))
        self.assertEqual(set(existing.links.filter(role="participant").values_list("entry_id", flat=True)),
                         {existing_person.pk, person.canonical_id})
        self.assertTrue(existing.links.filter(entry=item, role="item").exists())
        self.assertEqual(self.post(body, key).data, published.data)

        _, unchanged = self.reviewed(event, person)
        repeated = self.post(unchanged)
        self.assertEqual(repeated.status_code, 200, repeated.data)
        self.assertEqual(repeated.data["wiki_revision"], published.data["wiki_revision"])
        self.assertTrue(all(not effect["receipt_ids"] for effect in repeated.data["effects"]))
        self.assertEqual(self.wiki_receipts().count(), 2)

        # Simulate intervening canonical work after a publication. Replaying
        # its key verifies the actual role state without repeating its writes.
        existing.links.filter(entry=item, role="item").delete()
        replayed = self.post(body, key)
        self.assertEqual(replayed.status_code, 200, replayed.data)
        statuses = {effect["id"]: effect["status"] for effect in replayed.data["readback"]}
        self.assertEqual(statuses, {str(person.pk): "current_confirmed", str(event.pk): "changed_since_publication"})
        self.assertFalse(existing.links.filter(entry=item, role="item").exists())
        self.assertEqual(self.wiki_receipts().count(), 2)

    def test_stale_review_is_rejected_and_receipt_identity_is_verified(self):
        existing = WikiEntry.objects.create(wiki=self.wiki, kind="person", name="Old name", overview="Old overview")
        record = self.draft("  New name  ", "person", existing, description="New overview")
        preview, stale = self.reviewed(record)
        self.assertEqual(preview["items"][0]["mapped"]["name"], "New name")
        self.assertEqual(preview["items"][0]["retained_in_draft"]["title"], "  New name  ")
        WikiEntry.objects.filter(pk=existing.pk).update(overview="Intervening overview")
        self.assertEqual(self.post(stale).status_code, 409)
        self.assertFalse(self.wiki_receipts().exists())
        self.assertFalse(self.workspace.receipts.exists())

        _, body = self.reviewed(record)
        key = uuid4()
        published = self.post(body, key)
        self.assertEqual(published.status_code, 200, published.data)
        self.assertEqual(published.data["readback"], [{"id": str(record.pk), "status": "current_confirmed"}])
        self.assertEqual(len(published.data["effects"][0]["receipt_ids"]), 2)
        existing.refresh_from_db()
        record.refresh_from_db()
        self.assertEqual((existing.name, existing.overview), ("New name", "New overview"))
        self.assertEqual(record.payload["title"], "  New name  ")

        receipt = self.wiki_receipts().get(pk=published.data["effects"][0]["receipt_ids"][0])
        receipt.result["record_id"] = str(uuid4())
        receipt.save(update_fields=["result"])
        replayed = self.post(body, key)
        self.assertEqual(replayed.status_code, 200, replayed.data)
        self.assertEqual(replayed.data["readback"], [{"id": str(record.pk), "status": "unverified"}])
        self.assertEqual(self.wiki_receipts().count(), 2)
        self.assertEqual(AuthoringReceipt.objects.filter(workspace=self.workspace).count(), 1)
