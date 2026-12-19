"""A character can use only the exact contextual rate they were taught."""
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import WikiArtifactObservation, WikiAssertion, WikiUnitConversionRevision
from .test_wiki_action_composition import ref, role, text
from .test_wiki_expressions import call, literal
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_wire import actor_validator


def tick(value):
    return {"kind": "tick", "tick": value}


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class UnitConversionKnowledgeTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.actor = self.entry("Morgan", "person")
        self.from_entry = self.entry("Harbor tokens", "resource")
        self.to_entry = self.entry("Mint marks", "resource")
        self.market = self.entry("Harbor exchange")
        self.other = self.entry("Upland exchange")
        self.source = self.entry("Mint schedule", "source")
        self.from_unit = self.declare(self.from_entry, "tokens")
        self.to_unit = self.declare(self.to_entry, "marks")
        self.rate = self.save_rate()
        self.balance = self.fact(self.actor, "resource_amount", "25", qualifier_id=self.to_entry)
        self.apply({"op": "record_observation", "observer_id": self.actor, "source_kind": "assertion",
            "source_id": self.balance, "learned_at": 6, "about_tick": 6})
        self.lesson = self.mechanism()

    def declare(self, entry, label, **extra):
        assertion = self.fact(entry, "unit", label, **extra)
        return str(WikiAssertion.objects.get(pk=assertion).unit_revisions.get().pk)

    def save_rate(self, **changes):
        return self.apply({"op": "save_unit_conversion",
            "from_unit_id": self.from_unit, "to_unit_id": self.to_unit, "source_id": self.source,
            "from_time": tick(4), "until_time": tick(9), "context_ids": [self.market],
            "numerator": "2", "denominator": "1", **changes})

    def teach(self, source, kind="unit_conversion_revision", *, learned=7, **terms):
        return self.apply({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": kind, "source_id": source, "learned_at": learned, **terms})

    def calculation(self, *, context=None):
        return call("O08", literal("quantity", decimal="6", unit=self.from_entry, unit_version=self.from_unit),
            unit=text(self.to_entry), unit_version=text(self.to_unit), context=ref("place", context or self.market))

    def mechanism(self, *, context=None):
        effect = call("O16", payer=role(), resource=ref("resource", self.to_entry),
            amount=self.calculation(context=context))
        revision = self.apply({"op": "save_definition_revision", "version": 1, "policy": "flag", "supersedes": None,
            "definition": {"format_version": 2, "family": str(uuid4()),
                "entry": self.entry("Exchange mechanism " + str(uuid4())[:8], "process"),
                "purpose": "mechanism", "result_domain": "proposed_effects", "roles": {"holder": "character"},
                "registry": RATING_REGISTRY_V1, "source": [],
                "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
                "expression": effect, "outputs": {}}})
        return self.teach(revision, "definition_revision", learned=4)

    def preview(self, *, learned=7, time=6, lesson=None, key=None, **changes):
        data = {"kind": "actor_preview", "version": 2, "actor": self.actor,
            "definition_observation": lesson or self.lesson, "learned_by": learned, "tick": time,
            "bindings": {"holder": {"id": self.actor, "kind": "character"}}, "inputs": {}, **changes}
        response = self.browser.post(self.path + "/actor-previews", data, content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": key or str(uuid4())})
        self.assertEqual(response.status_code, 200, response.json())
        actor_validator("ActorResult").validate(response.json())
        return response.json()

    def assert_missing(self, result, code):
        self.assertEqual(result["effects"], [])
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")
        self.assertIn(code, {row["code"] for row in result["reasons"]})

    def test_correction_requires_explicit_reteaching_and_preserves_earlier_result(self):
        self.assert_missing(self.preview(), "UNIT_CONVERSION_MISSING")
        taught = self.teach(self.rate)
        key = str(uuid4())
        with patch("cgs.worlds.wiki_unit_conversions.capture_conversion", side_effect=AssertionError("live canon rate read")):
            original = self.preview(key=key)
        self.assertTrue(original["effects"], original)
        effect = original["effects"][0]["arguments"]
        self.assertEqual((effect["delta"]["decimal"], effect["after"]["decimal"]), ("-12", "13"))
        self.assertEqual(effect["delta"]["unit_version"], self.to_unit)
        self.assertIn({"kind": "artifact_observation", "id": taught}, original["visible_dependencies"])
        self.assertNotIn(self.source, str(original))
        self.assertNotIn(self.rate, str(original))
        row = WikiArtifactObservation.objects.get(pk=taught)
        self.assertEqual((row.format_version, str(row.unit_conversion_revision_id)), (7, self.rate))
        self.assertEqual(row.snapshot["_audit"]["source_id"], self.source)
        self.assertEqual((row.snapshot["rate"]["context_ids"], row.snapshot["rate"]["from_tick"],
            row.snapshot["rate"]["until_tick"]), ([self.market], 4, 9))
        self.assert_missing(self.preview(learned=6), "UNIT_CONVERSION_MISSING")
        self.assert_missing(self.preview(time=9), "UNIT_CONVERSION_OUTSIDE")
        self.assert_missing(self.preview(lesson=self.mechanism(context=self.other)), "UNIT_CONVERSION_MISSING")

        corrected = self.save_rate(numerator="3", supersedes=self.rate)
        self.assertEqual(self.preview(), original)
        corrected_lesson = self.teach(corrected, learned=9)
        self.assertEqual(self.preview(key=key), original)
        self.assertEqual(self.preview(), original)
        now = self.preview(learned=9)
        self.assertEqual(now["effects"][0]["arguments"]["after"]["decimal"], "7")
        self.assertIn({"kind": "artifact_observation", "id": corrected_lesson}, now["visible_dependencies"])
        self.assertNotIn({"kind": "artifact_observation", "id": taught}, now["visible_dependencies"])
        self.assertEqual(WikiAssertion.objects.get(pk=self.balance).value, "25")

    def test_untaught_private_and_conflicting_rates_do_not_silently_apply(self):
        private_source = self.apply({"op": "create_entry", "kind": "source", "name": "Sealed mint schedule",
            "author_only": True})
        hidden = self.save_rate(source_id=private_source, numerator="19", supersedes=self.rate)
        rejection = self.post({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "unit_conversion_revision", "source_id": hidden, "learned_at": 5})
        self.assertEqual(rejection.status_code, 422, rejection.json())
        self.assertIn("PRIVATE_KNOWLEDGE_REFERENCE", str(rejection.json()))
        self.teach(hidden, author_only=True)
        self.assert_missing(self.preview(), "UNIT_CONVERSION_MISSING")

        first = self.teach(self.rate)
        duplicate = self.teach(self.rate)
        one = self.preview()
        self.assertTrue(one["effects"], one)
        self.assertEqual(one["effects"][0]["arguments"]["after"]["decimal"], "13")
        separate = self.teach(self.save_rate(numerator="3"))
        result = self.preview()
        self.assert_missing(result, "UNIT_CONVERSION_CONFLICT")
        cited = {ref["id"] for ref in result["visible_dependencies"]}
        self.assertEqual(cited & {first, duplicate, separate}, {min(first, duplicate), separate})
        self.assertNotIn(private_source, str(result))

    def test_downgrade_and_legacy_writer_preserve_existing_artifacts(self):
        head = ("worlds", "0084_ordered_unit_rate_compatibility")
        previous = ("worlds", "0082_wiki_historical_units")
        self.addCleanup(lambda: MigrationExecutor(connection).migrate([head]))
        executor = MigrationExecutor(connection)
        executor.migrate([previous])
        old_model = executor.loader.project_state([previous]).apps.get_model("worlds", "WikiArtifactObservation")
        original = old_model.objects.get(pk=self.lesson)
        from_older_writer = old_model.objects.create(observer_id=self.actor, definition_revision_id=original.definition_revision_id,
            public_refs=original.public_refs, learned_at=4, source_edit=original.source_edit, snapshot=original.snapshot)
        MigrationExecutor(connection).migrate([head])
        migrated = WikiArtifactObservation.objects.get(pk=from_older_writer.pk)
        self.assertIsNone(migrated.unit_conversion_revision_id)
        self.assertEqual(migrated.snapshot, original.snapshot)
        self.assert_missing(self.preview(lesson=str(migrated.pk)), "UNIT_CONVERSION_MISSING")
        taught = self.teach(self.rate)
        with self.assertRaisesRegex(IrreversibleError, "captured unit conversion lessons"):
            MigrationExecutor(connection).migrate([previous])
        self.assertEqual(WikiArtifactObservation.objects.get(pk=taught).unit_conversion_revision_id,
            WikiUnitConversionRevision.objects.get(pk=self.rate).pk)

    def test_numeric_lesson_rejects_an_unproved_chronology(self):
        event = self.apply({"op": "record_event", "name": "Undated mint reopening",
            "date_precision": "unknown", "tick": None, "start_tick": None, "end_tick": None})
        rate = self.save_rate(from_time={"kind": "event", "event_id": event})
        rejection = self.post({"op": "record_artifact_observation", "observer_id": self.actor,
            "source_kind": "unit_conversion_revision", "source_id": rate, "learned_at": 5})
        self.assertEqual(rejection.status_code, 422, rejection.json())
        self.assertIn("UNIT_RATE_CHRONOLOGY_UNAVAILABLE", str(rejection.json()))
        self.assert_missing(self.preview(), "UNIT_CONVERSION_MISSING")
