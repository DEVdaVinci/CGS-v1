from django.test import TransactionTestCase, override_settings

from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_temporal_reads as door_fixtures
from . import test_wiki_temporal_inventory as inherited_fixtures
from .models import WikiAssertion, WikiEvent
from .wiki_temporal_article_values import read_author_article_values
from .wiki_temporal_state import replay_slot_states


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalArticleValuesTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    door_corpus = door_fixtures.TemporalSourceReadTests.corpus
    inherited_corpus = inherited_fixtures.TemporalInventoryTests.corpus

    def read(self, identity, query):
        return read_author_article_values(self.world, self.owner.pk, identity, source_edit=self.edit, query=query)

    def test_dated_article_values_use_effective_bounds_and_keep_unsupported_persistence_unknown(self):
        self.door_corpus()
        before, old_capture = self.read(self.door, {"kind": "tick", "tick": 0})
        self.assertEqual(next(row for row in before if row["field"] == "status")["value"], "Closed")
        incomparable, _ = self.read(self.door, {"kind": "tick", "tick": 7})
        self.assertEqual(next(row for row in incomparable if row["field"] == "status")["state"], "unknown")
        WikiEvent.objects.filter(pk=self.opening).update(date_precision="exact", tick=5)
        WikiEvent.objects.filter(pk=self.departure).update(date_precision="exact", tick=10)
        current, capture = self.read(self.door, {"kind": "tick", "tick": 7})
        self.assertEqual(next(row for row in current if row["field"] == "status")["value"], "Open")
        after_scope, _ = self.read(self.door, {"kind": "tick", "tick": 11})
        self.assertEqual(next(row for row in after_scope if row["field"] == "status")["state"], "unknown")
        self.assertEqual(replay_slot_states(old_capture["capture"]), old_capture["report"])
        self.assertEqual(replay_slot_states(capture["capture"]), capture["report"])

    def test_correlated_class_switch_is_ten_and_ordinary_numeric_defaults_keep_their_meaning(self):
        self.inherited_corpus()
        values, capture = self.read(self.holder, {"kind": "occurrence", "id": self.d})
        rating = next(row for row in values if row["field"] == "actual_rating" and row["qualifier_id"] == self.trait)
        self.assertEqual((rating["state"], rating["value"]), ("value", "10"))
        self.assertIn(self.b, rating["default_sources"])
        self.assertEqual(replay_slot_states(capture["capture"]), capture["report"])
        ordinary = self.entry("Ordinary actor", "person")
        self.fact(ordinary, "character_class", self.a)
        legacy, legacy_capture = self.read(ordinary, {"kind": "tick", "tick": 0})
        self.assertEqual(next(row for row in legacy if row["field"] == "actual_rating")["value"], "5")
        self.assertIsNone(legacy_capture)

    def test_distinct_class_events_do_not_invent_one_effective_rating_and_queries_are_authorized(self):
        self.inherited_corpus(distinct=True)
        values, _ = self.read(self.holder, {"kind": "occurrence", "id": self.d})
        self.assertEqual(next(row for row in values if row["field"] == "actual_rating")["state"], "unknown")
        stranger = fixtures.provision("article-state-stranger")
        with self.assertRaises(CgsError) as denied:
            read_author_article_values(self.world, stranger.pk, self.holder, source_edit=self.edit, query={"kind": "tick", "tick": 0})
        self.assertEqual(denied.exception.status_code, 404)
        with self.assertRaises(CgsError) as invalid:
            self.read(self.holder, {"kind": "tick", "tick": True})
        self.assertEqual(invalid.exception.status_code, 422)

    def test_unrelated_symbolic_history_does_not_limit_an_ordinary_articles_existing_numeric_fields(self):
        self.inherited_corpus()
        ordinary = self.entry("Many recorded names", "person")
        self.fact(ordinary, "character_class", self.a)
        WikiAssertion.objects.bulk_create([WikiAssertion(entry_id=ordinary, field="alias", value=f"Alias {index}", from_tick=0)
                                           for index in range(300)])
        values, capture = self.read(ordinary, {"kind": "tick", "tick": 0})
        self.assertEqual(len([row for row in values if row["field"] == "alias"]), 300)
        self.assertEqual(next(row for row in values if row["field"] == "actual_rating")["value"], "5")
        self.assertIsNone(capture)
