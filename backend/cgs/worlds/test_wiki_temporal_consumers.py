from unittest.mock import patch

from django.db import transaction
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_reads as door_fixtures
from . import test_wiki_temporal_query as location_fixtures
from . import test_wiki_temporal_place_context as path_fixtures
from .models import MutationReceipt, WikiAssertion, WikiEvent, WikiWorld
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import record_canonical_history, write_history_coverage
from .wiki_work_budget import WorkBudgetExceeded


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalConsumerTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    discover = fixtures.WikiTests.discover
    publish = location_fixtures.TemporalQueryTests.publish

    def stored(self):
        return (WikiWorld.objects.get(pk=self.world).edit_counter,
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("id").values()),
                MutationReceipt.objects.filter(world_id=self.world).count())

    def test_dated_door_http_reopens_known_and_unknown_without_mutation_or_actor_fallback(self):
        door_fixtures.TemporalSourceReadTests.corpus(self)
        actor = self.entry("Reader", "person")
        self.discover(self.door, actor)
        before = self.stored()
        zero = self.article(self.door, 0)
        self.assertEqual(next(row for row in zero["values"] if row["field"] == "status")["value"], "Closed")
        question = self.article(self.door, 7)
        state = next(row for row in question["values"] if row["field"] == "status")
        self.assertEqual((state["state"], state["temporal"]), ("unknown", True))
        self.assertEqual(question, self.article(self.door, 7))
        hidden = self.article(self.door, 7, actor)
        self.assertNotIn("values", hidden)
        self.assertNotIn("temporal_values", hidden)
        self.assertEqual(self.stored(), before)

    def test_location_alternate_articles_resolve_competition_and_label_incomplete_population(self):
        location_fixtures.TemporalQueryTests.corpus(self)
        initial = self.article(self.hall, 7)
        self.assertEqual(initial["contents"], [])
        candidate = next(row for row in initial["incoming_assessment"]["links"] if row["field"] == "located_in")
        self.assertEqual((candidate["state"], candidate["assessment"]), ("undetermined", True))
        self.assertNotIn("from_tick", candidate)
        WikiEvent.objects.filter(pk=self.o).update(date_precision="exact", tick=5)
        WikiEvent.objects.filter(pk=self.d).update(date_precision="exact", tick=10)
        before = self.stored()
        hall, court = self.article(self.hall, 7), self.article(self.court, 7)
        self.assertEqual([row["id"] for row in hall["occupants"]], [self.mira])
        self.assertEqual(court["contents"], [])
        self.assertEqual(next(row for row in self.article(self.mira, 7)["values"] if row["field"] == "located_in")["value"], self.hall)
        self.assertEqual(hall["incoming_assessment"]["population_coverage"], "partial")
        self.assertEqual(hall, self.article(self.hall, 7))
        self.assertEqual(self.stored(), before)

    def test_same_occurrence_containment_does_not_show_a_territory_from_another_possible_path(self):
        path_fixtures.TemporalPlaceContextTests.corpus(self)
        before = self.stored()
        zero = self.article(self.court, 0)
        self.assertEqual(zero["place_path"], [self.hall])
        self.assertEqual(zero["enclosing_territories"], [{"place_id": self.hall, "territory_id": self.county}])
        uncertain = self.article(self.court, 7)
        self.assertEqual(uncertain["place_path"], [])
        self.assertEqual(uncertain["enclosing_territories"], [])
        self.assertEqual(uncertain["place_assessment"]["territories"][0]["state"], "undetermined")
        self.assertEqual(uncertain, self.article(self.court, 7))
        self.assertEqual(self.stored(), before)

    def test_budget_exhaustion_is_explicitly_unfinished_without_a_semantic_answer(self):
        door = self.entry("Door")
        before = self.stored()
        with patch("cgs.worlds.wiki_temporal_consumers.dated_author_state", side_effect=WorkBudgetExceeded("nodes")):
            response = self.browser.get(self.path + "/entries/" + door, {"at": 0})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "WIKI_READ_UNFINISHED")
        self.assertNotIn("article", response.json())
        self.assertEqual(self.stored(), before)

    def test_family_http_keeps_unresolved_candidates_out_of_proven_relatives(self):
        parent = self.entry("Parent", "person")
        first, second = self.entry("Mira", "person"), self.entry("Tarin", "person")
        old = self.fact(first, "parent", parent)
        source = self.entry("Family account", "source")
        occurrence = self.apply({"op": "record_event", "name": "Family change", "date_precision": "unknown", "tick": None})
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            basis = {"basis": "world_authored_canon", "source_id": source}
            common = {**basis, "intent": "canonical_history", "field": "parent", "persistence": "standing", "event_id": occurrence}
            record_canonical_history(wiki, {**common, "declaration": "end", "entry_id": first,
                "value": parent, "end_assertion_id": old})
            record_canonical_history(wiki, {**common, "declaration": "member", "entry_id": second, "value": parent})
            self.publish(wiki)
        before = self.stored()
        article = self.article(first, 7)
        self.assertEqual(article["family"]["parents"], [])
        self.assertEqual(article["family"]["siblings"], [])
        self.assertEqual(article["family_assessment"]["parents"][0]["state"], "undetermined")
        self.assertEqual(article["family_assessment"]["siblings"][0]["state"], "undetermined")
        self.assertEqual(article, self.article(first, 7))
        self.assertEqual(self.stored(), before)
