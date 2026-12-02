from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import (WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiEvent, WikiEventOrderEvidence, WikiFinding,
                     WikiRuleEvaluation, WikiRuleFamily, WikiRuleRevision, WikiSlotHistoryCoverage)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalStorageTests(TransactionTestCase):
    # ORM setup below verifies storage constraints, not authoring acceptance.
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def corpus(self):
        door = self.entry("Door")
        source = self.entry("Canonical maintenance account", "source")
        closed = self.fact(door, "status", "Closed", 0)
        opening = self.apply({"op": "record_event", "name": "Opening", "date_precision": "unknown", "tick": None})
        departure = self.apply({"op": "record_event", "name": "Departure", "date_precision": "unknown", "tick": None})
        return door, source, closed, opening, departure

    def test_storage_preserves_numeric_declaration_and_uses_a_real_occurrence_variant(self):
        door, source, closed, opening, departure = self.corpus()
        before = WikiAssertion.objects.filter(pk=closed).values().get()
        anchored = WikiAssertion.objects.create(entry_id=door, field="status", value="Open", from_tick=None,
                                                opened_by_id=opening)
        WikiAssertionAnchor.objects.create(assertion=anchored, source_id=source, basis="world_authored_canon",
                                           persistence="standing", source_edit=self.edit + 1)
        original = WikiAssertionEventBoundary.objects.create(assertion_id=closed, event_id=opening, source_id=source,
            basis="world_authored_canon", source_edit=self.edit + 1)
        corrected = WikiAssertionEventBoundary.objects.create(assertion_id=closed, event_id=opening, source_id=source,
            basis="world_authored_canon", source_edit=self.edit + 2, active=False, supersedes=original)
        self.assertEqual(WikiAssertion.objects.filter(pk=closed).values().get(), before)
        self.assertIsNone(WikiAssertion.objects.get(pk=anchored.pk).from_tick)
        self.assertTrue(WikiAssertionEventBoundary.objects.get(pk=original.pk).active)
        self.assertEqual(WikiAssertionEventBoundary.objects.get(pk=corrected.pk).supersedes_id, original.pk)
        revision = WikiRuleRevision.objects.create(family=WikiRuleFamily.objects.create(entry_id=door),
            revision=1, source_edit=self.edit, definition={})
        checked = WikiRuleEvaluation.objects.create(revision=revision, subject_id=door, tick=None,
            occurrence_id=departure, source_edit=self.edit + 1, result={})
        self.assertIsNone(checked.tick)
        self.assertEqual(str(checked.occurrence_id), departure)
        for position in ({"tick": None, "occurrence_id": None}, {"tick": 0, "occurrence_id": departure}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                WikiRuleEvaluation.objects.create(revision=revision, subject_id=door,
                    source_edit=self.edit + 1, result={}, **position)
        with self.assertRaises(IntegrityError), transaction.atomic():
            WikiAssertion.objects.create(entry_id=door, field="status", value="Invalid", from_tick=None)

    def test_coverage_has_explicit_scope_positions_and_canonical_basis(self):
        door, source, _, opening, departure = self.corpus()
        values = {"entry_id": door, "field": "status", "source_id": source,
            "basis": "world_authored_canon", "scope": "all_producers", "from_tick": 0,
            "through_event_id": departure, "source_edit": self.edit + 1}
        coverage = WikiSlotHistoryCoverage.objects.create(**values)
        self.assertEqual(coverage.from_tick, 0)
        self.assertIsNone(coverage.from_event_id)
        invalid = [
            {"basis": "editor_can_edit"}, {"scope": "database_scan"},
            {"from_tick": None}, {"from_event_id": opening}, {"through_tick": 1},
            {"from_tick": 5, "through_event_id": None, "through_tick": 4},
        ]
        for changed in invalid:
            with self.assertRaises(IntegrityError), transaction.atomic():
                WikiSlotHistoryCoverage.objects.create(**{**values, **changed})

    def test_empty_schema_downgrade_and_reupgrade_preserve_existing_rows(self):
        door, _, closed, _, _ = self.corpus()
        before = WikiAssertion.objects.filter(pk=closed).values().get()
        old = [("worlds", "0058_repair_range_queue")]
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
        try:
            executor = MigrationExecutor(connection)
            executor.migrate(old)
            historical = executor.loader.project_state(old).apps.get_model("worlds", "WikiAssertion")
            self.assertEqual(historical.objects.filter(pk=closed).values().get(), before)
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assertEqual(WikiAssertion.objects.filter(pk=closed).values().get(), before)

    def test_null_finding_start_requires_its_explicit_versioned_scope_and_blocks_lossy_reverse(self):
        door, _, _, _, _ = self.corpus()
        values = {"entry_id": door, "field": "status", "key": "symbolic-finding", "code": "CANON_CONFLICT",
                  "record_ids": [], "from_tick": None}
        for details in ({}, {"kind": "temporal_finding_scope"}, {"kind": "temporal_finding_scope", "version": 2}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                WikiFinding.objects.create(**values, details=details)
        finding = WikiFinding.objects.create(**values, details={"kind": "temporal_finding_scope", "version": 1})
        try:
            with self.assertRaisesRegex(RuntimeError, "destructive downgrade is blocked"):
                MigrationExecutor(connection).migrate([("worlds", "0061_temporal_initial_inventory")])
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        self.assertTrue(WikiFinding.objects.filter(pk=finding.pk, from_tick__isnull=True).exists())

    def test_populated_destructive_reverse_is_blocked_before_schema_changes(self):
        _, source, _, opening, departure = self.corpus()
        row = WikiEventOrderEvidence.objects.create(wiki_id=self.world, before_id=opening, after_id=departure,
            source_id=source, basis="world_authored_canon", source_edit=self.edit + 1)
        guard = import_module("cgs.worlds.migrations.0059_symbolic_history_storage").prevent_populated_downgrade
        with self.assertRaisesRegex(RuntimeError, "retain the compatible reader"):
            guard(apps, SimpleNamespace(connection=connection))
        try:
            with self.assertRaisesRegex(RuntimeError, "destructive downgrade is blocked"):
                MigrationExecutor(connection).migrate([("worlds", "0058_repair_range_queue")])
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        self.assertTrue(MigrationRecorder(connection).migration_qs.filter(app="worlds", name="0059_symbolic_history_storage").exists())
        self.assertEqual(str(WikiEventOrderEvidence.objects.get(pk=row.pk).after_id), str(row.after_id))
        self.assertTrue(WikiRuleEvaluation._meta.get_field("occurrence").null)

    def test_editorial_date_requirement_defaults_off_and_blocks_a_lossy_downgrade(self):
        event = self.apply({"op": "record_event", "name": "Unplaced occurrence", "date_precision": "unknown", "tick": None})
        self.assertFalse(WikiEvent.objects.get(pk=event).requires_exact_date)
        WikiEvent.objects.filter(pk=event).update(requires_exact_date=True)
        try:
            with self.assertRaisesRegex(RuntimeError, "destructive downgrade is blocked"):
                MigrationExecutor(connection).migrate([("worlds", "0059_symbolic_history_storage")])
            self.assertTrue(WikiEvent.objects.get(pk=event).requires_exact_date)
            self.assertTrue(MigrationRecorder(connection).migration_qs.filter(app="worlds", name="0060_temporal_scope_requirements").exists())
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
