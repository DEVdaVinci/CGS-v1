from copy import deepcopy
from uuid import uuid4
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from .models import MutationReceipt, WikiAssertion, WikiLearnedAbility, WikiWorld
from .test_wiki_expressions import call, literal, quantity
from .wiki_action_composition import compile_action, evaluate_action
from .wiki_expressions import InvalidExpression
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_preview import preview_rating_candidate
from .wiki_rule_wire import rule_validator


def role(name="holder"):
    return {"kind": "role", "name": name}


def ref(kind, identity):
    return literal("ref", ref={"id": identity, "kind": kind})


def text(value):
    return literal("text", value=value)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ActionCompositionTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.holder = self.entry("Holder", "person")
        self.ability = self.entry("General action", "ability")
        self.resource = self.entry("Focus", "resource")
        self.origin, self.destination = self.entry("Court"), self.entry("Hall")
        self.item = self.entry("Parcel", "item")
        self.status = self.entry("Ward", "status_def")
        self.fact(self.holder, "resource_amount", "12", qualifier_id=self.resource)
        self.fact(self.holder, "located_in", self.origin)
        self.fact(self.holder, "inventory", 3, qualifier_id=self.item)
        self.fact(self.item, "mass_kg", "2")
        WikiLearnedAbility.objects.create(character_id=self.holder, ability_id=self.ability, learned_at=0)
        self.bindings = {"holder": {"id": self.holder, "kind": "character"}}

    def definition(self, *steps, roles=None):
        return {"family": str(uuid4()), "entry": self.ability, "purpose": "use", "result_domain": "proposed_effects",
                "roles": roles or {"holder": "character"}, "effective": {"kind": "constraints", "terms": [
                    {"kind": "lower", "tick": 0, "inclusive": True}]},
                "registry": RATING_REGISTRY_V1, "source": [], "expression": call("O23", *steps)}

    def cost(self, amount="4"):
        return call("O16", resource=ref("resource", self.resource), amount=quantity(amount, self.resource))

    def read(self, field="resource_amount", qualifier=None):
        return call("O02", subject=role(), field=text(field), qualifier=qualifier or ref("resource", self.resource))

    def evaluate(self, definition, bindings=None, tick=20):
        return evaluate_action(self.world, self.owner.pk, definition, bindings or self.bindings, tick, self.edit)

    def canon(self):
        return (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(),
                list(WikiAssertion.objects.order_by("pk").values_list("pk", "value", "from_tick", "until_tick")))

    def crossing(self):
        points = []
        for place, x in ((self.origin, 25), (self.destination, 75)):
            self.apply({"op": "save_layout", "place_id": place, "name": "Measured room", "from_tick": 0,
                "left_cm": 0, "top_cm": 0, "width_cm": 200, "height_cm": 100})
            points.append(self.apply({"op": "save_waypoint", "place_id": place, "name": "Door",
                "x_cm": x, "y_cm": 30, "from_tick": 0}))
        route = {"op": "save_connection", "name": "Passage", "from_place": self.origin, "from_point": points[0],
            "to_place": self.destination, "to_point": points[1], "from_tick": 0, "until_tick": 21, "length_cm": 500}
        route["connection_id"] = self.apply(route)
        position = {"op": "record_position", "subject_id": self.holder, "place_id": self.origin, "tick": 20,
            "point_id": points[0], "source_id": self.entry("Survey log", "source")}
        return route, position

    def leg(self, route, reverse=False):
        return call("O21", destination=ref("place", route["from_place" if reverse else "to_place"]),
            connection=text(route["connection_id"]), reverse=literal("boolean", value=reverse))

    @override_settings(WIKI_POSITION_WRITES=True)
    def test_exact_traversal_requires_a_position_and_pins_route_geometry_across_same_tick_edits(self):
        route, position = self.crossing()
        action = self.definition(self.leg(route))
        missing = self.evaluate(action)
        self.assertEqual(missing[1], "POSITION_UNRESOLVED")
        self.assertFalse(missing[3])
        identity = self.apply(position)
        history = self.article(self.holder, 20)["position_history"]
        self.assertEqual(history["frame"]["points"][0]["id"], position["point_id"])
        self.assertEqual(history["records"][0]["id"], identity)
        self.assertEqual(self.article(self.ability, 20)["route_choices"][0]["id"], route["connection_id"])
        before = self.canon()
        first = self.evaluate(action)
        self.assertEqual(first[:2], (True, "ACTIVATION_READY"))
        args = first[3][0]["arguments"]
        self.assertEqual(args["arrival_x"]["decimal"], "75")
        self.assertEqual(args["arrival_x"]["unit"], "cm")
        self.assertEqual(args["position"]["ref"]["id"], identity)
        self.assertTrue(args["bidirectional"]["value"])
        self.assertEqual(self.canon(), before)
        self.apply({"op": "save_waypoint", "place_id": self.destination, "name": "Moved door",
            "point_id": route["to_point"], "x_cm": 125, "y_cm": 30, "from_tick": 0})
        self.apply({**route, "bidirectional": False})
        revised = self.evaluate(action)[3][0]["arguments"]
        self.assertEqual(revised["arrival_x"]["decimal"], "125")
        self.assertFalse(revised["bidirectional"]["value"])
        self.assertEqual(args["arrival_x"]["decimal"], "75")
        self.assertEqual(self.evaluate(action, tick=21)[1], "CONNECTION_INACTIVE")

    @override_settings(WIKI_POSITION_WRITES=True)
    def test_moving_a_related_occurrence_keeps_the_position_and_invalidates_new_traversal(self):
        from .models import WikiRuleWork, WikiSubjectPosition
        from .test_wiki_temporal_eligibility import TemporalEligibilityTests

        route, authored = self.crossing()
        self.apply({**route, "until_tick": 23})
        event = self.apply({"op": "record_event", "name": "Measured departure", "tick": 20})
        identity = self.apply({**authored, "occurrence_id": event})
        action = self.definition(self.leg(route))
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": action,
            "supersedes": None, "policy": "flag"})
        request = TemporalEligibilityTests.request(self, action, 20, revision)
        first = TemporalEligibilityTests.http_preview(self, request)
        self.assertEqual(first.status_code, 200, first.json())
        original = first.json()
        self.assertEqual(original["effects"][0]["arguments"]["position"]["ref"]["id"], identity)
        work = WikiRuleWork.objects.get(kind="preview_rule")
        before = WikiSubjectPosition.objects.filter(pk=identity).values().get()
        self.apply({"op": "correct_event_date", "event_id": event, "tick": 21})

        self.assertEqual(self.evaluate(action, tick=20)[1], "POSITION_OCCURRENCE_CHANGED")
        self.assertEqual(self.evaluate(action, tick=21)[1], "POSITION_UNRESOLVED")
        self.assertEqual(WikiSubjectPosition.objects.filter(pk=identity).values().get(), before)
        position = self.article(self.holder, 20)["position_history"]["records"][0]
        self.assertEqual(position["id"], identity)
        self.assertTrue(position["occurrence_changed"])
        self.assertEqual(self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview",
            {"historical": "true"}).json(), original)
        self.apply(authored)
        self.assertEqual(self.evaluate(action, tick=20)[:2], (True, "ACTIVATION_READY"))

    @override_settings(WIKI_POSITION_WRITES=True)
    def test_route_preview_reopens_original_geometry_and_keeps_independent_legs(self):
        from .models import WikiRuleWork
        from .test_wiki_temporal_eligibility import TemporalEligibilityTests
        route, position = self.crossing()
        self.apply(position)
        action = self.definition(self.leg(route), self.leg(route, True))
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": action,
            "supersedes": None, "policy": "flag"})
        request = TemporalEligibilityTests.request(self, action, 20, revision)
        response = TemporalEligibilityTests.http_preview(self, request)
        self.assertEqual(response.status_code, 200, response.json())
        original = response.json()
        self.assertEqual([leg["arguments"]["arrival_x"]["decimal"] for leg in original["effects"]], ["75", "25"], original)
        work = WikiRuleWork.objects.get(kind="preview_rule")
        self.apply({**route, "bidirectional": False})
        current = self.evaluate(action)
        self.assertEqual(current[:2], (False, "CONNECTION_ONE_WAY"))
        self.assertFalse(current[3])
        self.assertEqual(sum(reason["code"] == "PROVISIONAL_STEP" for reason in current[4]), 1)
        self.apply({"op": "save_waypoint", "place_id": self.destination, "name": "Moved door",
            "point_id": route["to_point"], "x_cm": 125, "y_cm": 30, "from_tick": 0})
        path = self.path + "/rule-work/" + str(work.pk) + "/preview"
        self.assertEqual(self.article(self.ability, 20)["recent_proposals"], [
            {"id": str(work.pk), "revision": revision, "edit": work.source_edit, "tick": 20}])
        self.assertEqual(self.browser.get(path, {"historical": "true"}).json(), original)
        self.apply({"op": "save_waypoint", "place_id": self.origin, "name": "Moved departure",
            "point_id": route["from_point"], "x_cm": 35, "y_cm": 30, "from_tick": 0})
        self.assertEqual(self.evaluate(action)[1], "POSITION_UNRESOLVED")

    @override_settings(WIKI_POSITION_WRITES=True)
    def test_position_round_trip_under_intended_roles(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .models import WikiSubjectPosition
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .wiki_temporal_runtime import retire_runtime_logins
        schema = dict(connection.settings_dict)
        table = WikiSubjectPosition._meta.db_table
        with AuthorityPreviewTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=schema["NAME"])
            _, position = self.crossing()
            self.apply(position)
            self.apply(position)
            original = list(WikiSubjectPosition.objects.order_by("source_edit").values())
            self.assertEqual(len(original), 2)
            runtime = dict(connection.settings_dict)
            connection.close()
            connection.settings_dict.update(schema)
            latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
            try:
                MigrationExecutor(connection).migrate([("worlds", "0070_modifier_support")])
                with connection.cursor() as cursor:
                    cursor.execute("SELECT current_user, to_regclass(%s), to_regclass(%s)", [table, table + "_archive_v1"])
                    self.assertEqual(cursor.fetchone(), (schema["USER"], None, table + "_archive_v1"))
            finally:
                try:
                    MigrationExecutor(connection).migrate(latest)
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime)
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                sql.Identifier(runtime["USER"])))
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, to_regclass(%s), to_regclass(%s)", [table, table + "_archive_v1"])
                self.assertEqual(cursor.fetchone(), (runtime["USER"], table, None))
            self.assertEqual(list(WikiSubjectPosition.objects.order_by("source_edit").values()), original)

    def test_repeated_cost_and_formula_read_one_private_balance(self):
        condition = call("O03.EQ", self.read(), quantity("8", self.resource))
        action = self.definition(self.cost(), call("O15", condition,
            call("O23", self.cost("8")), call("O23", self.cost("13"))))
        before = self.canon()
        result = self.evaluate(action)
        self.assertEqual(result[:2], (True, "ACTIVATION_READY"))
        self.assertEqual([effect["arguments"]["after"]["decimal"] for effect in result[3]], ["8", "0"])
        self.assertEqual(before, self.canon())

    def test_failure_preserves_provisional_trace_but_no_executable_bundle(self):
        definition = self.definition(self.cost("8"), self.cost("5"))
        self.assertEqual(self.evaluate(definition)[:2], (False, "INSUFFICIENT_RESOURCE"))
        frame = {"world": self.world, "branch": self.world, "source_edit": self.edit, "perspective": {"kind": "canon"},
                 "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 20}]}}
        result = preview_rating_candidate(self.world, self.owner.pk, {"kind": "preview", "version": 1,
            "purpose": "use", "subject": self.bindings["holder"], "bindings": self.bindings, "overlay": [],
            "definition": {"kind": "candidate", "definition": definition}, "frame": frame})
        self.assertEqual(result["effects"], [])
        provisional = next(reason for reason in result["reasons"] if reason["code"] == "PROVISIONAL_STEP")
        members = provisional["actual"]["members"]
        self.assertEqual(result["reasons"][0]["actual"]["decimal"], "4")
        self.assertEqual(result["reasons"][0]["expected"]["decimal"], "5")
        self.assertTrue(result["visible_dependencies"])
        self.assertIn({"kind": "quantity", "decimal": "4", "unit": self.resource}, members)
        self.assertTrue(rule_validator("Result").is_valid(result), result)

    def test_quantity_types_integer_bounds_and_declared_units(self):
        adjust = lambda delta: call("O18", subject=role(), field=text("inventory"), qualifier=ref("item", self.item),
                                    delta=quantity(delta, "scalar"))
        for delta, expected in (("2", True), ("-4", False), ("0.5", False)):
            with self.subTest(delta=delta):
                result = self.evaluate(self.definition(adjust(delta)))
                self.assertIs(result[0], expected)
        with self.assertRaises(InvalidExpression):
            compile_action(self.definition(call("O18", subject=role(), field=text("inventory"),
                qualifier=ref("item", self.item), delta=quantity("2", "kg"))))
        with self.assertRaises(InvalidExpression):
            compile_action(self.definition(self.cost("-1")))
        with self.assertRaises(InvalidExpression):
            compile_action(self.definition(call("O17", subject=role(), field=text("status"), value=text("Changed"))))

    def test_set_value_converts_units_and_rejects_ambiguous_writes(self):
        set_mass = lambda amount: call("O17", subject=ref("item", self.item), field=text("mass_kg"), value=quantity(amount, "g"))
        self.assertEqual(self.evaluate(self.definition(set_mass("750")))[3][0]["arguments"]["after"]["decimal"], "0.750")
        self.assertEqual(self.evaluate(self.definition(set_mass("750"), set_mass("900")))[:2],
                         (False, "AMBIGUOUS_WORKING_WRITE"))
        condition = call("O03.EQ", call("O02", subject=ref("item", self.item), field=text("mass_kg")), quantity("0.75", "kg"))
        action = self.definition(set_mass("750"), call("O15", condition, call("O23", self.cost()), call("O23")))
        self.assertEqual(len(self.evaluate(action)[3]), 2)

    def test_end_one_registration_preserves_other_controller_and_store_balance(self):
        other = self.entry("Other controller", "person")
        self.fact(self.item, "resource_amount", "4", qualifier_id=self.resource)
        for controller in (self.holder, other):
            self.fact(self.item, "resource_controller", controller, qualifier_id=self.resource)
        item = ref("item", self.item)
        resource = ref("resource", self.resource)
        end = call("O20", source=item, relation=text("resource_controller"), qualifier=resource, target=role())
        balance = call("O02", subject=item, field=text("resource_amount"), qualifier=resource)
        def check(target, complete):
            return call("O07", subject=item, field=text("resource_controller"), qualifier=resource,
                target=target, coverage=literal("boolean", value=complete))
        condition = call("O04", call("O03.EQ", balance, quantity("4", self.resource)),
            check(ref("person", other), False), call("O06", check(role(), True)))
        action = self.definition(end, call("O15", condition, call("O23", self.cost("1")), call("O23", self.cost("99"))))
        before = self.canon()
        result = self.evaluate(action)
        self.assertEqual(result[:2], (True, "ACTIVATION_READY"))
        self.assertEqual([effect["operator"] for effect in result[3]], ["O20", "O18"])
        self.assertEqual(result[3][1]["arguments"]["after"]["decimal"], "11")
        self.assertEqual(self.evaluate(self.definition(end, call("O15", check(role(), False),
            call("O23", self.cost("1")), call("O23", self.cost("2")))))[:2], (None, "CONDITIONAL_BRANCHES_UNRESOLVED"))
        self.assertEqual(self.canon(), before)

    def test_possession_lookup_matches_bound_character_but_rejects_wrong_endpoint(self):
        self.fact(self.item, "possessor", self.holder)
        test = call("O07", subject=ref("item", self.item), field=text("possessor"), target=role(),
            coverage=literal("boolean", value=False))
        action = self.definition(call("O15", test, call("O23", self.cost("1")), call("O23", self.cost("99"))))
        self.assertEqual(self.evaluate(action)[:2], (True, "ACTIVATION_READY"))
        test["bindings"]["target"] = ref("place", self.origin)
        with self.assertRaises(InvalidExpression):
            compile_action(action)

    def test_possession_changes_have_legal_endpoints_and_preserve_ownership(self):
        other = self.entry("Carrier", "person")
        self.fact(self.item, "owner", self.holder)
        self.fact(self.item, "possessor", self.holder)
        link = lambda op, target: call(op, source=ref("item", self.item), relation=text("possessor"), target=target)
        action = self.definition(link("O20", role()), link("O19", ref("person", other)))
        before = self.canon()
        self.assertEqual([effect["operator"] for effect in self.evaluate(action)[3]], ["O20", "O19"])
        self.assertEqual(before, self.canon())
        self.assertEqual(self.evaluate(self.definition(link("O19", role())))[:2], (False, "DUPLICATE_ACTIVE_LINK"))
        missing = link("O20", ref("person", other))
        self.assertEqual(self.evaluate(self.definition(missing))[:2], (None, "RELATIONSHIP_HISTORY_UNRESOLVED"))
        missing["bindings"]["coverage"] = literal("boolean", value=True)
        self.assertEqual(self.evaluate(self.definition(missing))[:2], (False, "ABSENT_LINK"))
        with self.assertRaises(InvalidExpression):
            compile_action(self.definition(link("O19", ref("place", self.destination))))

    def test_cycle_detection_includes_prior_hypothetical_edges(self):
        second = self.entry("Crate", "item")
        link = lambda source, target: call("O19", source=ref("item", source), relation=text("item_container"), target=ref("item", target))
        self.assertEqual(self.evaluate(self.definition(link(self.item, second), link(second, self.item)))[:2],
                         (False, "RELATIONSHIP_CYCLE"))
        self.assertFalse(WikiAssertion.objects.filter(field="item_container").exists())
        first_goal, second_goal = self.entry("First goal", "goal"), self.entry("Second goal", "goal")
        self.fact(first_goal, "parent_goal", second_goal)
        action = self.definition(call("O19", source=ref("goal", second_goal), relation=text("shared_parent_goal"), target=ref("goal", first_goal)))
        self.assertEqual(self.evaluate(action)[:2], (False, "RELATIONSHIP_CYCLE"))

    def test_unresolved_choice_retains_branches_and_never_selects_failure(self):
        unknown = call("O03.GT", self.read("actual_rating", ref("trait", self.entry("Unrated", "trait"))), quantity("5", "rating_level"))
        action = self.definition(call("O15", unknown, call("O23", self.cost()), call("O23", self.cost("1"))))
        result = self.evaluate(action)
        self.assertEqual(result[:2], (None, "CONDITIONAL_BRANCHES_UNRESOLVED"))
        self.assertEqual(result[3], [])
        self.assertEqual(sum(reason["code"] == "POSSIBLE_BRANCH" for reason in result[4]), 2)

    def test_explicit_roles_status_bounds_and_payment_authority(self):
        roles = {"holder": "character", "destination": "place", "patient": "item"}
        action = self.definition(call("O21", destination=role("destination")),
            call("O22", subject=role("patient"), status=ref("status_def", self.status), start=quantity("20", "tick"), end=quantity("23", "tick")), roles=roles)
        bindings = {**self.bindings, "destination": {"id": self.destination, "kind": "place"},
                    "patient": {"id": self.item, "kind": "item"}}
        self.assertIs(self.evaluate(action, bindings)[0], True)
        with self.assertRaises(InvalidExpression):
            self.evaluate(action)
        action["expression"]["args"][1]["bindings"]["end"] = quantity("20", "tick")
        self.assertEqual(self.evaluate(action, bindings)[:2], (False, "STATUS_END_OUT_OF_RANGE"))
        payer = self.entry("Other payer", "person")
        self.fact(payer, "resource_amount", "20", qualifier_id=self.resource)
        cost = self.cost(); cost["bindings"]["payer"] = ref("person", payer)
        self.assertEqual(self.evaluate(self.definition(cost))[:2], (None, "PAYMENT_AUTHORITY_REQUIRED"))

    def test_saved_revision_reopens_sources_roles_and_clause_ids(self):
        source = self.entry("Action handbook", "source")
        action = self.definition(self.cost(), self.cost("2"))
        action["source"] = [{"id": source, "kind": "source"}]
        command = {"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict", "definition": action}
        first = self.apply(command)
        saved = self.article(self.ability)["activation_rules"][0]
        self.assertEqual(saved["id"], first)
        self.assertEqual(saved["definition"], action)
        changed = deepcopy(action)
        changed["expression"]["args"][1]["bindings"]["amount"] = quantity("3", self.resource)
        second = self.apply({**command, "supersedes": first, "definition": changed})
        self.assertNotEqual(first, second)
        from .models import WikiRuleRevision
        self.assertEqual(WikiRuleRevision.objects.get(pk=first).definition, action)
        self.assertEqual(self.article(self.ability)["activation_rules"][0]["definition"], changed)

    def test_any_active_status_preserves_sources_and_requires_unanimous_policy(self):
        other = self.entry("Second ward source", "item")
        def application(item, start, end):
            return call("O22", status=ref("status_def", self.status), contributor=ref("item", item),
                combination=text("any_active"), start=quantity(str(start), "tick"), end=quantity(str(end), "tick"))
        before = self.canon()
        for first_end, expected in ((4, [[self.item, other], [other], []]), (3, [[other], [other], []])):
            first, second = application(self.item, 1, first_end), application(other, 3, 6)
            result = self.evaluate(self.definition(first, second), tick=1)
            self.assertEqual(result[:2], (True, "ACTIVATION_READY"))
            self.assertEqual([row["source_clause"] for row in result[3]], [first["clause"], second["clause"]])
            values = [effect["arguments"] for effect in result[3]]
            self.assertTrue(all(row["combination"]["value"] == "any_active" for row in values))
            self.assertEqual([[row["contributor"]["ref"]["id"] for row in values
                if int(row["start"]["decimal"]) <= tick < int(row["end"]["decimal"])]
                for tick in (3, 4, 6)], expected)
        legacy = call("O22", status=ref("status_def", self.status), duration=quantity("4", "tick"))
        for pair in ((legacy, second), (second, legacy)):
            mixed = self.evaluate(self.definition(*pair), tick=1)
            self.assertEqual(mixed[:2], (None, "STATUS_STACKING_POLICY_REQUIRED"))
            self.assertEqual(mixed[3], [])
        self.assertEqual(self.canon(), before)

    def test_resource_bounds_and_status_stacking_require_world_policy(self):
        action = self.definition(call("O18", subject=role(), field=text("resource_amount"),
            qualifier=ref("resource", self.resource), delta=quantity("-13", self.resource)))
        self.assertEqual(self.evaluate(action)[:2], (None, "RESOURCE_BALANCE_POLICY_REQUIRED"))
        status = lambda start, end: call("O22", status=ref("status_def", self.status),
            start=quantity(start, "tick"), end=quantity(end, "tick"))
        self.assertEqual(self.evaluate(self.definition(status("20", "23"), status("22", "25")))[:2],
                         (None, "STATUS_STACKING_POLICY_REQUIRED"))
        self.assertIs(self.evaluate(self.definition(status("20", "23"), status("23", "25")))[0], True)

    def test_nested_unresolved_reference_never_invents_a_read_or_false_link(self):
        missing = call("O03.GE", self.read("actual_rating", ref("trait", self.entry("Missing", "trait"))), quantity("1", "rating_level"))
        chosen = call("O15", missing, ref("item", self.item), ref("item", self.item))
        unknown = call("O03.GT", call("O02", subject=chosen, field=text("mass_kg")), quantity("1", "kg"))
        result = self.evaluate(self.definition(call("O15", unknown, call("O23", self.cost()), call("O23"))))
        self.assertEqual(result[:2], (None, "CONDITIONAL_BRANCHES_UNRESOLVED"))
        self.assertFalse(any(dependency["subject"]["id"] == self.item for dependency in result[5]))
