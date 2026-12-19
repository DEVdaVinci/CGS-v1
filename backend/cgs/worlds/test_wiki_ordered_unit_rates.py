"""Ordered rate boundaries share occurrence ancestry with canonical history."""
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import WikiAssertion, WikiUnitConversionRevision, WikiWorld
from . import test_wiki_temporal_authoring as temporal
from .wiki_temporal_runtime import retire_runtime_logins
from .wiki_unit_conversions import apply_captured_conversion, capture_conversion


def tick(value):
    return {"kind": "tick", "tick": value}


def occurrence(identity, step=None):
    if step is None:
        return {"kind": "event", "event_id": identity}
    return {"kind": "event_step", "event_id": identity, "step_id": step}


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class OrderedUnitRateTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.source = self.entry("Exchange ledger", "source")
        self.old = self.entry("Travel tokens", "resource")
        self.new = self.entry("Dock marks", "resource")
        self.old_unit = self.declare(self.old, "tokens")
        self.new_unit = self.declare(self.new, "marks")
        self.market = self.entry("Port market")
        self.inland = self.entry("Inland market")

    def declare(self, entry, label):
        row = self.fact(entry, "unit", label)
        return str(WikiAssertion.objects.get(pk=row).unit_revisions.get().pk)

    def step(self, event, name, ordinal):
        return self.apply({"op": "record_event_step", "event_id": event, "name": name, "ordinal": ordinal,
            "source_id": self.source, "basis": "world_authored_canon"})

    def command(self, start, end=None, *, multiplier="2", context=None):
        return {"op": "save_unit_conversion", "from_unit_id": self.old_unit, "to_unit_id": self.new_unit,
            "from_time": start, **({"until_time": end} if end is not None else {}),
            "context_ids": [context or self.market], "source_id": self.source, "numerator": multiplier, "denominator": "1"}

    def read(self, point, context=None, source_edit=None):
        return capture_conversion(WikiWorld.objects.get(pk=self.world), self.edit if source_edit is None else source_edit,
            self.old_unit, self.new_unit, [context or self.market], point)

    def test_same_occurrence_arrival_steps_and_next_tick_preserve_half_open_rates(self):
        event = self.apply({"op": "record_event", "name": "Exchange session", "tick": 5})
        missing = self.apply({"op": "record_event", "name": "Undated market opening",
            "date_precision": "unknown", "tick": None, "start_tick": None, "end_tick": None})
        with temporal.TemporalAuthoringTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            earlier, change, later = [self.step(event, name, i) for i, name in enumerate(("Before", "Rate change", "After"), 1)]
            local_before, local_change, local_after = [self.step(missing, name, i)
                for i, name in enumerate(("Undated before", "Undated change", "Undated after"), 1)]
            old = self.apply(self.command(tick(0), occurrence(event, change)))
            new = self.apply(self.command(occurrence(event, change), occurrence(event, later), multiplier="3"))
            after = self.apply(self.command(occurrence(event, later), multiplier="4"))
            unknown_old = self.apply(self.command(occurrence(missing), occurrence(missing, local_change), context=self.inland))
            unknown_new = self.apply(self.command(occurrence(missing, local_change), multiplier="3", context=self.inland))

        expected = [(occurrence(event), old, "12"), (tick(5), old, "12"),
            (occurrence(event, earlier), old, "12"), (occurrence(event, change), new, "18"),
            (occurrence(event, later), after, "24"), (tick(6), after, "24")]
        for position, identity, amount in expected:
            with self.subTest(position=position):
                selected = self.read(position)
                self.assertEqual(selected["revision_id"], identity)
                self.assertEqual(apply_captured_conversion("6", selected), amount)
        self.assertEqual(self.read(occurrence(missing, local_before), self.inland)["revision_id"], unknown_old)
        self.assertEqual(self.read(occurrence(missing, local_after), self.inland)["revision_id"], unknown_new)
        self.assertEqual(self.read(tick(5), self.inland)["state"], "undetermined")
        impossible = self.post(self.command(occurrence(event, later), occurrence(event, earlier)))
        self.assertEqual(impossible.status_code, 422, impossible.json())
        self.assertIn("INVALID_UNIT_RATE_INTERVAL", str(impossible.json()))
        wrong_event = self.post(self.command(occurrence(missing, later)))
        self.assertEqual(wrong_event.status_code, 404, wrong_event.json())

        old_reader = {"base_edit": self.edit}
        headers = {"X-CGS-Wiki-Read-Version": "10"}
        url = self.path + "/entries/" + self.old + "/unit-history"
        unsupported = self.browser.get(url, old_reader, headers=headers)
        self.assertEqual(unsupported.status_code, 426, unsupported.json())
        current = self.browser.get(url, {**old_reader, "ordered_rates": "true"}, headers=headers)
        self.assertEqual(current.status_code, 200, current.json())
        provenance = current.json()
        self.assertEqual(provenance["rate_steps"][change], "Rate change")
        self.assertEqual(provenance["rate_events"][event], "Exchange session")
        rate = next(row for row in provenance["rates"] if row["id"] == new)
        self.assertEqual(rate["effective"]["from"], occurrence(event, change))

        original_edit = self.edit
        frozen = self.read(occurrence(event, change))
        revised = self.apply({**self.command(occurrence(event, change), occurrence(event, later), multiplier="5"),
            "supersedes": new})
        self.assertEqual(self.read(occurrence(event, change))["revision_id"], revised)
        self.assertEqual(self.read(occurrence(event, change), source_edit=original_edit), frozen)
        self.assertEqual(apply_captured_conversion("6", frozen), "18")

    def test_downgrade_preserves_ordinary_rate_rows_and_holds_when_a_named_position_exists(self):
        previous = ("worlds", "0083_unit_conversion_knowledge")
        head = ("worlds", "0084_ordered_unit_rate_compatibility")
        self.addCleanup(lambda: MigrationExecutor(connection).migrate([head]))

        event = self.apply({"op": "record_event", "name": "Exchange session", "tick": 5})
        numeric = self.apply(self.command(tick(0), occurrence(event)))
        ordinary = self.apply(self.command(occurrence(event), multiplier="3"))
        stored = {str(row.pk): row.effective for row in WikiUnitConversionRevision.objects.all()}
        MigrationExecutor(connection).migrate([previous])
        self.assertEqual({str(row.pk): row.effective for row in WikiUnitConversionRevision.objects.all()}, stored)
        self.assertEqual((self.read(tick(4))["revision_id"], self.read(tick(5))["revision_id"]), (numeric, ordinary))
        MigrationExecutor(connection).migrate([head])

        with temporal.TemporalAuthoringTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            named = self.step(event, "Market bell", 1)
            ordered = self.apply(self.command(occurrence(event, named), context=self.inland))
        actual_boundary = WikiUnitConversionRevision.objects.get(pk=ordered).effective["from"]
        self.assertNotIn("event_id", actual_boundary)
        self.assertEqual(actual_boundary["anchor"], {"event_id": event, "step_id": named})
        with self.assertRaisesRegex(IrreversibleError, "rates with named occurrence positions"):
            MigrationExecutor(connection).migrate([previous])
        self.assertEqual(self.read(occurrence(event, named), self.inland)["revision_id"], ordered)
