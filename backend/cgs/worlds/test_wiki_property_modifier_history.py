"""Read-side checks for current property modifiers and their separate archives."""

from uuid import uuid4

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from . import test_wiki as wiki_fixtures
from . import test_wiki_property_policy_responses as fixtures
from .models import WikiPropertyModifier, WikiWorld
from .wiki_effective_property import assess_effective_property


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"], WIKI_PROPERTY_POLICY_WRITES=True)
class PropertyModifierHistoryTests(TransactionTestCase):
    setUp = fixtures.PropertyPolicyResponseTests.setUp
    sign_in = fixtures.PropertyPolicyResponseTests.sign_in
    post = fixtures.PropertyPolicyResponseTests.post
    apply = fixtures.PropertyPolicyResponseTests.apply
    entry = fixtures.PropertyPolicyResponseTests.entry
    fact = fixtures.PropertyPolicyResponseTests.fact
    declare = fixtures.PropertyPolicyResponseTests.declare
    ref = fixtures.PropertyPolicyResponseTests.ref
    property = fixtures.PropertyPolicyResponseTests.property
    value = fixtures.PropertyPolicyResponseTests.value
    setup_response = fixtures.PropertyPolicyResponseTests.setup_response
    ordered_sensitivity = fixtures.PropertyPolicyResponseTests.ordered_sensitivity
    article = wiki_fixtures.WikiTests.article

    def record_modifier(self, tick, previous=None, operand="2", position=0):
        return self.apply({"op": "record_property_modifier", "subject_id": self.tile, "property_id": self.sensitivity,
            "operation": "multiply", "operand": {"kind": "quantity", "decimal": operand, "unit": "scalar"},
            "position": position, "from_tick": tick, "source_id": self.source, "author_only": True,
            **({"supersedes": previous} if previous else {})})

    def seed_archive_prefix(self, identity, start, stop):
        # Populate the old immutable revisions independently of the current article
        # projection. Both ends of the long chain use the normal command writer.
        initial = WikiPropertyModifier.objects.get(pk=identity)
        rows = []
        prior = initial.pk
        for tick in range(start, stop):
            row = WikiPropertyModifier(id=uuid4(), subject_id=initial.subject_id, property_id=initial.property_id,
                definition_revision_id=initial.definition_revision_id, supersedes_id=prior,
                source_id=initial.source_id, source_edit=self.edit + len(rows) + 1, operation=initial.operation,
                position=initial.position, from_tick=tick, operand=initial.operand, author_only=True)
            rows.append(row)
            prior = row.pk
        WikiPropertyModifier.objects.bulk_create(rows)
        self.edit += len(rows)
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        return [str(row.pk) for row in rows]

    def test_current_revision_remains_visible_beyond_the_first_101_revisions(self):
        self.ordered_sensitivity()

        def current(tick):
            return [row["id"] for row in self.article(self.tile, tick)["property_modifiers"] if not row["replaced"]]

        self.assertEqual(current(0), [])
        first = self.record_modifier(0)
        self.assertEqual(current(0), [first])
        second = self.record_modifier(1, first)
        self.assertEqual(current(1), [second])
        prefix = self.seed_archive_prefix(second, 2, 100)
        before_cutoff = self.record_modifier(100, prefix[-1])
        self.assertEqual(current(100), [before_cutoff])
        head = self.record_modifier(101, before_cutoff, operand="7")

        evaluated, _ = assess_effective_property(self.world, self.owner.pk, self.tile, self.sensitivity, 101, self.edit)
        self.assertEqual(evaluated["assessment"]["value"]["decimal"], "7")
        self.assertEqual(WikiPropertyModifier.objects.filter(subject_id=self.tile).count(), 102)
        self.assertEqual(current(101), [head])
        scoped = WikiPropertyModifier.objects.filter(subject_id=self.tile, property_id=self.sensitivity)
        self.assertEqual(list(scoped.filter(is_current_revision=True).values_list("pk", flat=True)),
            list(scoped.filter(successor__isnull=True).values_list("pk", flat=True)))

    def test_archive_pages_keep_the_pinned_head_and_stable_ties_after_a_current_correction(self):
        self.ordered_sensitivity()
        first = self.record_modifier(0)
        prefix = self.seed_archive_prefix(first, 1, 42)
        current = self.record_modifier(42, prefix[-1], operand="7")
        independent = self.record_modifier(42, operand="3", position=1)
        # Tie two immutable source edits on the first page boundary. The cursor
        # must use the record identity to include the entire tie group once.
        tied = WikiPropertyModifier.objects.get(pk=prefix[21]).source_edit
        WikiPropertyModifier.objects.filter(pk=prefix[20]).update(source_edit=tied)
        article = self.article(self.tile, 42)
        page = article["property_modifiers_history"]
        self.assertEqual({row["id"] for row in article["property_modifiers"] if not row["replaced"]},
            {current, independent})
        self.assertTrue(all(row["author_only"] for row in page["history"]))
        self.assertEqual(page["base_edit"], self.edit)
        self.assertEqual(len(page["history"]), 20)
        self.assertTrue(page["more"])
        self.assertEqual(page["next_after"], page["history"][-1]["id"])
        expected_ids = {first, *prefix}
        source_edits = {str(identity): edit for identity, edit in WikiPropertyModifier.objects.filter(pk__in=expected_ids)
            .values_list("pk", "source_edit")}
        expected = sorted(expected_ids, key=lambda identity: (-source_edits[identity], identity))
        endpoint = self.path + "/entries/" + self.tile + "/modifier-history"
        self.assertEqual(self.browser.get(endpoint, {"base_edit": page["base_edit"]}).json(), page)

        pin = page["base_edit"]
        head = self.record_modifier(43, current, operand="9")
        found = list(page["history"])
        while page["more"]:
            response = self.browser.get(endpoint, {"base_edit": pin, "after": page["next_after"]})
            self.assertEqual(response.status_code, 200, response.json())
            page = response.json()
            found.extend(page["history"])
        self.assertEqual([row["id"] for row in found], expected)
        self.assertIsNone(page["next_after"])
        self.assertTrue(all(row["replaced"] and row["source_id"] == self.source for row in found))
        self.assertEqual(found[-1]["supersedes"], None)
        old = self.browser.get(endpoint, {"base_edit": pin, "focus": found[-1]["id"]})
        self.assertEqual(old.status_code, 200, old.json())
        self.assertEqual(old.json()["history"], [found[-1]])
        unavailable = self.browser.get(endpoint, {"base_edit": pin, "focus": current})
        self.assertEqual(unavailable.status_code, 404, unavailable.json())

        fresh = self.article(self.tile, 43)
        self.assertEqual({row["id"] for row in fresh["property_modifiers"] if not row["replaced"]},
            {head, independent})
        self.assertEqual(fresh["property_modifiers_history"]["history"][0]["id"], current)
        self.assertEqual(WikiPropertyModifier.objects.get(pk=current).operand["decimal"], "7")


    def test_legacy_modifier_writer_and_rollback_preserve_authored_rows(self):
        self.ordered_sensitivity()
        first = self.record_modifier(0, operand="2")
        self.record_modifier(1, first, operand="3")
        independent = self.record_modifier(1, operand="4", position=1)
        before = ("worlds", "0078_world_title_revision")
        after = ("worlds", "0079_property_modifier_current_revision")

        def migrate(target):
            executor = MigrationExecutor(connection)
            executor.migrate([target])
            return executor.loader.project_state([target]).apps.get_model("worlds", "WikiPropertyModifier")

        def current_ids(*expected):
            scope = WikiPropertyModifier.objects.filter(subject_id=self.tile, property_id=self.sensitivity)
            self.assertSetEqual({str(identity) for identity in
                scope.filter(is_current_revision=True).values_list("pk", flat=True)}, set(expected))
            self.assertEqual(set(scope.filter(is_current_revision=True).values_list("pk", flat=True)),
                set(scope.filter(successor__isnull=True).values_list("pk", flat=True)))

        def old_writer(model, previous, operand):
            row = model.objects.get(pk=previous)
            return str(model.objects.create(subject_id=row.subject_id, property_id=row.property_id,
                definition_revision_id=row.definition_revision_id, supersedes_id=row.pk, source_id=row.source_id,
                source_edit=row.source_edit + 1, operation=row.operation, position=row.position,
                from_tick=row.from_tick + 1, operand={**row.operand, "decimal": operand}, author_only=True).pk)

        try:
            old_model = migrate(before)
            previous = str(old_model.objects.get(supersedes_id=first).pk)
            head = old_writer(old_model, previous, "5")
            original = list(old_model.objects.order_by("id").values())

            migrate(after)
            current_ids(head, independent)
            self.assertEqual(list(old_model.objects.order_by("id").values()), original)

            next_head = old_writer(old_model, head, "6")
            current_ids(next_head, independent)

            # Repairs to raw predecessor links and deleting a terminal row in
            # this disposable rehearsal exercise trigger paths independent of
            # the normal immutable author workflow.
            with transaction.atomic():
                old_model.objects.filter(pk=next_head).update(supersedes_id=independent)
                current_ids(next_head, head)
                old_model.objects.filter(pk=next_head).delete()
                current_ids(head, independent)
                undone = old_writer(old_model, head, "9")
                current_ids(undone, independent)
                transaction.set_rollback(True)
            current_ids(next_head, independent)

            old_model.objects.filter(pk=next_head).delete()
            current_ids(head, independent)
            self.assertEqual(list(old_model.objects.order_by("id").values()), original)
            migrated_back = migrate(before)
            self.assertEqual(list(migrated_back.objects.order_by("id").values()), original)
        finally:
            migrate(after)
        current_ids(head, independent)
        self.assertEqual(list(old_model.objects.order_by("id").values()), original)
