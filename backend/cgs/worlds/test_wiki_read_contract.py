from copy import deepcopy
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import MutationReceipt, WikiAssertion, WikiWorld
from .wiki_read_contract import project_wiki_read


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WikiReadContractTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    event = fixtures.WikiTests.event
    article = fixtures.WikiTests.article
    discover = fixtures.WikiTests.discover

    def stored(self):
        return (WikiWorld.objects.get(pk=self.world).edit_counter,
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("id").values()),
                MutationReceipt.objects.filter(world_id=self.world).count())

    def test_first_cutover_and_half_open_read_reopens_without_writes(self):
        door = self.entry("Door")
        closed = self.fact(door, "status", "Closed", 0)
        opening = self.apply({"op": "record_event", "name": "Opening", "tick": 5,
                              "cause_assertion_ids": [closed],
                              "changes": [{"entry_id": door, "field": "status", "value": "Open"}]})
        before = self.stored()
        for suffix in ("", "/timeline", "/entries/" + door):
            for version in ("", "1", "2", "3", "4", "5", "6", "7", "8", "9", "11"):
                response = self.browser.get(self.path + suffix, headers={"X-CGS-Wiki-Read-Version": version})
                self.assertEqual(response.status_code, 426, response.json())
                self.assertEqual(response.json()["code"], "WIKI_READER_UPDATE_REQUIRED")
                self.assertEqual(set(response.json()), {"code", "message", "field_errors"})
        for tick, expected in ((0, "Closed"), (4, "Closed"), (5, "Open")):
            article = self.article(door, tick)
            self.assertEqual(next(row["value"] for row in article["values"] if row["field"] == "status"), expected)
            fact = next(row for row in article["assertions"] if row["id"] == closed)
            self.assertNotIn("from_tick", fact)
            self.assertEqual(fact["declared_interval"], {"from_tick": 0, "until_tick": 5})
            self.assertEqual(fact["effective_interval"], {
                "start": {"kind": "tick", "tick": 0}, "end": {"kind": "tick", "tick": 5},
                "start_inclusive": True, "end_inclusive": False})
            self.assertNotIn(closed, article["overview_assertion_ids"])
            self.assertEqual(article, self.article(door, tick))
        timeline = self.browser.get(self.path + "/timeline").json()
        self.assertEqual(timeline["read_version"], 10)
        self.assertEqual(timeline["timeline"][0]["id"], opening)
        self.assertEqual(timeline["timeline"][0]["changes"][0]["previous_value"], "Closed")
        cause = timeline["timeline"][0]["cause_state"][0]
        self.assertEqual(cause["id"], closed)
        self.assertEqual(cause["declared_interval"], {"from_tick": 0, "until_tick": 5})
        self.assertNotIn("from_tick", cause)
        self.assertEqual(self.stored(), before)

    @override_settings(WIKI_AUTHORITY_KNOWLEDGE_WRITES=True)
    def test_uniform_upgrade_response_and_actor_permitted_disclosure(self):
        actor = self.entry("Observer", "person")
        door = self.entry("Door")
        hidden = self.entry("Hidden door", author_only=True)
        fact = self.fact(door, "status", "Open")
        self.discover(door, actor)
        params = {"at": 2, "view_as": actor}
        old_headers = {"X-CGS-Wiki-Read-Version": "1"}
        legacy = [self.browser.get(self.path + "/entries/" + identity, params, headers=old_headers)
                  for identity in (door, hidden, str(uuid4()))]
        self.assertEqual([response.status_code for response in legacy], [426] * 3)
        self.assertEqual(legacy[0].content, legacy[1].content)
        self.assertEqual(legacy[1].content, legacy[2].content)
        denied = self.browser.get(self.path + "/entries/" + hidden, params)
        absent = self.browser.get(self.path + "/entries/" + str(uuid4()), params)
        self.assertEqual((denied.status_code, absent.status_code), (404, 404))
        self.assertEqual(denied.content, absent.content)
        before = self.article(door, 2, actor)
        self.assertNotIn("assertions", before)
        self.assertNotIn("authority_authoring", before)
        self.assertNotIn("authority_enactment_authoring", before)
        self.assertNotIn("authority_knowledge_authoring", before)
        self.assertEqual(before["observations"], [])
        self.fact(hidden, "status", "Closed")
        self.assertEqual(self.article(door, 2, actor), before)
        self.apply({"op": "record_observation", "observer_id": actor, "source_kind": "assertion",
                    "source_id": fact, "learned_at": 2})
        after = self.article(door, 2, actor)
        self.assertNotIn("authority_enactment_authoring", after)
        self.assertNotIn("authority_knowledge_authoring", after)
        self.assertEqual([row["value"] for row in after["observations"]], ["Open"])
        self.assertNotIn("assertions", after)
        self.assertEqual(after, self.article(door, 2, actor))
        # Ordinary authorization precedes the uniform reader update response.
        stranger, _ = self.sign_in(fixtures.provision("reader-stranger"))
        response = stranger.get(self.path, headers=old_headers)
        self.assertEqual(response.status_code, 404)

    def test_projection_does_not_rewrite_captured_v1_results(self):
        saved = {"format_version": 1, "reasons": [{"from_tick": 0, "until_tick": None}], "tick": 0}
        raw = {"article": {"assertions": [], "rule_evaluations": [saved]}, "timeline": []}
        before = deepcopy(raw)
        projected = project_wiki_read(raw)
        self.assertEqual(projected["article"]["rule_evaluations"], [saved])
        self.assertEqual(raw, before)
