"""An authored denomination is an immutable operand source."""

from django.apps import apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import WikiAssertion, WikiClaim, WikiObservation, WikiProposition, WikiSignalCapture


@override_settings(WIKI_SIGNAL_WRITES=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class HistoricalUnitTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def test_unit_correction_preserves_an_independent_declaration_version(self):
        register = self.entry("Ledger", "source")
        correction = self.entry("Mint note", "source")
        resource = self.entry("River currency", "resource")
        person = self.entry("Holder", "person")
        other = self.entry("Other holder", "person")
        reader = self.entry("Reader", "person")
        sensor = self.entry("Gauge", "item")

        declaration = self.fact(resource, "unit", "tokens", citation_id=register, source="Trade ledger")
        amount = self.fact(person, "resource_amount", "8", start=3, qualifier_id=resource)
        claim_id = self.apply({"op": "record_claim", "entry_id": person, "field": "resource_amount",
            "qualifier_id": resource, "citation_id": register, "tick": 3, "value": "8"})
        capture_id = self.apply({"op": "capture_signal", "sensor_id": sensor, "source_kind": "assertion",
            "source_id": amount, "about_tick": 3})
        self.apply({"op": "correct_fact", "assertion_id": declaration, "value": "marks",
            "citation_id": correction, "source": "Mint note"})
        observation_id = self.apply({"op": "record_observation", "observer_id": reader,
            "source_kind": "claim", "source_id": claim_id, "learned_at": 5})
        belief_id = self.apply({"op": "record_proposition", "holder_id": reader, "entry_id": person,
            "field": "resource_amount", "qualifier_id": resource, "about_tick": 3, "from_tick": 5,
            "evidence_id": observation_id, "value": "8"})
        fresh = self.fact(other, "resource_amount", "6", start=6, qualifier_id=resource)

        prior = WikiAssertion.objects.get(pk=amount)
        # On the previous schema only the mutable source was available.
        former_version = getattr(prior, "unit_version", None)
        former_label = former_version.label if former_version is not None else prior.unit_source.value
        self.assertEqual(former_label, "tokens")
        self.assertEqual(prior.value, "8")
        for model, identity in ((WikiClaim, claim_id), (WikiObservation, observation_id),
                                (WikiProposition, belief_id), (WikiSignalCapture, capture_id)):
            self.assertEqual(model.objects.get(pk=identity).unit_version_id, former_version.pk)
        self.assertEqual(former_version.snapshot["citation_id"], register)
        self.assertEqual(former_version.snapshot["source"], "Trade ledger")
        current = WikiAssertion.objects.get(pk=fresh)
        self.assertEqual((current.value, current.recorded_unit, current.unit_version.label), ("6", "marks", "marks"))
        self.assertEqual(current.unit_version.snapshot["citation_id"], correction)
        self.assertEqual(current.unit_version.declaration_id, former_version.declaration_id)
        self.assertNotEqual(current.unit_version_id, former_version.pk)
        self.assertEqual(current.unit_version.source_edit, self.edit - 3)
        self.apply({"op": "correct_fact", "assertion_id": declaration, "value": "marks",
            "citation_id": correction, "source": "Mint note"})
        self.assertEqual(current.unit_source.unit_revisions.count(), 2)

    def test_migration_observes_existing_declaration_without_rebinding_legacy_rows(self):
        resource = self.entry("Chartered currency", "resource")
        person = self.entry("Holder", "person")
        other = self.entry("Other holder", "person")
        before = ("worlds", "0081_occurrence_point_facts")
        after = ("worlds", "0084_ordered_unit_rate_compatibility")
        executor = MigrationExecutor(connection)
        executor.migrate([before])
        try:
            assertion = executor.loader.project_state([before]).apps.get_model("worlds", "WikiAssertion")
            declaration = assertion.objects.create(entry_id=resource, field="unit", value="tokens", from_tick=0)
            legacy = assertion.objects.create(entry_id=person, field="resource_amount", qualifier_id=resource,
                value="7", recorded_unit="tokens", unit_source_id=declaration.pk, from_tick=0)
        finally:
            MigrationExecutor(connection).migrate([after])
        old = WikiAssertion.objects.get(pk=legacy.pk)
        self.assertEqual((old.value, old.recorded_unit, old.unit_source_id, old.unit_version_id),
            ("7", "tokens", declaration.pk, None))
        journal = apps.get_model("worlds", "WikiUnitDeclarationRevision")
        baseline = journal.objects.get(declaration_id=declaration.pk)
        self.assertIsNone(baseline.source_edit)
        measured = self.fact(other, "resource_amount", "8", start=1, qualifier_id=resource)
        self.assertEqual(WikiAssertion.objects.get(pk=measured).unit_version_id, baseline.pk)
        with self.assertRaisesRegex(RuntimeError, "Unit declaration versions and measurement pins"):
            MigrationExecutor(connection).migrate([before])
        self.assertEqual(WikiAssertion.objects.get(pk=measured).unit_version_id, baseline.pk)


    def test_conversion_is_directed_contextual_and_reopens_captured_rate(self):
        from .models import WikiWorld
        from .wiki_expressions import UnsupportedCalculation
        from .wiki_unit_conversions import apply_captured_conversion, capture_conversion

        source = self.entry("Rate register", "source")
        coast = self.entry("Harbor")
        market = self.entry("Inland market")
        old_resource = self.entry("Old currency", "resource")
        new_resource = self.entry("New currency", "resource")
        old = self.fact(old_resource, "unit", "tokens")
        new = self.fact(new_resource, "unit", "marks")
        old_version = str(WikiAssertion.objects.get(pk=old).unit_revisions.get().pk)
        new_version = str(WikiAssertion.objects.get(pk=new).unit_revisions.get().pk)

        tick = lambda value: {"kind": "tick", "tick": value}
        def author_rate(numerator, denominator, context, start, **terms):
            return self.apply({"op": "save_unit_conversion", "from_unit_id": old_version, "to_unit_id": new_version,
                "source_id": source, "from_time": tick(start) if isinstance(start, int) else start,
                "context_ids": context, "numerator": numerator, "denominator": denominator, **terms})

        opening = author_rate("2", "1", [coast], 0, until_time=tick(5))
        later = author_rate("3", "1", [coast], 5)
        inland = author_rate("3", "2", [market], 0)
        bounded, after = [self.apply({"op": "record_event", "name": name, "date_precision": "bounded",
            "tick": None, "start_tick": lower, "end_tick": upper})
            for name, lower, upper in (("Crossing the new rate", 4, 6), ("Following the new rate", 7, 9))]

        def rate(position, context, edit=None, reverse=False):
            if type(position) is int:
                position = tick(position)
            elif isinstance(position, str):
                position = {"kind": "event", "event_id": position}
            return capture_conversion(WikiWorld.objects.get(pk=self.world), self.edit if edit is None else edit,
                new_version if reverse else old_version, old_version if reverse else new_version, context, position)

        early, late, in_market = rate(4, [coast]), rate(5, [coast]), rate(5, [market])
        self.assertEqual((early["revision_id"], late["revision_id"], in_market["revision_id"]), (opening, later, inland))
        self.assertEqual([apply_captured_conversion("6", row) for row in (early, late, in_market)], ["12", "18", "9"])
        self.assertEqual(rate(bounded, [coast])["state"], "undetermined")
        self.assertEqual(rate(after, [coast])["revision_id"], later)
        self.assertEqual(rate(5, [coast], reverse=True)["state"], "missing")
        self.assertEqual(rate(5, [])["state"], "missing")
        self.assertEqual(late["source_id"], source)

        pin = self.edit
        revised = author_rate("4", "1", [coast], 5, supersedes=later)
        changed = rate(5, [coast])
        self.assertEqual(changed["revision_id"], revised)
        self.assertEqual(late, rate(5, [coast], edit=pin))
        self.assertEqual(apply_captured_conversion("6", late), "18")
        self.assertEqual(apply_captured_conversion("6", changed), "24")
        self.assertEqual(changed["conversion_id"], late["conversion_id"])
        author_rate("5", "1", [coast], 5)
        self.assertEqual(rate(5, [coast])["state"], "conflict")

        invalid = self.post({"op": "save_unit_conversion", "from_unit_id": old_version, "to_unit_id": new_version,
            "source_id": source, "from_time": tick(0), "numerator": "1", "denominator": "0"})
        self.assertEqual(invalid.status_code, 400)
        with self.assertRaises(UnsupportedCalculation):
            apply_captured_conversion("1", {**late, "numerator": "1", "denominator": "3"})


    def test_operational_conversion_uses_exact_operand_pins_in_both_replay_paths(self):
        from copy import deepcopy
        import json
        from uuid import uuid4

        from .test_wiki_expressions import call, literal
        from .models import WikiRuleEvaluation
        from .wiki_operational_rules import operational_result
        from .wiki_rule_eligibility import RATING_REGISTRY_V1
        from .wiki_rule_wire import rule_validator
        from .wiki_temporal_expressions import AUTHORED_UNIT_PROFILE, replay_temporal_expression, temporal_operational_result

        source = self.entry("Exchange source", "source")
        owner = self.entry("Comparison rule", "requirement")
        coast = self.entry("Port")
        currency = self.entry("Accounts", "resource")
        person = self.entry("Holder", "person")
        before = self.fact(currency, "unit", "tokens", until_tick=5)
        after = self.fact(currency, "unit", "marks", start=5)
        measured = self.fact(person, "resource_amount", "6", start=3, qualifier_id=currency, until_tick=10)
        older = str(WikiAssertion.objects.get(pk=before).unit_revisions.get().pk)
        newer = str(WikiAssertion.objects.get(pk=after).unit_revisions.get().pk)
        rate = {"op": "save_unit_conversion", "from_unit_id": older, "to_unit_id": newer, "source_id": source,
            "from_time": {"kind": "tick", "tick": 5}, "context_ids": [coast], "numerator": "2", "denominator": "1"}
        initial = self.apply(rate)
        self.assertEqual(str(WikiAssertion.objects.get(pk=measured).unit_version_id), older)

        subject = {"id": person, "kind": "person"}
        read = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="resource_amount"),
            qualifier=literal("ref", ref={"id": currency, "kind": "resource"}))
        amount = literal("quantity", decimal="12", unit=currency, unit_version=newer)
        converted = call("O08", read, unit=literal("text", value=currency), unit_version=literal("text", value=newer),
            context=literal("ref", ref={"id": coast, "kind": "place"}))
        definition = {"family": str(uuid4()), "entry": owner, "roles": {"subject": "person"},
            "purpose": "formula", "result_domain": "quantity", "registry": RATING_REGISTRY_V1,
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "source": [{"id": source, "kind": "source"}], "expression": converted}

        def frame():
            return {"world": self.world, "branch": self.world, "source_edit": self.edit,
                "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 6}]}, "perspective": {"kind": "canon"}}

        expected = {"type": "quantity", "value": {**amount["value"], "unit_label": "marks"}}
        actual, _, dependencies = operational_result(
            self.world, self.owner.pk, definition, {"subject": subject}, frame(), [])
        self.assertEqual(actual["outcome"], expected)
        self.assertTrue(rule_validator("Result").is_valid(actual), list(rule_validator("Result").iter_errors(actual)))
        self.assertEqual(dependencies[-1]["unit_conversion"]["revision_id"], initial)
        self.assertTrue(any(reason["code"] == "UNIT_CONVERSION_APPLIED" for reason in actual["reasons"]))
        joint, snapshots, _ = temporal_operational_result(
            self.world, self.owner.pk, definition, {"subject": subject}, frame(), [], fixed_registry=True)
        pinned = deepcopy(snapshots[0])
        self.assertEqual((pinned["version"], pinned["profile"]), (4, AUTHORED_UNIT_PROFILE))
        self.assertEqual(joint["outcome"], expected)

        direct_comparison = {**definition, "purpose": "compliance", "result_domain": "compliance",
            "expression": call("O03.EQ", read, amount)}
        lack_of_equivalence, _, _ = operational_result(
            self.world, self.owner.pk, direct_comparison, {"subject": subject}, frame(), [])
        self.assertEqual(lack_of_equivalence["outcome"]["value"]["kind"], "unknown")

        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": definition, "policy": "flag"})
        check = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": person,
            "tick": 6, "policy": "flag"})
        old_check = WikiRuleEvaluation.objects.get(pk=check)
        self.assertEqual(old_check.result["outcome"], expected)

        current = self.apply({**rate, "numerator": "3", "supersedes": initial})
        head = WikiRuleEvaluation.objects.filter(check_id=old_check.check_id).latest("source_edit")
        self.assertNotEqual(old_check.pk, head.pk)
        self.assertEqual(head.result["outcome"]["value"]["decimal"], "18")
        old_check.refresh_from_db()
        self.assertEqual(old_check.result["outcome"], expected)
        updated, _, evidence = operational_result(
            self.world, self.owner.pk, definition, {"subject": subject}, frame(), [])
        self.assertEqual(updated["outcome"]["value"]["decimal"], "18")
        self.assertEqual(evidence[-1]["unit_conversion"]["revision_id"], current)
        self.assertEqual(json.loads(replay_temporal_expression(pinned)[0].value_json), expected["value"])


    def test_intrinsic_actor_capture_survives_a_later_private_unit(self):
        from .models import WikiEntry, WikiLearnedAbility
        from .test_wiki_action_composition import ref
        from .test_wiki_expressions import call, literal
        from .wiki_actor_mechanisms import CompositionReader
        from .wiki_action_composition import evaluate_action
        from .wiki_rule_eligibility import RATING_REGISTRY_V1
        from uuid import uuid4

        resource = self.entry("Focus", "resource")
        person = self.entry("Holder", "person")
        reader = self.entry("Witness", "person")
        ability = self.entry("Use Focus", "ability")
        new_person = self.entry("New holder", "person")
        for holder_id in (person, new_person):
            WikiLearnedAbility.objects.create(character_id=holder_id, ability_id=ability, learned_at=0)
        amount = self.fact(person, "resource_amount", "12", qualifier_id=resource)
        observation_id = self.apply({"op": "record_observation", "observer_id": reader,
            "source_kind": "assertion", "source_id": amount, "learned_at": 2})
        self.assertTrue(WikiObservation.objects.get(pk=observation_id).unit_is_intrinsic)
        currency, holder = {"id": resource, "kind": "resource"}, {"id": person, "kind": "person"}

        def observed():
            scoped = CompositionReader(WikiEntry.objects.get(pk=reader), {"tick": 0, "learned_by": 2}, {person, resource})
            return scoped.read(holder, "resource_amount", currency)[0]

        original = [{"kind": "quantity", "decimal": "12", "unit": resource}]
        self.assertEqual(observed(), original)
        private = self.fact(resource, "unit", "sealed marks", author_only=True)
        self.assertEqual(observed(), original)
        pinned = str(WikiAssertion.objects.get(pk=private).unit_revisions.get().pk)
        self.fact(new_person, "resource_amount", "12", qualifier_id=resource)
        action = {"family": str(uuid4()), "entry": ability, "purpose": "use", "result_domain": "proposed_effects",
            "roles": {"holder": "character"}, "registry": RATING_REGISTRY_V1, "source": [],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}

        def evaluate(person_id, **unit):
            cost = literal("quantity", decimal="4", unit=resource, **unit)
            request = {**action, "expression": call("O23", call("O16", resource=ref("resource", resource), amount=cost))}
            return evaluate_action(self.world, self.owner.pk, request, {"holder": {"id": person_id, "kind": "character"}},
                20, self.edit)

        self.assertEqual(evaluate(person)[:2], (True, "ACTIVATION_READY"))
        missing = evaluate(new_person)
        self.assertEqual(missing[:2], (None, "UNIT_CONVERSION_UNRESOLVED"))
        self.assertEqual(missing[3], [])
        exact = evaluate(new_person, unit_version=pinned)
        self.assertEqual(exact[:2], (True, "ACTIVATION_READY"))
        self.assertEqual(exact[3][0]["arguments"]["after"]["unit_version"], pinned)
        self.assertEqual(exact[3][0]["arguments"]["after"]["decimal"], "8")


    def test_author_action_can_preview_a_converted_cost_without_changing_its_balance(self):
        from uuid import uuid4

        from .models import WikiLearnedAbility
        from .test_wiki_action_composition import ref, text
        from .test_wiki_expressions import call, literal
        from .wiki_action_composition import evaluate_action
        from .wiki_rule_eligibility import RATING_REGISTRY_V1
        from .wiki_temporal_frames import AUTHORED_UNIT_FRAME, compute_working_frame, replay_working_frame

        source = self.entry("Exchange ledger", "source")
        old_resource = self.entry("Travel tokens", "resource")
        resource = self.entry("Dock marks", "resource")
        person = self.entry("Payer", "person")
        ability = self.entry("Dock fee", "ability")
        WikiLearnedAbility.objects.create(character_id=person, ability_id=ability, learned_at=0)
        old_declaration = self.fact(old_resource, "unit", "tokens")
        declaration = self.fact(resource, "unit", "marks")
        older = str(WikiAssertion.objects.get(pk=old_declaration).unit_revisions.get().pk)
        newer = str(WikiAssertion.objects.get(pk=declaration).unit_revisions.get().pk)
        balance = self.fact(person, "resource_amount", "12", qualifier_id=resource)
        command = {"op": "save_unit_conversion", "from_unit_id": older, "to_unit_id": newer, "source_id": source,
            "from_time": {"kind": "tick", "tick": 0}, "numerator": "2", "denominator": "1"}
        exchange = self.apply(command)
        cost = call("O08", literal("quantity", decimal="2", unit=old_resource, unit_version=older),
            unit=text(resource), unit_version=text(newer))
        action = {"family": str(uuid4()), "entry": ability, "purpose": "use", "result_domain": "proposed_effects",
            "roles": {"holder": "character"}, "registry": RATING_REGISTRY_V1, "source": [],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": call("O23", call("O16", resource=ref("resource", resource), amount=cost))}
        bindings = {"holder": {"id": person, "kind": "character"}}
        immediate = evaluate_action(self.world, self.owner.pk, action, bindings, 20, self.edit)
        self.assertEqual(immediate[:2], (True, "ACTIVATION_READY"))
        self.assertEqual(immediate[3][0]["arguments"]["after"]["decimal"], "8")
        prepared, capture = compute_working_frame(self.world, self.owner.pk, action, bindings, 20, self.edit, {})
        self.assertEqual(capture["profile"], AUTHORED_UNIT_FRAME)
        self.assertEqual(prepared["effects"][0]["arguments"]["after"]["decimal"], "8")

        self.apply({**command, "numerator": "3", "supersedes": exchange})
        reapplied = evaluate_action(self.world, self.owner.pk, action, bindings, 20, self.edit)
        self.assertEqual(reapplied[3][0]["arguments"]["after"]["decimal"], "6")
        historical, _ = replay_working_frame(capture)
        self.assertEqual(historical["effects"][0]["arguments"]["after"]["decimal"], "8")
        self.assertEqual(WikiAssertion.objects.get(pk=balance).value, "12")


    def test_intrinsic_pin_is_reversible_without_versioned_unit_data(self):
        resource = self.entry("Focus", "resource")
        person = self.entry("Holder", "person")
        value = self.fact(person, "resource_amount", "12", qualifier_id=resource)
        before = ("worlds", "0081_occurrence_point_facts")
        after = ("worlds", "0084_ordered_unit_rate_compatibility")
        self.assertTrue(WikiAssertion.objects.get(pk=value).unit_is_intrinsic)
        executor = MigrationExecutor(connection)
        executor.migrate([before])
        try:
            self.assertIn("wiki_unit_intrinsic_archive_v1", connection.introspection.table_names())
            old = executor.loader.project_state([before]).apps.get_model("worlds", "WikiAssertion")
            self.assertEqual(old.objects.get(pk=value).value, "12")
        finally:
            MigrationExecutor(connection).migrate([after])
        self.assertTrue(WikiAssertion.objects.get(pk=value).unit_is_intrinsic)
        self.assertNotIn("wiki_unit_intrinsic_archive_v1", connection.introspection.table_names())


    def test_named_steps_on_each_side_of_a_currency_change_keep_their_own_unit(self):
        from .test_wiki_temporal_authoring import TemporalAuthoringTests
        from .wiki_temporal_runtime import retire_runtime_logins

        with TemporalAuthoringTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            source = self.entry("Exchange register", "source")
            resource = self.entry("Timed currency", "resource")
            first_holder = self.entry("Early holder", "person")
            final_holder = self.entry("Late holder", "person")
            old = self.fact(resource, "unit", "tokens")
            event = self.apply({"op": "record_event", "name": "Exchange session", "tick": 5})
            basis = {"basis": "world_authored_canon", "source_id": source}
            first, conversion, last = [self.apply({**basis, "op": "record_event_step", "event_id": event,
                "name": name, "ordinal": ordinal}) for ordinal, name in enumerate(("Before", "Conversion", "After"), 1)]
            standing = {**basis, "op": "record_canonical_history", "intent": "canonical_history",
                "declaration": "value", "persistence": "standing", "event_id": event}
            updated = self.apply({**standing, "entry_id": resource, "field": "unit", "step_id": conversion,
                "value": "marks", "end_assertion_id": old})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": resource, "field": "unit",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
                "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 12}})
            measure = {**standing, "field": "resource_amount", "value": "6", "qualifier_id": resource}
            early = self.apply({**measure, "entry_id": first_holder, "step_id": first})
            late = self.apply({**measure, "entry_id": final_holder, "step_id": last})
            early, late = WikiAssertion.objects.get(pk=early), WikiAssertion.objects.get(pk=late)
            self.assertEqual((early.recorded_unit, str(early.unit_source_id)), ("tokens", old))
            self.assertEqual((late.recorded_unit, str(late.unit_source_id)), ("marks", updated))
            pinned = late.unit_version_id
            self.assertIsNotNone(pinned)
            self.assertNotEqual(pinned, early.unit_version_id)
            self.apply({"op": "correct_fact", "assertion_id": str(late.pk), "value": "6", "bind_unit": True})
            late.refresh_from_db()
            self.assertEqual(late.unit_version_id, pinned)
