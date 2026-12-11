
from django.test import TransactionTestCase, override_settings

from .models import WikiArtifactObservation, WikiAssertion, WikiEntry
from . import test_wiki as wiki_fixtures
from . import test_wiki_position_knowledge as fixtures


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class NamedPositionMeasurementTests(TransactionTestCase):
    setUp = wiki_fixtures.WikiTests.setUp
    sign_in = wiki_fixtures.WikiTests.sign_in
    post = wiki_fixtures.WikiTests.post
    apply = wiki_fixtures.WikiTests.apply
    entry = wiki_fixtures.WikiTests.entry
    fact = wiki_fixtures.WikiTests.fact
    history = fixtures.NamedPositionKnowledgeTests.history
    event = fixtures.NamedPositionKnowledgeTests.event
    step = fixtures.NamedPositionKnowledgeTests.step
    review = fixtures.NamedPositionKnowledgeTests.review
    check = fixtures.NamedPositionKnowledgeTests.check
    teach = fixtures.NamedPositionKnowledgeTests.teach
    preview = fixtures.NamedPositionKnowledgeTests.preview

    def capture(self, kind):
        self.person = self.entry("Measured person", "person")
        observer = self.entry("Witness", "person")
        occurrence = self.event("Inspection with scale", 10)
        step = self.step(occurrence, "Reading written down", 1)
        field, qualifier, version, citation, unit, amount = "mass_kg", None, None, None, "kg", "14.25"
        if kind != "fixed":
            field, amount = "resource_amount", "8"
            qualifier = unit = self.entry("River currency", "resource")
            if kind == "declared":
                citation = self.entry("Mint ledger", "source")
                version = self.fact(qualifier, "unit", "tokens", citation_id=citation)
        self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.person,
            "field": field, "qualifier_id": qualifier, "selection": "slot", "scope": "all_producers",
            "initial_state_complete": True, "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 30}})
        self.door = self.person
        result = self.apply({**self.basis, "op": "record_canonical_history", "intent": "canonical_history",
            "event_id": occurrence, "step_id": step, "entry_id": self.person, "field": field, "qualifier_id": qualifier,
            "value": amount, "declaration": "value", "persistence": "instant"})
        row = WikiAssertion.objects.get(pk=result)
        self.assertIsNotNone(row.event_anchor.step_id)
        if kind == "declared":
            self.assertEqual(str(row.unit_source_id), version)
            self.assertEqual(row.unit_version.label, "tokens")
        if kind == "intrinsic":
            self.assertTrue(row.unit_is_intrinsic)
        capture = self.preview(occurrence, step, field=field, qualifier=qualifier)
        slot = capture["slots"][0]
        self.assertEqual(slot["state"], "value", slot)
        self.assertEqual(slot["value"]["value"], amount)
        expected = {"kind": "quantity", "decimal": amount, "unit": unit}
        if kind == "declared":
            expected.update(unit_version=str(row.unit_version_id), unit_label="tokens")
        return observer, capture["work_id"], expected, version, citation

    def test_fixed_mass_remains_teachable(self):
        with self.history():
            observer, work, expected, _, _ = self.capture("fixed")
            review = self.review(work)
            self.assertEqual(review.status_code, 200, review.json())
            lesson = self.apply(self.teach(observer, work, review.json(), 20))
            checked = self.check(observer, lesson, 20)
            self.assertEqual(checked.status_code, 200, checked.json())
            self.assertEqual(checked.json()["assessment"]["value"], expected)

    def test_intrinsic_resource_teaches_quantity_without_unit_revision(self):
        with self.history():
            observer, work, expected, _, _ = self.capture("intrinsic")
            review = self.review(work)
            self.assertEqual(review.status_code, 200, review.json())
            lesson = self.apply(self.teach(observer, work, review.json(), 20))
            checked = self.check(observer, lesson, 20)
            self.assertEqual(checked.status_code, 200, checked.json())
            self.assertEqual(checked.json()["assessment"]["value"], expected)

    def test_declared_resource_keeps_old_revision_and_current_privacy(self):
        with self.history():
            observer, work, expected, declaration, citation = self.capture("declared")
            review = self.review(work)
            self.assertEqual(review.status_code, 200, review.json())
            review = review.json()
            self.assertEqual(review["disclosure"]["assessment"]["value"], expected)
            self.assertNotIn(citation, str(review["disclosure"]))
            lesson = self.apply(self.teach(observer, work, review, 20))
            retained = WikiArtifactObservation.objects.get(pk=lesson)
            self.assertIn(citation, retained.snapshot["_audit"]["visibility_refs"])
            self.assertNotIn(citation, retained.public_refs)
            self.apply({"op": "correct_fact", "assertion_id": declaration, "value": "marks"})
            checked = self.check(observer, lesson, 20)
            self.assertEqual(checked.status_code, 200, checked.json())
            self.assertEqual(checked.json()["assessment"]["value"], expected)

            WikiEntry.objects.filter(pk=citation).update(author_only=True)
            self.assertEqual(self.check(observer, lesson, 20).status_code, 404)
            WikiEntry.objects.filter(pk=citation).update(author_only=False)
            self.assertEqual(self.check(observer, lesson, 20).status_code, 200)
            self.apply({"op": "correct_fact", "assertion_id": declaration, "value": "marks", "author_only": True})
            self.assertEqual(self.check(observer, lesson, 20).status_code, 404)
            protected = self.review(work)
            self.assertEqual(protected.status_code, 200, protected.json())
            self.assertTrue(protected.json()["requires_author_only"])
            self.assertEqual(self.post(self.teach(observer, work, protected.json(), 21)).status_code, 422)
