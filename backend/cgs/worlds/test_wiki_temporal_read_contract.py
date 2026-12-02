from copy import deepcopy
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_reads as temporal_fixtures
from .models import MutationReceipt, WikiAssertion, WikiAssertionAnchor, WikiEvent, WikiFinding, WikiObservation, WikiWorld


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalReadContractTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    discover = fixtures.WikiTests.discover
    corpus = temporal_fixtures.TemporalSourceReadTests.corpus

    def overview(self, identity):
        response = self.browser.get(self.path + "/entries/" + identity, {"overview": 1})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["article"]

    def test_first_symbolic_history_and_timeline_reopen_the_same_declarations(self):
        self.corpus()
        WikiEvent.objects.get(pk=self.opening).cause_assertions.add(self.closed)
        before = (list(WikiAssertion.objects.order_by("id").values()), MutationReceipt.objects.count(),
                  WikiWorld.objects.get(pk=self.world).edit_counter)
        article = self.overview(self.door)
        old = next(row for row in article["assertions"] if row["id"] == self.closed)
        new = next(row for row in article["assertions"] if row["id"] == str(self.opened.pk))
        self.assertEqual(old["declared_interval"], {"from_tick": 0, "until_tick": None})
        self.assertEqual(old["effective_interval"]["end"], {"kind": "occurrence", "id": self.opening, "name": "Opening"})
        self.assertEqual(new["declared_interval"]["from_tick"], None)
        self.assertEqual(new["effective_interval"]["start"], old["effective_interval"]["end"])
        self.assertNotIn(self.closed, article["overview_assertion_ids"])
        self.assertEqual(article, self.overview(self.door))
        response = self.browser.get(self.path + "/timeline", {"overview": 1})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        event = next(row for row in body["timeline"] if row["id"] == self.opening)
        self.assertEqual(event["cause_state"][0]["effective_interval"], old["effective_interval"])
        self.assertEqual(event["changes"][0]["previous_value"], "Closed")
        self.assertEqual(event["changes"][0]["value"], "Open")
        self.assertEqual(event["changes"][0]["intent"], "canonical_history")
        self.assertEqual(event, next(row for row in article["events"] if row["id"] == self.opening))
        self.assertNotIn("_temporal_intervals", body)
        legacy = self.browser.get(self.path + "/timeline", headers={"X-CGS-Wiki-Read-Version": "2"})
        self.assertEqual(legacy.status_code, 426)
        self.assertEqual(before, (list(WikiAssertion.objects.order_by("id").values()), MutationReceipt.objects.count(),
                                 WikiWorld.objects.get(pk=self.world).edit_counter))

    def test_point_observation_discloses_only_its_value_and_rejects_unresolved_effective_time(self):
        self.corpus()
        actor = self.entry("Observer", "person")
        self.discover(self.door, actor)
        unknown_id = str(uuid4())
        before = self.article(self.door, 2, actor)
        self.assertEqual(before["observations"], [])
        self.assertNotIn("assertions", before)
        absent = self.browser.get(self.path + "/entries/" + unknown_id, {"at": 2, "view_as": actor})
        private = self.entry("Private place", author_only=True)
        hidden = self.browser.get(self.path + "/entries/" + private, {"at": 2, "view_as": actor})
        self.assertEqual(hidden.content, absent.content)
        rejected = self.post({"op": "record_observation", "observer_id": actor, "source_kind": "assertion",
            "source_id": self.closed, "about_tick": 10, "learned_at": 10})
        self.assertEqual(rejected.status_code, 422, rejected.content)
        self.assertEqual(rejected.json()["field_errors"][0]["code"], "OBSERVATION_TIME_UNRESOLVED")
        self.assertEqual(WikiObservation.objects.count(), 0)
        self.apply({"op": "record_observation", "observer_id": actor, "source_kind": "assertion",
            "source_id": self.closed, "about_tick": 0, "learned_at": 2})
        disclosed = self.article(self.door, 2, actor)
        self.assertEqual([row["value"] for row in disclosed["observations"]], ["Closed"])
        self.assertNotIn("assertions", disclosed)
        self.assertNotIn(self.opening, str(disclosed))
        self.assertNotIn(str(self.order.pk), str(disclosed))
        self.assertNotIn(str(self.coverage.pk), str(disclosed))
        self.assertEqual(disclosed, self.article(self.door, 2, actor))

    def test_date_edit_and_correction_preserve_symbolic_identity_and_explain_empty_history(self):
        self.corpus()
        original = deepcopy(self.overview(self.door)["assertions"])
        self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 5})
        self.assertIsNone(WikiAssertion.objects.get(pk=self.opened.pk).from_tick)
        self.assertIsNone(WikiAssertion.objects.get(pk=self.closed).until_tick)
        self.apply({"op": "correct_event_date", "event_id": self.opening, "tick": 7})
        self.assertIsNone(WikiAssertion.objects.get(pk=self.opened.pk).from_tick)
        self.assertEqual(WikiEvent.objects.get(pk=self.opening).tick, 7)
        self.assertEqual(self.overview(self.door)["assertions"], original)
        self.apply({"op": "correct_event_date", "event_id": self.opening, "tick": 0})
        finding = WikiFinding.objects.get(entry_id=self.door, resolved_at_edit__isnull=True)
        self.assertEqual(finding.details["state"], "conflicting_temporal_evidence")
        self.assertIsNone(finding.from_tick)
        self.assertEqual(self.overview(self.door)["findings"][0]["details"], finding.details)

    def test_single_ended_declaration_has_a_real_conflict_and_strict_date_edit_rolls_back(self):
        self.corpus()
        WikiAssertionAnchor.objects.filter(assertion=self.opened).delete()
        self.opened.delete()
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        before = self.edit
        rejected = self.post({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 0})
        self.assertEqual(rejected.status_code, 422, rejected.content)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        self.assertEqual(WikiEvent.objects.get(pk=self.opening).date_precision, "unknown")
        self.assertFalse(WikiFinding.objects.filter(entry_id=self.door).exists())
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 0})
        finding = WikiFinding.objects.get(entry_id=self.door, resolved_at_edit__isnull=True)
        self.assertEqual(finding.record_ids, [self.closed])
        self.assertEqual(finding.details["state"], "conflicting_temporal_evidence")
