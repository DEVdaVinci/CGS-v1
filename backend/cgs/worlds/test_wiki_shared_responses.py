from copy import deepcopy
from uuid import uuid4
from django.test import TransactionTestCase, override_settings
from . import test_wiki as wiki_fixtures
from .test_wiki_expressions import call, literal, quantity
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_wire import rule_validator
from .models import WikiPropertyValue, WikiResponseEvaluation, WikiWorld


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SharedResponseTests(TransactionTestCase):
    setUp = wiki_fixtures.WikiTests.setUp
    sign_in = wiki_fixtures.WikiTests.sign_in
    post = wiki_fixtures.WikiTests.post
    apply = wiki_fixtures.WikiTests.apply
    entry = wiki_fixtures.WikiTests.entry
    fact = wiki_fixtures.WikiTests.fact
    article = wiki_fixtures.WikiTests.article

    def declare(self, entry, purpose, expression, *, roles=None, previous=None, family=None):
        definition = {"family": family or str(uuid4()), "entry": entry, "purpose": purpose, "result_domain": purpose,
                      "roles": roles or {}, "source": [], "registry": RATING_REGISTRY_V1, "expression": expression,
                      "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": previous,
                               "definition": definition, "policy": "strict"})
        return revision, definition

    def ref(self, identity, kind):
        return literal("ref", ref={"id": identity, "kind": kind})

    def property(self, name, scalar=False):
        identity = self.entry(name, "property")
        self.declare(identity, "property", call("O01", unit=literal("text", value="scalar" if scalar else identity),
            unit_label=literal("text", value="sensitivity" if scalar else "warmth marks"), inheritance=literal("text", value="none"),
            kinds=literal("collection", members=[{"kind": "text", "value": kind} for kind in ("item", "organism", "person")])))
        return identity

    def value(self, subject, property_id, amount, *, supersedes=None):
        return self.apply({"op": "record_property_value", "subject_id": subject, "property_id": property_id,
            "value": {"kind": "quantity", "decimal": amount, "unit": "scalar" if property_id == self.sensitivity else property_id},
            "from_tick": 0, "source_id": self.source, "supersedes": supersedes})

    def setup_response(self):
        self.source = self.entry("Property ledger", "source")
        self.zone = self.entry("Courtyard")
        self.tile = self.entry("Ceramic tile", "item")
        self.moss = self.entry("Living moss", "organism")
        self.caster = self.entry("Caster", "person")
        self.screen = self.entry("Screen", "item")
        self.sensitivity = self.property("Sensitivity", scalar=True)
        self.warmth = self.property("Warmth")
        for subject, sensitivity in ((self.tile, "1"), (self.moss, "0.5"), (self.caster, "0.5"), (self.screen, "1")):
            self.value(subject, self.sensitivity, sensitivity)
            self.value(subject, self.warmth, "0")
            if subject != self.screen:
                self.fact(subject, "located_in", self.zone)
        self.stimulus = self.entry("Thermal", "stimulus")
        self.declare(self.stimulus, "stimulus", call("O01", unit=literal("text", value=self.stimulus),
            unit_label=literal("text", value="exposure marks"), allocation=literal("text", value="per_contact")))
        self.response = self.entry("Warming", "response")
        self.response_expression = call("O18", call("O11",
            call("O08", {"kind": "role", "name": "delivered"}, unit=literal("text", value=self.warmth)),
            call("O11", call("O02", subject={"kind": "role", "name": "receiver"}, field=literal("text", value="property"),
                             qualifier=self.ref(self.sensitivity, "property")), quantity("1", "scalar"))),
            stimulus=self.ref(self.stimulus, "stimulus"), output=self.ref(self.warmth, "property"))
        self.response_revision, self.response_definition = self.declare(self.response, "response", self.response_expression,
            roles={"receiver": "entity", "delivered": "quantity"})
        self.fireball = self.entry("Fireball", "ability")
        self.beam = self.entry("Beam", "ability")
        self.emissions = {}
        for ability, amount, distribution in ((self.fireball, "4", "zone"), (self.beam, "6", "contacts")):
            self.emissions[ability] = self.declare(ability, "emission", call("O24",
                stimulus=self.ref(self.stimulus, "stimulus"), response=self.ref(self.response, "response"),
                amount=quantity(amount, self.stimulus), distribution=literal("text", value=distribution),
                contacts=literal("collection", members=[{"kind": "ref", "ref": {"id": self.tile, "kind": "item"}},
                                                       {"kind": "ref", "ref": {"id": self.moss, "kind": "organism"}}]),
                zone=self.ref(self.zone, "place"), coverage=literal("boolean", value=True), stage=self.ref(str(uuid4()), "stage")))

    def preview(self, ability, *, invocation=None):
        response = self.browser.post(self.path + "/responses/preview", {"emission_revision": self.emissions[ability][0],
            "targets": [self.tile], "tick": 0, "expected_edit": self.edit, "invocation_id": str(invocation or uuid4())},
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 200, response.json())
        resource = response.json()
        self.assertTrue(rule_validator("Result").is_valid(resource["result"]), resource["result"])
        for resolved in resource["resolved_stages"]:
            self.assertTrue(rule_validator("Stage").is_valid(resolved["stage"]))
        return resource

    def save_analysis(self, ability):
        return self.apply({"op": "record_response_evidence", "emission_revision": self.emissions[ability][0],
            "targets": [self.tile], "tick": 0, "expected_edit": self.edit, "invocation_id": str(uuid4())})

    def increments(self, resource):
        return {row["subject"]["id"]: row["delta"]["decimal"] for row in resource["receivers"] if row["state"] == "ready"}

    def model_pair(self, *, policy="prefer_detailed", previous=None, save_policy="strict", factor="2", coefficient=None):
        if previous is None:
            self.detailed = self.entry("Detailed warming", "response")
            self.model_family = str(uuid4())
        definition = deepcopy(self.response_definition)
        definition.update(entry=self.detailed, family=self.model_family, format_version=7,
            source=[{"kind": "source", "id": self.source}])
        definition["expression"]["bindings"].update(baseline=self.ref(self.response, "response"),
            reconciliation=literal("text", value=policy))
        sensitivity = definition["expression"]["args"][0]["args"][1]["args"]
        sensitivity[1]["value"]["decimal"] = factor
        if coefficient:
            sensitivity[0]["bindings"]["qualifier"] = self.ref(coefficient, "property")
        return self.apply({"op": "save_definition_revision", "version": 1, "supersedes": previous,
            "definition": definition, "policy": save_policy})

    @override_settings(WIKI_RESPONSE_MODEL_WRITES=True)
    def test_two_emitters_reconcile_one_pair_and_preserve_prior_predictions(self):
        self.setup_response()
        originals = [WikiResponseEvaluation.objects.get(pk=self.save_analysis(ability))
            for ability in (self.fireball, self.beam)]
        detailed = self.model_pair()
        for original, low, high in zip(originals, ("4", "6"), ("8", "12")):
            self.assertEqual(WikiResponseEvaluation.objects.get(pk=original.pk).result, original.result)
            self.assertEqual(self.increments(original.result)[self.tile], low)
            current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
            self.assertEqual(self.increments(current.result)[self.tile], high)
            rows = [row for row in current.result["receivers"] if row["subject"]["id"] == self.tile]
            self.assertEqual({row["response_revision"]: row["delta"]["decimal"] for row in rows},
                {self.response_revision: low, detailed: high})
            self.assertEqual([row["response_revision"] for row in rows if row.get("proposal")], [detailed])
            self.assertEqual(len(current.result["result"]["effects"]), len(self.increments(current.result)))
        compared = self.model_pair(policy="require_agreement", previous=detailed, save_policy="flag")
        conflict = self.preview(self.beam)
        self.assertEqual(conflict["result"]["effects"], [])
        self.assertTrue(all(row["state"] == "conflict" and row.get("delta") for row in conflict["receivers"]))
        self.model_pair(policy="prefer_baseline", previous=compared)
        self.assertEqual(self.increments(self.preview(self.beam))[self.tile], "6")

    @override_settings(WIKI_RESPONSE_MODEL_WRITES=True)
    def test_reconciliation_requires_evidence_and_an_unambiguous_pair(self):
        self.setup_response()
        coefficient = self.property("Detailed coefficient", scalar=True)
        self.model_pair(policy="require_agreement", factor="1.0", coefficient=coefficient)
        missing = self.preview(self.beam)
        self.assertFalse(missing["result"]["effects"])
        self.assertTrue(all(row["model"]["selected_revision"] is None for row in missing["receivers"]))
        for subject, amount in ((self.tile, "1"), (self.moss, "0.5")):
            self.apply({"op": "record_property_value", "subject_id": subject, "property_id": coefficient,
                "value": {"kind": "quantity", "decimal": amount, "unit": "scalar"},
                "from_tick": 0, "source_id": self.source})
        agreed = self.preview(self.beam)
        self.assertEqual(len(agreed["result"]["effects"]), 2)
        self.assertTrue(all(row["model"]["agreement"] for row in agreed["receivers"]))
        third = self.entry("Independent warming", "response")
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict",
            "definition": {**self.response_definition, "family": str(uuid4()), "entry": third}})
        ambiguous = self.preview(self.beam)
        self.assertFalse(ambiguous["result"]["effects"])
        self.assertTrue(all(row["state"] == "conflict" for row in ambiguous["receivers"]))

    def test_shared_response_edit_rechecks_both_abilities_and_preserves_pins(self):
        self.setup_response()
        before = self.edit
        self.assertEqual(self.increments(self.preview(self.fireball))[self.tile], "4")
        self.assertEqual(self.increments(self.preview(self.fireball))[self.moss], "2.0")
        self.assertEqual(self.increments(self.preview(self.beam))[self.tile], "6")
        self.assertEqual(self.increments(self.preview(self.beam))[self.moss], "3.0")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        first, second = self.save_analysis(self.fireball), self.save_analysis(self.beam)
        originals = {str(row.pk): deepcopy(row.result) for row in WikiResponseEvaluation.objects.filter(pk__in=(first, second))}
        updated = deepcopy(self.response_expression)
        updated["args"][0]["args"][1]["args"][1]["value"]["decimal"] = "2"
        new, _ = self.declare(self.response, "response", updated, roles={"receiver": "entity", "delivered": "quantity"},
                              previous=self.response_revision, family=self.response_definition["family"])
        self.assertEqual(WikiResponseEvaluation.objects.count(), 4)
        for row in WikiResponseEvaluation.objects.filter(pk__in=originals):
            self.assertEqual(row.result, originals[str(row.pk)])
            self.assertIn(self.response_revision, row.result["result"]["revisions"])
        for ability, tile, moss in ((self.fireball, "8", "4.0"), (self.beam, "12", "6.0")):
            resource = self.preview(ability)
            self.assertEqual((self.increments(resource)[self.tile], self.increments(resource)[self.moss]), (tile, moss))
            self.assertIn(new, resource["result"]["revisions"])
            self.assertTrue(all(row["response_id"] == self.response for row in resource["receivers"]))
        self.assertTrue(all(row.value["decimal"] == "0" for row in WikiPropertyValue.objects.filter(property_id=self.warmth)))
        self.assertNotIn("response_history", self.article(self.caster, observer=self.caster))

    def test_interception_includes_bystanders_and_deduplicates_contributions(self):
        self.setup_response()
        self.declare(self.screen, "interception", call("O24", emitter=self.ref(self.fireball, "ability"),
            stimulus=self.ref(self.stimulus, "stimulus"), receiver=self.ref(self.moss, "organism"),
            amount=quantity("2", self.stimulus), order=quantity("0", "scalar"), profile=literal("text", value="one_hop")))
        invocation = uuid4()
        resource = self.preview(self.fireball, invocation=invocation)
        self.assertEqual(resource, self.preview(self.fireball, invocation=invocation))
        increments = self.increments(resource)
        self.assertEqual(increments, {self.tile: "4", self.moss: "1.0", self.caster: "2.0", self.screen: "2"})
        self.assertEqual(resource["emitted_known"], resource["delivered_known"])
        self.assertEqual(resource["emitted_known"]["decimal"], "12")
        self.assertEqual(len(resource["contacts"]), 4)
        self.assertFalse(next(row for row in resource["receivers"] if row["subject"]["id"] == self.caster)["intended"])
        self.fact(self.screen, "located_in", self.zone)
        again = self.preview(self.fireball)
        self.assertEqual(self.increments(again)[self.screen], "6")
        self.assertEqual(len(next(row for row in again["receivers"] if row["subject"]["id"] == self.screen)["contacts"]), 2)
        self.assertEqual(len(again["result"]["effects"]), 4)

    def test_missing_zero_conflicting_properties_recheck_without_spending(self):
        self.setup_response()
        moss_value = WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.sensitivity)
        # An evidenced zero is distinct from a missing or conflicting input.
        self.value(self.moss, self.sensitivity, "0.0", supersedes=str(moss_value.pk))
        zero = self.preview(self.beam)
        self.assertEqual(self.increments(zero)[self.moss], "0")
        self.save_analysis(self.beam)
        conflict = self.value(self.moss, self.sensitivity, "1")
        unresolved = self.preview(self.beam)
        self.assertEqual(next(row for row in unresolved["receivers"] if row["subject"]["id"] == self.moss)["state"], "conflict")
        self.assertEqual(unresolved["result"]["effects"], [])
        self.value(self.moss, self.sensitivity, "0", supersedes=conflict)
        self.assertEqual(self.increments(self.preview(self.beam))[self.moss], "0")

    def test_absent_property_is_rechecked_and_new_response_conflicts_are_explained(self):
        self.setup_response()
        fern = self.entry("Fern", "organism")
        self.value(fern, self.warmth, "0")
        emission = deepcopy(self.emissions[self.beam][1])
        emission["expression"]["bindings"]["contacts"]["value"]["members"].append({"kind": "ref", "ref": {"id": fern, "kind": "organism"}})
        revision, definition = self.declare(self.beam, "emission", emission["expression"], previous=self.emissions[self.beam][0], family=emission["family"])
        self.emissions[self.beam] = revision, definition
        missing = self.preview(self.beam)
        self.assertEqual(next(row for row in missing["receivers"] if row["subject"]["id"] == fern)["state"], "unresolved")
        saved = self.save_analysis(self.beam)
        self.value(fern, self.sensitivity, "0")
        original = WikiResponseEvaluation.objects.get(pk=saved)
        self.assertEqual(WikiResponseEvaluation.objects.filter(check_id=original.check_id).count(), 2)
        self.assertEqual(next(row for row in original.result["receivers"] if row["subject"]["id"] == fern)["state"], "unresolved")
        self.assertEqual(self.increments(self.preview(self.beam))[fern], "0")
        # Two authored exclusive responses are a conflict, not an arbitrary winner.
        second = self.entry("Other warming", "response")
        declaration = deepcopy(self.response_definition)
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag",
                    "definition": {**declaration, "family": str(uuid4()), "entry": second}})
        conflict = self.preview(self.beam)
        self.assertEqual(conflict["result"]["effects"], [])
        self.assertTrue(all(row["state"] == "conflict" for row in conflict["receivers"]))

    def test_conditional_reads_only_the_selected_property_branch(self):
        self.setup_response()
        fern = self.entry("Fern", "organism")
        self.value(fern, self.warmth, "0")
        self.fact(fern, "located_in", self.zone)
        conditional = deepcopy(self.response_expression)
        conditional["args"] = [call("O15", literal("boolean", value=True),
            quantity("0", self.warmth), conditional["args"][0])]
        revision, definition = self.declare(self.response, "response", conditional,
            roles={"receiver": "entity", "delivered": "quantity"}, previous=self.response_revision,
            family=self.response_definition["family"])
        resource = self.preview(self.fireball)
        row = next(row for row in resource["receivers"] if row["subject"]["id"] == fern)
        self.assertEqual(row["state"], "ready")
        self.assertEqual(row["delta"]["decimal"], "0")
        self.assertEqual([read["property_id"] for read in row["properties"]], [self.warmth])
        self.save_analysis(self.fireball)
        conditional["args"][0]["args"][0]["value"]["value"] = False
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": revision,
            "policy": "flag", "definition": {**definition, "expression": conditional}})
        changed = self.preview(self.fireball)
        row = next(row for row in changed["receivers"] if row["subject"]["id"] == fern)
        self.assertEqual(row["state"], "unresolved")
        self.assertEqual(next(read for read in row["properties"] if read["property_id"] == self.sensitivity)["state"], "missing")
        self.assertEqual(changed["result"]["effects"], [])

    def test_saved_response_evidence_retry_stale_and_scope(self):
        self.setup_response()
        command = {"op": "record_response_evidence", "emission_revision": self.emissions[self.beam][0],
            "targets": [self.tile], "tick": 0, "expected_edit": self.edit, "invocation_id": str(uuid4())}
        key, expected = uuid4(), self.edit
        saved = self.post(command, key=key)
        self.assertEqual(saved.status_code, 200, saved.json())
        replay = self.post(command, expected=expected, key=key)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(saved.json(), replay.json())
        self.assertEqual(WikiResponseEvaluation.objects.count(), 1)
        self.assertEqual(self.post(command, expected=expected).status_code, 409)
        changed = {**command, "tick": 1}
        self.assertEqual(self.post(changed, expected=expected, key=key).status_code, 409)
        self.edit = saved.json()["edit_counter"]
        self.assertEqual(self.post(command).status_code, 409)  # stale inner frame
        other = wiki_fixtures.provision("response-outsider")
        browser, token = self.sign_in(other)
        inputs = {key: value for key, value in command.items() if key != "op"}
        inputs["expected_edit"] = self.edit
        denied = browser.post(self.path + "/responses/preview", inputs,
            content_type="application/json", headers={"X-CSRFToken": token})
        self.assertEqual(denied.status_code, 404)
        forbidden_scope = self.browser.post(self.path + "/responses/preview", {**inputs, "perspective": {"kind": "actor", "actor": self.caster}},
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(forbidden_scope.status_code, 400)
        self.assertEqual(WikiResponseEvaluation.objects.count(), 1)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    def test_contact_accounting_preserves_supported_exact_precision(self):
        self.setup_response()
        amount = "123456789012345678901234567890"
        old_revision, old = self.emissions[self.beam]
        expression = deepcopy(old["expression"])
        expression["bindings"]["amount"] = quantity(amount, self.stimulus)
        self.emissions[self.beam] = self.declare(self.beam, "emission", expression,
            previous=old_revision, family=old["family"])
        resource = self.preview(self.beam)
        self.assertEqual(resource["emitted_known"]["decimal"], str(int(amount) * 2))
        self.assertEqual(resource["emitted_known"], resource["delivered_known"])
        self.assertEqual(self.increments(resource)[self.tile], amount)
