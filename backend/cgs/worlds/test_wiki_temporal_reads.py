import json
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.db import transaction

from cgs.api import CgsError
from . import test_wiki as fixtures
from .models import (MutationReceipt, WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary,
                     WikiEvent, WikiEventOrderEvidence, WikiRuleEvaluation, WikiRuleFamily, WikiRuleRevision,
                     WikiSlotHistoryCoverage, WikiWorld)
from .wiki_temporal import UpperBound, SharedPlacement
from .wiki_temporal_reads import outstanding_exact_dates, read_author_direct_temporal_slot, replay_temporal_slot
from .wiki_temporal_source import proposed_temporal_source


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalSourceReadTests(TransactionTestCase):
    # Direct ORM temporal fixtures exercise storage/service capture before the
    # new authoring writer is enabled; they are not browser/save acceptance.
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def corpus(self):
        self.door = self.entry("Door")
        self.source = self.entry("Explicit canonical maintenance account", "source")
        self.closed = self.fact(self.door, "status", "Closed", 0)
        self.opening, self.departure, self.closing = [self.apply({"op": "record_event", "name": name,
            "date_precision": "unknown", "tick": None}) for name in ("Opening", "Departure", "Closing")]
        self.opened = WikiAssertion.objects.create(entry_id=self.door, field="status", value="Open", from_tick=None,
                                                  opened_by_id=self.opening)
        WikiAssertionAnchor.objects.create(assertion=self.opened, source_id=self.source, basis="world_authored_canon",
                                           persistence="standing", source_edit=self.edit)
        self.boundary = WikiAssertionEventBoundary.objects.create(assertion_id=self.closed, event_id=self.opening,
            source_id=self.source, basis="world_authored_canon", source_edit=self.edit)
        self.order = WikiEventOrderEvidence.objects.create(wiki_id=self.world, before_id=self.opening, after_id=self.departure,
            source_id=self.source, basis="world_authored_canon", source_edit=self.edit)
        self.coverage = WikiSlotHistoryCoverage.objects.create(entry_id=self.door, field="status", source_id=self.source,
            from_event_id=self.opening, through_event_id=self.departure, scope="all_producers",
            basis="world_authored_canon", source_edit=self.edit)

    def read(self, **position):
        return read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "status", source_edit=self.edit,
            **(position or {"occurrence_id": self.departure}))

    def next_source(self):
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)

    def test_early_saved_undated_door_proof_and_reopened_capture_after_order_correction(self):
        self.corpus()
        before = (WikiAssertion.objects.get(pk=self.closed).from_tick, WikiAssertion.objects.get(pk=self.closed).until_tick,
                  MutationReceipt.objects.filter(world_id=self.world).count())
        result, snapshot = self.read()
        self.assertEqual((result.state, json.loads(result.value_json)), ("value", {"value": "Open", "unit": None}))
        self.assertTrue({self.opening, str(self.order.pk), str(self.coverage.pk)} <= set(result.evidence))
        self.assertEqual(snapshot["query"], {"kind": "occurrence", "id": self.departure})
        self.assertTrue(all(row["tick"] is None for row in snapshot["events"]))
        self.assertEqual(self.read(), (result, snapshot))
        with transaction.atomic():
            self.assertEqual(self.read(), (result, snapshot))
        earlier, _ = self.read(tick=0)
        self.assertEqual(json.loads(earlier.value_json)["value"], "Closed")
        self.assertEqual((WikiAssertion.objects.get(pk=self.closed).from_tick, WikiAssertion.objects.get(pk=self.closed).until_tick,
                         MutationReceipt.objects.filter(world_id=self.world).count()), before)
        revision = WikiRuleRevision.objects.create(family=WikiRuleFamily.objects.create(entry_id=self.door),
            revision=1, source_edit=self.edit, definition={})
        saved = WikiRuleEvaluation.objects.create(revision=revision, subject_id=self.door, occurrence_id=self.departure,
            tick=None, source_edit=self.edit, result={"storage_test": True}, snapshots=[snapshot])
        self.next_source()
        WikiEventOrderEvidence.objects.create(wiki_id=self.world, order_id=self.order.order_id, before_id=self.departure,
            after_id=self.opening, source_id=self.source, basis="world_authored_canon", source_edit=self.edit,
            supersedes=self.order)
        current, _ = self.read()
        self.assertEqual((current.state, json.loads(current.value_json)["value"]), ("value", "Closed"))
        reopened = WikiRuleEvaluation.objects.get(pk=saved.pk)
        self.assertIsNone(reopened.tick)
        self.assertEqual(replay_temporal_slot(reopened.snapshots[0]), result)
        self.assertEqual(reopened.snapshots[0], snapshot)
        with self.assertRaises(CgsError) as rejected:
            read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "status",
                source_edit=self.edit - 1, occurrence_id=self.departure)
        self.assertEqual(rejected.exception.status_code, 409)

    def test_missing_coverage_retired_order_and_an_actual_cycle_have_distinct_results(self):
        self.corpus()
        self.next_source()
        WikiSlotHistoryCoverage.objects.create(coverage_id=self.coverage.coverage_id, entry_id=self.door, field="status",
            source_id=self.source, from_event_id=self.opening, through_event_id=self.departure, scope="all_producers",
            basis="world_authored_canon", source_edit=self.edit, active=False, supersedes=self.coverage)
        self.assertEqual(self.read()[0].state, "undetermined")
        self.assertEqual(json.loads(self.read(tick=0)[0].value_json)["value"], "Closed")
        self.next_source()
        retired = WikiEventOrderEvidence.objects.create(order_id=self.order.order_id, wiki_id=self.world,
            before_id=self.opening, after_id=self.departure, source_id=self.source, basis="world_authored_canon",
            source_edit=self.edit, active=False, supersedes=self.order)
        result, _ = self.read()
        self.assertEqual(result.state, "undetermined")
        self.assertEqual({json.loads(value)["value"] for value in result.possible_values}, {"Closed", "Open"})
        self.next_source()
        WikiEventOrderEvidence.objects.create(order_id=self.order.order_id, wiki_id=self.world,
            before_id=self.opening, after_id=self.departure, source_id=self.source, basis="world_authored_canon",
            source_edit=self.edit, active=True, supersedes=retired)
        opposite = WikiEventOrderEvidence.objects.create(wiki_id=self.world, before_id=self.departure, after_id=self.opening,
            source_id=self.source, basis="world_authored_canon", source_edit=self.edit)
        result, _ = self.read()
        self.assertEqual(result.state, "conflict")
        self.assertIn(str(opposite.pk), result.evidence)

    def test_possible_close_at_departure_and_no_automatic_predecessor_resurrection(self):
        self.corpus()
        self.next_source()
        WikiAssertionEventBoundary.objects.create(assertion=self.opened, event_id=self.closing, source_id=self.source,
            basis="world_authored_canon", source_edit=self.edit)
        self.assertEqual(self.read()[0].state, "undetermined")
        WikiEvent.objects.filter(pk__in=(self.closing, self.departure)).update(date_precision="exact", tick=7)
        self.next_source()
        result, old_snapshot = self.read()
        self.assertEqual(result.state, "absent")
        self.assertNotIn('"Closed"', result.possible_values)
        self.next_source()
        closed_again = WikiAssertion.objects.create(entry_id=self.door, field="status", value="Closed", from_tick=None,
            opened_by_id=self.closing)
        WikiAssertionAnchor.objects.create(assertion=closed_again, source_id=self.source, basis="world_authored_canon",
            persistence="standing", source_edit=self.edit)
        current, _ = self.read()
        self.assertEqual((current.state, json.loads(current.value_json)["value"]), ("value", "Closed"))
        self.assertEqual(replay_temporal_slot(old_snapshot).state, "absent")

    def test_author_authorization_and_snapshot_version_are_required(self):
        self.corpus()
        stranger = fixtures.provision("temporal-stranger")
        with self.assertRaises(CgsError) as denied:
            read_author_direct_temporal_slot(self.world, stranger.pk, self.door, "status", source_edit=self.edit,
                occurrence_id=self.departure)
        self.assertEqual(denied.exception.status_code, 404)
        for identity in (str(uuid4()), self.source):
            with self.assertRaises(CgsError) as missing:
                self.read(occurrence_id=identity)
            self.assertEqual(missing.exception.status_code, 404)
        _, snapshot = self.read()
        snapshot["graph"]["solver"] = "future-profile"
        with self.assertRaisesRegex(ValueError, "pinned reader"):
            replay_temporal_slot(snapshot)

    def test_proposed_metadata_is_visible_only_in_its_explicit_write_source(self):
        self.corpus()
        original, original_snapshot = self.read()
        WikiEventOrderEvidence.objects.create(wiki_id=self.world, order_id=self.order.order_id,
            before_id=self.departure, after_id=self.opening, source_id=self.source,
            basis="world_authored_canon", source_edit=self.edit + 1, supersedes=self.order)
        self.assertEqual(self.read()[0], original)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            candidate, captured = self.read()
            self.assertEqual(json.loads(candidate.value_json)["value"], "Closed")
            self.assertEqual(captured["source_edit"], self.edit + 1)
            self.assertEqual(captured["source_mode"], "candidate")
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(self.read()[0], original)
        with proposed_temporal_source(self.world, self.edit):
            with self.assertRaisesRegex(ValueError, "write transaction"):
                self.read()
        self.next_source()
        current, current_snapshot = self.read()
        self.assertEqual(current, candidate)
        self.assertEqual(current_snapshot["source_mode"], "canon")
        self.assertEqual(replay_temporal_slot(original_snapshot), original)

    def test_known_state_keeps_an_explicit_date_requirement_and_zero_is_an_exact_date(self):
        self.corpus()
        WikiEvent.objects.filter(pk=self.departure).update(requires_exact_date=True)
        result, captured = self.read()
        self.assertEqual(result.state, "value")
        self.assertEqual(captured["outstanding_requirements"], [{"code": "EXACT_DATE_REQUIRED", "event_id": self.departure}])
        self.next_source()
        WikiEvent.objects.filter(pk=self.departure).update(date_precision="exact", tick=7)
        self.assertEqual(self.read()[1]["outstanding_requirements"], [])
        self.assertEqual(replay_temporal_slot(captured), result)
        self.assertEqual(captured["outstanding_requirements"][0]["event_id"], self.departure)
        self.assertEqual(outstanding_exact_dates([{"id": "zero", "requires_exact_date": True,
            "date_precision": "exact", "tick": 0}]), [])
