from uuid import uuid4

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TransactionTestCase, override_settings

from .draft_validation import candidate_draft
from .models import DraftPolicy, DraftRecordKey, DraftRevision, WorldAccess, WorldDraft
from .services import create_world, digest_json
from .test_drafts import edit_entry
from .tests import SESSION, provision


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DraftRecordReferencesTests(TransactionTestCase):
    def setUp(self):
        self.owner = provision("r05-owner")
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.token = self.client.get(SESSION).json()["csrf_token"]
        self.url, self.draft_id = self.create_draft("Reference workshop")
        self.place = edit_entry("North hall")
        self.subject = self.place["value"]["id"]
        self.fact_id = str(uuid4())
        self.rule_id = str(uuid4())
        self.old_fact = self.fact(self.subject, "entrance")
        self.old_rule = {
            "id": self.rule_id, "name": "Report finding", "template": "report",
            "rule_version": 1, "parameters": {"audiences": ["party"]},
        }

    def create_draft(self, name):
        _, result = create_world(self.owner.pk, uuid4(), name)
        url = "/api/v1/worlds/" + result["world"]["id"] + "/draft"
        reply = self.client.get(url)
        self.assertEqual(reply.status_code, 200)
        return url, reply.json()["draft_id"]

    def fact(self, subject, predicate):
        return {
            "id": self.fact_id, "kind": "truth", "subject_id": subject, "predicate": predicate,
            "value": {"kind": "boolean", "value": True}, "visibility": "author",
            "effective_from_tick": 0, "effective_until_tick": None, "source_ref_ids": [],
        }

    @staticmethod
    def add(collection, value):
        return {"op": "add", "pointer": f"/{collection}/{value['id']}", "value": value}

    def save(self, edits, revision=0, *, key=None, draft_id=None, url=None):
        data = {"mode": "manual", "expected_revision": revision, "edits": edits}
        if draft_id is not None:
            data["expected_draft_id"] = draft_id
        return self.client.post(
            (url or self.url) + "/edits", data, content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": str(key or uuid4())},
        )

    def legacy_snapshot(self, edits, revision):
        # Construct a snapshot a pre-reservation writer could have saved.
        with transaction.atomic():
            draft = WorldDraft.objects.select_for_update().get(pk=self.draft_id)
            self.assertEqual(draft.head_revision, revision)
            old = DraftRevision.objects.get(draft=draft, revision=revision)
            policy = DraftPolicy.objects.get(draft=draft, version=old.policy_version)
            document, resolved, _ = candidate_draft(old.document, edits, policy.policy)
            DraftRevision.objects.create(draft=draft, world_id=draft.world_id, revision=revision + 1,
                previous_revision=revision, policy_version=policy.version, author=self.owner, document=document,
                digest=digest_json(document), provenance={"mode": "manual", "source_refs": [], "edits": resolved})
            draft.head_revision = revision + 1
            draft.save(update_fields=["head_revision"])

    def seed_and_reuse(self):
        key = uuid4()
        initial = [self.place, self.add("facts", self.old_fact), self.add("rules", self.old_rule)]
        receipt = self.save(initial, key=key)
        self.assertEqual(receipt.status_code, 200, receipt.json())
        correction = {"op": "set", "pointer": f"/facts/{self.fact_id}/predicate", "value": "north_gate"}
        reply = self.save([correction], 1)
        self.assertEqual(reply.status_code, 200, reply.json())
        cuts = [{"op": "remove", "pointer": edit["pointer"]} for edit in initial[1:]]
        new_rule = {**self.old_rule, "name": "Wait here", "template": "wait", "parameters": {}}
        reused = [self.add("facts", self.fact(self.subject, "exit")), self.add("rules", new_rule)]
        same_change = self.save(cuts + reused, 2)
        self.assertEqual(same_change.status_code, 422, same_change.json())
        self.assertEqual(same_change.json()["field_errors"][0]["code"], "IDENTITY_ALREADY_ISSUED")
        self.assertEqual(self.save(cuts, 2).status_code, 200)
        replayed = self.save(reused, 3)
        self.assertEqual(replayed.status_code, 422, replayed.json())
        self.assertEqual(replayed.json()["field_errors"][0]["code"], "IDENTITY_ALREADY_ISSUED")
        self.legacy_snapshot(reused, 3)
        self.assertEqual(self.save(initial, key=key).json(), receipt.json())
        return new_rule

    def address(self, revision, collection, record_id, *, url=None, draft_id=None):
        url = url or self.url
        return f"{url}/{draft_id or self.draft_id}/revisions/{revision}/records/{collection}/{record_id}"

    def test_permanent_identity_allows_correction_fresh_replacement_and_explicit_restore(self):
        edits = [self.place, self.add("facts", self.old_fact), self.add("rules", self.old_rule)]
        self.assertEqual(self.save(edits).status_code, 200)
        fact_pointer, rule_pointer = (edit["pointer"] for edit in edits[1:])
        self.assertEqual(self.save([{"op": "set", "pointer": fact_pointer + "/predicate", "value": "north_gate"}], 1).status_code, 200)
        removed = [{"op": "remove", "pointer": pointer} for pointer in (fact_pointer, rule_pointer)]
        self.assertEqual(self.save(removed, 2).status_code, 200)
        for addition in edits[1:]:
            result = self.save([addition], 3)
            self.assertEqual(result.status_code, 422, result.json())
            self.assertEqual(result.json()["field_errors"][0]["code"], "IDENTITY_ALREADY_ISSUED")
        replacement = self.fact(self.subject, "outer_gate") | {"id": str(uuid4())}
        self.assertEqual(self.save([self.add("facts", replacement)], 3).status_code, 200)
        commands = [{"op": "restore", "pointer": pointer, "from_revision": 1} for pointer in (fact_pointer, rule_pointer)]
        missing = self.save([{**commands[0], "from_revision": 3}], 4)
        self.assertEqual(missing.json()["field_errors"][0]["code"], "DRAFT_RESTORE_SOURCE_MISSING")
        key = uuid4()
        accepted = self.save(commands, 4, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(self.save(commands, 4, key=key).json(), accepted.json())
        restored = self.client.get(self.address(5, "facts", self.fact_id)).json()
        self.assertEqual(restored["record"], self.old_fact)
        self.assertEqual(self.client.get(self.address(5, "rules", self.rule_id)).json()["record"], self.old_rule)
        self.assertEqual(self.client.get(self.address(2, "facts", self.fact_id)).json()["record"]["predicate"], "north_gate")
        current = DraftRevision.objects.get(draft_id=self.draft_id, revision=5)
        self.assertEqual([item["revision"] for item in current.provenance["source_refs"]], [1, 1])
        self.assertEqual(DraftRecordKey.objects.filter(draft_id=self.draft_id).count(), 3)
        older = [("worlds", "0079_property_modifier_current_revision")]
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
        try:
            MigrationExecutor(connection).migrate(older)
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assertFalse(DraftRecordKey.objects.get(draft_id=self.draft_id, collection="facts", record_id=self.fact_id).ambiguous_history)
        self.assertEqual(DraftRevision.objects.get(pk=current.pk).provenance, current.provenance)

    def test_upgrade_marks_legacy_reuse_without_changing_author_history(self):
        self.seed_and_reuse()
        older = [("worlds", "0079_property_modifier_current_revision")]
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
        digest_chain = list(DraftRevision.objects.filter(draft_id=self.draft_id).order_by("revision").values_list("digest", flat=True))
        try:
            MigrationExecutor(connection).migrate(older)
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assertEqual(list(DraftRevision.objects.filter(draft_id=self.draft_id).order_by("revision").values_list("digest", flat=True)), digest_chain)
        self.assertEqual(DraftRecordKey.objects.filter(draft_id=self.draft_id, ambiguous_history=True).count(), 2)
        fact_pointer = f"/facts/{self.fact_id}"
        self.assertEqual(self.save([{"op": "remove", "pointer": fact_pointer}], 4).status_code, 200)
        refused = self.save([{"op": "restore", "pointer": fact_pointer, "from_revision": 1}], 5)
        self.assertEqual(refused.json()["field_errors"][0]["code"], "DRAFT_IDENTITY_NEEDS_REVIEW")
        self.assertEqual(self.client.get(self.address(1, "facts", self.fact_id)).json()["record"], self.old_fact)

    def test_legacy_snapshot_and_replay_control(self):
        new_rule = self.seed_and_reuse()
        for rev, predicate, rule_name in (
            (1, "entrance", "Report finding"), (2, "north_gate", "Report finding"),
            (3, None, None), (4, "exit", "Wait here"),
        ):
            with self.subTest(revision=rev):
                source = self.client.get(self.url, {"revision": rev}).json()["source"]
                self.assertEqual(source["facts"].get(self.fact_id, {}).get("predicate"), predicate)
                self.assertEqual(source["rules"].get(self.rule_id, {}).get("name"), rule_name)
        self.assertEqual(new_rule["template"], "wait")
        self.assertEqual(DraftRevision.objects.filter(draft_id=self.draft_id).count(), 5)

    def test_exact_record_reads_distinguish_correction_absence_reuse_and_restoration(self):
        new_rule = self.seed_and_reuse()
        self.assertEqual(self.save([
            {"op": "remove", "pointer": f"/facts/{self.fact_id}"},
            {"op": "remove", "pointer": f"/rules/{self.rule_id}"},
        ], 4).status_code, 200)
        self.legacy_snapshot([self.add("facts", self.old_fact), self.add("rules", self.old_rule)], 5)
        for revision, expected_fact, expected_rule in (
            (1, self.old_fact, self.old_rule),
            (2, {**self.old_fact, "predicate": "north_gate"}, self.old_rule),
            (3, None, None), (4, self.fact(self.subject, "exit"), new_rule), (5, None, None),
            (6, self.old_fact, self.old_rule),
        ):
            for collection, key, expected in (
                ("facts", self.fact_id, expected_fact), ("rules", self.rule_id, expected_rule),
            ):
                with self.subTest(revision=revision, collection=collection):
                    reply = self.client.get(self.address(revision, collection, key))
                    if expected is None:
                        self.assertEqual(reply.status_code, 404)
                        self.assertEqual(reply.json()["code"], "RESOURCE_UNAVAILABLE")
                    else:
                        self.assertEqual(reply.status_code, 200, str(reply.content[:300]))
                        self.assertEqual(reply.json()["record"], expected)
                        self.assertEqual(reply.json()["reference"], {
                            "world_id": self.url.split("/")[4], "draft_id": self.draft_id,
                            "revision": revision, "collection": collection, "record_id": key,
                        })

    def test_pinned_write_accepts_exact_draft_and_returns_original_receipt(self):
        key = uuid4()
        reply = self.save([self.place], key=key, draft_id=self.draft_id)
        self.assertEqual(reply.status_code, 200, reply.json())
        self.assertEqual(reply.json()["revision"], 1)
        self.assertEqual(self.save([self.place], key=key, draft_id=self.draft_id).json(), reply.json())
        self.assertEqual(DraftRevision.objects.filter(draft_id=self.draft_id).count(), 2)

    def test_same_local_id_in_two_owned_worlds_resolves_independently(self):
        other_url, other_id = self.create_draft("Separate workshop")
        other_place = edit_entry("South hall")
        key = uuid4()
        self.assertEqual(self.save([self.place, self.add("facts", self.old_fact)], key=key).status_code, 200)
        self.assertEqual(self.save(
            [other_place, self.add("facts", self.fact(other_place["value"]["id"], "south_gate"))], key=key, url=other_url,
        ).status_code, 200)
        own = self.client.get(self.address(1, "facts", self.fact_id))
        other = self.client.get(self.address(1, "facts", self.fact_id, url=other_url, draft_id=other_id))
        self.assertEqual(own.status_code, 200)
        self.assertEqual(other.status_code, 200)
        self.assertEqual(own.json()["record"]["predicate"], "entrance")
        self.assertEqual(other.json()["record"]["predicate"], "south_gate")
        self.assertEqual(self.client.get(self.address(1, "facts", self.fact_id, draft_id=other_id)).status_code, 404)
        self.assertEqual(self.client.get(self.address(1, "rules", self.fact_id)).status_code, 404)
        self.assertEqual(self.client.get(self.address(0, "facts", self.fact_id)).status_code, 404)

    def test_read_only_editor_can_resolve_retained_record_without_writes(self):
        self.assertEqual(self.save([self.place, self.add("facts", self.old_fact)]).status_code, 200)
        reader = provision("r05-draft-reader")
        WorldAccess.objects.create(
            world_id=self.url.split("/")[4], account=reader,
            role=WorldAccess.Role.EDITOR, capabilities=[], enabled=True,
        )
        browser = Client()
        browser.force_login(reader)
        reply = browser.get(self.address(1, "facts", self.fact_id))
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()["record"], self.old_fact)
        self.assertEqual(DraftRevision.objects.filter(draft_id=self.draft_id).count(), 2)

    def test_each_collection_resolves_in_exact_snapshot_and_keeps_legacy_entry_detail(self):
        points = [
            {"id": str(uuid4()), "label": label, "place_id": self.subject,
             "at": {"x_cm": index * 10, "y_cm": 0}, "visibility": "author"}
            for index, label in enumerate(("Front", "Back"))
        ]
        edge = {"id": str(uuid4()), "from_point_id": points[0]["id"], "to_point_id": points[1]["id"],
                "traversable": False, "required_fact_id": self.fact_id}
        layout = {"frame_id": str(uuid4()), "unit": "cm", "origin": {"x_cm": 0, "y_cm": 0}, "grid_cm": 100,
                  "points": {row["id"]: row for row in points}, "edges": {edge["id"]: edge}}
        item = edit_entry("Lantern", kind="item")
        link = {"id": str(uuid4()), "kind": "located_in", "from_id": item["value"]["id"], "to_id": self.subject,
                "visibility": "author"}
        reply = self.save([
            self.place, item, self.add("links", link), self.add("facts", self.old_fact), self.add("rules", self.old_rule),
            {"op": "set", "pointer": "/layout", "value": layout},
        ], draft_id=self.draft_id)
        self.assertEqual(reply.status_code, 200, reply.json())
        for collection, record in (
            ("entities", self.place["value"]), ("links", link), ("facts", self.old_fact),
            ("rules", self.old_rule), ("layout-points", points[0]), ("layout-edges", edge),
        ):
            with self.subTest(collection=collection):
                detail = self.client.get(self.address(1, collection, record["id"]))
                self.assertEqual(detail.status_code, 200, str(detail.content[:300]))
                self.assertEqual(detail.json()["record"], record)
                if collection == "entities":
                    legacy = self.client.get(self.url + "/entries/" + self.subject, {"revision": 1}).json()
                    self.assertEqual(detail.json()["problems"], legacy["problems"])
                    self.assertEqual(detail.json()["links"], [link])
        pinned = self.client.get(self.url, {"revision": 1, "draft_id": self.draft_id})
        self.assertEqual(pinned.status_code, 200, pinned.json())
        self.assertEqual(pinned.json()["source"]["rules"][self.rule_id], self.old_rule)
        self.assertEqual(self.client.get(self.url, {"draft_id": self.draft_id}).status_code, 400)
        with self.subTest(collection="null layout"):
            missing = self.client.get(self.address(0, "layout-points", points[0]["id"]))
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["code"], "RESOURCE_UNAVAILABLE")

    def test_incorrect_snapshot_pin_leaves_canon_and_original_receipt_unchanged(self):
        _, other_id = self.create_draft("Separate own draft")
        key = uuid4()
        accepted = self.save([self.place], key=key, draft_id=self.draft_id)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(self.save([self.place], key=key, draft_id=other_id).status_code, 404)
        self.assertEqual(self.save([self.place], key=key, draft_id=self.draft_id).json(), accepted.json())
        stale = self.save([edit_entry("Outdated changes")], draft_id=self.draft_id)
        self.assertEqual(stale.status_code, 409, stale.json())
        self.assertEqual(stale.json()["code"], "STALE_DRAFT")
        self.assertEqual(DraftRevision.objects.filter(draft_id=self.draft_id).count(), 2)
