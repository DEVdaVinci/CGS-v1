from contextlib import contextmanager
import json
import os
from secrets import token_hex
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_expressions as temporal
from .models import MutationReceipt, WikiAppliedTransitionEnd, WikiAssertion, WikiAssertionEventBoundary, WikiEvent, WikiFinding, WikiRuleEvaluation, WikiRuleWork, WikiWorld
from .wiki_temporal_reads import read_author_direct_temporal_slot, replay_temporal_slot
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalAuthoringTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article

    def corpus(self):
        self.door = self.entry("Door")
        self.source = self.entry("Canonical maintenance account", "source")
        self.closed = self.fact(self.door, "status", "Closed")
        self.opening, self.departure = [self.apply({"op": "record_event", "name": name,
            "date_precision": "unknown", "tick": None}) for name in ("Opening", "Departure")]
        self.basis = {"basis": "world_authored_canon", "source_id": self.source}
        return {**self.basis, "op": "record_canonical_history", "intent": "canonical_history",
            "event_id": self.opening, "entry_id": self.door, "field": "status", "value": "Open",
            "declaration": "value", "persistence": "standing", "end_assertion_id": self.closed}

    @contextmanager
    def runtime(self):
        original = dict(connection.settings_dict)
        suffix = uuid4().hex[:16]
        retired, compatible = "w2_old_" + suffix, "w2_current_" + suffix
        passwords = {retired: token_hex(24), compatible: token_hex(24)}
        def connect(role, password):
            return psycopg.connect(host=original["HOST"], port=original["PORT"] or 5432,
                dbname=original["NAME"], user=role, password=password, autocommit=True, connect_timeout=5)
        admin, previous = connect(original["USER"], original["PASSWORD"]), None
        created = []
        try:
            for role in (retired, compatible):
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(
                    sql.Identifier(role), sql.Literal(passwords[role])))
                created.append(role)
            admin.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(compatible)))
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(compatible)))
            admin.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(sql.Identifier(compatible)))
            previous = connect(retired, passwords[retired])
            connection.close()
            connection.settings_dict.update(USER=compatible, PASSWORD=passwords[compatible])
            with override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=True, WIKI_COMPATIBLE_RUNTIME_ROLE=compatible,
                                   WIKI_RETIRED_RUNTIME_ROLES=(retired,)), patch.dict(os.environ, {
                    "CGS_SYMBOLIC_HISTORY_WRITES": "1", "CGS_COMPATIBLE_RUNTIME_ROLE": compatible,
                    "CGS_RETIRED_RUNTIME_ROLES": retired}):
                yield admin, previous, retired
        finally:
            connection.close()
            connection.settings_dict.update(original)
            if previous:
                previous.close()
            for role in reversed(created):
                admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
            admin.close()

    def test_default_off_and_live_old_session_block_the_real_writer_before_native_history_saves(self):
        command = self.corpus()
        before = WikiAssertion.objects.filter(pk=self.closed).values().get()
        count = WikiAssertion.objects.count()
        blocked = self.post(command)
        self.assertEqual((blocked.status_code, blocked.json()["code"]), (503, "HISTORY_AUTHORING_UNAVAILABLE"))
        with self.runtime() as (admin, previous, retired):
            blocked = self.post(command)
            self.assertEqual((blocked.status_code, blocked.json()["code"]), (503, "HISTORY_RUNTIME_NOT_FENCED"))
            self.assertEqual(WikiAssertion.objects.count(), count)
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
            proof = retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.assertEqual(proof["terminated_sessions"], 1)
            with self.assertRaises(psycopg.OperationalError):
                previous.execute("SELECT 1")
            opened = self.apply(command)
            self.apply({**self.basis, "op": "record_event_order", "before_id": self.opening, "after_id": self.departure})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "event", "event_id": self.departure}})
            state, capture = read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "status",
                source_edit=self.edit, occurrence_id=self.departure)
            self.assertEqual((state.state, json.loads(state.value_json)["value"]), ("value", "Open"))
            self.assertEqual(capture["source_edit"], self.edit)
            self.assertIsNone(WikiAssertion.objects.get(pk=opened).from_tick)
            self.assertIsNone(WikiEvent.objects.get(pk=self.opening).tick)
            self.assertEqual(WikiAssertion.objects.filter(pk=self.closed).values().get(), before)

    def test_real_children_publish_the_same_guarded_history_candidate_once(self):
        command = self.corpus()
        request = temporal.TemporalExpressionTests.request(self)
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": request["definition"]["definition"], "policy": "flag"})
        originals = [self.apply({"op": "record_rule_evaluation", "revision_id": revision,
            "subject_id": self.door, "occurrence_id": self.departure,
            "bindings": request["bindings"], "policy": "flag"}) for _ in range(3)]
        self.inline_work_adapter.stop()
        before = WikiAssertion.objects.count()
        key, original_head = uuid4(), self.edit
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=1):
                pending = self.post(command, key=key)
                self.assertEqual(pending.status_code, 202, pending.json())
                work = WikiRuleWork.objects.get(pk=pending.json()["record_id"])
                self.assertEqual(WikiAssertion.objects.count(), before)
                for _ in range(16):
                    response = self.post(command, key=key, expected=original_head)
                    if response.status_code == 200:
                        break
                    self.assertEqual(response.status_code, 202, response.json())
                    self.assertEqual(WikiAssertion.objects.count(), before)
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, original_head)
                else:
                    self.fail("The guarded native history publication did not finish.")
            opened = WikiAssertion.objects.get(pk=response.json()["record_id"])
            self.assertIsNone(opened.from_tick)
            self.assertEqual(WikiAssertion.objects.count(), before + 1)
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, original_head + 1)
            self.assertEqual(WikiRuleEvaluation.objects.filter(pk__in=originals).count(), 3)
            self.assertEqual(WikiRuleEvaluation.objects.filter(source_edit=original_head + 1).count(), 3)
            self.assertEqual(self.post(command, key=key, expected=original_head).json(), response.json())
            work.refresh_from_db()
            self.assertEqual(work.state, "complete")
            attempts = list(work.process_attempts.all())
            self.assertGreaterEqual(len(attempts), 2)
            for attempt in attempts:
                self.assertNotEqual(attempt.pid, os.getpid())
                self.assertEqual(attempt.return_code, 0)
                self.assertGreater(attempt.peak_memory_bytes, 0)
                self.assertLess(attempt.peak_memory_bytes, attempt.profile["memory_bytes"])

    def test_ordinary_value_correction_preserves_a_symbolic_start_and_refreshes_its_scope(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            opened = self.apply(command)
            self.apply({"op": "correct_fact", "assertion_id": opened, "value": "Locked"})
            fact = WikiAssertion.objects.get(pk=opened)
            self.assertEqual(fact.value, "Locked")
            self.assertEqual(str(fact.opened_by_id), self.opening)
            self.assertIsNone(fact.from_tick)

    def test_dated_applied_change_uses_the_independent_temporal_predecessor(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply(command)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            self.apply({"op": "record_event", "name": "Locking", "tick": 5,
                "changes": [{"entry_id": self.door, "field": "status", "value": "Locked"}]})
            state, _ = read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "status", source_edit=self.edit, tick=5)
            self.assertEqual((state.state, json.loads(state.value_json)["value"] if state.value_json else None), ("value", "Locked"))

    def test_flagged_global_conflict_keeps_every_identity_in_a_bounded_diagnostic(self):
        self.door = self.entry("Door")
        self.source = self.entry("Independent canonical account", "source")
        closed = self.apply({"op": "record_fact", "entry_id": self.door, "field": "status", "value": "Closed",
            "from_tick": 0, "until_tick": 10})
        opening = self.apply({"op": "record_event", "name": "Opening", "tick": 2})
        later = self.apply({"op": "record_event", "name": "Locking", "tick": 8})
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            base = {"op": "record_canonical_history", "intent": "canonical_history", "basis": "world_authored_canon",
                "source_id": self.source, "entry_id": self.door, "field": "status", "declaration": "value", "persistence": "standing"}
            opened = self.apply({**base, "event_id": opening, "value": "Open", "end_assertion_id": closed, "end_relation": "same_boundary"})
            locked = self.apply({**base, "event_id": later, "value": "Locked"})
            finding = WikiFinding.objects.get(entry_id=self.door, resolved_at_edit__isnull=True, details__state="conflicting_temporal_evidence")
            self.assertLessEqual(len(finding.key), 100)
            self.assertEqual(set(finding.record_ids), {closed, opened, locked})

    def test_unknown_future_producer_caps_the_applied_value_and_old_capture_reopens_after_correction(self):
        schema_settings = dict(connection.settings_dict)
        self.assertTrue(schema_settings["NAME"].startswith("test"))
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply(command)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            future = self.apply({"op": "record_event", "name": "Future closing", "date_precision": "bounded", "tick": None,
                "start_tick": 8, "end_tick": 10})
            self.apply({**command, "event_id": future, "value": "Closed", "end_assertion_id": None})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 12}})
            applied = self.apply({"op": "record_event", "name": "Locking", "tick": 5,
                "changes": [{"entry_id": self.door, "field": "status", "value": "Locked"}]})
            derived = WikiAppliedTransitionEnd.objects.get(applied_event_id=applied)
            before_capture = json.loads(json.dumps(derived.capture))
            self.assertEqual(str(derived.boundary_event_id), future)
            self.assertIsNone(derived.assertion.until_tick)
            def at(tick):
                return read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "status", source_edit=self.edit, tick=tick)
            before, saved = at(7)
            self.assertEqual((before.state, json.loads(before.value_json)["value"]), ("value", "Locked"))
            self.assertEqual(at(9)[0].state, "undetermined")
            self.assertEqual(json.loads(at(11)[0].value_json)["value"], "Closed")
            self.assertIsNone(WikiEvent.objects.get(pk=future).tick)
            article = self.article(self.door, 7)
            displayed = next(row for row in article["assertions"] if row["id"] == str(derived.assertion_id))
            self.assertEqual(displayed["effective_interval"]["end"], {"kind": "occurrence", "id": future, "name": "Future closing"})
            self.assertNotIn("history_declaration", displayed)
            # Compatible application rollback keeps schema and the reader,
            # turns off new authoring, and preserves already captured data.
            from django.db.migrations.executor import MigrationExecutor
            from django.db.migrations.recorder import MigrationRecorder
            with override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False):
                self.assertEqual(at(7)[0], before)
                self.assertEqual(self.article(self.door, 7)["assertions"], article["assertions"])
                blocked = self.post(command)
                self.assertEqual((blocked.status_code, blocked.json()["code"]), (503, "HISTORY_AUTHORING_UNAVAILABLE"))
                runtime_settings = dict(connection.settings_dict)
                connection.close()
                connection.settings_dict.update(schema_settings)
                latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
                try:
                    with self.assertRaisesRegex(RuntimeError, "destructive downgrade is blocked"):
                        MigrationExecutor(connection).migrate([("worlds", "0063_temporal_assessment_knowledge")])
                    self.assertTrue(MigrationRecorder(connection).migration_qs.filter(app="worlds", name="0064_applied_transition_ends").exists())
                finally:
                    try:
                        MigrationExecutor(connection).migrate(latest)
                    finally:
                        connection.close()
                        connection.settings_dict.update(runtime_settings)
                admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(runtime_settings["USER"])))
                admin.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(sql.Identifier(runtime_settings["USER"])))
            self.assertEqual(at(7)[0], before)
            actor = self.entry("Observer", "person")
            self.apply({"op": "set_discovery", "observer_id": actor, "entry_id": self.door, "learned_at": 0, "source": ""})
            unknown = self.article(self.door, 10, actor)
            self.assertEqual(unknown["observations"], [])
            self.apply({"op": "edit_event", "event_id": future, "name": "Future closing", "source": "Private revised account"})
            self.assertEqual(self.article(self.door, 10, actor), unknown)
            self.apply({"op": "record_observation", "observer_id": actor, "source_kind": "assertion",
                "source_id": str(derived.assertion_id), "about_tick": 7, "learned_at": 10})
            permitted = self.article(self.door, 10, actor)
            self.assertEqual(permitted["observations"][0]["value"], "Locked")
            self.assertNotEqual(permitted, unknown)
            self.apply({"op": "edit_event", "event_id": future, "name": "Future closing", "date_precision": "exact", "tick": 7,
                "start_tick": None, "end_tick": None})
            self.assertEqual(json.loads(at(7)[0].value_json)["value"], "Closed")
            self.assertEqual(self.article(self.door, 10, actor), permitted)
            self.assertEqual(replay_temporal_slot(saved), before)
            derived.refresh_from_db()
            self.assertEqual(derived.capture, before_capture)

    def test_independent_actual_end_requires_review_and_is_not_transferred_to_a_successor(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            opened = self.apply(command)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            ending = self.apply({"op": "record_event", "name": "Declared ending", "tick": 8})
            boundary = self.apply({**command, "declaration": "end", "event_id": ending,
                "end_assertion_id": opened})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            change = {"op": "record_event", "name": "Locking", "tick": 5,
                "changes": [{"entry_id": self.door, "field": "status", "value": "Locked"}]}
            before = (self.edit, WikiEvent.objects.count(), WikiAssertion.objects.count())
            response = self.post(change)
            self.assertEqual((response.status_code, response.json()["code"]), (422, "HISTORY_END_REVIEW_REQUIRED"))
            self.assertEqual(response.json()["field_errors"][0]["related_record"]["id"], boundary)
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, WikiEvent.objects.count(), WikiAssertion.objects.count()))
            self.apply({**self.basis, "op": "correct_event_boundary", "intent": "canonical_history",
                "revision_id": boundary, "event_id": ending, "active": False})
            applied = self.apply(change)
            locked = WikiAssertion.objects.get(opened_by_id=applied)
            self.assertIsNone(locked.until_tick)
            self.assertFalse(WikiAppliedTransitionEnd.objects.filter(assertion=locked).exists())
            self.assertEqual(str(WikiAssertionEventBoundary.objects.get(pk=boundary).event_id), ending)

    def test_finite_expiry_and_symbolic_next_producer_are_independent_caps(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            self.apply({**command, "declaration": "end", "value": "Closed"})
            self.fact(self.door, "status", "Open", start=2, until_tick=7)
            future = self.apply({"op": "record_event", "name": "Future closing", "date_precision": "bounded",
                "tick": None, "start_tick": 8, "end_tick": 10})
            self.apply({**command, "event_id": future, "value": "Closed", "end_assertion_id": None})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "tick", "tick": 2}, "through": {"kind": "tick", "tick": 12}})
            applied = self.apply({"op": "record_event", "name": "Locking", "tick": 5,
                "changes": [{"entry_id": self.door, "field": "status", "value": "Locked"}]})
            derived = WikiAppliedTransitionEnd.objects.get(applied_event_id=applied)
            self.assertEqual(derived.assertion.until_tick, 7)
            def at(tick):
                return read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "status", source_edit=self.edit, tick=tick)[0]
            self.assertEqual(json.loads(at(6).value_json)["value"], "Locked")
            self.assertEqual(at(7).state, "absent")
            shown = next(row for row in self.article(self.door, 6)["assertions"] if row["id"] == str(derived.assertion_id))
            self.assertEqual(shown["effective_interval"]["end"], {"kind": "earlier_of", "bounds": [
                {"kind": "tick", "tick": 7}, {"kind": "occurrence", "id": future, "name": "Future closing"}]})
            self.apply({"op": "correct_fact", "assertion_id": str(derived.assertion_id), "value": "Barred"})
            self.assertEqual(json.loads(at(6).value_json)["value"], "Barred")
            self.assertEqual(at(7).state, "absent")

    def test_ambiguous_first_future_blocks_a_split_until_an_explicit_order_is_saved(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply(command)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            future = []
            for name in ("One closing", "Another closing"):
                occurrence = self.apply({"op": "record_event", "name": name, "date_precision": "bounded",
                    "tick": None, "start_tick": 8, "end_tick": 10})
                future.append(occurrence)
                self.apply({**command, "event_id": occurrence, "value": "Closed", "end_assertion_id": None})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 12}})
            change = {"op": "record_event", "name": "Locking", "tick": 5,
                "changes": [{"entry_id": self.door, "field": "status", "value": "Locked"}]}
            before = WikiAssertion.objects.count(), WikiEvent.objects.count(), self.edit
            response = self.post(change)
            self.assertEqual((response.status_code, response.json()["code"]), (422, "TRANSITION_END_UNRESOLVED"))
            self.assertEqual(before, (WikiAssertion.objects.count(), WikiEvent.objects.count(), WikiWorld.objects.get(pk=self.world).edit_counter))
            order = self.apply({**self.basis, "op": "record_event_order", "before_id": future[0], "after_id": future[1]})
            applied = self.apply(change)
            derived = WikiAppliedTransitionEnd.objects.get(applied_event_id=applied)
            saved = json.loads(json.dumps(derived.capture))
            self.assertEqual(str(derived.boundary_event_id), future[0])
            self.apply({**self.basis, "op": "record_event_order", "before_id": future[0], "after_id": future[1],
                "revision_id": order, "active": False})
            shown = next(row for row in self.article(self.door, 7)["assertions"] if row["id"] == str(derived.assertion_id))
            self.assertEqual(shown["effective_interval"]["end"]["kind"], "unresolved")
            derived.refresh_from_db()
            self.assertEqual(derived.capture, saved)

    def test_real_queued_applied_change_publishes_its_derived_boundary_only_with_canon(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            opened = self.apply(command)
            for occurrence, tick, name in ((self.opening, 2, "Opening"), (self.departure, 7, "Departure")):
                self.apply({"op": "edit_event", "event_id": occurrence, "name": name, "date_precision": "exact", "tick": tick})
            future = self.apply({"op": "record_event", "name": "Future closing", "date_precision": "bounded",
                "tick": None, "start_tick": 8, "end_tick": 10})
            self.apply({**command, "event_id": future, "value": "Closed", "end_assertion_id": None})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 12}})
            request = temporal.TemporalExpressionTests.request(self)
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                "definition": request["definition"]["definition"], "policy": "flag"})
            checks = [self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door,
                "occurrence_id": self.departure, "bindings": request["bindings"], "policy": "flag"}) for _ in range(3)]
            self.inline_work_adapter.stop()
            change = {"op": "record_event", "name": "Locking", "tick": 5,
                "changes": [{"entry_id": self.door, "field": "status", "value": "Locked"}]}
            before, key = self.edit, uuid4()
            with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=1):
                response = self.post(change, key=key, expected=before)
                self.assertEqual(response.status_code, 202, response.json())
                for _ in range(24):
                    self.assertFalse(WikiAppliedTransitionEnd.objects.exists())
                    self.assertIsNone(WikiAssertion.objects.get(pk=opened).until_tick)
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
                    response = self.post(change, key=key, expected=before)
                    if response.status_code == 200:
                        break
                    self.assertEqual(response.status_code, 202, response.json())
                else:
                    self.fail("The derived-boundary publication did not finish.")
            derived = WikiAppliedTransitionEnd.objects.get(applied_event_id=response.json()["record_id"])
            self.assertEqual(str(derived.boundary_event_id), future)
            self.assertEqual(derived.capture["inputs"]["source_edit"], before + 1)
            self.assertEqual(WikiRuleEvaluation.objects.filter(pk__in=checks).count(), 3)
            self.assertEqual(WikiRuleEvaluation.objects.filter(source_edit=before + 1).count(), 3)
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before + 1)
            self.assertEqual(self.post(change, key=key, expected=before).json(), response.json())
            self.assertEqual(WikiAppliedTransitionEnd.objects.count(), 1)
            state, _ = read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "status", source_edit=self.edit + 1, tick=7)
            self.assertEqual(json.loads(state.value_json)["value"], "Locked")

    def test_mixed_lifespan_conflict_preserves_scope_in_both_entry_orders(self):
        source = self.entry("Chronicle", "source")
        event = self.apply({"op": "record_event", "name": "Ceremony", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 6})
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            for reverse, death, policy in ((False, 21, "strict"), (False, 10, "strict"), (True, 10, "flag")):
                with self.subTest(reverse=reverse, death=death, policy=policy):
                    person = self.entry("Archivist " + str(self.edit), "person")
                    birth = {"op": "record_fact", "entry_id": person, "field": "birth_tick", "from_tick": 0, "value": 20}
                    ending = {"op": "record_canonical_history", "intent": "canonical_history", "basis": "world_authored_canon",
                        "event_id": event, "entry_id": person, "source_id": source, "field": "death_tick", "value": death,
                        "persistence": "standing", "declaration": "value"}
                    first, second = (ending, birth) if reverse else (birth, ending)
                    initial = self.apply(first)
                    self.apply({"op": "set_rule_policy", "policy": policy})
                    head = self.edit
                    result = self.post(second)
                    if death == 10 and policy == "strict":
                        self.assertEqual(result.status_code, 422, result.json())
                        self.assertEqual(result.json()["field_errors"][0]["code"], "NEW_CONSISTENCY_CONFLICT")
                        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                        self.assertEqual(WikiAssertion.objects.filter(entry_id=person).count(), 1)
                    else:
                        self.assertEqual(result.status_code, 200, result.json())
                        self.edit = result.json()["edit_counter"]
                        findings = self.article(person)["findings"]
                        if death == 21:
                            self.assertEqual(findings, [])
                        else:
                            finding, = findings
                            self.assertEqual(finding["code"], "LIFESPAN_CONFLICT")
                            self.assertEqual(set(finding["record_ids"]), {initial, result.json()["record_id"]})
                            self.assertIsNone(finding["from_tick"])
                            self.assertIsNone(finding["until_tick"])
                            self.assertEqual(finding["details"]["state"], "proven_overlap")
                            self.assertIn(event, finding["details"]["evidence"])

    def test_mixed_date_and_probability_ranges_report_only_overlapping_evidence(self):
        source = self.entry("Chronicle", "source")
        event = self.apply({"op": "record_event", "name": "Ceremony", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 6})
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            for kind, expected_field, exact, range_field, limits, code in (
                ("person", "birth_tick", 9, "birth_window", "4:8", "DATE_OUTSIDE_WINDOW"),
                ("context", "context_probability", "0.6", "context_probability_range", "0.7:0.9", "PROBABILITY_OUTSIDE_RANGE"),
            ):
                for until, certainty in ((4, None), (5, "possible_overlap"), (7, "proven_overlap")):
                    with self.subTest(field=expected_field, until=until):
                        subject = self.entry(f"Chronicle {kind} {until}", kind)
                        reference = self.fact(subject, expected_field, exact, 0, until_tick=until)
                        declaration = self.apply({"op": "record_canonical_history", "intent": "canonical_history",
                            "basis": "world_authored_canon", "event_id": event, "entry_id": subject, "source_id": source,
                            "field": range_field, "value": limits, "persistence": "standing", "declaration": "value"})
                        results = self.article(subject)["findings"]
                        if certainty is None:
                            self.assertEqual(results, [])
                        else:
                            finding, = results
                            self.assertEqual(finding["code"], code)
                            self.assertEqual(set(finding["record_ids"]), {reference, declaration})
                            self.assertEqual(finding["details"]["state"], certainty)
                            self.assertIsNone(finding["from_tick"])

    def test_same_standing_boundary_is_rejected_on_creation_and_correction(self):
        door = self.entry("Door")
        source = self.entry("Chronicle", "source")
        opening = self.apply({"op": "record_event", "name": "Opening", "tick": 2})
        closing = self.apply({"op": "record_event", "name": "Closing", "tick": 8})
        base = {"op": "record_canonical_history", "intent": "canonical_history", "basis": "world_authored_canon",
            "event_id": opening, "entry_id": door, "source_id": source, "field": "status", "value": "Open",
            "persistence": "standing", "declaration": "value"}
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            fact = self.apply(base)
            end = {**base, "declaration": "end", "end_assertion_id": fact}
            impossible = self.post(end)
            self.assertEqual(impossible.status_code, 422, impossible.json())
            self.assertEqual(impossible.json()["field_errors"][0]["code"], "SAME_EVENT_EMPTY_INTERVAL")
            boundary = self.apply({**end, "event_id": closing})
            change = {"op": "correct_event_boundary", "intent": "canonical_history", "basis": "world_authored_canon",
                "source_id": source, "revision_id": boundary, "event_id": opening, "active": True}
            for policy in ("strict", "flag"):
                with self.subTest(policy=policy):
                    refused = self.post({**change, "policy": policy})
                    self.assertEqual(refused.status_code, 422, refused.json())
                    self.assertEqual(refused.json()["field_errors"][0]["code"], "SAME_EVENT_EMPTY_INTERVAL")
            self.assertEqual(WikiAssertionEventBoundary.objects.filter(assertion_id=fact).count(), 1)
            self.assertEqual(str(WikiAssertionEventBoundary.objects.get(pk=boundary).event_id), closing)
            self.apply({**change, "event_id": closing, "active": False})
            self.assertTrue(WikiAssertionEventBoundary.objects.filter(pk=boundary, active=True).exists())
            self.assertTrue(WikiAssertionEventBoundary.objects.filter(supersedes_id=boundary, active=False).exists())

    def test_strict_ordering_preserves_uncertainty_and_rejects_new_proven_conflict(self):
        self.door = self.entry("Door")
        self.source = self.entry("Canonical account", "source")
        self.fact(self.door, "status", "Closed", until_tick=5)
        opening = self.apply({"op": "record_event", "name": "Opening", "date_precision": "unknown", "tick": None})
        cutoff = self.apply({"op": "record_event", "name": "Cutoff", "tick": 5})
        base = {"basis": "world_authored_canon", "source_id": self.source}
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({**base, "op": "record_canonical_history", "intent": "canonical_history", "event_id": opening,
                "entry_id": self.door, "field": "status", "value": "Open", "declaration": "value", "persistence": "standing"})
            def conflicts():
                return WikiFinding.objects.filter(entry_id=self.door, code="CANON_CONFLICT", resolved_at_edit__isnull=True)
            self.assertEqual(conflicts().count(), 1)
            self.assertEqual(conflicts().get().details["state"], "possible_overlap")
            order = self.apply({**base, "op": "record_event_order", "before_id": cutoff, "after_id": opening})
            self.assertFalse(conflicts().exists())
            retract = {**base, "op": "record_event_order", "before_id": cutoff, "after_id": opening,
                "revision_id": order, "active": False, "policy": "strict"}
            self.apply(retract)
            finding = conflicts().get()
            self.assertEqual(finding.details["state"], "possible_overlap")
            confirm = {**base, "op": "record_event_order", "before_id": opening, "after_id": cutoff, "policy": "strict"}
            before = self.edit, MutationReceipt.objects.filter(world_id=self.world).count()
            response = self.post(confirm)
            self.assertEqual((response.status_code, response.json()["code"]), (422, "VALIDATION_FAILED"))
            self.assertEqual(response.json()["field_errors"][0]["code"], "NEW_CONSISTENCY_CONFLICT")
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()))
            self.assertEqual(conflicts().get().details["state"], "possible_overlap")
            self.apply({**confirm, "policy": "flag"})
            proven = conflicts().get()
            self.assertEqual(proven.pk, finding.pk)
            self.assertEqual(proven.details["state"], "proven_overlap")

    def test_order_retraction_rechecks_joint_hierarchy_before_accepting_a_cycle(self):
        a, b = self.entry("Court"), self.entry("Hall")
        source = self.entry("Canonical reorganization account", "source")
        prior = self.fact(a, "located_in", b)
        ending, opening = [self.apply({"op": "record_event", "name": name, "date_precision": "unknown", "tick": None})
            for name in ("Court leaves Hall", "Hall enters Court")]
        base = {"basis": "world_authored_canon", "source_id": source}
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({**base, "op": "record_canonical_history", "intent": "canonical_history", "event_id": ending,
                "entry_id": a, "field": "located_in", "value": b, "declaration": "end", "persistence": "standing", "end_assertion_id": prior})
            order = self.apply({**base, "op": "record_event_order", "before_id": ending, "after_id": opening})
            self.apply({**base, "op": "record_canonical_history", "intent": "canonical_history", "event_id": opening,
                "entry_id": b, "field": "located_in", "value": a, "declaration": "value", "persistence": "standing"})
            before = self.edit, MutationReceipt.objects.filter(world_id=self.world).count()
            response = self.post({**base, "op": "record_event_order", "before_id": ending, "after_id": opening,
                "revision_id": order, "active": False, "policy": "flag"})
            self.assertEqual((response.status_code, response.json()["code"]), (422, "VALIDATION_FAILED"))
            self.assertEqual(response.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()))

    def test_state_assessment_uses_a_real_read_only_preview_and_reopens_its_captured_result(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply(command)
            self.apply({**self.basis, "op": "record_event_order", "before_id": self.opening, "after_id": self.departure})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "event", "event_id": self.departure}})
            before = (self.edit, MutationReceipt.objects.count(), WikiRuleEvaluation.objects.count())
            self.inline_preview_adapter.stop()
            key = uuid4()
            request = {"kind": "state_assessment", "version": 1, "source_edit": self.edit, "questions": [{
                "entry_id": self.door, "field": "status", "query": {"kind": "event", "event_id": self.departure}}]}
            def preview():
                return self.browser.post(self.path + "/state-assessments", request, content_type="application/json",
                    headers={"X-CSRFToken": self.token, "Idempotency-Key": str(key)})
            response = preview()
            self.assertEqual(response.status_code, 200, response.json())
            result = response.json()
            self.assertEqual((result["kind"], result["slots"][0]["state"]), ("canonical_slot_states", "value"))
            self.assertEqual(result["slots"][0]["value"]["value"], "Open")
            self.assertEqual(preview().json(), result)
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(), WikiRuleEvaluation.objects.count()))
            work = WikiRuleWork.objects.get(payload__preview_key=str(key), wiki_id=self.world)
            self.assertIsNone(work.original_receipt_id)
            attempt = work.process_attempts.get()
            self.assertNotEqual(attempt.pid, os.getpid())
            self.assertEqual((attempt.return_code, attempt.receipt_id), (0, None))
            self.assertGreater(attempt.peak_memory_bytes, 0)
            self.apply({"op": "rename_entry", "entry_id": self.door, "name": "Renamed door"})
            reopened = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview", {"historical": "true"})
            self.assertEqual((reopened.status_code, reopened.json()), (200, result))

    def test_author_catalogs_scope_and_page_before_projection_and_reject_actor_queries(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            opened = self.apply(command)
            order = self.apply({**self.basis, "op": "record_event_order", "before_id": self.opening, "after_id": self.departure})
            coverage = self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "event", "event_id": self.departure}})
            endpoint = self.path + "/history-evidence"
            def catalog(**params):
                response = self.browser.get(endpoint, params)
                self.assertEqual(response.status_code, 200, response.json())
                return response.json()
            values = catalog(kind="assertions", subject=self.door, field="status")
            row = next(row for row in values["items"] if row["id"] == opened)
            self.assertEqual((row["from_tick"], row["opened_by_id"], row["canonical_source_id"]), (None, self.opening, self.source))
            ends = catalog(kind="boundaries", event=self.opening)
            self.assertEqual(ends["items"][0]["assertion_id"], self.closed)
            self.assertEqual(catalog(kind="orders", subject=self.door)["items"][0]["id"], order)
            self.assertEqual(catalog(kind="coverages", subject=self.door)["items"][0]["id"], coverage)
            self.assertEqual(self.browser.get(endpoint, {"kind": "occurrences", "view_as": self.door}).status_code, 400)
            self.assertEqual(self.browser.get(endpoint, {"kind": "assertions", "subject": str(uuid4())}).status_code, 404)
            WikiEvent.objects.bulk_create([WikiEvent(wiki_id=self.world, name=f"Paged {index:02}", date_precision="unknown") for index in range(25)])
            WikiEvent.objects.create(wiki_id=self.world, name="Paged group", node_kind="group")
            before = (self.edit, MutationReceipt.objects.count())
            first = catalog(kind="occurrences", q="Paged")
            second = catalog(kind="occurrences", q="Paged", offset=first["next_offset"])
            self.assertEqual((len(first["items"]), first["more"], len(second["items"]), second["more"]), (20, True, 5, False))
            self.assertEqual(len({row["id"] for row in first["items"] + second["items"]}), 25)
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()))
