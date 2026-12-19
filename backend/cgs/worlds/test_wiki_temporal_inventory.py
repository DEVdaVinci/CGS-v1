from dataclasses import replace
import json
from unittest.mock import patch

from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import (WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiEvent,
                     WikiSlotHistoryCoverage, WikiWorld)
from .wiki_schema import FIELDS
from .wiki_temporal_inventory import read_author_inherited_temporal_slot, replay_inherited_temporal_slot
from .wiki_temporal_reads import capture_author_temporal_collection, read_author_direct_temporal_slot


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalInventoryTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def corpus(self, *, distinct=False):
        self.holder = self.entry("Mira", "person")
        self.a, self.b = self.entry("Class A", "class"), self.entry("Class B", "class")
        self.trait, self.source = self.entry("Focus", "trait"), self.entry("Canonical training account", "source")
        self.own = self.fact(self.holder, "actual_rating", "10", qualifier_id=self.trait)
        self.old_class = self.fact(self.holder, "character_class", self.a)
        self.fact(self.a, "actual_rating", "5", qualifier_id=self.trait)
        self.b_value = self.fact(self.b, "actual_rating", "10", qualifier_id=self.trait)
        self.o, self.d, self.e = [self.apply({"op": "record_event", "name": name, "date_precision": "unknown", "tick": None})
                                for name in ("Opening", "Departure", "Override ends")]
        WikiEvent.objects.filter(pk=self.d).update(requires_exact_date=True)
        self.end = self.e if distinct else self.o
        for identity, event in ((self.own, self.end), (self.old_class, self.o)):
            WikiAssertionEventBoundary.objects.create(assertion_id=identity, event_id=event, source_id=self.source,
                basis="world_authored_canon", source_edit=self.edit)
        newer = WikiAssertion.objects.create(entry_id=self.holder, field="character_class", value=self.b,
            from_tick=None, opened_by_id=self.o)
        WikiAssertionAnchor.objects.create(assertion=newer, source_id=self.source, basis="world_authored_canon",
            persistence="standing", source_edit=self.edit)
        for key, event, qualifier in (("actual_rating", self.end, self.trait), ("character_class", self.o, None)):
            WikiSlotHistoryCoverage.objects.create(entry_id=self.holder, field=key, qualifier_id=qualifier,
                from_event_id=event, through_event_id=self.d, source_id=self.source, basis="world_authored_canon",
                scope="all_producers", source_edit=self.edit)
        self.initial = []
        for key, selection in (("species", "slot"), ("extra_class", "collection")):
            self.initial.append(WikiSlotHistoryCoverage.objects.create(entry_id=self.holder, field=key, selection=selection,
                initial_state_complete=True, from_tick=0, through_event_id=self.d, source_id=self.source,
                basis="world_authored_canon", scope="all_producers", source_edit=self.edit))

    def read(self):
        return read_author_inherited_temporal_slot(self.world, self.owner.pk, self.holder, "actual_rating",
            qualifier_id=self.trait, source_edit=self.edit, occurrence_id=self.d)

    def test_database_inventory_proves_the_same_ten_and_replays_after_a_changed_default(self):
        self.corpus()
        result, snapshot = self.read()
        self.assertEqual((result.state, json.loads(result.value_json)), ("value", {"value": "10", "unit": None}))
        self.assertEqual(len(result.alternatives), 2)
        self.assertEqual(snapshot["version"], 2)
        self.assertEqual(snapshot["outstanding_requirements"], [{"code": "EXACT_DATE_REQUIRED", "event_id": self.d}])
        self.assertEqual(self.read(), (result, snapshot))
        WikiAssertion.objects.filter(pk=self.b_value).update(value="11")
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        current, _ = self.read()
        self.assertEqual(current.state, "undetermined")
        self.assertEqual({json.loads(leaf.value.value_json)["value"] for leaf in current.alternatives}, {"10", "11"})
        self.assertEqual(replay_inherited_temporal_slot(snapshot), result)
        # Replay uses the captured field/precedence profile, not mutable code
        # defaults or a fresh database read of the corrected value.
        with patch.dict(FIELDS, {"actual_rating": replace(FIELDS["actual_rating"], inherited=False, many=True)}):
            self.assertEqual(replay_inherited_temporal_slot(snapshot), result)

    def test_distinct_events_are_not_merged_and_initial_collection_knowledge_is_explicit(self):
        self.corpus(distinct=True)
        result, _ = self.read()
        self.assertEqual(result.state, "undetermined")
        self.assertEqual({json.loads(leaf.value.value_json)["value"] for leaf in result.alternatives}, {"5", "10"})
        WikiSlotHistoryCoverage.objects.filter(pk=self.initial[1].pk).update(initial_state_complete=False)
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        incomplete, _ = self.read()
        self.assertEqual(incomplete.state, "undetermined")
        self.assertIn("undetermined", {leaf.value.state for leaf in incomplete.alternatives})

    def test_empty_initial_inventory_is_not_inferred_from_a_complete_change_log(self):
        holder, source = self.entry("Unassigned actor", "person"), self.entry("Change account", "source")
        occurrence = self.apply({"op": "record_event", "name": "Review", "date_precision": "unknown", "tick": None})
        scope = WikiSlotHistoryCoverage.objects.create(entry_id=holder, field="species", from_tick=0,
            through_event_id=occurrence, source_id=source, basis="world_authored_canon", scope="all_producers", source_edit=self.edit)
        result, _ = read_author_direct_temporal_slot(self.world, self.owner.pk, holder, "species", source_edit=self.edit,
            occurrence_id=occurrence)
        self.assertEqual(result.state, "undetermined")
        scope.initial_state_complete = True
        scope.save(update_fields=["initial_state_complete"])
        result, _ = read_author_direct_temporal_slot(self.world, self.owner.pk, holder, "species", source_edit=self.edit,
            occurrence_id=occurrence)
        self.assertEqual(result.state, "absent")
        collection = capture_author_temporal_collection(self.world, self.owner.pk, holder, "extra_class",
            source_edit=self.edit, occurrence_id=occurrence)
        self.assertEqual(collection["kind"], "canonical_temporal_collection_inventory")
        self.assertEqual(collection["declarations"], [])
        self.assertEqual(collection["coverage_evidence"], [])
