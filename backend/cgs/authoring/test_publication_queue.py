from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from cgs.api import CgsError
from cgs.worlds import test_wiki as wiki_fixtures, test_wiki_discovery as discovery_fixtures
from cgs.worlds.models import MutationReceipt, WikiDiscoveryRun, WikiEvent, WikiEventLink, WikiRuleCandidate, WikiRuleWork, WikiWorld, WorldAccess
from cgs.worlds.test_wiki_discovery_work import DiscoveryWorkTests
from cgs.worlds.wiki_pending_saves import NeedsValidation, resume_pending_save
from .models import AuthoringRecord, AuthoringWorkspace
from .publication import preview_publication, publish
from .publication_queue import cancel_publication, complete_authoring_publication, pending_publications, publication_changed, publication_status
from .services import edit_saved
from .test_contracts import content


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class QueuedAuthoringPublicationTests(TransactionTestCase):
    sign_in = wiki_fixtures.WikiTests.sign_in
    post = wiki_fixtures.WikiTests.post
    apply = wiki_fixtures.WikiTests.apply
    entry = wiki_fixtures.WikiTests.entry
    declaration = discovery_fixtures.DiscoveryTests.declaration
    scope = discovery_fixtures.DiscoveryTests.scope
    setup_scope = DiscoveryWorkTests.setup_scope

    def setUp(self):
        wiki_fixtures.WikiTests.setUp(self)
        self.setup_scope()
        self.workspace = AuthoringWorkspace.objects.create(owner=self.owner, world_id=self.world)
        self.people_drafts = [self.draft(f"Person {index}", "person", canonical_id=person)
                              for index, person in enumerate(self.people)]
        self.event = self.draft("Bounded event", "event", time={"domain": "world", "description": "", "exact": 0,
            "lower": None, "upper": None}, links=[{"relation": "performer", "target": str(person.pk), "role": "", "qualifier": ""}
            for person in self.people_drafts])
        self.authoring_client = APIClient()
        self.authoring_client.force_authenticate(self.owner)
        self.publication_path = f"/api/v1/authoring/workspaces/{self.workspace.pk}/publication"

    def draft(self, title, kind, canonical_id=None, **fields):
        payload = content(title, kind=kind)
        payload.pop("kind")
        return AuthoringRecord.objects.create(workspace=self.workspace, kind=kind, revision=1, payload={**payload, **fields},
            canonical_id=canonical_id, canonical_kind="entry" if canonical_id else "")

    def queue(self):
        selection = [{"id": str(self.event.pk), "revision": 1}]
        preview = self.authoring_client.post(self.publication_path, {"operation": "preview", "selection": selection}, format="json")
        self.assertEqual(preview.status_code, 200, preview.data)
        preview = preview.data
        self.body = {"operation": "publish", "selection": selection, "reviewed_digest": preview["digest"]}
        self.key = uuid4()
        with override_settings(WIKI_INTERACTIVE_NODES=1, WIKI_WORK_NODES=18):
            response = self.authoring_client.post(self.publication_path, self.body, format="json", HTTP_IDEMPOTENCY_KEY=str(self.key))
        self.assertEqual(response.status_code, 202, response.data)
        response = response.data
        self.assertEqual(response["state"], "queued", response)
        self.assertEqual(response["effects"], [])
        self.assertEqual(response["readback"], [])
        self.assertNotIn("plan", response)
        self.receipt_id = response["receipt_id"]
        self.work = WikiRuleWork.objects.get(pk=response["work_id"])
        self.wiki_receipt_id = self.work.original_receipt_id
        self.head = self.edit
        self.assertEqual(self.work.payload["authoring_publication"], {"version": 1,
            "receipt_id": self.receipt_id, "workspace_id": str(self.workspace.pk)})
        self.assert_draft_unpublished()
        return response

    def assert_draft_unpublished(self):
        self.event.refresh_from_db()
        self.assertIsNone(self.event.canonical_id)
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world, name="Bounded event").exists())
        self.assertFalse(WikiRuleCandidate.objects.filter(run__event__wiki_id=self.world).exists())

    def finish(self):
        for _ in range(24):
            result = resume_pending_save(self.wiki_receipt_id)
            if not result.get("pending"):
                return result
        self.fail("The queued authoring publication did not complete.")

    def prepare_without_activation(self):
        with patch("cgs.worlds.wiki_pending_saves.publish_pending_save", side_effect=RuntimeError("stop before activation")):
            with self.assertRaisesRegex(RuntimeError, "stop before activation"):
                self.finish()
        self.work.refresh_from_db()
        self.assertTrue(self.work.cursor["publication"]["complete"])
        self.assertTrue(WikiEvent.all_objects.filter(wiki_id=self.world, publication=self.work).exists())
        self.assert_draft_unpublished()

    def assert_terminal_failure(self, expected_code):
        result = publication_status(self.owner, self.workspace.pk, self.receipt_id)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["error"]["code"], expected_code)
        self.assertEqual(result["effects"], [])
        self.assertEqual(publish(self.owner, self.workspace.pk, self.key, self.body), result)
        self.assertEqual(MutationReceipt.objects.get(pk=self.wiki_receipt_id).response_status, 409)
        self.assert_draft_unpublished()

    def test_single_event_buffers_real_w2_generation_then_attaches_mapping_atomically(self):
        pending = self.queue()
        listing = self.authoring_client.get(self.publication_path)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.data["publications"][0]["receipt_id"], self.receipt_id)
        status = self.authoring_client.get(self.publication_path, {"receipt": self.receipt_id})
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.data["state"], "queued")
        replay = self.authoring_client.post(self.publication_path, self.body, format="json", HTTP_IDEMPOTENCY_KEY=str(self.key))
        self.assertEqual(replay.status_code, 202)
        self.assertEqual(replay.data["receipt_id"], self.receipt_id)
        self.assertEqual(WikiRuleWork.objects.filter(pk=self.work.pk).count(), 1)
        self.prepare_without_activation()
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.head)
        self.assertEqual(self.workspace.receipts.get(pk=self.receipt_id).result["state"], "queued")
        self.assertEqual(MutationReceipt.objects.get(pk=self.wiki_receipt_id).response_status, 202)

        writer = self.finish()
        status = self.authoring_client.get(self.publication_path, {"receipt": self.receipt_id})
        self.assertEqual(status.status_code, 200)
        completed = status.data
        self.assertEqual(completed["state"], "complete")
        self.assertEqual(completed["readback"], [{"id": str(self.event.pk), "status": "current_confirmed"}])
        self.assertEqual(completed["effects"][0]["receipt_ids"], [str(self.wiki_receipt_id)])
        self.assertEqual(completed["wiki_revision"], self.head + 1)
        self.workspace.refresh_from_db()
        self.event.refresh_from_db()
        self.assertEqual(self.workspace.revision, 1)
        self.assertEqual(str(self.event.canonical_id), writer["record_id"])
        self.assertEqual(self.event.canonical_kind, "event")
        self.assertEqual(self.event.revision, 1)
        self.assertEqual(WikiEvent.objects.filter(wiki_id=self.world, name="Bounded event").count(), 1)
        self.assertEqual({str(value) for value in WikiEventLink.objects.filter(event_id=self.event.canonical_id, role="performer")
                             .values_list("entry_id", flat=True)}, {str(person.canonical_id) for person in self.people_drafts})
        discovery = WikiDiscoveryRun.objects.get(event_id=self.event.canonical_id)
        self.assertTrue(discovery.complete)
        self.assertEqual(discovery.candidates.count(), len(self.people))
        self.assertEqual(publish(self.owner, self.workspace.pk, self.key, self.body), completed)
        self.assertEqual(cancel_publication(self.owner, self.workspace.pk, self.receipt_id), completed)
        self.assertEqual(pending_publications(self.owner, self.workspace.pk), [])
        with self.assertRaises(CgsError):
            publish(self.owner, self.workspace.pk, self.key, {**self.body, "reviewed_digest": "different"})
        self.assertEqual(pending["receipt_id"], completed["receipt_id"])

    def test_draft_revision_changed_after_preparation_fences_activation(self):
        self.queue()
        self.prepare_without_activation()
        edit_saved(self.owner, self.workspace.pk, self.event.pk, uuid4(), {"operation": "edit", "expected_revision": 1,
            "payload": {**self.event.payload, "description": "Later draft correction"}})
        with self.assertRaises(CgsError):
            self.finish()
        self.assert_terminal_failure("AUTHORING_PUBLICATION_CHANGED")
        self.assertEqual(self.event.revision, 2)
        self.assertEqual(self.event.payload["description"], "Later draft correction")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.head)

    def test_revoked_and_restored_grant_does_not_activate_old_publication(self):
        self.queue()
        grant = WorldAccess.objects.get(world_id=self.world, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=False)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=True)
        with self.assertRaises(CgsError):
            self.finish()
        self.assert_terminal_failure("PUBLICATION_AUTHORIZATION_CHANGED")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.head)

    def test_cancelled_prepared_publication_stays_private_and_retains_exact_receipt(self):
        self.queue()
        self.prepare_without_activation()
        before_generation = self.work.lease_generation
        response = self.authoring_client.post(self.publication_path, {"operation": "cancel", "receipt_id": self.receipt_id}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        cancelled = response.data
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(cancelled["error"]["code"], "AUTHORING_PUBLICATION_CANCELLED")
        self.assertEqual(cancel_publication(self.owner, self.workspace.pk, self.receipt_id), cancelled)
        self.assertEqual(publish(self.owner, self.workspace.pk, self.key, self.body), cancelled)
        with self.assertRaises(CgsError):
            self.finish()
        self.work.refresh_from_db()
        self.assertEqual(self.work.lease_generation, before_generation + 1)
        self.assertEqual(self.work.state, "stale")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.head)
        self.assert_draft_unpublished()

    def test_direct_wiki_change_settles_authoring_and_w2_receipts_without_new_effect(self):
        self.queue()
        self.entry("Independent change", "person")
        self.assert_terminal_failure("AUTHORING_PUBLICATION_CHANGED")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.head + 1)

    def test_failure_after_draft_mapping_rolls_back_the_entire_activation(self):
        self.queue()
        self.prepare_without_activation()

        def fail_after_mapping(*args):
            complete_authoring_publication(*args)
            self.assertTrue(AuthoringRecord.objects.filter(pk=self.event.pk, canonical_id__isnull=False).exists())
            raise publication_changed()

        with patch("cgs.authoring.publication_queue.complete_authoring_publication", side_effect=fail_after_mapping):
            with self.assertRaises(CgsError):
                self.finish()
        self.assert_terminal_failure("AUTHORING_PUBLICATION_CHANGED")
        self.workspace.refresh_from_db()
        self.assertEqual(self.workspace.revision, 0)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.head)

    def test_two_writer_commands_fail_whole_selection_instead_of_reserving_queue(self):
        person = self.people_drafts[0]
        person.payload = {**person.payload, "title": "Renamed", "description": "Changed overview"}
        person.save(update_fields=["payload"])
        # Existing canonical entry needs two commands (rename and overview).
        selection = [{"id": str(person.pk), "revision": 1}]
        preview = preview_publication(self.workspace, selection)
        with patch("cgs.authoring.publication._save_immediate", side_effect=NeedsValidation()):
            with self.assertRaises(CgsError) as failure:
                publish(self.owner, self.workspace.pk, uuid4(), {"operation": "publish", "selection": selection,
                                                                "reviewed_digest": preview["digest"]})
        self.assertEqual(failure.exception.envelope["code"], "PUBLICATION_REQUIRES_VALIDATION")
        self.assertFalse(self.workspace.receipts.exists())
        self.assertFalse(WikiRuleWork.objects.filter(kind="save_validation", wiki_id=self.world).exists())
