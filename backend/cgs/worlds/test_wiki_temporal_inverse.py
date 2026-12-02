from django.db import transaction
from django.test import TransactionTestCase, override_settings

from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_temporal_query as query_fixtures
from .models import WikiAssertion, WikiWorld
from .wiki_temporal_inverse import read_author_reference_memberships, replay_reference_memberships
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import write_event_order


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalInverseTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    corpus = query_fixtures.TemporalQueryTests.corpus
    publish = query_fixtures.TemporalQueryTests.publish

    def read(self, target, subjects=None, query=None):
        return read_author_reference_memberships(self.world, self.owner.pk, source_edit=self.edit,
            field="located_in", target_id=target, query=query or {"kind": "occurrence", "id": self.d},
            subject_ids=[self.mira] if subjects is None else subjects)

    def test_first_author_inverse_report_keeps_partial_population_and_reopens_its_original_question(self):
        self.corpus()
        report, captured = self.read(self.hall)
        self.assertEqual(report["memberships"], [{"subject_id": self.mira, "state": "undetermined"}])
        self.assertEqual(report["population_coverage"], "partial")
        self.assertEqual(len(report["cases"]), 2)
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            write_event_order(wiki, {**self.basis, "before_id": self.o, "after_id": self.d})
            self.publish(wiki)
        known, _ = self.read(self.hall)
        absent, _ = self.read(self.court)
        self.assertEqual(known["memberships"][0]["state"], "present")
        self.assertEqual(absent["memberships"][0]["state"], "absent")
        self.assertEqual(replay_reference_memberships(captured), report)
        empty, empty_capture = self.read(self.hall, [])
        self.assertEqual(empty["memberships"], [])
        self.assertEqual(empty["population_coverage"], "partial")
        self.assertEqual(replay_reference_memberships(empty_capture), empty)

    def test_conditional_collision_and_missing_subject_location_do_not_become_absence(self):
        self.corpus()
        tarin = self.entry("Tarin", "person")
        WikiAssertion.objects.filter(pk=self.new).update(opened_by_id=self.e)
        report, _ = self.read(self.hall, [self.mira, tarin])
        states = {row["subject_id"]: row["state"] for row in report["memberships"]}
        self.assertEqual(states[self.mira], "conditional_conflict")
        self.assertEqual(states[tarin], "undetermined")
        self.assertEqual(report["population_coverage"], "partial")

    def test_inverse_authorization_stale_source_and_target_namespace_are_checked(self):
        self.corpus()
        stranger = fixtures.provision("inverse-stranger")
        with self.assertRaises(CgsError) as denied:
            read_author_reference_memberships(self.world, stranger.pk, source_edit=self.edit, field="located_in",
                target_id=self.hall, query={"kind": "tick", "tick": 0}, subject_ids=[self.mira])
        self.assertEqual(denied.exception.status_code, 404)
        with self.assertRaises(CgsError) as wrong_kind:
            self.read(self.source)
        self.assertEqual(wrong_kind.exception.status_code, 404)
        with self.assertRaises(CgsError) as stale:
            read_author_reference_memberships(self.world, self.owner.pk, source_edit=self.edit - 1, field="located_in",
                target_id=self.hall, query={"kind": "tick", "tick": 0}, subject_ids=[self.mira])
        self.assertEqual(stale.exception.status_code, 409)
