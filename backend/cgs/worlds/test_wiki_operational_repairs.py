from uuid import uuid4
from unittest.mock import patch

from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures, test_wiki_discovery as discovery
from .models import WikiAssertion, WikiFinding, WikiOperationalRepairApplication, WikiRuleEvaluation, WikiRuleWork, WikiWorld
from .test_wiki_expressions import call, literal, quantity


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class OperationalRepairTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    discover = fixtures.WikiTests.discover
    declaration = discovery.DiscoveryTests.declaration
    direct_limit = discovery.DiscoveryTests.direct_limit
    article = fixtures.WikiTests.article

    def evaluate(self, name, expression):
        article = self.entry(name, "requirement")
        revision, _ = self.declaration(article, "feasibility", expression, {"subject": "item"})
        result = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.parcel,
            "tick": 0, "policy": "flag"})
        return result, revision

    def preview(self, finding, *, variable=None, edits=()):
        command = {"expected_edit": self.edit, "edits": [{"assertion_id": identity, "value": value} for identity, value in edits],
            **({"variable": variable} if variable else {})}
        response = self.browser.post(self.path + "/evaluations/" + finding + "/repair-preview", command,
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 200, response.json())
        return response.json()

    def measurement(self, entry=None):
        ref = literal("ref", ref={"id": entry, "kind": "item"}) if entry else {"kind": "role", "name": "subject"}
        return call("O02", subject=ref, field=literal("text", value="mass_kg"))

    def test_independent_load_checks_preview_exact_bounds_without_changing_the_fact(self):
        self.parcel = self.entry("Pallet", "item")
        ledger = self.entry("Scale ledger", "source")
        mass = self.fact(self.parcel, "mass_kg", "501", citation_id=ledger)
        measured = self.measurement()
        base, _ = self.evaluate("Lift ceiling", call("O03.LE", measured, quantity("0.5", "tonne")))
        single = self.preview(base, variable=mass, edits=[(mass, "500")])
        self.assertEqual(single["checks"][0]["status"], "passed")
        self.assertEqual(single["measurements"][0]["citation_id"], ledger)
        self.assertEqual(single["measurements"][0]["value"], "501")
        self.assertEqual(single["intervals"], [
            {"lower": "0", "lower_inclusive": True, "upper": "500", "upper_inclusive": True}])
        self.assertEqual(self.preview(base, edits=[(mass, "501")])["checks"][0]["status"], "failed")
        dependent, _ = self.evaluate("Counterweight floor", call("O03.GE", measured, quantity("480", "kg")))
        joint = self.preview(base, variable=mass, edits=[(mass, "470")])
        self.assertEqual(joint["intervals"], [
            {"lower": "480", "lower_inclusive": True, "upper": "500", "upper_inclusive": True}])
        self.assertEqual({row["id"]: row["status"] for row in joint["checks"]}, {base: "passed", dependent: "failed"})
        self.evaluate("Conflict", call("O03.GE", measured, quantity("510", "kg")))
        self.assertEqual(self.preview(base, variable=mass)["intervals"], [])
        self.assertEqual(WikiAssertion.objects.get(pk=mass).value, "501")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(WikiRuleEvaluation.objects.filter(subject_id=self.parcel).count(), 3)

    def test_two_inputs_and_conditional_alternatives_are_forward_checked(self):
        self.parcel = self.entry("Pallet", "item")
        frame = self.entry("Sling", "item")
        mass = self.fact(self.parcel, "mass_kg", "490")
        sling = self.fact(frame, "mass_kg", "20")
        total = call("O09", self.measurement(), self.measurement(frame))
        comparison = call("O03.LE", total, quantity("0.5", "tonne"))
        finding, _ = self.evaluate("Combined weight", comparison)
        one = self.preview(finding, variable=mass, edits=[(mass, "480")])
        self.assertTrue(one["plan"])
        self.assertEqual(one["intervals"][0]["upper"], "480")
        another = self.preview(finding, variable=mass, edits=[(mass, "490"), (sling, "10")])
        self.assertTrue(another["plan"])
        self.assertEqual(another["intervals"][0]["upper"], "490")
        conditional = call("O15", call("O03.LE", self.measurement(), quantity("495")), total, quantity("520"))
        self.evaluate("Conditional limit", call("O03.LE", conditional, quantity("500")))
        forward = self.preview(finding, variable=mass, edits=[(mass, "480")])
        self.assertEqual(forward["range_status"], "unsupported")
        self.assertIsNone(forward["intervals"])
        self.assertEqual([row["status"] for row in forward["checks"]], ["passed", "passed"])
        self.assertTrue(forward["plan"])

    def test_direct_repair_preserves_scope_and_checks_newly_applicable_rules(self):
        lift, rule, scope = self.direct_limit()
        self.apply(scope)
        self.parcel = self.entry("Pallet in lift", "item")
        source = self.entry("Reweigh ticket", "source")
        mass = self.fact(self.parcel, "mass_kg", "501")
        self.fact(self.parcel, "item_container", lift)
        base = WikiRuleEvaluation.objects.get(subject_id=self.parcel, revision__family_id=rule["family"])
        base_id = str(base.pk)
        trial = self.preview(base_id, edits=[(mass, "500")], variable=mass)
        self.assertEqual(trial["checks"][0]["status"], "passed")
        self.assertTrue(trial["plan"])

        article = self.entry("Occupied lift handling", "requirement")
        _, other = self.declaration(article, "compliance", literal("boolean", value=False), {"subject": "item"})
        membership = call("O03.LT", self.measurement(), quantity("495"))
        selector = call("O24", membership,
            rule_family=literal("ref", ref={"id": other["family"], "kind": "rule_family"}),
            node_kinds=literal("collection", members=[{"kind": "text", "value": "entry"}]),
            role_subject=literal("text", value="subject"))
        self.declaration(article, "discovery", selector, {"subject": "item"})
        self.assertFalse(WikiRuleEvaluation.objects.filter(subject_id=self.parcel, revision__family_id=other["family"]).exists())
        newly_applicable = self.preview(base_id, edits=[(mass, "490")])
        self.assertEqual([(row["id"], row["status"]) for row in newly_applicable["checks"]], [(base_id, "passed"), (None, "failed")])
        self.assertIsNone(newly_applicable["plan"])
        trial = self.preview(base_id, edits=[(mass, "500")])
        applied = self.apply({"op": "apply_operational_repair", "base_evaluation": base_id, "source_id": source,
            "measurements": [{"assertion_id": mass, "value": "500"}], "plan": trial["plan"]})
        stored = WikiOperationalRepairApplication.objects.get(pk=applied)
        self.assertEqual(stored.successor_evaluation.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(stored.successor_evaluation.snapshots[0]["scope_revisions"], base.snapshots[0]["scope_revisions"])

    def test_related_measurement_can_resolve_a_dependent_check_on_the_same_branch(self):
        self.parcel = self.entry("Pallet", "item")
        accessory = self.entry("Ballast", "item")
        mass = self.fact(self.parcel, "mass_kg", "501")
        ballast = self.fact(accessory, "mass_kg", "9")
        measured = self.measurement()
        base, _ = self.evaluate("Lift ceiling", call("O03.LE", measured, quantity("500")))
        coupled = call("O09", measured, self.measurement(accessory))
        dependent, _ = self.evaluate("Transport minimum", call("O03.GE", coupled, quantity("510")))
        candidate = self.preview(base, edits=[(mass, "500")])
        self.assertEqual({row["id"]: row["status"] for row in candidate["checks"]}, {base: "passed", dependent: "failed"})
        self.assertEqual({row["id"] for row in candidate["measurements"]}, {mass, ballast})
        self.assertIsNone(candidate["plan"])
        resolved = self.preview(base, edits=[(mass, "499.00"), (ballast, "11")], variable=mass)
        self.assertTrue(resolved["plan"])
        self.assertEqual(resolved["changed_measurements"], 2)
        self.assertEqual(resolved["intervals"], [{"lower": "499", "upper": "500", "lower_inclusive": True, "upper_inclusive": True}])

    def test_save_reopens_prior_and_resulting_findings_and_refuses_tampering(self):
        self.parcel = self.entry("Pallet", "item")
        scale = self.entry("Scale ledger", "source")
        correction = self.entry("Verified reweigh report", "source")
        mass = self.fact(self.parcel, "mass_kg", "501", citation_id=scale)
        measured = self.measurement()
        finding, _ = self.evaluate("Lift ceiling", call("O03.LE", measured, quantity("500")))
        floor, _ = self.evaluate("Counterweight floor", call("O03.GE", measured, quantity("480")))
        review = self.preview(finding, variable=mass, edits=[(mass, "500")])
        self.assertTrue(review["plan"])
        command = {"op": "apply_operational_repair", "base_evaluation": finding, "source_id": correction,
            "measurements": [{"assertion_id": mass, "value": "500"}], "plan": review["plan"]}
        self.assertEqual(self.post({**command, "measurements": [{"assertion_id": mass, "value": "499"}]}).status_code, 422)
        self.assertEqual(self.post(command, expected=self.edit - 1).status_code, 409)
        denied = self.browser.post(f"{self.path}/evaluations/{finding}/repair-preview?observer={self.parcel}",
            {"expected_edit": self.edit}, content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(denied.status_code, 400, denied.json())
        self.assertNotIn("measurements", denied.json())
        self.assertEqual(WikiAssertion.objects.get(pk=mass).value, "501")
        self.assertEqual(WikiOperationalRepairApplication.objects.count(), 0)
        key = uuid4()
        first = self.post(command, key=key)
        self.assertEqual(first.status_code, 200, first.json())
        self.assertEqual(self.post(command, key=key).json(), first.json())
        application = WikiOperationalRepairApplication.objects.get()
        self.assertEqual(str(application.receipt_id), first.json()["receipt_id"])
        self.assertEqual(WikiAssertion.objects.get(pk=mass).value, "500")
        self.assertEqual(str(WikiAssertion.objects.get(pk=mass).citation_id), correction)
        self.assertEqual(application.evidence["measurements"][0]["before"]["value"], "501")
        self.assertEqual(application.evidence["measurements"][0]["before"]["citation_id"], scale)
        self.assertEqual({row["id"] for row in application.evidence["checked"]}, {finding, floor})
        current = self.article(self.parcel)["rule_evaluations"]
        statuses = {row["id"]: row["status"] for row in current}
        self.assertEqual(statuses[finding], "failed")
        self.assertEqual(statuses[str(application.successor_evaluation_id)], "passed")
        for identity in (finding, application.successor_evaluation_id):
            response = self.browser.get(f"{self.path}/evaluations/{identity}/repair-history")
            self.assertEqual(response.status_code, 200, response.json())
            self.assertEqual(response.json()["application"]["source_id"], correction)

    @override_settings(WIKI_VALIDATION_BATCH=1)
    def test_pending_repair_preserves_original_measurement_until_publication(self):
        from .wiki_pending_saves import NeedsValidation

        self.parcel = self.entry("Pallet", "item")
        observer = self.entry("Lift operator", "person")
        correction = self.entry("Restricted reweigh report", "source", author_only=True)
        mass = self.fact(self.parcel, "mass_kg", "501")
        self.discover(self.parcel, observer)
        previously_taught = {"op": "record_observation", "source_kind": "assertion", "source_id": mass,
            "observer_id": observer, "learned_at": 1}
        self.apply(previously_taught)
        self.assertEqual(self.article(self.parcel, 0, observer)["observations"], [])
        original_knowledge = self.article(self.parcel, 1, observer)
        self.assertEqual([row["value"] for row in original_knowledge["observations"]], ["501"])
        finding, _ = self.evaluate("Lift ceiling", call("O03.LE", self.measurement(), quantity("500")))
        self.evaluate("Minimum load", call("O03.GT", self.measurement(), quantity("450")))
        review = self.preview(finding, edits=[(mass, "500")])
        self.assertEqual([row["learned_at"] for row in review["preserved_observations"]], [1])
        command = {"op": "apply_operational_repair", "base_evaluation": finding, "source_id": correction,
            "measurements": [{"assertion_id": mass, "value": "500"}], "plan": review["plan"]}
        self.assertEqual(self.post(command).json()["field_errors"][0]["code"], "OPERATIONAL_REPAIR_OBSERVATIONS_REQUIRE_REVIEW")
        self.assertEqual(WikiAssertion.objects.get(pk=mass).value, "501")
        command["acknowledge_observation_findings"] = True
        key = uuid4()
        with patch("cgs.worlds.wiki_writes._save_immediate", side_effect=NeedsValidation):
            pending = self.post(command, key=key)
        self.assertEqual(pending.status_code, 202, pending.json())
        self.assertFalse(WikiOperationalRepairApplication.objects.exists())
        response = pending
        for _ in range(12):
            if response.status_code != 202:
                break
            self.assertEqual(WikiAssertion.objects.get(pk=mass).value, "501")
            self.assertFalse(WikiOperationalRepairApplication.objects.exists())
            response = self.post(command, key=key)
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.post(command, key=key).json(), response.json())
        self.assertEqual(WikiRuleWork.objects.get(pk=pending.json()["record_id"]).state, "complete")
        self.assertFalse(WikiAssertion.objects.get(pk=mass).author_only)
        self.assertEqual(WikiOperationalRepairApplication.objects.count(), 1)
        self.assertTrue(WikiFinding.objects.filter(code="OBSERVATION_SOURCE_CHANGED", entry_id=self.parcel,
            resolved_at_edit__isnull=True).exists())
        self.edit = response.json()["edit_counter"]
        self.assertEqual(self.article(self.parcel, 1, observer), original_knowledge)
        self.assertEqual([row["value"] for row in self.article(self.parcel, 2, observer)["observations"]], ["501"])
        self.apply({**previously_taught, "learned_at": 2})
        taught = self.article(self.parcel, 2, observer)
        self.assertEqual([row["value"] for row in taught["observations"]], ["501", "500"])
        self.assertNotIn(correction, str(taught))
        self.assertEqual(self.browser.get(self.path + "/entries/" + correction, {"view_as": observer, "at": 2}).status_code, 404)
