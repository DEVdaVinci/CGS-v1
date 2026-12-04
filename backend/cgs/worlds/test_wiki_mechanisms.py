from copy import deepcopy
from uuid import uuid4
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from . import test_wiki as fixtures
from . import test_wiki_action_composition as actions
from .test_wiki_action_composition import ref, role, text
from .test_wiki_expressions import call, literal, quantity
from .wiki_action_composition import evaluate_action
from .wiki_expressions import InvalidExpression
from .wiki_mechanisms import MechanismCompiler, mechanism_preview
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_wire import rule_validator


def milestone(stage, name="completed"):
    return {"kind": "stage_milestone", "stage": stage["id"], "milestone": name}


def output(stage, name="reading"):
    return {"kind": "stage_output", "stage": stage["id"], "port": name}


class MechanismProjectionTests(SimpleTestCase):
    def test_large_revision_or_evidence_scope_returns_a_valid_nonexecutable_resource(self):
        from .wiki_rule_preview import project_author_result, _reason
        identity = str(uuid4())
        frame = {"world": identity, "branch": identity, "source_edit": 0, "perspective": {"kind": "canon"},
            "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}}
        for scope in ("revisions", "evidence"):
            pins = [str(uuid4()) for _ in range(513)]
            reasons = [_reason("MECHANISM_READY", evidence=[{"id": value, "kind": "assertion"} for value in pins] if scope == "evidence" else [])]
            result = project_author_result(frame, revisions=pins if scope == "revisions" else [], reasons=reasons,
                outcome={"type": "mechanism_outputs", "value": {"kind": "boolean", "value": True}},
                effects=[{"operator": "O21", "source_clause": identity, "stage": identity, "arguments": {}}])
            with self.subTest(scope=scope):
                self.assertEqual(result["computation"], "exhausted")
                self.assertEqual(result["coverage"], "partial")
                self.assertEqual(result["effects"], [])
                self.assertIsNone(result["outcome"])
                self.assertTrue(result["outstanding"])
                self.assertTrue(rule_validator("Result").is_valid(result), result)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class MechanismTests(TransactionTestCase):
    setUp = actions.ActionCompositionTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    canon = actions.ActionCompositionTests.canon
    cost = actions.ActionCompositionTests.cost

    def mechanism(self, *, roles=None, outputs=None, expression=None):
        definition = {"format_version": 2, "family": str(uuid4()), "entry": self.entry("Reading mechanism", "process"),
            "purpose": "mechanism", "roles": roles or {}, "outputs": outputs or {}, "result_domain": "proposed_effects",
            "registry": RATING_REGISTRY_V1, "source": [], "effective": {"kind": "constraints", "terms": [
                {"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": expression or literal("boolean", value=True)}
        identity = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "policy": "strict", "definition": definition})
        return identity, definition

    def reader(self):
        return self.mechanism(roles={"value": "quantity:mark"}, outputs={"reading": role("value")})[0]

    def stage(self, revision, inputs=None, *, entry=None, domain="quantity:mark", outputs=True):
        return {"id": str(uuid4()), "mechanism_revision": revision,
            "entry": entry or literal("boolean", value=True), "inputs": inputs or {},
            "outputs": [{"name": "reading", "domain": domain, "multiplicity": "one"}] if outputs else [],
            "support": [], "completion": literal("boolean", value=True), "interrupt_effects": []}

    def composed(self, stages, *, roles=None, expression=None):
        return {"format_version": 2, "family": str(uuid4()), "entry": self.ability, "purpose": "use",
            "result_domain": "proposed_effects", "roles": roles or {"holder": "character"}, "outputs": {},
            "registry": RATING_REGISTRY_V1, "source": [], "effective": {"kind": "constraints", "terms": [
                {"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": expression or literal("boolean", value=True), "stages": stages}

    def evaluate(self, definition, inputs=None):
        return evaluate_action(self.world, self.owner.pk, definition, self.bindings, 20, self.edit, inputs)

    def compile(self, definition):
        from .models import WikiWorld
        return MechanismCompiler(WikiWorld.objects.get(pk=self.world)).definition(definition)

    def test_named_outputs_typed_inputs_wire_and_saved_readback(self):
        revision, definition = self.mechanism(roles={"mass": "quantity:kg"}, outputs={
            "mass": call("O09", role("mass"), quantity("1", "kg")), "description": literal("text", value="Measured")})
        self.assertEqual(self.article(definition["entry"])["mechanism_rules"][0]["definition"], definition)
        frame = {"world": self.world, "branch": self.world, "source_edit": self.edit, "perspective": {"kind": "canon"},
            "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 20}]}}
        request = {"kind": "preview", "version": 1, "purpose": "mechanism", "subject": {"id": definition["entry"], "kind": "process"},
            "definition": {"kind": "saved", "revision": revision}, "bindings": {}, "inputs": {"mass": quantity("2", "kg")["value"]},
            "overlay": [], "frame": frame}
        self.assertTrue(rule_validator("Preview").is_valid(request))
        before = self.canon()
        result = mechanism_preview(self.world, self.owner.pk, definition, request, [revision])
        self.assertTrue(rule_validator("Result").is_valid(result), result)
        self.assertIn(quantity("3", "kg")["value"], result["outcome"]["value"]["members"])
        self.assertEqual(before, self.canon())
        unsupported = deepcopy(request); unsupported["inputs"]["mass"] = quantity("2", "cm")["value"]
        self.assertEqual(mechanism_preview(self.world, self.owner.pk, definition, unsupported, [revision])["computation"], "unsupported")

    def test_survey_join_and_typed_fallback_read_either_reader(self):
        revision = self.reader()
        anchor = self.stage(revision, {"value": quantity("1", "mark")})
        first = self.stage(revision, {"value": quantity("10", "mark")})
        second = self.stage(revision, {"value": quantity("20", "mark")})
        label = self.stage(revision, {"value": quantity("99", "mark")}, entry=literal("boolean", value=False))
        selected = call("O15", milestone(first, "qualified_output"), output(first), output(second))
        marker = self.stage(revision, {"value": selected}, entry=call("O04", milestone(anchor),
            call("O05", milestone(first, "qualified_output"), milestone(second, "qualified_output"))))
        definition = self.composed([marker, second, label, anchor, first], expression=milestone(marker))
        before = self.canon()
        result = self.evaluate(definition)
        self.assertEqual(result[:2], (True, "ACTIVATION_READY"))
        self.assertEqual(sum(reason["code"] == "STAGE_COMPLETED" for reason in result[4]), 4)
        self.assertEqual(sum(reason["code"] == "STAGE_SKIPPED" for reason in result[4]), 1)
        self.assertEqual(before, self.canon())
        first["entry"] = literal("boolean", value=False)
        result = self.evaluate(definition)
        self.assertEqual(result[0], True)
        values = [reason["actual"] for reason in result[4] if reason["code"] == "STAGE_COMPLETED"]
        expected = {"kind": "collection", "members": [{"kind": "text", "value": "reading"}, quantity("20", "mark")["value"]]}
        self.assertTrue(any(expected in value["members"] for value in values))

    def test_missing_port_input_units_and_unguaranteed_path_reject(self):
        revision = self.reader()
        first = self.stage(revision, {"value": quantity("10", "mark")})
        second = self.stage(revision, {"value": quantity("20", "mark")})
        consumer = self.stage(revision, {"value": output(first)}, entry=call("O05", milestone(first), milestone(second)))
        with self.assertRaisesRegex(InvalidExpression, "allowed entry/input path"):
            self.compile(self.composed([first, second, consumer]))
        for change in ("missing", "units", "port"):
            broken = deepcopy(first)
            if change == "missing": broken["inputs"] = {}
            elif change == "units": broken["inputs"]["value"] = quantity("2", "kg")
            else: broken["outputs"][0]["name"] = "absent"
            with self.subTest(change=change), self.assertRaises(InvalidExpression):
                self.compile(self.composed([broken]))

    def test_threshold_counts_distinct_branches_and_cycles_fail(self):
        revision = self.reader()
        first = self.stage(revision, {"value": quantity("1", "mark")})
        second = self.stage(revision, {"value": quantity("2", "mark")})
        threshold = call("O04.at_least", milestone(first), milestone(second), count=quantity("2", "scalar"))
        self.assertTrue(self.evaluate(self.composed([first, second], expression=threshold))[0])
        threshold["bindings"]["count"] = quantity("2.0", "scalar")
        self.assertTrue(self.evaluate(self.composed([first, second], expression=threshold))[0])
        threshold["args"][1] = milestone(first)
        with self.assertRaises(InvalidExpression): self.compile(self.composed([first, second], expression=threshold))
        first["entry"], second["entry"] = milestone(second), milestone(first)
        with self.assertRaisesRegex(InvalidExpression, "cycles"):
            self.compile(self.composed([first, second]))

    def test_pending_unknown_closed_and_independent_support(self):
        revision = self.reader()
        first = self.stage(revision, {"value": quantity("1", "mark")})
        first["completion"] = literal("boolean", value=False)
        second = self.stage(revision, {"value": output(first)}, entry=milestone(first))
        result = self.evaluate(self.composed([first, second]))
        self.assertIn("STAGE_PENDING", [reason["code"] for reason in result[4]])
        self.assertIn("STAGE_WAITING", [reason["code"] for reason in result[4]])
        first["support"] = [role("left")]
        second = self.stage(revision, {"value": quantity("2", "mark")})
        second["support"] = [role("right")]
        definition = self.composed([first, second], roles={"holder": "character", "left": "boolean", "right": "boolean"})
        result = self.evaluate(definition, {"left": {"kind": "boolean", "value": False}, "right": {"kind": "boolean", "value": True}})
        self.assertIn("STAGE_INTERRUPTED", [reason["code"] for reason in result[4]])
        self.assertIn("STAGE_COMPLETED", [reason["code"] for reason in result[4]])
        result = self.evaluate(definition, {"left": {"kind": "unknown", "reason": "Missing posture"}, "right": {"kind": "boolean", "value": True}})
        self.assertIn("STAGE_UNRESOLVED", [reason["code"] for reason in result[4]])

    def test_shared_calls_pin_revisions_and_cannot_hide_effects_in_formula(self):
        revision, mechanism = self.mechanism(roles={"mass": "quantity:kg"}, outputs={"mass": call("O09", role("mass"), quantity("1", "kg"))})
        invoke = call("O24", definition=ref("definition_revision", revision), output=text("mass"), mass=quantity("2", "kg"))
        effect = call("O17", subject=ref("item", self.item), field=text("mass_kg"), value=invoke)
        definition = self.composed([], expression=call("O23", effect))
        self.assertEqual(self.evaluate(definition)[3][0]["arguments"]["after"]["decimal"], "3")
        amended = deepcopy(mechanism); amended["outputs"]["mass"]["args"][1] = quantity("9", "kg")
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": revision, "policy": "strict", "definition": amended})
        self.assertEqual(self.evaluate(definition)[3][0]["arguments"]["after"]["decimal"], "3")
        effectful, _ = self.mechanism(roles={"holder": "character", "mass": "quantity:kg"},
            outputs={"mass": role("mass")}, expression=call("O23", self.cost()))
        invoke["bindings"]["definition"] = ref("definition_revision", effectful)
        invoke["bindings"]["holder"] = role()
        with self.assertRaisesRegex(InvalidExpression, "Invoke effects"): self.compile(definition)

    @override_settings(WIKI_MODIFIER_SUPPORT_WRITES=True)
    def test_parallel_stages_preserve_separate_sources_for_one_status(self):
        other = self.entry("Ward clasp", "item")
        apply_status = call("O22", subject=role("recipient"), status=ref("status_def", self.status),
            contributor=role("item"), combination=text("any_active"), duration=quantity("3", "tick"))
        revision, _ = self.mechanism(roles={"recipient": "character", "item": "item"},
            expression=call("O23", apply_status))
        with self.settings(WIKI_MODIFIER_SUPPORT_WRITES=False):
            from .models import WikiRuleRevision
            definition = WikiRuleRevision.objects.get(pk=revision).definition
            rejected = self.post({"op": "save_definition_revision", "version": 1, "supersedes": revision,
                "policy": "strict", "definition": definition}, expected=self.edit, key=uuid4())
            self.assertEqual(rejected.status_code, 503, rejected.json())
        stages = [self.stage(revision, {"recipient": role(), "item": ref("item", item)}, outputs=False)
                  for item in (self.item, other)]
        before = self.canon()
        result = self.evaluate(self.composed(stages))
        self.assertEqual(result[:2], (True, "ACTIVATION_READY"))
        self.assertCountEqual([row["arguments"]["contributor"]["ref"]["id"] for row in result[3]], [self.item, other])
        self.assertEqual(self.canon(), before)

    def test_concurrent_costs_need_authored_order_and_sequential_costs_share_balance(self):
        debit = self.cost(); debit["bindings"]["payer"] = role("payer")
        revision, _ = self.mechanism(roles={"payer": "character"}, expression=call("O23", debit))
        first = self.stage(revision, {"payer": role()}, outputs=False)
        second = self.stage(revision, {"payer": role()}, outputs=False)
        before = self.canon()
        self.assertEqual(self.evaluate(self.composed([first, second]))[:2], (None, "AMBIGUOUS_PARALLEL_WRITE"))
        self.assertEqual(before, self.canon())
        second["entry"] = milestone(first)
        result = self.evaluate(self.composed([first, second]))
        self.assertEqual([effect["arguments"]["after"]["decimal"] for effect in result[3]], ["8", "4"])
        self.assertEqual(before, self.canon())

    def test_completion_can_wait_for_a_consumer_of_qualified_outputs(self):
        revision = self.reader()
        producer = self.stage(revision, {"value": quantity("10", "mark")})
        available = call("O01.available", output(producer))
        consumer = self.stage(revision, {"value": output(producer)}, entry=available)
        producer["completion"] = milestone(consumer)
        result = self.evaluate(self.composed([producer, consumer], expression=milestone(producer)))
        self.assertIs(result[0], True)
        self.assertEqual(sum(reason["code"] == "STAGE_COMPLETED" for reason in result[4]), 2)

    def test_explicit_output_preference_can_use_known_b_without_declaring_unknown_a_failed(self):
        revision, _ = self.mechanism(roles={"qualifies": "boolean", "value": "quantity:mark"},
            outputs={"reading": role("value")}, expression=role("qualifies"))
        first = self.stage(revision, {"qualifies": role("quality"), "value": quantity("10", "mark")})
        second = self.stage(revision, {"qualifies": literal("boolean", value=True), "value": quantity("20", "mark")})
        choice = call("O01.first_resolved", output(first), output(second))
        marker = self.stage(self.reader(), {"value": choice}, entry=call("O05", milestone(first, "qualified_output"), milestone(second, "qualified_output")))
        definition = self.composed([first, second, marker], roles={"holder": "character", "quality": "boolean"}, expression=milestone(marker))
        result = self.evaluate(definition, {"quality": {"kind": "unknown", "reason": "Unresolved reading quality"}})
        self.assertIs(result[0], True)
        self.assertNotIn("STAGE_FAILED", [reason["code"] for reason in result[4]])
        selection = next(reason for reason in result[4] if reason["code"] == "OUTPUT_PREFERENCE_SELECTED")
        self.assertIn(quantity("20", "mark")["value"], selection["actual"]["members"])
        result = self.evaluate(definition, {"quality": {"kind": "boolean", "value": True}})
        selection = next(reason for reason in result[4] if reason["code"] == "OUTPUT_PREFERENCE_SELECTED")
        self.assertIn(quantity("10", "mark")["value"], selection["actual"]["members"])

    def test_named_partial_output_is_available_without_inventing_other_outputs(self):
        hand = self.entry("Hand", "body_part")
        revision, _ = self.mechanism(roles={"subject": "character", "value": "quantity:mark"}, outputs={
            "reading": role("value"), "annotation": call("O02", subject=role("subject"), field=text("condition"), qualifier=ref("body_part", hand))})
        producer = self.stage(revision, {"subject": role(), "value": quantity("10", "mark")})
        producer["outputs"].append({"name": "annotation", "domain": "text", "multiplicity": "one"})
        consumer = self.stage(self.reader(), {"value": output(producer)}, entry=call("O01.available", output(producer)))
        result = self.evaluate(self.composed([producer, consumer], expression=milestone(consumer)))
        self.assertIs(result[0], True)
        self.assertEqual(sum(reason["code"] == "STAGE_UNRESOLVED" for reason in result[4]), 1)
        self.assertEqual(sum(reason["code"] == "STAGE_COMPLETED" for reason in result[4]), 1)

    def test_dead_conditional_links_and_redundant_gates_do_not_order_competing_costs(self):
        debit = self.cost(); debit["bindings"]["payer"] = role("payer")
        first_revision, _ = self.mechanism(roles={"payer": "character"}, outputs={"reading": quantity("1", "mark")}, expression=call("O23", debit))
        next_debit = self.cost(); next_debit["bindings"]["payer"] = role("payer")
        next_revision, _ = self.mechanism(roles={"payer": "character", "seed": "quantity:mark"}, expression=call("O23", next_debit))
        first = self.stage(first_revision, {"payer": role()})
        second = self.stage(next_revision, {"payer": role(), "seed": call("O15", literal("boolean", value=False), output(first), quantity("1", "mark"))}, outputs=False)
        conflict = self.evaluate(self.composed([first, second]))
        self.assertIsNone(conflict[0])
        self.assertIn(conflict[1], ("AMBIGUOUS_PARALLEL_READ", "AMBIGUOUS_PARALLEL_WRITE"))
        self.assertEqual(conflict[3], [])
        second["entry"] = call("O05", milestone(first), literal("boolean", value=True))
        second["inputs"]["seed"] = quantity("1", "mark")
        self.assertEqual(self.evaluate(self.composed([first, second]))[:2], (None, "AMBIGUOUS_PARALLEL_READ"))

    def test_false_support_is_decisive_despite_another_unknown_support(self):
        first = self.stage(self.reader(), {"value": quantity("1", "mark")})
        first["support"] = [literal("boolean", value=False), role("uncertain")]
        second = self.stage(first["mechanism_revision"], {"value": quantity("2", "mark")})
        definition = self.composed([first, second], roles={"holder": "character", "uncertain": "boolean"})
        result = self.evaluate(definition, {"uncertain": {"kind": "unknown", "reason": "Missing support evidence"}})
        codes = [reason["code"] for reason in result[4]]
        self.assertIn("STAGE_INTERRUPTED", codes)
        self.assertIn("STAGE_COMPLETED", codes)

    def test_proposed_debit_cannot_overwrite_a_later_consumer_debit(self):
        debit = self.cost(); debit["bindings"]["payer"] = role("payer")
        revision, _ = self.mechanism(roles={"payer": "character", "seed": "quantity:mark"},
            outputs={"reading": quantity("1", "mark")}, expression=call("O23", debit))
        producer = self.stage(revision, {"payer": role(), "seed": quantity("1", "mark")})
        consumer = self.stage(revision, {"payer": role(), "seed": output(producer)}, entry=call("O01.available", output(producer)))
        producer["completion"] = milestone(consumer)
        before = self.canon()
        self.assertEqual(self.evaluate(self.composed([producer, consumer]))[:2], (None, "STALE_WORKING_PROPOSAL"))
        self.assertEqual(before, self.canon())

    def test_calculation_failure_stays_unresolved_instead_of_selecting_failed_branch(self):
        revision, _ = self.mechanism(roles={"divisor": "quantity:scalar"}, outputs={
            "reading": call("O12", quantity("1", "mark"), role("divisor"))})
        first = self.stage(revision, {"divisor": quantity("0", "scalar")})
        second = self.stage(self.reader(), {"value": quantity("2", "mark")})
        failure = self.stage(second["mechanism_revision"], {"value": quantity("99", "mark")}, entry=milestone(first, "failed"))
        result = self.evaluate(self.composed([first, second, failure]))
        codes = [reason["code"] for reason in result[4]]
        self.assertIn("STAGE_CALCULATION_UNSUPPORTED", codes)
        self.assertNotIn("STAGE_FAILED", codes)
        self.assertIn("STAGE_COMPLETED", codes)

    def test_optional_cardinality_is_proven_and_nested_foreign_references_are_rejected(self):
        revision, _ = self.mechanism(outputs={"reading": literal("collection", members=[quantity("1", "mark")["value"], quantity("2", "mark")["value"]])})
        stage = self.stage(revision)
        stage["outputs"][0]["multiplicity"] = "optional"
        with self.assertRaisesRegex(InvalidExpression, "at most one"):
            self.compile(self.composed([stage]))
        from .models import WikiRuleRevision, WikiWorld
        definition = {"format_version": 2, "family": str(uuid4()), "entry": self.ability, "purpose": "mechanism", "roles": {},
            "outputs": {"places": literal("collection", members=[ref("place", str(uuid4()))["value"]])},
            "expression": literal("boolean", value=True), "result_domain": "proposed_effects", "source": [],
            "registry": RATING_REGISTRY_V1, "effective": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 20}]}}
        count = WikiRuleRevision.objects.count()
        response = self.post({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict", "definition": definition})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(WikiRuleRevision.objects.count(), count)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
