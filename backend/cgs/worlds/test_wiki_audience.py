"""Narrower Wiki requests must not silently obtain author-only information."""
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.db.models import Prefetch

from . import test_wiki as fixtures
from .models import MutationReceipt, WikiEntry, WikiEventReport, WikiRuleWork, WikiWorld
from .test_wiki_expressions import call, literal
from .test_wiki_rule_eligibility import ward_step_expression
from .wiki_rule_eligibility import RATING_REGISTRY_V1


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AudienceDisclosureTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    discover = fixtures.WikiTests.discover
    article = fixtures.WikiTests.article

    def setup_audience(self):
        self.holder = self.entry("Mira", "person")
        self.peer = self.entry("Tarin", "person")
        self.ability = self.entry("Ward Step", "ability")
        self.issuer = self.entry("Quest council", "group")
        self.private = self.entry("Private award ledger", "source", author_only=True)
        self.notice = self.entry("Public quest notice", "source")
        first, second = self.entry("Focus control", "trait"), self.entry("Ward control", "trait")
        for trait in (first, second):
            fact = self.fact(self.holder, "actual_rating", "5", qualifier_id=trait)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion", "source_id": fact, "learned_at": 0})
        for actor in (self.holder, self.peer):
            self.discover(self.ability, actor)
        self.discover(self.holder, self.peer)
        self.definition = {"family": str(uuid4()), "entry": self.ability, "purpose": "acquisition", "roles": {"holder": "character"},
            "source": [], "registry": RATING_REGISTRY_V1,
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": call("O14", ward_step_expression(first, second), issuer=literal("ref", ref={"id": self.issuer, "kind": "group"}))}
        self.revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": self.definition})
        self.apply({"op": "record_learned_ability", "character_id": self.holder, "ability_id": self.ability, "learned_at": 0, "policy": "flag"})
        event = self.apply({"op": "record_event", "name": "Practice", "tick": 0, "performer_ids": [self.holder]})
        self.apply({"op": "record_event_report", "event_id": event, "observer_id": self.holder, "title": "Practice report", "learned_at": 0,
                    "known_entry_ids": [self.holder, self.ability]})

    def request(self):
        subject = {"id": self.holder, "kind": "character"}
        return {"kind": "preview", "version": 1, "purpose": "acquisition", "subject": subject,
            "bindings": {"holder": subject}, "definition": {"kind": "saved", "revision": self.revision}, "overlay": [],
            "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit, "perspective": {"kind": "canon"},
                "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}}}

    def preview_work(self):
        result = self.browser.post(self.path + "/evaluations/preview", self.request(), content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(result.status_code, 200, result.json())
        return WikiRuleWork.objects.filter(wiki_id=self.world, kind="preview_rule").get()

    def actor_reads(self, actor, tick):
        result = {}
        for suffix in ("", "/entries/" + self.holder, "/entries/" + self.ability, "/timeline"):
            response = self.browser.get(self.path + suffix, {"view_as": actor, "at": tick})
            self.assertEqual(response.status_code, 200, response.json())
            for field in ("edit_counter", "analysis_indexes", "shared_library", "mechanisms", "operational_rules"):
                self.assertNotIn(field, response.json())
            result[suffix] = response.content
        return result

    def test_hidden_award_changes_author_check_without_changing_either_actor_read(self):
        self.setup_audience()
        before = {(actor, tick): self.actor_reads(actor, tick) for actor in (self.holder, self.peer) for tick in (0, 4, 5)}
        self.assertEqual(self.article(self.holder)["learned_abilities"][0]["evaluations"][0]["status"], "failed")
        self.apply({"op": "record_quest_award", "ability_id": self.ability, "holder_id": self.holder,
            "issuer_id": self.issuer, "source_id": self.private, "from_tick": 0})
        self.assertEqual(self.article(self.holder)["learned_abilities"][0]["evaluations"][0]["status"], "passed")
        for (actor, tick), payloads in before.items():
            with self.subTest(actor=actor, tick=tick):
                self.assertEqual(self.actor_reads(actor, tick), payloads)
                denied = self.browser.get(self.path + "/entries/" + self.private, {"view_as": actor, "at": tick})
                missing = self.browser.get(self.path + "/entries/" + str(uuid4()), {"view_as": actor, "at": tick})
                self.assertEqual((denied.status_code, missing.status_code), (404, 404))
                self.assertEqual(denied.json()["code"], "RESOURCE_UNAVAILABLE")
                self.assertEqual(denied.content, missing.content)
        self.discover(self.notice, self.holder, 5)
        self.assertEqual(self.actor_reads(self.holder, 4), before[self.holder, 4])
        self.assertEqual(self.actor_reads(self.peer, 5), before[self.peer, 5])
        after = self.actor_reads(self.holder, 5)
        self.assertNotEqual(after, before[self.holder, 5])
        self.assertIn(self.notice.encode(), after[""])
        self.assertNotIn(self.private.encode(), after[""])

    def test_report_identity_disclosure_is_stable_across_database_row_orders(self):
        from .wiki_reads import _serialize_event_report

        self.setup_audience()
        reports = WikiEventReport.objects.filter(observer_id=self.holder)
        ascending = reports.prefetch_related(Prefetch("known_entries", queryset=WikiEntry.objects.order_by("id"))).get()
        descending = reports.prefetch_related(Prefetch("known_entries", queryset=WikiEntry.objects.order_by("-id"))).get()
        for author in (False, True):
            with self.subTest(author=author):
                first = _serialize_event_report(ascending, author=author)
                second = _serialize_event_report(descending, author=author)
                self.assertEqual(first, second)
                self.assertEqual(set(first["known_entry_ids"]), {self.holder, self.ability})

    def test_author_only_reads_reject_narrower_or_unknown_query_fields_before_lookup(self):
        self.setup_audience()
        work = self.preview_work()
        endpoints = ("/home", "/definitions/revisions/" + self.revision, "/rule-work/" + str(work.pk))
        for endpoint in endpoints:
            self.assertEqual(self.browser.get(self.path + endpoint).status_code, 200)
            for query in ({"view_as": self.holder, "at": 0}, {"perspective": "actor"}, {"offset": 100}):
                response = self.browser.get(self.path + endpoint, query)
                self.assertEqual(response.status_code, 400, response.json())
                if endpoint != "/home":
                    missing = endpoint.rsplit("/", 1)[0] + "/" + str(uuid4())
                    self.assertEqual(response.json(), self.browser.get(self.path + missing, query).json())
        result_path = self.path + "/rule-work/" + str(work.pk) + "/preview"
        self.assertEqual(self.browser.get(result_path, {"historical": "true"}).status_code, 200)
        self.assertEqual(self.browser.get(result_path, {"view_as": self.holder}).status_code, 400)
        self.assertEqual(self.browser.get(self.path + "/search", {"q": "Private", "view_as": self.holder}).status_code, 400)

    def test_scope_bearing_author_posts_reject_before_work_or_canonical_mutation(self):
        self.setup_audience()
        work = self.preview_work()
        before = (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(), WikiRuleWork.objects.count())
        for endpoint, body in (
            ("/changes", {"expected_edit": self.edit, "command": {"op": "create_entry", "kind": "source", "name": "Must not save"}}),
            ("/evaluations/preview", self.request()), ("/responses/preview", {}),
            ("/rule-work/" + str(work.pk) + "/preview", {}), ("/maps/uploads", {}),
        ):
            response = self.browser.post(self.path + endpoint + "?view_as=" + self.holder, body, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
            self.assertEqual(response.status_code, 400, response.json())
            expected = self.browser.get(self.path + "/home", {"view_as": self.holder}).json()
            self.assertEqual(response.json(), expected)
        self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(), WikiRuleWork.objects.count()))
