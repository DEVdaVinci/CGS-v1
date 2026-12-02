from django.db import transaction
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import WikiAssertion, WikiWorld
from .wiki_temporal_place_context import read_author_place_context, replay_place_context
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import record_canonical_history, write_event_order, write_history_coverage


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalPlaceContextTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def corpus(self):
        self.court, self.hall = self.entry("Court"), self.entry("Hall")
        self.county, self.source = self.entry("County", "territory"), self.entry("Canonical reorganization account", "source")
        old = self.fact(self.court, "located_in", self.hall)
        self.fact(self.hall, "territory", self.county)
        self.o, self.d, self.e = [self.apply({"op": "record_event", "name": name, "date_precision": "unknown", "tick": None})
                                for name in ("Reorganization", "Departure", "Other beginning")]
        self.basis = {"basis": "world_authored_canon", "source_id": self.source}
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            base = {**self.basis, "intent": "canonical_history", "field": "located_in", "persistence": "standing", "event_id": self.o}
            record_canonical_history(wiki, {**base, "declaration": "end", "entry_id": self.court,
                "value": self.hall, "end_assertion_id": old})
            self.new, _ = record_canonical_history(wiki, {**base, "declaration": "value", "entry_id": self.hall, "value": self.court})
            for subject in (self.court, self.hall):
                write_history_coverage(wiki, {**self.basis, "entry_id": subject, "field": "located_in", "selection": "slot",
                    "scope": "all_producers", "initial_state_complete": True,
                    "from": {"kind": "tick", "tick": 0}, "through": {"kind": "event", "event_id": self.d}})
            self.publish(wiki)

    def publish(self, wiki):
        self.edit += 1
        wiki.edit_counter = self.edit
        wiki.save(update_fields=["edit_counter"])

    def read(self, subject, query=None):
        return read_author_place_context(self.world, self.owner.pk, subject, source_edit=self.edit,
            query=query or {"kind": "occurrence", "id": self.d})

    def test_same_occurrence_preserves_path_territory_correlation_and_reopens_the_old_question(self):
        self.corpus()
        report, capture = self.read(self.court)
        self.assertEqual(report["state"], "undetermined")
        self.assertEqual({tuple(case["path"]) for case in report["cases"]}, {(), (self.hall,)})
        self.assertEqual(report["known_path"], [])
        self.assertEqual(report["territories"], [{"place_id": self.hall, "territory_id": self.county, "state": "undetermined"}])
        at_zero, _ = self.read(self.court, {"kind": "tick", "tick": 0})
        self.assertEqual((at_zero["state"], at_zero["known_path"]), ("value", [self.hall]))
        self.assertEqual(at_zero["territories"][0]["state"], "present")
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            write_event_order(wiki, {**self.basis, "before_id": self.o, "after_id": self.d})
            self.publish(wiki)
        after, _ = self.read(self.court)
        self.assertEqual((after["state"], after["known_path"], after["territories"]), ("value", [], []))
        self.assertEqual(replay_place_context(capture), report)

    def test_distinct_occurrences_keep_a_conditional_cycle_instead_of_choosing_a_path(self):
        self.corpus()
        WikiAssertion.objects.filter(pk=self.new).update(opened_by_id=self.e)
        report, capture = self.read(self.court)
        self.assertEqual(report["state"], "conditional_conflict")
        self.assertIn("conflict", {case["terminal"] for case in report["cases"]})
        self.assertEqual(report["known_path"], [])
        self.assertEqual(replay_place_context(capture), report)

    def test_an_empty_parent_scan_does_not_prove_a_fictional_root_or_all_territories(self):
        place = self.entry("Unassessed place")
        report, capture = self.read(place, {"kind": "tick", "tick": 0})
        self.assertEqual(report["state"], "undetermined")
        self.assertEqual(report["known_path"], [])
        self.assertEqual(report["territory_coverage"], "partial")
        self.assertEqual(replay_place_context(capture), report)
