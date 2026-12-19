from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from .models import MutationReceipt, WikiAssertion, WikiWorld
from .test_wiki_action_composition import ref, role, text
from .test_wiki_expressions import call, quantity
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_wire import actor_validator


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ActorMechanismTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.holder = self.entry("Mira", "person")
        self.resource = self.entry("Focus", "resource")
        self.balance = self.fact(self.holder, "resource_amount", "12", qualifier_id=self.resource)
        self.child_definition = self.definition("Fee", {"holder": "character", "amount": "quantity:" + self.resource},
            call("O16", payer=role(), resource=ref("resource", self.resource), amount=role("amount")))
        self.child = self.save(self.child_definition)
        self.root_definition = self.definition("Two fees", {"holder": "character", "fee": "quantity:" + self.resource}, call("O23",
            call("O24", definition=ref("definition_revision", self.child), holder=role(), amount=role("fee")),
            call("O24", definition=ref("definition_revision", self.child), holder=role(), amount=role("fee"))))
        self.root = self.save(self.root_definition)
        self.lesson = self.teach(self.root)

    def definition(self, name, roles, expression):
        return {"format_version": 2, "family": str(uuid4()), "entry": self.entry(name, "process"), "purpose": "mechanism",
            "result_domain": "proposed_effects", "roles": roles, "registry": RATING_REGISTRY_V1, "source": [],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": expression, "outputs": {"remaining": call("O02", subject=role(), field=text("resource_amount"), qualifier=ref("resource", self.resource))}}

    def save(self, definition):
        return self.apply({"op": "save_definition_revision", "version": 1, "definition": definition, "supersedes": None, "policy": "flag"})

    def teach(self, revision, learned=5):
        return self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": "definition_revision", "source_id": revision, "learned_at": learned})

    def observe(self):
        return self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
            "source_id": self.balance, "learned_at": 5, "about_tick": 0})

    def preview(self, *, key=None, **changes):
        request = {"kind": "actor_preview", "version": 2, "actor": self.holder, "definition_observation": self.lesson,
            "learned_by": 5, "tick": 0, "bindings": {"holder": {"id": self.holder, "kind": "character"}},
            "inputs": {"fee": quantity("4", self.resource)["value"]}, **changes}
        response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": str(key or uuid4())})
        self.assertEqual(response.status_code, 200, response.json())
        actor_validator("ActorResult").validate(response.json())
        return response.json()

    def canon(self):
        return (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(),
            list(WikiAssertion.objects.order_by("pk").values_list("pk", "value", "from_tick", "until_tick")))

    def test_early_vertical_case_requires_separate_body_and_balance_disclosure_and_ignores_private_canonical_edits(self):
        missing = self.preview()
        self.assertEqual(missing["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(missing["effects"], [])
        self.assertEqual(missing["reasons"][0]["code"], "MECHANISM_KNOWLEDGE_REQUIRED")
        child_lesson = self.teach(self.child)
        missing_balance = self.preview()
        self.assertEqual(missing_balance["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(missing_balance["effects"], [])
        self.assertEqual(missing_balance["reasons"][0]["code"], "BALANCE_UNRESOLVED")
        observation = self.observe()
        before = self.canon()
        with patch("cgs.worlds.wiki_action_composition.effective_values", side_effect=AssertionError("Canonical values read")), patch(
                "cgs.worlds.wiki.unit_at", side_effect=AssertionError("Canonical units read")):
            ready = self.preview()
        self.assertEqual(before, self.canon())
        self.assertEqual(ready["reasons"][0]["code"], "MECHANISM_READY")
        self.assertEqual([(item["arguments"]["before"]["decimal"], item["arguments"]["after"]["decimal"]) for item in ready["effects"]], [("12", "8"), ("8", "4")])
        self.assertEqual(set(ready["revisions"]), {self.root, self.child})
        for identity, kind in ((child_lesson, "artifact_observation"), (observation, "observation")):
            self.assertIn({"id": identity, "kind": kind}, ready["visible_dependencies"])
        self.apply({"op": "correct_fact", "assertion_id": self.balance, "value": "2"})
        self.fact(self.resource, "unit", "Private unit label", author_only=True)
        self.assertEqual(self.preview(), ready)
        self.assertEqual(WikiAssertion.objects.get(pk=self.balance).value, "2")

    def ready(self):
        self.teach(self.child)
        self.observe()

    def test_required_failure_retains_provisional_evidence_without_executable_effects(self):
        self.ready()
        result = self.preview(inputs={"fee": quantity("7", self.resource)["value"]})
        self.assertEqual(result["effects"], [])
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(result["reasons"][0]["code"], "INSUFFICIENT_RESOURCE")
        self.assertEqual(result["reasons"][0]["actual"]["decimal"], "5")
        self.assertEqual(result["reasons"][0]["expected"]["decimal"], "7")
        self.assertTrue(any(row["code"] == "PROVISIONAL_STEP" for row in result["reasons"]))

    def test_child_revision_pin_and_actor_capture_survive_a_new_canonical_revision(self):
        self.ready()
        before = self.preview()
        changed = deepcopy(self.child_definition)
        changed["expression"]["bindings"]["amount"] = quantity("10", self.resource)
        replacement = self.apply({"op": "save_definition_revision", "version": 1, "definition": changed,
            "supersedes": self.child, "policy": "flag"})
        self.teach(replacement)
        self.assertEqual(self.preview(), before)

    def test_named_stage_outputs_join_from_independently_taught_body_without_canonical_reads(self):
        from .test_wiki_expressions import literal
        reader = self.definition("Reader", {"value": "quantity:mark"}, literal("boolean", value=True))
        reader["outputs"] = {"reading": role("value")}
        revision = self.save(reader)
        def stage(amount):
            return {"id": str(uuid4()), "name": "Reading " + amount, "mechanism_revision": revision,
                "entry": literal("boolean", value=True), "inputs": {"value": quantity(amount, "mark")},
                "outputs": [{"name": "reading", "domain": "quantity:mark", "multiplicity": "one"}],
                "support": [], "completion": literal("boolean", value=True), "interrupt_effects": []}
        first, second = stage("3"), stage("4")
        root = self.definition("Joined readings", {}, call("O04",
            {"kind": "stage_milestone", "stage": first["id"], "milestone": "completed"},
            {"kind": "stage_milestone", "stage": second["id"], "milestone": "completed"}))
        root["stages"] = [first, second]
        root["outputs"] = {"total": call("O09", {"kind": "stage_output", "stage": first["id"], "port": "reading"},
            {"kind": "stage_output", "stage": second["id"], "port": "reading"})}
        self.lesson = self.teach(self.save(root))
        self.assertEqual(self.preview(bindings={}, inputs={})["outcome"]["value"]["kind"], "unknown")
        self.teach(revision)
        with patch("cgs.worlds.wiki_action_composition.effective_values", side_effect=AssertionError("Canonical values read")):
            result = self.preview(bindings={}, inputs={})
        self.assertEqual(result["reasons"][0]["code"], "MECHANISM_READY")
        self.assertEqual(result["outcome"]["value"]["members"][1], quantity("7", "mark")["value"])
        self.assertEqual(sum(row["code"] == "STAGE_COMPLETED" for row in result["reasons"]), 2)

    def test_unsupported_stage_calculation_cannot_publish_a_complete_effect_bundle(self):
        from .test_wiki_expressions import literal
        self.ready()
        reader = self.definition("Inexact reader", {}, literal("boolean", value=True))
        reader["outputs"] = {"reading": call("O12", quantity("1", "mark"), quantity("3", "scalar"))}
        revision = self.save(reader)
        self.teach(revision)
        root = self.definition("Fee with inexact stage", {"holder": "character"},
            call("O16", payer=role(), resource=ref("resource", self.resource), amount=quantity("4", self.resource)))
        root["outputs"] = {}
        root["stages"] = [{"id": str(uuid4()), "name": "Inexact reading", "mechanism_revision": revision,
            "entry": literal("boolean", value=True), "inputs": {},
            "outputs": [{"name": "reading", "domain": "quantity:mark", "multiplicity": "one"}],
            "support": [], "completion": literal("boolean", value=True), "interrupt_effects": []}]
        self.lesson = self.teach(self.save(root))
        before = self.canon()
        result = self.preview(inputs={})
        self.assertIn("STAGE_CALCULATION_UNSUPPORTED", [row["code"] for row in result["reasons"]])
        self.assertEqual(result["computation"], "unsupported")
        self.assertIsNone(result["outcome"])
        self.assertEqual(result["effects"], [])
        self.assertEqual(self.canon(), before)

    def test_typed_reference_and_collection_inputs_obey_actor_identity_scope(self):
        from .test_wiki_expressions import literal
        peer = self.entry("Tarin", "person")
        definition = self.definition("Typed echo", {"subject": "character", "values": "many:quantity:mark", "label": "text", "ready": "boolean"}, literal("boolean", value=True))
        definition["outputs"] = {name: role(name) for name in definition["roles"]}
        self.lesson = self.teach(self.save(definition))
        result = self.preview(bindings={"subject": {"id": self.holder, "kind": "character"}}, inputs={
            "values": {"kind": "collection", "members": [quantity("1", "mark")["value"], quantity("2", "mark")["value"]]},
            "label": {"kind": "text", "value": "Readings"}, "ready": {"kind": "boolean", "value": True}})
        self.assertEqual(result["reasons"][0]["code"], "MECHANISM_READY")
        request = {"kind": "actor_preview", "version": 2, "actor": self.holder, "definition_observation": self.lesson,
            "learned_by": 5, "tick": 0, "bindings": {"subject": {"id": peer, "kind": "character"}},
            "inputs": {"values": {"kind": "collection", "members": []}, "label": {"kind": "text", "value": "Readings"}, "ready": {"kind": "boolean", "value": True}}}
        response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 404)

    def test_unobserved_relationship_frontier_does_not_use_canonical_absence_as_complete_coverage(self):
        origin, destination = self.entry("Court", "place"), self.entry("Hall", "place")
        position = self.fact(self.holder, "located_in", origin)
        self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion", "source_id": position, "about_tick": 0, "learned_at": 5})
        definition = self.definition("Known move", {"holder": "character"}, call("O21", subject=role(), destination=ref("place", destination)))
        definition["outputs"] = {}
        self.lesson = self.teach(self.save(definition))
        result = self.preview(inputs={})
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(result["effects"], [])

    @override_settings(WIKI_POSITION_WRITES=True)
    def test_disclosed_place_is_readable_but_does_not_disclose_a_private_waypoint(self):
        from .test_wiki_action_composition import ActionCompositionTests
        from .test_wiki_expressions import literal
        self.origin, self.destination = self.entry("Court"), self.entry("Hall")
        location = self.fact(self.holder, "located_in", self.origin)
        route, position = ActionCompositionTests.crossing(self)
        identity = self.apply(position)
        read = self.definition("Read location", {"holder": "character"}, literal("boolean", value=True))
        read["outputs"] = {"place": call("O02", subject=role(), field=text("located_in"))}
        self.lesson = self.teach(self.save(read), 21)
        request = {"tick": 20, "learned_by": 21, "inputs": {}}
        hidden = self.preview(**request)
        self.assertNotIn(self.origin, str(hidden))
        self.assertEqual(hidden["outcome"]["value"]["members"][1]["kind"], "unknown")
        disclosed = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
            "source_id": location, "learned_at": 21, "about_tick": 20})
        known = self.preview(**request)
        self.assertEqual(known["outcome"]["value"]["members"][1]["ref"]["id"], self.origin)
        self.assertIn({"id": disclosed, "kind": "observation"}, known["visible_dependencies"])
        move = self.definition("Attempt crossing", {"holder": "character"}, call("O23", ActionCompositionTests.leg(self, route)))
        move.pop("outputs")
        self.lesson = self.teach(self.save(move), 21)
        with patch("cgs.worlds.wiki_layouts.traversal_snapshot", side_effect=AssertionError("Canonical route read")):
            result = self.preview(**request)
            self.assertEqual(result["effects"], [])
            self.assertEqual(result["reasons"][0]["code"], "POSITION_UNRESOLVED")
            for private in (position["point_id"], identity, position["source_id"], route["to_point"]):
                self.assertNotIn(private, str(result))
            self.apply({**route, "bidirectional": False})
            self.assertEqual(self.preview(**request), result)

    def test_registered_controller_can_be_taught_without_teaching_storage_or_other_controllers(self):
        from .test_wiki_expressions import literal
        store = self.entry("Device", "item")
        other = self.entry("Other operator", "person")
        amount = self.fact(store, "resource_amount", "4", qualifier_id=self.resource)
        registration = self.fact(store, "resource_controller", self.holder, qualifier_id=self.resource)
        second = self.fact(store, "resource_controller", other, qualifier_id=self.resource, author_only=True)
        read = self.definition("Registration", {"holder": "character"}, literal("boolean", value=True))
        read["outputs"] = {"control": call("O07", subject=ref("item", store), field=text("resource_controller"),
            qualifier=ref("resource", self.resource), target=role(), coverage=literal("boolean", value=False))}
        self.lesson = self.teach(self.save(read))
        hidden = self.preview(inputs={})
        self.assertEqual(hidden["outcome"]["value"]["members"][1]["kind"], "unknown")
        taught = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
            "source_id": registration, "learned_at": 5, "about_tick": 0})
        known = self.preview(inputs={})
        self.assertEqual(known["outcome"]["value"]["members"][1], {"kind": "boolean", "value": True})
        self.assertIn({"id": taught, "kind": "observation"}, known["visible_dependencies"])
        for private in (other, second, amount):
            self.assertNotIn(private, str(known))
        self.apply({"op": "correct_fact", "assertion_id": amount, "value": "8"})
        self.assertEqual(self.preview(inputs={}), known)

    def test_movement_amount_requires_disclosure_and_keeps_its_captured_nominal_unit(self):
        from .test_wiki_expressions import literal
        movement = self.entry("Private movement", "resource_mv")
        private_amount = self.fact(movement, "movement_amount", "99", qualifier_id=self.resource, author_only=True)
        amount = self.fact(movement, "movement_amount", "7", qualifier_id=self.resource)
        definition = self.definition("Disclosed movement reading", {}, literal("boolean", value=True))
        definition["outputs"] = {"amount": call("O02", subject=ref("resource_mv", movement),
            field=text("movement_amount"), qualifier=ref("resource", self.resource))}
        self.lesson = self.teach(self.save(definition))
        hidden = self.preview(bindings={}, inputs={})
        self.assertEqual(hidden["outcome"]["value"]["members"][1]["kind"], "unknown")
        self.assertNotIn(amount, str(hidden))
        self.assertNotIn(private_amount, str(hidden))
        observation = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
            "source_id": amount, "learned_at": 5, "about_tick": 0})
        before = self.canon()
        with patch("cgs.worlds.wiki_action_composition.effective_values", side_effect=AssertionError("Canonical values read")), patch(
                "cgs.worlds.wiki.unit_at", side_effect=AssertionError("Canonical units read")):
            disclosed = self.preview(bindings={}, inputs={})
        self.assertEqual(disclosed["outcome"]["value"]["members"][1], quantity("7", self.resource)["value"])
        self.assertIn({"id": observation, "kind": "observation"}, disclosed["visible_dependencies"])
        self.assertEqual(self.canon(), before)
        self.apply({"op": "correct_fact", "assertion_id": private_amount, "value": "100"})
        self.assertEqual(self.preview(bindings={}, inputs={}), disclosed)
        self.apply({"op": "correct_fact", "assertion_id": amount, "value": "88"})
        self.assertEqual(self.preview(bindings={}, inputs={}), disclosed)

    def test_taught_conditional_values_keep_output_identity_and_only_use_permitted_evidence(self):
        from .models import WikiRuleWork
        from .test_wiki_expressions import literal
        from .wiki_actor_mechanisms import ActorWorkingFrame, evaluate_actor_mechanism

        sample = self.entry("Measured sample", "item")
        reserve = self.entry("Reserve sample", "item")
        measured = self.fact(sample, "mass_kg", "2")
        private = self.fact(reserve, "mass_kg", "762", author_only=True)
        def condition():
            return call("O03.GE", call("O02", subject=ref("item", sample), field=text("mass_kg")), quantity("10"))
        definition = self.definition("Two possible measurements", {}, literal("boolean", value=True))
        definition["outputs"] = {
            "mass": call("O15", condition(), quantity("1"), quantity("0.5")),
            "reserve": call("O15", condition(), call("O02", subject=ref("item", reserve), field=text("mass_kg")), quantity("2")),
        }
        revision = self.save(definition)
        lesson = self.teach(revision)
        key = uuid4()
        before = self.canon()
        read_original = ActorWorkingFrame.read
        def only_observed_condition(frame, subject, field, qualifier):
            self.assertEqual(subject["id"], sample, "An open branch was evaluated.")
            return read_original(frame, subject, field, qualifier)

        with patch.object(ActorWorkingFrame, "read", only_observed_condition), patch(
                "cgs.worlds.wiki_action_composition.effective_values", side_effect=AssertionError("Canonical values read")):
            unknown = self.preview(key=key, definition_observation=lesson, bindings={}, inputs={})
        self.assertEqual(unknown["reasons"][0]["code"], "MECHANISM_OUTPUT_UNRESOLVED")
        self.assertEqual(unknown["effects"], [])
        choices = {}
        for item in unknown["reasons"]:
            if item["code"] == "CONDITIONAL_VALUE_ALTERNATIVES":
                members = item["actual"]["members"]
                pairs = dict((key["value"], value) for key, value in zip(members[::2], members[1::2]))
                choices[pairs["output"]["value"]] = pairs
                self.assertEqual(item["evidence"], [])
        self.assertEqual(set(choices), {"mass", "reserve"})
        self.assertEqual(choices["mass"]["when_true"], quantity("1")["value"])
        self.assertEqual(choices["mass"]["when_false"], quantity("0.5")["value"])
        self.assertEqual(choices["reserve"]["when_true"]["kind"], "unknown")
        self.assertIn("O02", choices["reserve"]["when_true"]["reason"])
        self.assertEqual(choices["reserve"]["when_false"], quantity("2")["value"])
        self.assertEqual(unknown["visible_dependencies"], [{"id": lesson, "kind": "artifact_observation"}])
        self.assertNotIn(private, str(unknown))
        self.assertNotIn("'decimal': '762'", str(unknown))
        self.assertEqual(self.canon(), before)

        retained = WikiRuleWork.objects.get(payload__preview_key=str(key))
        legacy = dict(retained.payload["request"])
        legacy.pop("_conditional_value_profile")
        prior_result = evaluate_actor_mechanism(self.world, self.owner.pk, legacy)["public"]
        self.assertEqual(prior_result["outcome"], unknown["outcome"])
        self.assertFalse(any(row["code"] == "CONDITIONAL_VALUE_ALTERNATIVES" for row in prior_result["reasons"]))

        observation = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
            "source_id": measured, "learned_at": 7, "about_tick": 0})
        self.apply({"op": "correct_fact", "assertion_id": private, "value": "763"})
        with patch.object(ActorWorkingFrame, "read", only_observed_condition):
            known = self.preview(definition_observation=lesson, learned_by=7, bindings={}, inputs={})
        self.assertEqual(known["reasons"][0]["code"], "MECHANISM_READY")
        self.assertEqual(known["effects"], [])
        values = known["outcome"]["value"]["members"]
        self.assertEqual(dict((key["value"], value) for key, value in zip(values[::2], values[1::2])),
            {"mass": quantity("0.5")["value"], "reserve": quantity("2")["value"]})
        self.assertIn({"id": observation, "kind": "observation"}, known["visible_dependencies"])
        self.assertFalse(any(row["code"] == "CONDITIONAL_VALUE_ALTERNATIVES" for row in known["reasons"]))
        self.assertEqual(self.preview(key=key, definition_observation=lesson, bindings={}, inputs={}), unknown)

    def test_unlearned_child_body_is_never_a_conditional_value(self):
        from .test_wiki_expressions import literal

        child = self.definition("Unread calibration", {}, literal("boolean", value=True))
        child["outputs"] = {"reading": quantity("349")}
        child_revision = self.save(child)
        root = self.definition("Taught conditional calibration", {"selection": "boolean"}, literal("boolean", value=True))
        root["outputs"] = {"reading": call("O15", role("selection"),
            call("O24", definition=ref("definition_revision", child_revision), output=text("reading")), quantity("2"))}
        lesson = self.teach(self.save(root))
        inputs = {"selection": {"kind": "unknown", "reason": "Calibration has no selection."}}
        missing = self.preview(definition_observation=lesson, bindings={}, inputs=inputs)
        self.assertEqual(missing["reasons"][0]["code"], "MECHANISM_KNOWLEDGE_REQUIRED")
        self.assertFalse(any(row["code"] == "CONDITIONAL_VALUE_ALTERNATIVES" for row in missing["reasons"]))
        self.assertNotIn("'decimal': '349'", str(missing))
        self.teach(child_revision)
        reviewed = self.preview(definition_observation=lesson, bindings={}, inputs=inputs)
        choice, = [row for row in reviewed["reasons"] if row["code"] == "CONDITIONAL_VALUE_ALTERNATIVES"]
        self.assertIn("O24", str(choice["actual"]))
        self.assertNotIn("'decimal': '349'", str(reviewed))
        self.assertEqual(reviewed["effects"], [])

    def test_mixed_unit_taught_output_retains_both_readings_without_inference(self):
        from .test_wiki_expressions import literal

        definition = self.definition("Taught unlike measurements", {"selection": "boolean"}, literal("boolean", value=True))
        definition["outputs"] = {"reading": call("O15", role("selection"), quantity("1"), quantity("2", "cm"))}
        lesson = self.teach(self.save(definition))
        for selected in ({"kind": "unknown", "reason": "Selection unavailable"}, {"kind": "boolean", "value": True}):
            preview = self.preview(definition_observation=lesson, bindings={}, inputs={"selection": selected})
            self.assertEqual(preview["reasons"][0]["code"], "MECHANISM_OUTPUT_UNRESOLVED")
            self.assertEqual(preview["outcome"]["value"]["members"][1]["kind"], "unknown")
            self.assertEqual(preview["effects"], [])
            reason, = [row for row in preview["reasons"] if row["code"] == "CONDITIONAL_VALUE_ALTERNATIVES"]
            members = reason["actual"]["members"]
            pairs = dict((key["value"], value) for key, value in zip(members[::2], members[1::2]))
            self.assertEqual(pairs, {
                "output": {"kind": "text", "value": "reading"},
                "needs_common_unit": {"kind": "boolean", "value": True},
                "when_true": quantity("1")["value"], "when_false": quantity("2", "cm")["value"],
            })

    def test_existing_pure_profile_request_is_not_silently_upgraded_to_composition(self):
        from .models import WikiRuleWork
        from .services import digest_json
        from .wiki_preview_work import preview_result, run_claimed_preview
        self.ready()
        claims = []
        def hold(claim):
            claims.append(claim)
            return preview_result(self.world, self.owner.pk, claim.work_id)
        with patch("cgs.worlds.wiki_work_process.resume_isolated_preview", side_effect=hold):
            response = self.browser.post(self.path + "/actor-previews", {
                "kind": "actor_preview", "version": 2, "actor": self.holder, "definition_observation": self.lesson,
                "learned_by": 5, "tick": 0, "bindings": {"holder": {"id": self.holder, "kind": "character"}},
                "inputs": {"fee": quantity("4", self.resource)["value"]}}, content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 202)
        work = WikiRuleWork.objects.get(pk=claims[0].work_id)
        work.payload["request"]["_actor_profile"] = "actor-pure-v2.1"
        work.payload["preview_digest"] = digest_json(work.payload["request"])
        work.save(update_fields=["payload"])
        legacy = run_claimed_preview(claims[0])
        self.assertEqual(legacy["computation"], "unsupported")
        self.assertEqual(legacy["effects"], [])
        self.assertEqual(self.preview()["reasons"][0]["code"], "MECHANISM_READY")
