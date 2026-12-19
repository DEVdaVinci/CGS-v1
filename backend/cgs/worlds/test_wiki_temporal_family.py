from django.db import transaction
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import WikiWorld
from .wiki_temporal_family import read_author_family_assessment, replay_family_assessment
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import record_canonical_history, write_history_coverage


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalFamilyTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def read(self, subject, query):
        return read_author_family_assessment(self.world, self.owner.pk, subject, source_edit=self.edit, query=query)

    def test_numeric_shared_parent_is_positive_but_empty_inventory_is_not_no_family(self):
        parent, first, second = [self.entry(name, "person") for name in ("Parent", "Mira", "Tarin")]
        self.fact(first, "parent", parent)
        self.fact(second, "parent", parent)
        report, capture = self.read(first, {"kind": "tick", "tick": 0})
        sibling = next(row for row in report["siblings"] if row["entry_id"] == second)
        self.assertEqual(sibling["state"], "present")
        self.assertEqual(sibling["shared_parent_ids"], [parent])
        self.assertEqual(report["parent_coverage"], "partial")
        self.assertEqual(replay_family_assessment(capture), report)
        empty = self.entry("No recorded family", "person")
        unknown, saved = self.read(empty, {"kind": "tick", "tick": 0})
        self.assertEqual(unknown["parents"], [])
        self.assertEqual(unknown["population_coverage"], "partial")
        self.assertEqual(unknown["parent_coverage"], "partial")
        self.assertEqual(replay_family_assessment(saved), unknown)

    def test_opposite_sides_of_one_occurrence_do_not_create_a_shared_parent(self):
        parent, first, second = [self.entry(name, "person") for name in ("Parent", "Mira", "Tarin")]
        source = self.entry("Complete family account", "source")
        old = self.fact(first, "parent", parent)
        event, departure = [self.apply({"op": "record_event", "name": name, "date_precision": "unknown", "tick": None})
                            for name in ("Change", "Departure")]
        wiki = WikiWorld.objects.get(pk=self.world)
        basis = {"basis": "world_authored_canon", "source_id": source}
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            common = {**basis, "intent": "canonical_history", "field": "parent", "persistence": "standing", "event_id": event}
            record_canonical_history(wiki, {**common, "declaration": "end", "entry_id": first, "value": parent, "end_assertion_id": old})
            record_canonical_history(wiki, {**common, "declaration": "member", "entry_id": second, "value": parent})
            for identity in (first, second):
                for field in ("parent", "sibling"):
                    write_history_coverage(wiki, {**basis, "entry_id": identity, "field": field, "selection": "collection",
                        "scope": "all_producers", "initial_state_complete": True,
                        "from": {"kind": "tick", "tick": 0}, "through": {"kind": "event", "event_id": departure}})
            self.edit += 1
            wiki.edit_counter = self.edit
            wiki.save(update_fields=["edit_counter"])
        report, captured = self.read(first, {"kind": "occurrence", "id": departure})
        sibling = next(row for row in report["siblings"] if row["entry_id"] == second)
        self.assertEqual(sibling["state"], "absent")
        self.assertEqual(sibling["shared_parent_ids"], [])
        self.assertEqual(report["parent_coverage"], "complete")
        self.assertTrue(all(case["siblings"][second]["value"] is False for case in report["cases"]))
        self.assertEqual(replay_family_assessment(captured), report)
