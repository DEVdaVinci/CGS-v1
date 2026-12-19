from collections import Counter
from unittest.mock import patch
from uuid import uuid4
from django.db import transaction
from django.test import TransactionTestCase, override_settings
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_discovery as discovery_fixtures
from .models import (WikiAnalysisContext, WikiDiscoveryRun, WikiEntry, WikiEvent, WikiEventLink,
    WikiRuleCandidate, WikiRuleWork, WikiWorld, WorldAccess)
from .test_wiki_expressions import literal
from .wiki_discovery import _inspect, advance_discovery
from .wiki_work_budget import WorkBudget, work_budget


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DiscoveryWorkTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    declaration = discovery_fixtures.DiscoveryTests.declaration
    scope = discovery_fixtures.DiscoveryTests.scope

    def setup_scope(self, count=8):
        owner = self.entry("Rule", "requirement")
        rule = self.declaration(owner, "compliance", literal("boolean", value=True), {"subject": "character"})
        self.scope(rule, [])
        self.people = [str(row.pk) for row in WikiEntry.objects.bulk_create([
            WikiEntry(wiki_id=self.world, name=f"Person {i}", kind="person") for i in range(count)])]

    def queue(self, command):
        self.before, self.command, self.key = self.edit, command, uuid4()
        with override_settings(WIKI_INTERACTIVE_NODES=1, WIKI_WORK_NODES=18):
            response = self.post(command, key=self.key)
        self.assertEqual(response.status_code, 202, response.json())
        self.work = WikiRuleWork.objects.get(pk=response.json()["record_id"])
        self.receipt = response.json()["receipt_id"]

    def step(self):
        response = self.post(self.command, key=self.key, expected=self.before)
        if response.status_code in (200, 202):
            self.assertEqual(response.json()["receipt_id"], self.receipt)
        return response

    def finish(self):
        for _ in range(16):
            response = self.step()
            if response.status_code != 202:
                self.assertEqual(response.status_code, 200, response.json())
                return response.json()["record_id"]
        self.fail("Event binding checkpoints did not finish: " + str(response.json()))

    def partial_existing_event(self):
        event = WikiEvent.objects.create(wiki_id=self.world, name="Existing discovery", tick=0)
        WikiEventLink.objects.bulk_create([WikiEventLink(event=event, entry_id=person, role="performer") for person in self.people])
        wiki = WikiWorld.objects.get(pk=self.world)
        run = WikiDiscoveryRun.objects.create(event=event, source_edit=self.edit + 1, last_edit=self.edit + 1)
        budget = WorkBudget({"checks": 2, "nodes": 65536, "queries": 32768, "bytes": 16 * 1024 * 1024, "seconds": 30})
        with transaction.atomic(), work_budget(budget):
            advance_discovery(wiki, run, self.owner.pk)
            wiki.edit_counter += 1
            wiki.save(update_fields=["edit_counter"])
        self.edit += 1
        self.assertEqual((run.checked, run.complete), (2, False))
        return event, run

    def test_interrupted_event_keeps_each_completed_binding_private_and_does_not_repeat_it(self):
        self.setup_scope()
        self.queue({"op": "record_event", "name": "Bounded event", "tick": 0, "performer_ids": self.people})
        calls = []
        def inspect(*args, **kwargs):
            row = _inspect(*args, **kwargs)
            calls.append(args[4]["subject"]["id"])
            return row
        with patch("cgs.worlds.wiki_discovery._inspect", side_effect=inspect):
            pending = self.step()
            self.assertEqual(pending.status_code, 202, pending.json())
            self.assertGreater(pending.json()["pending"]["checks"], 0)
            self.assertEqual(pending.json()["pending"]["processed"], 0)
            self.assertFalse(WikiEvent.objects.exists())
            self.assertFalse(WikiRuleCandidate.objects.exists())
            event_id = self.finish()
        self.assertEqual(Counter(calls), Counter(self.people))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.before + 1)
        run = WikiDiscoveryRun.objects.get(event_id=event_id)
        self.assertEqual((run.checked, run.complete, run.candidates.count()), (8, True, 8))
        self.assertEqual(WikiAnalysisContext.objects.get(wiki_id=self.world, consumer="event", identity=event_id).evaluation_id, run.pk)
        with transaction.atomic():
            full = WikiDiscoveryRun.objects.create(event_id=event_id, source_edit=run.source_edit, last_edit=run.last_edit)
            advance_discovery(WikiWorld.objects.get(pk=self.world), full, self.owner.pk)
            self.assertEqual(set(full.candidates.values_list("fingerprint", flat=True)), set(run.candidates.values_list("fingerprint", flat=True)))
            transaction.set_rollback(True)

    def test_queued_departure_stays_private_until_the_saved_assignment_is_checked(self):
        from .wiki_discovery import describe_event_discovery
        self.setup_scope()
        event_id = self.apply({"op": "record_event", "name": "Departure", "tick": 0,
            "performer_ids": self.people[:1]})
        event = WikiEvent.objects.get(pk=event_id)
        proposal = describe_event_discovery(event)["candidates"][0]
        self.apply({"op": "review_rule_candidate", "candidate_id": proposal["id"], "decision": "accept"})
        before = describe_event_discovery(event)
        self.queue({"op": "edit_event", "name": "Departure", "event_id": event_id,
            "performer_ids": self.people[1:]})
        self.assertEqual(self.step().status_code, 202)
        self.assertEqual(describe_event_discovery(event), before)
        self.finish()
        after = describe_event_discovery(event)
        self.assertTrue(after["run"]["complete"])
        self.assertEqual(after["run"]["checked"], len(self.people))
        self.assertEqual(after["associations"], before["associations"])
        self.assertEqual(after["reviews"], before["reviews"])
        self.assertCountEqual([(row["bindings"]["subject"]["id"], row["action"]) for row in after["candidates"]],
            [(self.people[0], "remove"), *((person, "correct") for person in self.people[1:])])

    def test_explicit_continuation_preserves_the_run_and_prior_candidate_ids(self):
        self.setup_scope()
        event, run = self.partial_existing_event()
        old = set(run.candidates.values_list("pk", flat=True))
        self.queue({"op": "continue_rule_discovery", "run_id": str(run.pk)})
        self.assertEqual(self.step().status_code, 202)
        run.refresh_from_db()
        self.assertEqual((run.checked, set(run.candidates.values_list("pk", flat=True))), (2, old))
        with patch("cgs.worlds.wiki_pending_saves.publish_pending_save", side_effect=RuntimeError("interrupted publication")):
            with self.assertRaises(RuntimeError):
                self.finish()
        with patch("cgs.worlds.wiki_discovery._inspect", side_effect=AssertionError("Publication must not evaluate a completed tranche")):
            replay = self.step()
        self.assertEqual(replay.status_code, 200, replay.json())
        self.assertEqual(replay.json()["record_id"], str(run.pk))
        run.refresh_from_db()
        self.assertEqual((run.checked, run.complete, run.candidates.count()), (8, True, 8))
        self.assertTrue(old <= set(run.candidates.values_list("pk", flat=True)))
        self.assertEqual(WikiDiscoveryRun.objects.filter(event=event).count(), 1)

    def test_explicit_restart_publishes_a_new_run_and_keeps_old_evidence(self):
        self.setup_scope()
        event, old = self.partial_existing_event()
        old_ids = set(old.candidates.values_list("pk", flat=True))
        self.queue({"op": "restart_rule_discovery", "event_id": str(event.pk)})
        self.assertEqual(self.step().status_code, 202)
        self.assertEqual(WikiDiscoveryRun.objects.filter(event=event).count(), 1)
        new_id = self.finish()
        self.assertNotEqual(new_id, str(old.pk))
        new = WikiDiscoveryRun.objects.get(pk=new_id)
        self.assertEqual((new.checked, new.complete, new.candidates.count()), (8, True, 8))
        old.refresh_from_db()
        self.assertEqual((old.checked, set(old.candidates.values_list("pk", flat=True))), (2, old_ids))

    def test_revoked_and_stale_work_cannot_publish_private_bindings(self):
        self.setup_scope()
        self.queue({"op": "record_event", "name": "Private event", "tick": 0, "performer_ids": self.people})
        self.assertEqual(self.step().status_code, 202)
        self.work.refresh_from_db(); cursor = self.work.cursor
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.step().status_code, 404)
        self.work.refresh_from_db(); self.assertEqual(self.work.cursor, cursor)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        self.entry("An intervening source", "source")
        self.assertEqual(self.step().status_code, 409)
        self.assertFalse(WikiEvent.objects.exists())
        self.assertFalse(WikiRuleCandidate.objects.exists())

    def test_final_rejection_rolls_back_the_existing_run_update_and_new_candidates(self):
        self.setup_scope()
        event, run = self.partial_existing_event()
        old_cursor = run.cursor
        old_ids = set(run.candidates.values_list("pk", flat=True))
        self.queue({"op": "continue_rule_discovery", "run_id": str(run.pk)})
        with patch("cgs.worlds.wiki_writes.finish_candidate", side_effect=CgsError(422, "CONFLICT", "Final conflict")):
            for _ in range(16):
                response = self.step()
                if response.status_code != 202:
                    break
        self.assertEqual(response.status_code, 422, response.json())
        run.refresh_from_db()
        self.assertEqual((run.cursor, run.checked, run.complete), (old_cursor, 2, False))
        self.assertEqual(set(run.candidates.values_list("pk", flat=True)), old_ids)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.before)
