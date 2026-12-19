from django.db import transaction
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_query as query_fixtures
from .models import WikiAssertion, WikiWorld
from .wiki_temporal_query import TemporalReadKey
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_state import read_author_slot_states, replay_slot_states
from .wiki_temporal_writes import write_event_order


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalStateTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    corpus = query_fixtures.TemporalQueryTests.corpus
    publish = query_fixtures.TemporalQueryTests.publish

    def keys(self):
        return [TemporalReadKey.capture(self.mira, "located_in", {"kind": "occurrence", "id": self.d}),
                TemporalReadKey.capture(self.mira, "status", {"kind": "occurrence", "id": self.d}),
                TemporalReadKey.capture(self.mira, "located_in", {"kind": "tick", "tick": 0})]

    def test_one_uncertain_output_does_not_erase_invariant_outputs_or_cross_query_correlation(self):
        self.corpus()
        self.fact(self.mira, "status", "Ready")
        report, capture = read_author_slot_states(self.world, self.owner.pk, source_edit=self.edit, keys=self.keys())
        self.assertEqual([row["state"] for row in report["slots"]], ["undetermined", "value", "value"])
        self.assertEqual(report["slots"][1]["value"]["value"], "Ready")
        self.assertEqual(report["slots"][2]["value"]["value"], self.court)
        self.assertEqual({row["slots"][0]["value"]["value"] for row in report["cases"]}, {self.court, self.hall})
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            write_event_order(wiki, {**self.basis, "before_id": self.o, "after_id": self.d})
            self.publish(wiki)
        current, _ = read_author_slot_states(self.world, self.owner.pk, source_edit=self.edit, keys=self.keys())
        self.assertEqual(current["slots"][0]["value"]["value"], self.hall)
        self.assertEqual(replay_slot_states(capture), report)
        self.assertEqual(report["inventory_coverage"], "requested_slots")

    def test_a_conditional_field_collision_stays_local_and_no_base_history_is_reported_as_conflict(self):
        self.corpus()
        self.fact(self.mira, "status", "Ready")
        WikiAssertion.objects.filter(pk=self.new).update(opened_by_id=self.e)
        report, capture = read_author_slot_states(self.world, self.owner.pk, source_edit=self.edit, keys=self.keys())
        self.assertEqual(report["slots"][0]["state"], "conditional_conflict")
        self.assertEqual(report["slots"][1]["state"], "value")
        self.assertEqual(report["slots"][1]["value"]["value"], "Ready")
        self.assertEqual(replay_slot_states(capture), report)
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            write_event_order(wiki, {**self.basis, "before_id": self.o, "after_id": self.d})
            write_event_order(wiki, {**self.basis, "before_id": self.d, "after_id": self.o})
            self.publish(wiki)
        contradictory, _ = read_author_slot_states(self.world, self.owner.pk, source_edit=self.edit, keys=self.keys())
        self.assertEqual({row["state"] for row in contradictory["slots"]}, {"conflict"})
        self.assertEqual(contradictory["cases"], [])
