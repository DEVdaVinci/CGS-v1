import json
from contextlib import contextmanager
from secrets import token_hex
from uuid import uuid4

import psycopg
from psycopg import sql

from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from .models import WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiEvent, WikiWorld
from . import test_wiki as fixtures
from .wiki_temporal_reads import read_author_direct_temporal_slot, replay_temporal_slot


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class OccurrencePersistenceTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    article = fixtures.WikiTests.article
    discover = fixtures.WikiTests.discover

    @contextmanager
    def history(self):
        self.door = self.entry("Inspection door")
        self.source = self.entry("Inspection record", "source")
        self.basis = {"basis": "world_authored_canon", "source_id": self.source, "policy": "flag"}
        original = dict(connection.settings_dict)
        suffix = uuid4().hex[:16]
        retired, compatible = "e08_old_" + suffix, "e08_runtime_" + suffix
        password = token_hex(24)
        with psycopg.connect(host=original["HOST"], port=original["PORT"] or 5432,
                              dbname=original["NAME"], user=original["USER"], password=original["PASSWORD"],
                              autocommit=True, connect_timeout=5) as owner:
            old, runtime = sql.Identifier(retired), sql.Identifier(compatible)
            owner.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(old))
            owner.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}").format(
                runtime, sql.Literal(password)))
            try:
                owner.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(runtime))
                owner.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(runtime))
                owner.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(runtime))
                connection.close()
                connection.settings_dict.update(USER=compatible, PASSWORD=password)
                with override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=True, WIKI_COMPATIBLE_RUNTIME_ROLE=compatible,
                                       WIKI_RETIRED_RUNTIME_ROLES=(retired,)):
                    yield
            finally:
                connection.close()
                connection.settings_dict.update(original)
                owner.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {}").format(runtime))
                owner.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(runtime))
                owner.execute(sql.SQL("REVOKE USAGE ON SCHEMA public FROM {}").format(runtime))
                owner.execute(sql.SQL("DROP ROLE {}").format(runtime))
                owner.execute(sql.SQL("DROP ROLE {}").format(old))

    def event(self, name, tick=None):
        return self.apply({"op": "record_event", "name": name, "tick": tick,
                           "date_precision": "exact" if tick is not None else "unknown"})

    def declaration(self, at, *, value="Open", persistence="standing", prior=None):
        return {
            **self.basis, "op": "record_canonical_history", "intent": "canonical_history",
            "event_id": at, "entry_id": self.door, "field": "status", "value": value,
            "declaration": "end" if prior else "value", "persistence": persistence,
            "end_assertion_id": prior,
        }

    def add_coverage(self):
        self.apply({
            **self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
            "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
            "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 30},
        })

    def state(self, *, tick=None, occurrence_id=None, step_id=None):
        outcome, snapshot = read_author_direct_temporal_slot(
            self.world, self.owner.pk, self.door, "status", source_edit=self.edit,
            tick=tick, occurrence_id=occurrence_id, step_id=step_id,
        )
        return outcome.state, json.loads(outcome.value_json)["value"] if outcome.value_json else None, snapshot

    def test_instantaneous_declaration_is_present_only_at_its_point_and_replays(self):
        with self.history():
            inspection = self.event("Brief inspection", 10)
            self.add_coverage()
            response = self.post(self.declaration(inspection, persistence="instant"))
            self.assertEqual(response.status_code, 200, response.json())
            row_id = response.json()["record_id"]
            self.edit = response.json()["edit_counter"]
            raw = WikiAssertion.objects.filter(pk=row_id).values().get()
            anchor = WikiAssertionAnchor.objects.get(assertion_id=row_id)
            self.assertEqual(anchor.persistence, "instant")
            self.assertEqual((raw["from_tick"], raw["until_tick"], raw["closed_by_id"]), (None, None, None))
            self.assertEqual(self.state(tick=9)[:2], ("absent", None))
            self.assertEqual(self.state(tick=10)[:2], ("value", "Open"))
            self.assertEqual(self.state(tick=11)[:2], ("absent", None))
            state, value, capture = self.state(occurrence_id=inspection)
            self.assertEqual((state, value), ("value", "Open"))
            with self.subTest("instantaneous value has no separate actual end"):
                later = self.event("Later", 14)
                rejected = self.post(self.declaration(later, prior=row_id))
                self.assertEqual(rejected.status_code, 422, rejected.json())
                self.assertEqual(rejected.json()["field_errors"][0]["code"], "INSTANT_HAS_NO_END")
                self.assertFalse(WikiAssertionEventBoundary.objects.filter(assertion_id=row_id).exists())
            self.assertEqual(replay_temporal_slot(capture).state, "value")
            self.assertEqual(WikiAssertion.objects.filter(pk=row_id).values().get(), raw)

    def test_structurally_reversed_ending_rejected_symmetrically_without_appending(self):
        with self.history():
            start, prior, later = (self.event(name, tick) for name, tick in (
                ("Work begins", 10), ("Before the work", 4), ("Work completed", 20),
            ))
            opened = self.apply(self.declaration(start))
            head = WikiWorld.objects.get(pk=self.world).edit_counter
            receipt = self.post(self.declaration(prior, prior=opened))
            self.assertEqual(receipt.status_code, 422, receipt.json())
            self.assertEqual(receipt.json()["field_errors"][0]["code"], "IMPOSSIBLE_STANDING_INTERVAL")
            self.assertFalse(WikiAssertionEventBoundary.objects.filter(assertion_id=opened).exists())
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
            ending = self.apply(self.declaration(later, prior=opened))
            head = self.edit
            correction = self.post({
                **self.basis, "op": "correct_event_boundary", "intent": "canonical_history",
                "revision_id": ending, "event_id": prior, "active": True,
            })
            self.assertEqual(correction.status_code, 422, correction.json())
            self.assertEqual(correction.json()["field_errors"][0]["code"], "IMPOSSIBLE_STANDING_INTERVAL")
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
            self.assertEqual(list(WikiAssertionEventBoundary.objects.filter(assertion_id=opened).values_list("id", flat=True)),
                             [WikiAssertionEventBoundary.objects.get(pk=ending).pk])

    def test_known_standing_and_undated_end_remain_distinct_from_known_impossibility(self):
        with self.history():
            self.add_coverage()
            start = self.event("Known opening", 10)
            end = self.event("Undated clearing")
            opened = self.apply(self.declaration(start))
            boundary = self.apply(self.declaration(end, prior=opened))
            self.assertIsNone(WikiEvent.objects.get(pk=end).tick)
            self.assertEqual(str(WikiAssertionEventBoundary.objects.get(pk=boundary).event_id), end)
            self.assertEqual(self.state(tick=10)[:2], ("value", "Open"))
            self.assertEqual(self.state(tick=19)[:2], ("undetermined", None))

    def step(self, occurrence, name, ordinal):
        return self.apply({**self.basis, "op": "record_event_step",
                           "event_id": occurrence, "name": name, "ordinal": ordinal})

    def add_event_coverage(self, occurrence, last):
        self.apply({
            **self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
            "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
            "from": {"kind": "event", "event_id": occurrence},
            "through": {"kind": "event_step", "event_id": occurrence, "step_id": last},
        })

    def test_ordered_local_extent_reopens_and_correction_keeps_prior_capture(self):
        with self.history():
            occurrence = self.event("Undated review")
            after = self.step(occurrence, "After review", 20)
            start = self.step(occurrence, "Begin review", 10)
            last = self.step(occurrence, "Final record", 30)
            self.add_event_coverage(occurrence, last)
            opened = self.apply({**self.declaration(occurrence), "step_id": start})
            ended = self.apply({**self.declaration(occurrence, prior=opened), "step_id": after})
            self.assertEqual(self.state(occurrence_id=occurrence)[:2], ("absent", None))
            self.assertEqual(self.state(occurrence_id=occurrence, step_id=start)[:2], ("value", "Open"))
            saved = self.state(occurrence_id=occurrence, step_id=after)
            self.assertEqual(saved[:2], ("absent", None))
            self.assertEqual(saved[2]["query"], {"kind": "occurrence", "id": occurrence, "step_id": after})
            self.assertEqual([row["id"] for row in saved[2]["events"][0]["ordered_steps"]], [start, after, last])
            self.assertIsNone(WikiEvent.objects.get(pk=occurrence).tick)
            self.assertIsNone(WikiAssertion.objects.get(pk=opened).from_tick)
            previous = WikiAssertionEventBoundary.objects.filter(pk=ended).values().get()

            change = {**self.basis, "op": "correct_event_boundary", "intent": "canonical_history",
                      "revision_id": ended, "event_id": occurrence, "active": True}
            head = self.edit
            rejected = self.post({**change, "step_id": start})
            self.assertEqual(rejected.status_code, 422)
            self.assertEqual(rejected.json()["field_errors"][0]["code"], "SAME_EVENT_EMPTY_INTERVAL")
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
            later = self.apply({**change, "step_id": last})
            self.assertEqual(self.state(occurrence_id=occurrence, step_id=after)[:2], ("value", "Open"))
            self.assertEqual(self.state(occurrence_id=occurrence, step_id=last)[:2], ("absent", None))
            self.assertEqual(WikiAssertionEventBoundary.objects.filter(pk=ended).values().get(), previous)
            self.assertEqual(str(WikiAssertionEventBoundary.objects.get(pk=later).supersedes_id), ended)
            self.assertEqual(replay_temporal_slot(saved[2]).state, "absent")

    def test_coarse_tick_stays_unresolved_but_precise_instant_is_readable(self):
        from .wiki_temporal_state import preview_requested_states, replay_slot_states
        with self.history():
            occurrence = self.event("Known review", 10)
            first = self.step(occurrence, "First inspection", 1)
            flash = self.step(occurrence, "Brief signal", 2)
            last = self.step(occurrence, "Recorded finish", 3)
            self.add_coverage()
            self.apply({**self.declaration(occurrence, value="Flash", persistence="instant"), "step_id": flash})
            self.assertEqual(self.state(tick=9)[:2], ("absent", None))
            self.assertEqual(self.state(tick=10)[:2], ("undetermined", None))
            self.assertEqual(self.state(tick=11)[:2], ("absent", None))
            for position, expected in ((first, "absent"), (flash, "value"), (last, "absent")):
                question = {"entry_id": self.door, "field": "status", "qualifier_id": None, "member_value": None,
                            "query": {"kind": "event_step", "event_id": occurrence, "step_id": position}}
                report = preview_requested_states(
                    self.world, self.owner.pk, {"source_edit": self.edit, "questions": [question]},
                )
                self.assertEqual(report["slots"][0]["state"], expected)
                self.assertEqual(replay_slot_states(report["capture"])["slots"], report["slots"])
            self.assertEqual(WikiEvent.objects.get(pk=occurrence).tick, 10)

    def test_adjacent_substeps_are_disjoint_while_simultaneous_values_conflict(self):
        from .models import WikiFinding
        with self.history():
            occurrence = self.event("Sequence", 10)
            first = self.step(occurrence, "Open", 1)
            then = self.step(occurrence, "Shut", 2)
            other = self.event("Independent occurrence", 10)
            foreign = self.step(other, "Other position", 1)
            opened = self.apply({**self.declaration(occurrence), "step_id": first})
            check = {**self.declaration(occurrence), "step_id": foreign}
            wrong_scope = self.post(check)
            self.assertEqual(wrong_scope.status_code, 422)
            self.assertEqual(wrong_scope.json()["field_errors"][0]["code"], "INVALID_EVENT_STEP")
            self.apply({**self.declaration(occurrence, prior=opened), "step_id": then})
            self.apply({**self.declaration(occurrence, value="Closed"), "step_id": then, "policy": "strict"})
            conflicting = self.post({
                **self.declaration(occurrence, value="Flash", persistence="instant"), "step_id": first, "policy": "strict",
            })
            self.assertEqual(conflicting.status_code, 422, conflicting.json())
            self.apply({**self.declaration(occurrence, value="Flash", persistence="instant"), "step_id": first})
            self.assertTrue(WikiFinding.objects.filter(entry_id=self.door, code="CANON_CONFLICT",
                                                       details__state="proven_overlap", resolved_at_edit__isnull=True).exists())


    def test_ordinary_date_and_order_changes_cannot_reverse_retained_canonical_intervals(self):
        from .models import WikiEventOrderEvidence
        with self.history():
            opening, ending = self.event("Known opening", 10), self.event("Known finish", 20)
            first = self.apply(self.declaration(opening))
            self.apply(self.declaration(ending, prior=first))
            self.assertEqual(WikiWorld.objects.get(pk=self.world).rule_policy, "flag")
            for command in (
                {"op": "edit_event", "event_id": ending, "name": "Known finish", "date_precision": "exact", "tick": 4},
                {"op": "correct_event_date", "event_id": ending, "tick": 4},
            ):
                head = self.edit
                rejected = self.post(command)
                self.assertEqual(rejected.status_code, 422, rejected.json())
                self.assertEqual(rejected.json()["field_errors"][0]["code"], "IMPOSSIBLE_STANDING_INTERVAL")
                self.assertEqual(WikiEvent.objects.get(pk=ending).tick, 20)
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
            self.apply({"op": "correct_event_date", "event_id": ending, "tick": 30})
            self.assertEqual(WikiEvent.objects.get(pk=ending).tick, 30)

            opening, ending = self.event("Undated opening"), self.event("Undated finish")
            second = self.apply(self.declaration(opening))
            self.apply(self.declaration(ending, prior=second))
            reply = self.post({**self.basis, "op": "record_event_order", "before_id": ending, "after_id": opening})
            self.assertEqual(reply.status_code, 422, reply.json())
            self.assertEqual(reply.json()["field_errors"][0]["code"], "IMPOSSIBLE_STANDING_INTERVAL")
            self.assertFalse(WikiEventOrderEvidence.objects.filter(before_id=ending, after_id=opening).exists())


    def test_competing_testimony_and_earlier_actor_observations_survive_a_point_correction(self):
        from .models import WikiClaim, WikiObservation
        with self.history():
            observer = self.entry("Listener", "person")
            first = self.entry("First witness", "person")
            second = self.entry("Second witness", "person")
            self.discover(self.door, observer)
            event = self.event("Recorded inspection", 10)
            self.add_coverage()
            assertion = self.apply(self.declaration(event, value="Open", persistence="instant"))
            claims = [
                self.apply({"op": "record_claim", "entry_id": self.door, "field": "status", "value": value,
                            "speaker_id": speaker, "tick": 10, "anchor_event_id": event})
                for speaker, value in ((first, "Sealed"), (second, "Unlatched"))
            ]
            observations = [
                self.apply({"op": "record_observation", "observer_id": observer, "source_kind": "claim",
                            "source_id": claim, "learned_at": 10}) for claim in claims
            ]
            before = list(WikiObservation.objects.filter(pk__in=observations).order_by("pk").values())
            self.apply({"op": "correct_fact", "assertion_id": assertion, "value": "Ajar"})
            self.assertEqual(self.state(tick=10)[:2], ("value", "Ajar"))
            self.assertEqual(self.state(tick=11)[:2], ("absent", None))
            self.assertEqual(set(WikiClaim.objects.filter(pk__in=claims).values_list("value", flat=True)),
                             {"Sealed", "Unlatched"})
            self.assertEqual(list(WikiObservation.objects.filter(pk__in=observations).order_by("pk").values()), before)
            self.assertEqual({row["value"] for row in self.article(self.door, 10, observer=observer)["observations"]},
                             {"Sealed", "Unlatched"})


