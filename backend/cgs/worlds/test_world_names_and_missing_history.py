from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.db import connections
from django.test import Client, TransactionTestCase, override_settings

from .models import MutationReceipt, WikiWorld, World, WorldAccess, WorldDraft
from .tests import SESSION, WORLDS, create_world, provision


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WorldNamesAndHistoryTests(TransactionTestCase):
    def setUp(self):
        self.owner = provision("world-name-owner")
        self.browser, self.token = self.login(self.owner)

    def login(self, account):
        client = Client(enforce_csrf_checks=True, raise_request_exception=False, headers={"X-CGS-Wiki-Read-Version": "10"})
        client.force_login(account)
        return client, client.get(SESSION).json()["csrf_token"]

    def world_detail(self, name="Synthetic world"):
        created = create_world(self.browser, self.token, name=name)
        self.assertEqual(created.status_code, 201, created.json())
        return WORLDS + "/" + created.json()["world"]["id"]

    def rename(self, path, name, revision, *, key=None, browser=None, token=None):
        return (browser or self.browser).patch(path, {"name": name, "expected_title_revision": revision},
            content_type="application/json",
            headers={"Idempotency-Key": str(key or uuid4()), "X-CSRFToken": token or self.token})

    def test_new_names_require_a_visible_base_but_keep_language_joiners(self):
        for blank in (" \t ", "\u200b", "\u200d\u200c", "\u2800", "\u115f", "\ufe0f"):
            with self.subTest(blank=repr(blank)):
                response = create_world(self.browser, self.token, name=blank)
                self.assertEqual(response.status_code, 400, response.json())
        self.assertFalse(World.objects.exists())
        for name in ("خانه\u200cها", "क्\u200dष", "🌌", "Cafe\u0301"):
            with self.subTest(name=name):
                created = create_world(self.browser, self.token, name=name)
                self.assertEqual(created.status_code, 201, created.json())
                expected = "Café" if name.endswith("\u0301") else name
                self.assertEqual(created.json()["world"]["name"], expected)
        self.assertEqual(World.objects.count(), 4)

    def test_world_lookup_normalizes_equivalent_titles_across_pages_and_preserves_raw_names(self):
        raw = "Cafe\u0301\u00a0\u2009Road"
        first = self.world_detail("Version A").rsplit("/", 1)[-1]
        second = self.world_detail("Café Road").rsplit("/", 1)[-1]
        World.objects.filter(pk=first).update(title=raw)
        first_page = self.browser.get(WORLDS, {"q": "Cafe\u0301  Road", "limit": 1})
        self.assertEqual(first_page.status_code, 200, first_page.json())
        cursor = first_page.json()["next_cursor"]
        self.assertTrue(cursor)
        second_page = self.browser.get(WORLDS, {"q": "Café Road", "limit": 1, "cursor": cursor})
        values = first_page.json()["items"] + second_page.json()["items"]
        self.assertEqual({row["id"] for row in values}, {first, second})
        self.assertTrue(all(row["title_collision"] for row in values))
        self.assertEqual({row["name"] for row in values}, {raw, "Café Road"})
        self.assertEqual([row["id"] for row in self.browser.get(WORLDS, {"q": first[:8]}).json()["items"]], [first])

    def test_rename_recovers_a_legacy_name_without_changing_world_or_draft_identity(self):
        path = self.world_detail()
        world_id = path.rsplit("/", 1)[-1]
        legacy = " \u200b\u200d "
        World.objects.filter(pk=world_id).update(title=legacy)
        draft = WorldDraft.objects.get(world_id=world_id)
        sibling = self.world_detail("خانه\u200cها")
        key = uuid4()
        denied = self.rename(path, "\u200b", 0)
        self.assertEqual(denied.status_code, 400, denied.json())
        reply = self.rename(path, "خانه\u200cها", 0, key=key)
        self.assertEqual(reply.status_code, 200, reply.json())
        outcome = reply.json()
        self.assertEqual(outcome["world"]["id"], world_id)
        self.assertEqual(outcome["world"]["name"], "خانه\u200cها")
        self.assertEqual(outcome["world"]["title_revision"], 1)
        replay = self.rename(path, "خانه\u200cها", 0, key=key)
        self.assertEqual((replay.status_code, replay.json()), (200, outcome))
        self.assertEqual(self.rename(path, "Different", 0, key=key).json()["code"], "KEY_REUSED")
        records = MutationReceipt.objects.filter(world_id=world_id, operation="rename_world")
        self.assertEqual(records.count(), 1)
        self.assertEqual(records.get().result["previous_name"], legacy)
        self.assertEqual(self.browser.get(path).json(), outcome["world"])
        self.assertEqual(self.browser.get(sibling).json()["name"], "خانه\u200cها")
        self.assertNotEqual(self.browser.get(sibling).json()["id"], world_id)
        self.assertEqual(WorldDraft.objects.get(world_id=world_id).pk, draft.pk)
        self.assertEqual(WorldDraft.objects.get(world_id=world_id).head_revision, draft.head_revision)
        self.assertFalse(WikiWorld.objects.filter(pk=world_id).exists())

    def test_rename_has_a_stale_fence_after_an_aba_and_replays_its_historical_receipt(self):
        path = self.world_detail("Original")
        key = uuid4()
        first = self.rename(path, "Changed", 0, key=key)
        self.assertEqual(first.status_code, 200, first.json())
        second = self.rename(path, "Original", 1)
        self.assertEqual(second.status_code, 200, second.json())
        stale = self.rename(path, "Old proposed name", 0)
        self.assertEqual((stale.status_code, stale.json()["code"]), (409, "STALE_WORLD_TITLE"))
        replay = self.rename(path, "Changed", 0, key=key)
        self.assertEqual(replay.status_code, 200, replay.json())
        self.assertEqual(replay.json()["receipt_id"], first.json()["receipt_id"])
        self.assertEqual(replay.json()["saved_title_revision"], 1)
        self.assertEqual((replay.json()["world"]["name"], replay.json()["world"]["title_revision"]), ("Original", 2))
        noop = self.rename(path, "Original", 2)
        self.assertEqual(noop.status_code, 200, noop.json())
        self.assertEqual(noop.json()["world"]["title_revision"], 2)

    def test_rename_is_owned_by_world_owner_and_serializes_competing_changes(self):
        path = self.world_detail()
        world_id = path.rsplit("/", 1)[-1]
        editor = provision("world-name-editor")
        WorldAccess.objects.create(world_id=world_id, account=editor, role=WorldAccess.Role.EDITOR,
            enabled=True, capabilities=["edit_world"])
        editor_browser, editor_token = self.login(editor)
        self.assertEqual(self.rename(path, "Rename by editor", 0, browser=editor_browser, token=editor_token).status_code, 403)
        barrier = Barrier(2)

        def write(name):
            try:
                client, token = self.login(self.owner)
                barrier.wait(timeout=10)
                return self.rename(path, name, 0, browser=client, token=token)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, ("First name", "Second name")))
        self.assertEqual(sorted(reply.status_code for reply in results), [200, 409])
        winner = next(reply.json()["world"] for reply in results if reply.status_code == 200)
        self.assertEqual(self.browser.get(path).json(), winner)
        self.assertEqual(MutationReceipt.objects.filter(world_id=world_id, operation="rename_world").count(), 1)

    def test_missing_histories_match_before_and_after_wiki_initialization(self):
        detail = self.world_detail()
        world_id = detail.rsplit("/", 1)[-1]
        wiki = detail + "/wiki"
        missing = str(uuid4())
        paths = [
            (f"/entries/{missing}/operational-history", {}),
            (f"/entries/{missing}/response-history", {}),
            (f"/grants/{missing}/history", {"phase": "acquisition", "at": 0}),
            (f"/grants/{missing}/retention-repairs", {}),
            (f"/response-preview-histories/{missing}", {}),
            (f"/response-temporal-proofs/{missing}", {}),
        ]
        expected = self.browser.get(wiki + "/entries/" + missing)
        self.assertEqual(expected.status_code, 404)

        def assert_history_absent(head):
            for path, arguments in paths:
                with self.subTest(path=path.split("/")[-1], head=head):
                    reply = self.browser.get(wiki + path, {**arguments, "base_edit": head}
                        if "response-preview-histories" not in path and "response-temporal-proofs" not in path else arguments)
                    self.assertEqual(reply.status_code, 404)
                    self.assertEqual(reply.json(), expected.json())

        assert_history_absent(0)
        self.assertFalse(WikiWorld.objects.filter(pk=world_id).exists())
        create = self.browser.post(wiki + "/changes",
            {"expected_edit": 0, "command": {"op": "create_entry", "kind": "place", "name": "Harbor"}},
            content_type="application/json", headers={"Idempotency-Key": str(uuid4()), "X-CSRFToken": self.token})
        self.assertEqual(create.status_code, 200, create.json())
        saved = create.json()
        assert_history_absent(saved["edit_counter"])
        for suffix in ("operational-history", "response-history"):
            response = self.browser.get(f"{wiki}/entries/{saved['record_id']}/{suffix}", {"base_edit": saved["edit_counter"]})
            self.assertEqual(response.status_code, 200, response.json())
            self.assertEqual(response.json()["history"], [])
        self.assertEqual(WikiWorld.objects.get(pk=world_id).edit_counter, saved["edit_counter"])
