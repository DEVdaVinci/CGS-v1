"""Historical unit pinning uses scoped declarations, including named occurrences."""

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_authoring as temporal_fixtures
from .models import WikiAssertion, WikiClaim, WikiWorld
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalMeasurementUnitTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    runtime = temporal_fixtures.TemporalAuthoringTests.runtime

    def unit_history(self):
        source = self.entry("Account register", "source")
        resource = self.entry("Charge denomination", "resource")
        person = self.entry("Account holder", "person")
        original = self.fact(resource, "unit", "tokens")
        prior = self.fact(person, "resource_amount", "2", qualifier_id=resource, until_tick=5)
        change = self.apply({"op": "record_event", "name": "New denomination", "tick": 5})
        basis = {"basis": "world_authored_canon", "source_id": source}
        standing = {**basis, "op": "record_canonical_history", "intent": "canonical_history",
            "declaration": "value", "persistence": "standing"}
        successor = self.apply({**standing, "entry_id": resource, "field": "unit", "event_id": change,
            "value": "marks", "end_assertion_id": original})
        self.apply({**basis, "op": "record_history_coverage", "entry_id": resource, "field": "unit",
            "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
            "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 12}})
        return standing, resource, person, original, successor, prior

    def assert_unit(self, row, label, identity):
        self.assertEqual((row.recorded_unit, str(row.unit_source_id) if row.unit_source_id else None), (label, identity))

    def test_numeric_facts_and_statements_pin_the_applicable_event_backed_declaration(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            standing, resource, person, original, successor, prior = self.unit_history()
            current = self.fact(person, "resource_amount", "8", start=8, qualifier_id=resource)
            claim_id = self.apply({"op": "record_claim", "entry_id": person, "field": "resource_amount",
                "qualifier_id": resource, "citation_id": standing["source_id"], "tick": 8, "value": "8"})

            self.assert_unit(WikiAssertion.objects.get(pk=prior), "tokens", original)
            self.assert_unit(WikiAssertion.objects.get(pk=current), "marks", successor)
            self.assert_unit(WikiClaim.objects.get(pk=claim_id), "marks", successor)
            for tick, entered, denomination in ((3, "2", "tokens"), (9, "8", "marks")):
                article = self.article(person, tick)
                field = next(row for row in article["values"] if row["field"] == "resource_amount")
                self.assertEqual((field["value"], field["unit"]), (entered, denomination))

    def test_named_occurrences_bind_only_a_proven_unit_and_never_rebind_on_a_date_edit(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            standing, resource, _, original, successor, _ = self.unit_history()
            known, ambiguous = [self.entry(name, "person") for name in ("Inspector", "Traveller")]
            later, uncertain = [self.apply({"op": "record_event", "name": name, "date_precision": "bounded",
                "tick": None, "start_tick": lower, "end_tick": upper})
                for name, lower, upper in (("After conversion", 7, 9), ("Across conversion", 4, 6))]
            measurement = {**standing, "field": "resource_amount", "value": "12", "qualifier_id": resource}
            pinned = self.apply({**measurement, "entry_id": known, "event_id": later})
            unresolved = self.apply({**measurement, "entry_id": ambiguous, "event_id": uncertain})
            self.assert_unit(WikiAssertion.objects.get(pk=pinned), "marks", successor)
            self.assert_unit(WikiAssertion.objects.get(pk=unresolved), None, None)

            rebind = {"op": "correct_fact", "assertion_id": unresolved, "value": "12", "bind_unit": True}
            denied = self.post(rebind)
            self.assertEqual(denied.status_code, 422, denied.json())
            self.assertEqual(denied.json()["field_errors"][0]["code"], "UNIT_UNAVAILABLE")
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
            self.assert_unit(WikiAssertion.objects.get(pk=unresolved), None, None)

            for occurrence in (later, uncertain):
                self.apply({"op": "edit_event", "event_id": occurrence, "name": "Reviewed occurrence",
                    "date_precision": "exact", "tick": 4, "start_tick": None, "end_tick": None})
            self.apply({"op": "correct_fact", "assertion_id": pinned, "value": "12"})
            self.assert_unit(WikiAssertion.objects.get(pk=pinned), "marks", successor)
            self.assert_unit(WikiAssertion.objects.get(pk=unresolved), None, None)
            self.apply(rebind)
            self.assert_unit(WikiAssertion.objects.get(pk=unresolved), "tokens", original)