class OrderedPositionOracleTests(SimpleTestCase):
    def test_same_clock_does_not_infer_order_between_independent_occurrences(self):
        from itertools import product
        from .wiki_temporal import SharedPlacement, UpperBound, ZERO
        from .wiki_temporal_ordered import compare_positions, decode_condition, encode_condition, event_position

        first, second = event_position("rail-event", "first"), event_position("rail-event", "second")
        independent = event_position("other-event", "only")
        days = ("rail-event", "other-event")
        clock = [term for day in days for term in (UpperBound(day, ZERO, 10), UpperBound(ZERO, day, -10))]
        order = [UpperBound(ZERO, phase, -1) for phase in (first, second, independent)]
        order.append(UpperBound(first, second, -1))
        graph = SharedPlacement((*days, first, second, independent), (*clock, *order))

        placements = [(left, middle, right) for left, middle, right in product(range(1, 4), repeat=3) if left < middle]
        for left, right, states in (
            (first, second, [left < middle for left, middle, independent in placements]),
            (second, first, [middle < left for left, middle, independent in placements]),
            (first, independent, [left < other for left, middle, other in placements]),
        ):
            expected = "proven" if all(states) else "refuted" if not any(states) else "undetermined"
            predicate = compare_positions(left, right, inclusive=False)
            self.assertEqual(graph.decide(decode_condition(encode_condition(predicate))).state, expected)
