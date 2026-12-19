from copy import deepcopy
from dataclasses import replace
import json

from django.db import transaction
from django.test import TransactionTestCase, override_settings
from cgs.api import CgsError

from . import test_wiki as fixtures
from .models import WikiAssertion, WikiAssertionEventBoundary, WikiSlotHistoryCoverage, WikiWorld
from .wiki_schema import FIELDS
from .wiki_temporal_inventory import read_author_inherited_temporal_slot
from .wiki_temporal_query import (CanonicalReadPlan, MissingTemporalRead, TemporalReadKey,
                                 evaluate_author_read_plan, reference_membership)
from .wiki_temporal_regions import RegionalValue
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import record_canonical_history, write_event_order, write_history_coverage
from unittest.mock import patch


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalQueryTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def corpus(self):
        self.mira = self.entry("Mira", "person")
        self.court, self.hall = self.entry("Court"), self.entry("Hall")
        self.source = self.entry("Canonical journey account", "source")
        self.old = self.fact(self.mira, "located_in", self.court)
        self.o, self.d, self.e = [self.apply({"op": "record_event", "name": name,
            "date_precision": "unknown", "tick": None}) for name in ("Moving", "Departure", "Other arrival")]
        self.basis = {"basis": "world_authored_canon", "source_id": self.source}
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            self.new, _ = record_canonical_history(wiki, {**self.basis, "intent": "canonical_history",
                "declaration": "value", "entry_id": self.mira, "field": "located_in", "value": self.hall,
                "event_id": self.o, "end_assertion_id": self.old, "persistence": "standing"})
            write_history_coverage(wiki, {**self.basis, "entry_id": self.mira, "field": "located_in",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
                "from": {"kind": "tick", "tick": 0}, "through": {"kind": "event", "event_id": self.d}})
            self.publish(wiki)

    def publish(self, wiki):
        self.edit += 1
        wiki.edit_counter = self.edit
        wiki.save(update_fields=["edit_counter"])

    def capture(self, *, tick=None):
        _, snapshot = read_author_inherited_temporal_slot(self.world, self.owner.pk, self.mira, "located_in",
            source_edit=self.edit, tick=tick, occurrence_id=self.d if tick is None else None)
        return snapshot

    def test_early_inverse_case_keeps_exclusive_locations_and_replays_after_new_order_evidence(self):
        self.corpus()
        capture = self.capture()
        key = TemporalReadKey.from_snapshot(capture)
        plan = CanonicalReadPlan([capture])
        inverse = plan.evaluate(lambda view: reference_membership(view, key, self.hall))
        self.assertEqual(inverse.state, "undetermined")
        self.assertEqual({row.value.value_json for row in inverse.alternatives}, {"true", "false"})
        def exclusive(view):
            value = view.read(key)
            if value.state != "value":
                return value
            location = json.loads(value.value_json)["value"]
            return RegionalValue.known([location == self.court, location == self.hall])
        paths = plan.evaluate(exclusive)
        self.assertEqual({row.value.value_json for row in paths.alternatives}, {"[true,false]", "[false,true]"})
        stored = plan.snapshot()
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            order, _ = write_event_order(wiki, {**self.basis, "before_id": self.o, "after_id": self.d})
            self.publish(wiki)
        current_capture = self.capture()
        current_key = TemporalReadKey.from_snapshot(current_capture)
        current = CanonicalReadPlan([current_capture])
        hall = current.evaluate(lambda view: reference_membership(view, current_key, self.hall))
        court = current.evaluate(lambda view: reference_membership(view, current_key, self.court))
        self.assertEqual((hall.state, hall.value_json, court.value_json), ("value", "true", "false"))
        self.assertIn(str(order), hall.evidence)
        self.assertEqual(CanonicalReadPlan.reopen(stored).evaluate(lambda view: reference_membership(view, key, self.hall)), inverse)

    def test_distinct_end_and_start_retains_conditional_collision_and_does_not_certify_missing_inventory(self):
        self.corpus()
        WikiAssertion.objects.filter(pk=self.new).update(opened_by_id=self.e)
        capture = self.capture()
        key = TemporalReadKey.from_snapshot(capture)
        plan = CanonicalReadPlan([capture])
        result = plan.evaluate(lambda view: reference_membership(view, key, self.hall))
        self.assertEqual(result.state, "undetermined")
        self.assertIn("conflict", {row.value.state for row in result.alternatives})
        missing = TemporalReadKey.capture(self.hall, "located_in", capture["query"])
        with self.assertRaises(MissingTemporalRead) as incomplete:
            plan.evaluate(lambda view: reference_membership(view, missing, self.court))
        self.assertEqual(incomplete.exception.key, missing)
        WikiSlotHistoryCoverage.objects.update(active=False)
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        uncovered = self.capture()
        unknown = CanonicalReadPlan([uncovered]).evaluate(lambda view: reference_membership(view,
            TemporalReadKey.from_snapshot(uncovered), self.hall))
        self.assertEqual(unknown.state, "undetermined")

    def test_joint_queries_pin_source_record_meanings_field_profiles_and_distinct_query_points(self):
        self.corpus()
        at_zero, at_d = self.capture(tick=0), self.capture()
        first, second = TemporalReadKey.from_snapshot(at_zero), TemporalReadKey.from_snapshot(at_d)
        plan = CanonicalReadPlan([at_zero, at_d])
        def two_questions(view):
            zero = view.read(first)
            later = view.read(second)
            self.assertEqual(json.loads(zero.value_json)["value"], self.court)
            return later
        original = plan.evaluate(two_questions)
        self.assertEqual(original.state, "undetermined")
        with patch.dict(FIELDS, {"located_in": replace(FIELDS["located_in"], many=True, inherited=True)}):
            self.assertEqual(CanonicalReadPlan.reopen(plan.snapshot()).evaluate(two_questions), original)
        bad_source = deepcopy(at_d)
        bad_source["source_edit"] += 1
        with self.assertRaisesRegex(ValueError, "source revisions"):
            CanonicalReadPlan([at_zero, bad_source])
        bad_record = deepcopy(at_d)
        next(row for row in bad_record["captures"][0]["declarations"] if row["id"] == self.old)["source"] = "Different meaning"
        with self.assertRaisesRegex(ValueError, "same captured record"):
            CanonicalReadPlan([at_zero, bad_record])

    def test_author_collector_discovers_a_needed_read_and_restarts_the_joint_question(self):
        self.corpus()
        at_d = TemporalReadKey.capture(self.mira, "located_in", {"kind": "occurrence", "id": self.d})
        at_zero = TemporalReadKey.capture(self.mira, "located_in", {"kind": "tick", "tick": 0})
        def operation(view):
            view.read(at_d)
            return reference_membership(view, at_zero, self.court)
        result, snapshot = evaluate_author_read_plan(self.world, self.owner.pk, source_edit=self.edit,
            initial_keys=[at_d], operation=operation)
        self.assertEqual((result.state, result.value_json), ("value", "true"))
        self.assertEqual(len(snapshot["captures"]), 2)
        self.assertEqual(CanonicalReadPlan.reopen(snapshot).evaluate(operation), result)
        stranger = fixtures.provision("joint-read-stranger")
        with self.assertRaises(CgsError) as denied:
            evaluate_author_read_plan(self.world, stranger.pk, source_edit=self.edit, initial_keys=[at_d], operation=operation)
        self.assertEqual(denied.exception.status_code, 404)
        with self.assertRaises(CgsError) as stale:
            evaluate_author_read_plan(self.world, self.owner.pk, source_edit=self.edit - 1, initial_keys=[at_d], operation=operation)
        self.assertEqual(stale.exception.status_code, 409)
