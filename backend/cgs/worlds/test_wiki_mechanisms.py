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
    def test_author_truth_survives_display_boundaries_with_full_evidence(self):
        from .wiki_rule_preview import project_author_result, _reason
        identity = str(uuid4())
        frame = {"world": identity, "branch": identity, "source_edit": 0, "perspective": {"kind": "canon"},
            "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}}
        pins = [str(uuid4()) for _ in range(512)]
        for count in (99, 100, 101, 111, 512):
            for value in (True, False):
                with self.subTest(count=count, value=value):
                    reasons = [_reason("CONDITION_MET") for _ in range(count - 1)]
                    reasons.append(_reason("CONDITION_MET" if value else "CONDITION_UNMET",
                        evidence=[{"id": pin, "kind": "assertion"} for pin in pins]))
                    outcome = {"type": "mechanism_outputs", "value": {"kind": "boolean", "value": value}}
                    result = project_author_result(frame, revisions=[], reasons=reasons, effects=[],
                        outcome=outcome, dependencies=[{"evidence": pins}])
                    self.assertEqual(result["computation"], "complete")
                    self.assertEqual(result["outcome"], outcome)
                    self.assertEqual(result["reasons"], reasons)
                    self.assertEqual(len(result["visible_dependencies"]), 512)
                    rule_validator("Result").validate(result)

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

    def test_threshold_join_identifies_impossible_correlated_completions(self):
        reader = self.reader()
        before = self.canon()
        for threshold in (1, 2):
            left = self.stage(reader, {"value": quantity("1", "mark")}, entry=role("selection"))
            right = self.stage(reader, {"value": quantity("2", "mark")}, entry=call("O06", role("selection")))
            gate = call("O04.at_least", milestone(left), milestone(right), count=quantity(str(threshold), "scalar"))
            final = self.stage(reader, {"value": quantity("3", "mark")}, entry=gate)
            recipe = self.composed([left, right, final], roles={"holder": "character", "selection": "boolean"})
            self.compile(recipe)
            for selected in (False, True, None):
                with self.subTest(threshold=threshold, selected=selected):
                    value = ({"kind": "unknown", "reason": "Selection is unavailable"} if selected is None
                             else {"kind": "boolean", "value": selected})
                    outcome = self.evaluate(recipe, {"selection": value})
                    self.assertEqual(outcome[:2], (True, "ACTIVATION_READY"))
                    self.assertEqual(outcome[3], [])
                    diagnostics = [reason for reason in outcome[4] if reason["code"] == "STAGE_JOIN_IMPOSSIBLE"]
                    self.assertEqual(len(diagnostics), int(threshold == 2))
                    coverage = [reason for reason in outcome[4] if reason["code"] == "STAGE_JOIN_ONE_ENTRY_IN_EVERY_BINDING"]
                    self.assertEqual(len(coverage), int(threshold == 1))
                    stage = {"kind": "ref", "ref": {"id": final["id"], "kind": "stage"}}
                    if diagnostics:
                        self.assertIn(stage, diagnostics[0]["actual"]["members"])
                    completed = [reason for reason in outcome[4] if reason["code"] == "STAGE_COMPLETED"
                                 and stage in reason["actual"]["members"]]
                    self.assertEqual(bool(completed), threshold == 1 and selected is not None)
            self.assertEqual(self.canon(), before)

    def test_independent_branch_entries_do_not_prove_join_coverage(self):
        reader = self.reader()
        left = self.stage(reader, {"value": quantity("1", "mark")}, entry=role("left"))
        right = self.stage(reader, {"value": quantity("2", "mark")}, entry=role("right"))
        gate = call("O04.at_least", milestone(left), milestone(right), count=quantity("1", "scalar"))
        join = self.stage(reader, {"value": quantity("3", "mark")}, entry=gate)
        recipe = self.composed([left, right, join], roles={"holder": "character", "left": "boolean", "right": "boolean"})
        unknown = {"kind": "unknown", "reason": "Both selections are unresolved"}
        outcome = self.evaluate(recipe, {"left": unknown, "right": unknown})
        self.assertFalse(any(reason["code"] in ("STAGE_JOIN_ENTRY_GUARANTEED", "STAGE_JOIN_ONE_ENTRY_IN_EVERY_BINDING",
            "STAGE_JOIN_IMPOSSIBLE") for reason in outcome[4]))

    def test_mixed_unit_named_choice_remains_unresolved_and_cannot_feed_an_expression(self):
        revision, definition = self.mechanism(roles={"selection": "boolean"},
            outputs={"reading": call("O15", role("selection"), quantity("1", "kg"), quantity("2", "cm"))})
        before = self.canon()
        request = {"kind": "preview", "version": 1, "purpose": "mechanism",
            "subject": {"id": definition["entry"], "kind": "process"},
            "definition": {"kind": "saved", "revision": revision}, "bindings": {},
            "inputs": {"selection": {"kind": "boolean", "value": True}}, "overlay": [],
            "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 20}]}}}
        result = mechanism_preview(self.world, self.owner.pk, definition, request, [revision])
        self.assertEqual(result["outcome"]["value"]["members"][1]["kind"], "unknown")
        self.assertEqual(result["effects"], [])
        self.assertTrue(rule_validator("Result").is_valid(result), result)
        reason, = [row for row in result["reasons"] if row["code"] == "CONDITIONAL_VALUE_ALTERNATIVES"]
        self.assertIn(quantity("1", "kg")["value"], reason["actual"]["members"])
        self.assertIn(quantity("2", "cm")["value"], reason["actual"]["members"])
        use = self.composed([])
        use["outputs"] = {"reading": call("O24", definition=ref("definition_revision", revision),
            output=text("reading"), selection=literal("boolean", value=True))}
        with self.assertRaisesRegex(InvalidExpression, "common unit"):
            self.compile(use)
        self.assertEqual(self.canon(), before)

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

    def device_preview(self, saved, tick=20, **inputs):
        revision, definition = saved
        request = {"kind": "preview", "version": 1, "purpose": "mechanism",
            "subject": {"id": definition["entry"], "kind": "process"},
            "definition": {"kind": "saved", "revision": revision},
            "bindings": {"holder": {"id": self.item, "kind": "item"}},
            "inputs": inputs, "overlay": [], "frame": {"world": self.world, "branch": self.world,
                "source_edit": self.edit, "perspective": {"kind": "canon"},
                "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}}}
        rule_validator("Preview").validate(request)
        result = mechanism_preview(self.world, self.owner.pk, definition, request, [revision])
        rule_validator("Result").validate(result)
        return result

    def test_device_charge_and_cooldown_preview_two_distinct_triggers_without_settlement(self):
        charge = self.entry("Charge", "resource")
        cooldown = self.entry("Cooling down", "status_def")
        self.fact(self.item, "resource_amount", "1", qualifier_id=charge, until_tick=24)
        self.fact(self.item, "resource_amount", "0", qualifier_id=charge, start=24)
        self.fact(self.item, "assigned_status", cooldown, start=21, until_tick=23)
        def cooling():
            return call("O07", subject=role(), field=text("assigned_status"), target=ref("status_def", cooldown),
                coverage=role("covered"))
        saved = self.mechanism(roles={"holder": "item", "trigger": "text", "covered": "boolean"},
            expression=call("O15", cooling(), call("O23"), call("O23",
                call("O16", payer=role(), resource=ref("resource", charge), amount=quantity("1", charge)),
                call("O22", subject=role(), status=ref("status_def", cooldown), duration=quantity("3", "tick")),
                call("O22", subject=role(), status=ref("status_def", self.status), duration=quantity("1", "tick")))),
            outputs={"trigger": role("trigger"), "cooling": cooling(),
                "remaining": call("O02", subject=role(), field=text("resource_amount"), qualifier=ref("resource", charge))})
        before = self.canon()
        def run(tick, trigger, covered=True):
            return self.device_preview(saved, tick, trigger=text(trigger)["value"], covered=literal("boolean", value=covered)["value"])
        for trigger in ("Arrival A", "Arrival B"):
            result = run(20, trigger)
            self.assertEqual([row["operator"] for row in result["effects"]], ["O18", "O22", "O22"], result["reasons"][0])
            debit, delay, immediate = [row["arguments"] for row in result["effects"]]
            self.assertEqual((debit["holder"]["ref"]["id"], debit["after"]["decimal"]), (self.item, "0"))
            self.assertEqual((delay["start"]["decimal"], delay["end"]["decimal"]), ("20", "23"))
            self.assertEqual(immediate["status"]["ref"]["id"], self.status)
            outputs = result["outcome"]["value"]["members"]
            self.assertIn(text(trigger)["value"], outputs)
            self.assertIn(literal("boolean", value=True)["value"], outputs)
        self.assertEqual(run(21, "Blocked")["effects"], [])
        self.assertEqual(len(run(23, "Reopened")["effects"]), 3)
        self.assertEqual(run(24, "Empty")["reasons"][0]["code"], "INSUFFICIENT_RESOURCE")
        self.assertEqual(run(20, "Uncertain", False)["reasons"][0]["code"], "CONDITIONAL_BRANCHES_UNRESOLVED")
        self.assertEqual(self.canon(), before)

    def test_repair_only_recharges_when_authored_and_within_declared_limit(self):
        charge = self.entry("Charge", "resource")
        damaged = self.entry("Damaged", "status_def")
        self.fact(self.item, "assigned_status", damaged)
        self.fact(self.item, "resource_amount", "1", qualifier_id=charge)
        def balance():
            return call("O02", subject=role(), field=text("resource_amount"), qualifier=ref("resource", charge))
        def repair(replenish, maximum):
            steps = [call("O20", source=role(), target=ref("status_def", damaged), relation=text("assigned_status"))]
            if replenish:
                steps.append(call("O15", call("O03.LE", call("O09", balance(), quantity("1", charge)), quantity(maximum, charge)),
                    call("O23", call("O18", subject=role(), field=text("resource_amount"),
                        qualifier=ref("resource", charge), delta=quantity("1", charge))), call("O23")))
            return self.mechanism(roles={"holder": "item"}, outputs={"remaining": balance()}, expression=call("O23", *steps))
        for replenish, maximum, expected in ((False, "2", "1"), (True, "2", "2"), (True, "1", "1")):
            saved = repair(replenish, maximum)
            before = self.canon()
            result = self.device_preview(saved)
            self.assertEqual([row["operator"] for row in result["effects"]], ["O20", "O18"] if expected == "2" else ["O20"])
            self.assertIn(quantity(expected, charge)["value"], result["outcome"]["value"]["members"])
            self.assertEqual(self.canon(), before)

    def test_parallel_status_lookup_needs_order_and_active_interval(self):
        def lookup():
            return call("O07", subject=role(), field=text("assigned_status"), target=ref("status_def", self.status),
                coverage=literal("boolean", value=True))
        reader, _ = self.mechanism(roles={"holder": "character"}, outputs={"reading": lookup()})
        read = self.stage(reader, {"holder": role()}, domain="boolean")
        def status(start, end):
            revision, _ = self.mechanism(roles={"holder": "character"}, expression=call("O23",
                call("O22", subject=role(), status=ref("status_def", self.status),
                    start=quantity(start, "tick"), end=quantity(end, "tick"))))
            return self.stage(revision, {"holder": role()}, outputs=False)
        active = status("20", "23")
        for stages in ([active, read], [read, active]):
            self.assertEqual(self.evaluate(self.composed(stages))[:2], (None, "AMBIGUOUS_PARALLEL_READ"))
        other = lookup()
        other["bindings"]["target"] = ref("status_def", self.entry("Independent status", "status_def"))
        separate, _ = self.mechanism(roles={"holder": "character"}, outputs={"reading": other})
        independent = self.stage(separate, {"holder": role()}, domain="boolean")
        for stages in ([active, independent], [independent, active]):
            self.assertTrue(self.evaluate(self.composed(stages))[0])
        for start, end in (("17", "20"), ("21", "23")):
            self.assertTrue(self.evaluate(self.composed([status(start, end), read]))[0])
        read["entry"] = milestone(active)
        action = self.composed([active, read], expression=call("O15", output(read), call("O23", self.cost("1")), call("O23", self.cost("99"))))
        self.assertTrue(self.evaluate(action)[0])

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
