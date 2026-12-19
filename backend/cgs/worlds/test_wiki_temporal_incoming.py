from django.db import transaction
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_query as query_fixtures
from .models import WikiAssertion, WikiWorld
from .wiki_temporal_incoming import read_author_incoming_assessments, replay_incoming_assessments
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import record_canonical_history, write_event_order, write_history_coverage


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalIncomingTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    corpus = query_fixtures.TemporalQueryTests.corpus
    publish = query_fixtures.TemporalQueryTests.publish

    def read(self, target, query=None):
        return read_author_incoming_assessments(self.world, self.owner.pk, target, source_edit=self.edit,
            query=query or {"kind": "occurrence", "id": self.d})

    def test_place_contents_resolve_competing_destinations_and_reopen_the_original_partial_inventory(self):
        self.corpus()
        initial, capture = self.read(self.hall)
        self.assertEqual(initial["links"][0]["state"], "undetermined")
        self.assertEqual(initial["links"][0]["history_record_ids"], [str(self.new)])
        self.assertEqual(initial["population_coverage"], "partial")
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            write_event_order(wiki, {**self.basis, "before_id": self.o, "after_id": self.d})
            self.publish(wiki)
        hall, _ = self.read(self.hall)
        court, _ = self.read(self.court)
        self.assertEqual(hall["links"][0]["state"], "present")
        self.assertEqual(court["links"][0]["state"], "absent")
        self.assertEqual(replay_incoming_assessments(capture), initial)
        nowhere = self.entry("No recorded candidates")
        empty, saved = self.read(nowhere)
        self.assertEqual(empty["links"], [])
        self.assertEqual(empty["population_coverage"], "partial")
        self.assertEqual(replay_incoming_assessments(saved), empty)

    def test_distinct_events_keep_a_possible_location_collision(self):
        self.corpus()
        WikiAssertion.objects.filter(pk=self.new).update(opened_by_id=self.e)
        result, _ = self.read(self.hall)
        self.assertEqual(result["links"][0]["state"], "conditional_conflict")

    def test_primary_subgoal_precedence_and_its_own_order_survive_joint_projection(self):
        parent, child = self.entry("Parent", "goal"), self.entry("Shared child", "goal")
        self.fact(child, "parent_goal", parent)
        self.fact(child, "shared_parent_goal", parent)
        self.fact(child, "goal_order", 3)
        self.fact(child, "shared_goal_order", 8, qualifier_id=parent)
        result, capture = self.read(parent, {"kind": "tick", "tick": 0})
        links = {row["field"]: row for row in result["links"]}
        self.assertEqual(links["parent_goal"]["state"], "present")
        self.assertEqual(links["parent_goal"]["order"], 3)
        self.assertEqual(links["shared_parent_goal"]["state"], "shadowed_by_primary")
        self.assertEqual(links["shared_parent_goal"]["order"], 8)
        self.assertEqual(replay_incoming_assessments(capture), result)

    def test_unresolved_primary_link_cannot_establish_an_unshadowed_shared_subgoal(self):
        parent, child = self.entry("Parent", "goal"), self.entry("Shared child", "goal")
        source = self.entry("Primary goal account", "source")
        occurrence = self.apply({"op": "record_event", "name": "New primary", "date_precision": "unknown", "tick": None})
        self.fact(child, "shared_parent_goal", parent)
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            basis = {"basis": "world_authored_canon", "source_id": source}
            record_canonical_history(wiki, {**basis, "intent": "canonical_history", "declaration": "value",
                "entry_id": child, "field": "parent_goal", "value": parent, "event_id": occurrence, "persistence": "standing"})
            self.publish(wiki)
        result, capture = self.read(parent, {"kind": "tick", "tick": 7})
        shared = next(row for row in result["links"] if row["field"] == "shared_parent_goal")
        self.assertEqual(shared["state"], "undetermined")
        self.assertEqual(replay_incoming_assessments(capture), result)
