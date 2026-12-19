from copy import deepcopy
from uuid import uuid4

from django.test import Client, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from cgs.worlds.models import DraftRevision, WikiEntry, WikiEvent, WorldAccess, WorldDraft
from cgs.worlds.services import create_world, digest_json
from cgs.worlds.tests import provision, SESSION
from .models import AuthoringWorkspace
from .services import edit_saved


def scenario_entity(kind, name, *, visibility="public", identifier=None, **fields):
    return {"kind": kind, "id": identifier or str(uuid4()), "name": name, "visibility": visibility, **fields}


def scenario_link(first, second, *, identifier=None, visibility="public", kind="located_in"):
    return {"id": identifier or str(uuid4()), "kind": kind, "from_id": first, "to_id": second, "visibility": visibility}


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class LegacyImportTests(TransactionTestCase):
    def setUp(self):
        self.owner = provision("legacy-import-owner")
        self.other = provision("legacy-import-other")
        _, created = create_world(self.owner.pk, uuid4(), "Legacy import fixture")
        self.world = created["world"]["id"]
        self.workspace = AuthoringWorkspace.objects.create(owner=self.owner, world_id=self.world)
        self.legacy_path = f"/api/v1/worlds/{self.world}/draft"
        self.legacy_client = Client(enforce_csrf_checks=True)
        self.legacy_client.force_login(self.owner)
        self.token = self.legacy_client.get(SESSION).json()["csrf_token"]
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.path = f"/api/v1/authoring/workspaces/{self.workspace.pk}/legacy-import"
        self.place = scenario_entity("place", "Hall", bounds={"x_min_cm": 0, "y_min_cm": 0, "x_max_cm": 400, "y_max_cm": 300})
        self.item = scenario_entity("item", "Lantern", description="A brass lantern.")
        self.link = scenario_link(self.item["id"], self.place["id"])
        edits = [{"op": "add", "pointer": f"/{collection}/{row['id']}", "value": row}
                 for collection, row in (("entities", self.place), ("entities", self.item), ("links", self.link))]
        saved = self.legacy_edit(edits)
        self.assertEqual(saved.status_code, 200, saved.json())
        self.draft = WorldDraft.objects.get(world_id=self.world)

    def legacy_edit(self, edits, revision=0):
        return self.legacy_client.post(self.legacy_path + "/edits", {"mode": "manual", "expected_revision": revision, "edits": edits},
            content_type="application/json", headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})

    def preview(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def confirm(self, preview, group_ids, key=None):
        return self.client.post(self.path, {"operation": "confirm", "reviewed_digest": preview["digest"], "groups": group_ids},
            format="json", HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))

    def assert_source_unchanged(self, source):
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.head_revision, source.revision)
        current = DraftRevision.objects.get(draft=self.draft, revision=source.revision)
        self.assertEqual((current.document, current.digest), (source.document, source.digest))
        fetched = self.legacy_client.get(self.legacy_path)
        self.assertEqual(fetched.status_code, 200, fetched.json())
        self.assertEqual(fetched.json()["source"], source.document)
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world).exists())
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world).exists())

    def test_real_draft_pair_maps_stable_identities_and_exact_link_without_replacing_later_edit(self):
        source = DraftRevision.objects.get(draft=self.draft, revision=1)
        preview = self.preview()
        self.assertEqual(preview["source"], {"world_id": self.world, "draft_id": str(self.draft.pk), "revision": 1, "digest": source.digest})
        self.assertEqual(len(preview["groups"]), 1)
        group = preview["groups"][0]
        self.assertTrue(group["eligible"])
        self.assertEqual(len(group["items"]), 3)
        self.assertIn(f"/entities/{self.place['id']}/bounds", {row["pointer"] for row in preview["issues"]})
        self.assertFalse(self.workspace.records.exists())
        key = uuid4()
        response = self.confirm(preview, [group["id"]], key)
        self.assertIn(response.status_code, (200, 201), response.data)
        self.assertEqual(self.confirm(preview, [group["id"]], key).data, response.data)
        self.assertEqual({row["status"] for row in response.data["effects"]}, {"created"})
        self.assertEqual(self.workspace.records.count(), 3)
        by_kind = {record.kind: record for record in self.workspace.records.all()}
        relationship = by_kind["relationship"]
        self.assertEqual(relationship.payload["attributes"][0]["value"], "located_in")
        self.assertEqual([(link["relation"], link["target"]) for link in relationship.payload["links"]],
                         [("subject", str(by_kind["item"].pk)), ("place", str(by_kind["place"].pk))])
        for record in by_kind.values():
            provenance = record.evidence[0]
            self.assertEqual((provenance["draft_id"], provenance["revision"], provenance["digest"]),
                             (str(self.draft.pk), 1, source.digest))
            self.assertEqual(provenance["relation"], "legacy_draft_import")
            self.assertIsNone(record.canonical_id)
            self.assertEqual(record.history.count(), 1)
            self.assertEqual(record.history.first().receipt_id, self.workspace.receipts.get(key=key).pk)
        self.assertEqual(relationship.evidence[0]["record_id"], self.link["id"])
        self.assert_source_unchanged(source)

        item = by_kind["item"]
        edit_saved(self.owner, self.workspace.pk, item.pk, uuid4(), {"operation": "edit", "expected_revision": 1,
            "payload": {**item.payload, "description": "A later author edit."}})
        item.refresh_from_db(); self.workspace.refresh_from_db()
        revision = self.workspace.revision
        refreshed = self.preview()
        self.assertEqual(refreshed["groups"][0]["id"], group["id"])
        self.assertEqual({row["status"] for row in refreshed["groups"][0]["items"]}, {"already_imported"})
        replay = self.confirm(refreshed, [group["id"]])
        self.assertIn(replay.status_code, (200, 201), replay.data)
        self.assertEqual({row["status"] for row in replay.data["effects"]}, {"already_imported"})
        self.assertEqual({row["id"] for row in response.data["effects"]}, {row["id"] for row in replay.data["effects"]})
        self.workspace.refresh_from_db(); item.refresh_from_db()
        self.assertEqual((self.workspace.revision, item.revision, item.payload["description"]), (revision, 2, "A later author edit."))
        self.assert_source_unchanged(source)

    def test_malformed_legacy_snapshot_holds_dangling_and_nonpublic_groups_and_keeps_independent_pair(self):
        # The normal legacy editor refuses dangling links. This exact immutable
        # malformed legacy snapshot represents historical data imported before
        # that validation and is isolated to this disposable test world.
        old = DraftRevision.objects.get(draft=self.draft, revision=1)
        document = deepcopy(old.document)
        bad_place = scenario_entity("place", "Broken room")
        bad_item = scenario_entity("item", "Broken item")
        actor = scenario_entity("actor", "Unmapped actor")
        private = scenario_entity("item", "Restricted original", visibility="author")
        for record in (bad_place, bad_item, actor, private):
            document["entities"][record["id"]] = record
        related = scenario_link(bad_item["id"], bad_place["id"])
        dangling = scenario_link(bad_item["id"], str(uuid4()))
        for link in (related, dangling):
            document["links"][link["id"]] = link
        rule = {"id": str(uuid4()), "template": "wait", "rule_version": 1, "name": "Legacy wait", "parameters": {}}
        document["rules"][rule["id"]] = rule
        fact = {"kind": "truth", "id": str(uuid4()), "subject_id": bad_item["id"], "predicate": "material",
            "value": {"kind": "text", "value": "metal"}, "effective_from_tick": 0, "effective_until_tick": None,
            "visibility": "public", "source_ref_ids": []}
        document["facts"][fact["id"]] = fact
        document["layout"] = {"legacy": "unmapped layout"}
        document["start"] = {"legacy": "unmapped start state"}
        source = DraftRevision.objects.create(draft=self.draft, world_id=self.world, revision=2, previous_revision=1,
            author=self.owner, document=document, digest=digest_json(document), provenance={"mode": "legacy_fixture"})
        WorldDraft.objects.filter(pk=self.draft.pk).update(head_revision=2)

        preview = self.preview()
        codes = {row["code"] for row in preview["issues"]}
        self.assertTrue({"LEGACY_DANGLING_REFERENCE", "LEGACY_KIND_UNMAPPED", "LEGACY_VISIBILITY_UNMAPPED",
                         "LEGACY_FIELD_RETAINED", "LEGACY_COLLECTION_RETAINED"} <= codes)
        self.assertIn(f"/facts/{fact['id']}", {row["pointer"] for row in preview["issues"]})
        eligible = [group for group in preview["groups"] if group["eligible"]]
        held = [group for group in preview["groups"] if not group["eligible"]]
        self.assertEqual(len(eligible), 1)
        self.assertEqual(len(held), 3)
        invalid_group = next(group for group in held if any(row["code"] == "LEGACY_DANGLING_REFERENCE" for row in group["issues"]))
        rejected = self.confirm(preview, [eligible[0]["id"], invalid_group["id"]])
        self.assertEqual(rejected.status_code, 422, rejected.data)
        self.assertFalse(self.workspace.records.exists())
        self.assertFalse(self.workspace.receipts.exists())

        accepted = self.confirm(preview, [eligible[0]["id"]])
        self.assertIn(accepted.status_code, (200, 201), accepted.data)
        self.assertEqual(self.workspace.records.count(), 3)
        self.assertFalse(self.workspace.records.filter(payload__title__in=["Broken room", "Broken item", "Unmapped actor", "Restricted original"]).exists())
        self.assert_source_unchanged(source)

    def test_stale_source_head_and_revoked_authority_reject_old_preview(self):
        preview = self.preview()
        refreshed_source = self.legacy_edit([{"op": "set", "pointer": f"/entities/{self.place['id']}/name", "value": "New Hall"}], revision=1)
        self.assertEqual(refreshed_source.status_code, 200, refreshed_source.json())
        self.assertEqual(self.confirm(preview, [preview["groups"][0]["id"]]).status_code, 409)
        self.assertFalse(self.workspace.records.exists())
        preview = self.preview()
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.client.force_authenticate(self.owner)
        grant = WorldAccess.objects.get(world_id=self.world, account=self.owner)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=False)
        self.assertEqual(self.confirm(preview, [preview["groups"][0]["id"]]).status_code, 404)
        WorldAccess.objects.filter(pk=grant.pk).update(enabled=True)
        self.assertEqual(self.confirm(preview, [preview["groups"][0]["id"]]).status_code, 409)
        self.assertFalse(self.workspace.records.exists())
