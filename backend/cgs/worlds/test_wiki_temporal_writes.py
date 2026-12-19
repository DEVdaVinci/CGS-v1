import json

from django.db import transaction
from django.test import TransactionTestCase, override_settings

from cgs.api import CgsError
from . import test_wiki as fixtures
from .models import (MutationReceipt, WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary,
                     WikiEvent, WikiEventOrderEvidence, WikiSlotHistoryCoverage, WikiWorld)
from .wiki_temporal_reads import read_author_direct_temporal_slot
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import record_canonical_history, write_event_order, write_history_coverage


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalCandidateWriteTests(TransactionTestCase):
    # Exercise typed candidate helpers under a transaction. Public dispatch,
    # full validation/publication and receipt integration remain separate checks.
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article

    def corpus(self):
        door = self.entry("Door")
        source = self.entry("Canonical maintenance account", "source")
        old = self.fact(door, "status", "Closed")
        opening, departure = [self.apply({"op": "record_event", "name": name, "date_precision": "unknown", "tick": None})
                              for name in ("Opening", "Departure")]
        wiki = WikiWorld.objects.get(pk=self.world)
        basis = {"basis": "world_authored_canon", "source_id": source}
        change = {**basis, "event_id": opening, "entry_id": door, "field": "status", "value": "Open",
            "intent": "canonical_history", "declaration": "value", "persistence": "standing", "end_assertion_id": old}
        return wiki, basis, change, departure

    def test_typed_candidate_helpers_read_proposed_source_then_publish_same_state(self):
        wiki, basis, change, departure = self.corpus()
        before = WikiAssertion.objects.filter(pk=change["end_assertion_id"]).values().get()
        receipts = MutationReceipt.objects.filter(world_id=self.world).count()
        with transaction.atomic(), proposed_temporal_source(self.world, wiki.edit_counter):
            identity, affected = record_canonical_history(wiki, change)
            self.assertEqual(affected, {(WikiAssertion.objects.get(pk=identity).entry_id, "status")})
            write_event_order(wiki, {**basis, "before_id": change["event_id"], "after_id": departure})
            write_history_coverage(wiki, {**basis, "entry_id": change["entry_id"], "field": "status",
                "scope": "all_producers", "selection": "slot", "from": {"kind": "event", "event_id": change["event_id"]},
                "through": {"kind": "event", "event_id": departure}})
            candidate, captured = read_author_direct_temporal_slot(self.world, self.owner.pk, change["entry_id"], "status",
                source_edit=wiki.edit_counter, occurrence_id=departure)
            self.assertEqual((candidate.state, json.loads(candidate.value_json)["value"]), ("value", "Open"))
            self.assertEqual(captured["source_edit"], wiki.edit_counter + 1)
            wiki.edit_counter += 1
            wiki.save(update_fields=["edit_counter"])
        result, _ = read_author_direct_temporal_slot(self.world, self.owner.pk, change["entry_id"], "status",
            source_edit=wiki.edit_counter, occurrence_id=departure)
        self.assertEqual(result, candidate)
        self.assertIsNone(WikiAssertion.objects.get(pk=identity).from_tick)
        self.assertEqual(WikiAssertion.objects.filter(pk=change["end_assertion_id"]).values().get(), before)
        self.assertEqual(MutationReceipt.objects.filter(world_id=self.world).count(), receipts)

    def test_invalid_basis_slot_and_duplicate_end_do_not_change_candidate_rows(self):
        wiki, basis, change, departure = self.corpus()
        before = (WikiAssertion.objects.count(), WikiAssertionAnchor.objects.count(), WikiAssertionEventBoundary.objects.count())
        invalid = [{"intent": "apply_change"}, {"basis": "editor_can_edit"}, {"declaration": "end", "value": "Wrong predecessor value"},
                   {"entry_id": basis["source_id"]}]
        for data in invalid:
            with self.assertRaises(CgsError), transaction.atomic():
                record_canonical_history(wiki, {**change, **data})
            self.assertEqual((WikiAssertion.objects.count(), WikiAssertionAnchor.objects.count(), WikiAssertionEventBoundary.objects.count()), before)
        with transaction.atomic():
            record_canonical_history(wiki, change)
            with self.assertRaises(CgsError) as conflict:
                record_canonical_history(wiki, {**change, "event_id": departure})
            self.assertEqual(conflict.exception.envelope["field_errors"][0]["code"], "PREDECESSOR_ALREADY_ENDED")
        self.assertEqual(WikiAssertionEventBoundary.objects.count(), 1)

    def test_finite_expiry_requires_explicit_same_boundary_and_never_silently_caps_or_replaces_it(self):
        wiki, basis, change, departure = self.corpus()
        WikiAssertion.objects.filter(pk=change["end_assertion_id"]).update(until_tick=10)
        with self.assertRaises(CgsError) as ambiguous, transaction.atomic():
            record_canonical_history(wiki, change)
        self.assertEqual(ambiguous.exception.envelope["field_errors"][0]["code"], "FINITE_END_RELATION_REQUIRED")
        with transaction.atomic(), proposed_temporal_source(self.world, wiki.edit_counter):
            record_canonical_history(wiki, {**change, "end_relation": "same_boundary"})
            write_event_order(wiki, {**basis, "before_id": change["event_id"], "after_id": departure})
            write_history_coverage(wiki, {**basis, "entry_id": change["entry_id"], "field": "status",
                "scope": "all_producers", "from": {"kind": "event", "event_id": change["event_id"]},
                "through": {"kind": "event", "event_id": departure}})
            result, snapshot = read_author_direct_temporal_slot(self.world, self.owner.pk, change["entry_id"], "status",
                source_edit=wiki.edit_counter, occurrence_id=departure)
            self.assertEqual((result.state, json.loads(result.value_json)["value"]), ("value", "Open"))
            # The explicitly identified same boundary entails O=10 without
            # replacing its unknown editorial precision or choosing a witness.
            for tick in (8, 12):
                WikiEvent.objects.filter(pk=change["event_id"]).update(date_precision="exact", tick=tick)
                conflict, _ = read_author_direct_temporal_slot(self.world, self.owner.pk, change["entry_id"], "status",
                    source_edit=wiki.edit_counter, occurrence_id=departure)
                self.assertEqual(conflict.state, "conflict")
            self.assertEqual(WikiAssertion.objects.get(pk=change["end_assertion_id"]).until_tick, 10)
            self.assertEqual(snapshot["events"][0]["date_precision"], "unknown")

    def test_existing_dated_change_retains_scheduled_expiry_and_future_producer(self):
        for with_future in (False, True):
            door = self.entry("Dated door " + str(with_future))
            closed = self.fact(door, "status", "Closed", until_tick=10)
            future = self.fact(door, "status", "Locked", start=9) if with_future else None
            self.apply({"op": "record_event", "name": "Dated opening", "tick": 8,
                "changes": [{"entry_id": door, "field": "status", "value": "Open"}]})
            opened = WikiAssertion.objects.get(entry_id=door, value="Open")
            self.assertEqual(opened.until_tick, 9 if with_future else 10)
            self.assertEqual(WikiAssertion.objects.get(pk=closed).until_tick, 8)
            if future:
                self.assertEqual(WikiAssertion.objects.get(pk=future).from_tick, 9)
            for tick, expected in ((7, "Closed"), (8, "Open"), (9, "Locked" if with_future else "Open"),
                                   (10, "Locked" if with_future else None)):
                values = self.article(door, tick)["values"]
                value = next(row for row in values if row["field"] == "status")
                self.assertEqual(value.get("value"), expected)

    def test_independent_canonical_declarations_keep_conflicting_evidence_instead_of_selecting_one(self):
        wiki, basis, change, departure = self.corpus()
        with transaction.atomic(), proposed_temporal_source(self.world, wiki.edit_counter):
            record_canonical_history(wiki, change)
            record_canonical_history(wiki, {**change, "value": "Locked", "end_assertion_id": None})
            write_event_order(wiki, {**basis, "before_id": change["event_id"], "after_id": departure})
            write_history_coverage(wiki, {**basis, "entry_id": change["entry_id"], "field": "status",
                "scope": "all_producers", "from": {"kind": "event", "event_id": change["event_id"]},
                "through": {"kind": "event", "event_id": departure}})
            result, _ = read_author_direct_temporal_slot(self.world, self.owner.pk, change["entry_id"], "status",
                source_edit=wiki.edit_counter, occurrence_id=departure)
            self.assertEqual(result.state, "conflict")

    def test_one_member_and_whole_collection_are_separate_authored_declarations(self):
        holder = self.entry("Mira", "person")
        peer = self.entry("Peer", "person")
        source = self.entry("Complete relationship account", "source")
        wiki = WikiWorld.objects.get(pk=self.world)
        base = {"entry_id": holder, "field": "sibling", "basis": "world_authored_canon", "source_id": source,
                "scope": "all_producers", "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 7}}
        with transaction.atomic():
            collection, _ = write_history_coverage(wiki, {**base, "selection": "collection"})
            member, _ = write_history_coverage(wiki, {**base, "selection": "slot", "member_value": peer})
        self.assertNotEqual(collection, member)
        self.assertIsNone(WikiSlotHistoryCoverage.objects.get(pk=collection).member_value)
        self.assertEqual(WikiSlotHistoryCoverage.objects.get(pk=member).member_value, peer)
        for changed in ({"selection": "collection", "member_value": peer}, {"selection": "slot"},
                        {"selection": "collection", "field": "status"}, {"selection": "collection", "scope": "database_scan"}):
            with self.assertRaises(CgsError), transaction.atomic():
                write_history_coverage(wiki, {**base, **changed})
        self.assertEqual(WikiSlotHistoryCoverage.objects.count(), 2)
