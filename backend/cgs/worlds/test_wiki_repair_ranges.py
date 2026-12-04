from copy import deepcopy
from uuid import uuid4
from decimal import Decimal
from unittest import TestCase
import json
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from .test_wiki_expressions import call, literal, quantity
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .models import WikiWorld, WikiAssertion, WikiRuleEvaluation, MutationReceipt


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class RepairRangeTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    _repair_fixture = fixtures.WikiTests._repair_fixture

    def constraint(self, holder, trait, expression, source, *, purpose="feasibility", tick=2, policy="strict"):
        owner = self.entry("Rating constraint", "group")
        definition = {"family": str(uuid4()), "entry": owner, "purpose": purpose, "result_domain": purpose,
            "roles": {"subject": "character"}, "registry": RATING_REGISTRY_V1, "source": [{"id": source, "kind": "source"}],
            "expression": expression, "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": None, "policy": "strict"})
        checked = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": holder, "tick": tick, "policy": policy})
        return revision, checked

    def rating(self, trait):
        return call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="actual_rating"),
            qualifier=literal("ref", ref={"id": trait, "kind": "trait"}))

    def preview(self, original, proposed=None, *, keep_access=True, route_page=None):
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": keep_access}
        if route_page is not None:
            params["route_page"] = route_page
        if proposed is not None:
            params["proposed_ratings"] = json.dumps(proposed)
        response = self.browser.get(self.path + "/grant-evaluations/" + original["id"] + "/repairs",
            params)
        self.assertEqual(response.status_code, 200, response.json())
        return response.json()

    def test_early_incompatible_fixed_ceiling_is_not_offered_as_a_repaired_route(self):
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        revision, checked = self.constraint(holder, trait, call("O03.LE", self.rating(trait), quantity("9", "rating_level")), source)
        before = (self.edit, list(WikiAssertion.objects.filter(entry_id=holder).values()),
            list(WikiRuleEvaluation.objects.filter(subject_id=holder).values()), MutationReceipt.objects.filter(world_id=self.world).count())
        tree = self.preview(original)
        root = tree["root_issue_ids"][0]
        repaired = [option for option in tree["options"] if root in option["fixed_issue_ids"] and option["edits"]]
        self.assertFalse(repaired, "A correction to 10 must not be advertised as repaired while a fixed ceiling is 9.")
        blocked = next(option for option in tree["options"] if "No admissible" in option["description"])
        self.assertEqual(blocked["edits"], [])
        self.assertEqual(blocked["fixed_issue_ids"], [])
        self.assertIn(checked, str(blocked["requirements"]))
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,
            list(WikiAssertion.objects.filter(entry_id=holder).values()), list(WikiRuleEvaluation.objects.filter(subject_id=holder).values()),
            MutationReceipt.objects.filter(world_id=self.world).count()), before)

    def test_closed_range_accepts_an_explicit_evidenced_value_and_preserves_original_results(self):
        _, holder, _, trait, source, _, original, command = self._repair_fixture()
        _, checked = self.constraint(holder, trait, call("O04", call("O03.GE", self.rating(trait), quantity("0", "rating_level")),
            call("O03.LE", self.rating(trait), quantity("15", "rating_level"))), source)
        original_check = deepcopy(WikiRuleEvaluation.objects.get(pk=checked).result)
        tree = self.preview(original)
        option = next(option for option in tree["options"] if option["edits"])
        self.assertIn("[10, 15]", option["description"])
        self.assertEqual(option["edits"][0]["value"]["decimal"], "10")
        outside = self.preview(original, {trait: "16"})
        self.assertTrue(any("Proposed value outside admissible" in option["description"] and not option["edits"] for option in outside["options"]))
        chosen = next(option for option in self.preview(original, {trait: "12"})["options"] if option["edits"])
        self.assertEqual(chosen["edits"][0]["value"]["decimal"], "12")
        self.assertEqual(chosen["downstream_issue_ids"], [])
        self.assertEqual(chosen["cost"]["minimum"], "incomplete")
        unsourced = {**command, "edits": chosen["edits"]}; del unsourced["source"]
        self.assertEqual(self.post(unsourced).status_code, 422)
        before = self.edit
        self.apply({**command, "edits": chosen["edits"]})
        self.assertEqual(self.edit, before + 1)
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=checked).result, original_check)
        evaluations = self.article(holder, 2)["learned_abilities"][0]["evaluations"]
        self.assertEqual(evaluations[0]["status"], "passed")
        self.assertIn(original, evaluations)
        self.assertEqual(WikiAssertion.objects.get(entry_id=holder, field="actual_rating", qualifier_id=trait, from_tick=2).value, "12")
        self.assertEqual(self.post({**command, "edits": chosen["edits"]}, expected=before).status_code, 409)

    def test_independent_acquisition_rules_offer_one_joint_plan_instead_of_two_partial_repairs(self):
        from .models import WikiRuleRevision
        ability, holder, a, b, source, _, _, command = self._repair_fixture()
        first = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        extra = deepcopy(first.definition)
        extra["family"] = str(uuid4())
        extra["expression"] = deepcopy(extra["expression"]["args"][0])
        extra["expression"]["args"][1]["value"]["decimal"] = "10"
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": extra, "policy": "flag"})
        original = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        tree = self.preview(original)
        root = tree["root_issue_ids"][0]
        complete = [option for option in tree["options"] if root in option["fixed_issue_ids"] and not option["downstream_issue_ids"]]
        self.assertEqual(len(complete), 1, "Independent acquisition rules must be repaired together.")
        self.assertEqual({edit["qualifier"]["id"] for edit in complete[0]["edits"]}, {a, b})
        self.assertEqual(complete[0]["cost"]["distinct_edits"], 2)
        self.apply({**command, "base_evaluation": original["id"], "edits": complete[0]["edits"]})
        learned = self.article(holder, 2)["learned_abilities"][0]
        self.assertEqual(learned["evaluations"][0]["status"], "passed")
        self.assertIn(original, learned["evaluations"])

    def test_joint_alternatives_stop_at_a_bounded_prefix_without_a_minimum_claim(self):
        from .models import WikiRuleRevision
        ability, holder, _, _, _, _, _, _ = self._repair_fixture()
        first = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        for group in range(6):
            definition = deepcopy(first.definition)
            definition["family"] = str(uuid4())
            definition["expression"]["operator"] = "O05"
            for index, node in enumerate(definition["expression"]["args"]):
                trait = self.entry(f"Joint route {group} rating {index}", "trait")
                self.fact(holder, "actual_rating", "5", qualifier_id=trait)
                node["args"][0]["bindings"]["qualifier"]["value"]["ref"]["id"] = trait
                node["args"][1]["value"]["decimal"] = "10"
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
        original = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        tree = self.preview(original)
        self.assertEqual(len(tree["options"]), 32)
        for option in tree["options"]:
            self.assertEqual(option["cost"]["distinct_edits"], 7)
            self.assertEqual(option["cost"]["minimum"], "incomplete")
            self.assertIn(tree["root_issue_ids"][0], option["fixed_issue_ids"])
            self.assertTrue(any("first 32 explored combinations" in scope for scope in option["unexamined"]))
        first = self.preview(original, route_page=1)
        second = self.preview(original, route_page=2)
        def signatures(page):
            return {tuple(sorted(edit["qualifier"]["id"] for edit in option["edits"])) for option in page["options"]}
        self.assertEqual(len(signatures(first) | signatures(second)), 64)
        self.assertIn("MORE_RATING_ROUTES", {row["code"] for row in first["reasons"]})
        self.assertNotIn("MORE_RATING_ROUTES", {row["code"] for row in second["reasons"]})
        self.assertTrue(all(option["cost"]["minimum"] == "incomplete" for option in second["options"]))
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": True, "route_page": 3}
        self.assertEqual(self.browser.get(path, params).status_code, 422)
        self.entry("Later change", "source")
        self.assertEqual(self.browser.get(path, {**params, "route_page": 2}).status_code, 409)

    def test_strict_bounds_choose_a_writer_representable_value_and_retain_the_open_region(self):
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        self.constraint(holder, trait, call("O04", call("O03.GT", self.rating(trait), quantity("10", "rating_level")),
            call("O03.LT", self.rating(trait), quantity("15", "rating_level"))), source, policy="flag")
        option = next(option for option in self.preview(original)["options"] if option["edits"])
        self.assertIn("(10, 15)", option["description"])
        self.assertEqual(option["edits"][0]["value"]["decimal"], "10.000000001")
        self.assertEqual(option["downstream_issue_ids"], [])

    def test_compliance_remains_a_dependent_finding_and_other_times_do_not_supply_hard_bounds(self):
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        other = self.entry("Other holder", "person")
        self.fact(other, "actual_rating", "5", qualifier_id=trait)
        self.constraint(other, trait, call("O03.LE", self.rating(trait), quantity("9", "rating_level")), source)
        self.constraint(holder, trait, call("O03.LE", self.rating(trait), quantity("9", "rating_level")), source, tick=3)
        first = next(option for option in self.preview(original)["options"] if option["edits"])
        self.assertEqual(first["edits"][0]["value"]["decimal"], "10")
        self.assertNotIn("numeric range", first["description"])
        self.constraint(holder, trait, call("O03.LE", self.rating(trait), quantity("9", "rating_level")), source, purpose="compliance")
        tree = self.preview(original)
        option = next(option for option in tree["options"] if option["edits"])
        self.assertEqual(option["edits"][0]["value"]["decimal"], "10")
        self.assertTrue(option["downstream_issue_ids"])
        self.assertTrue(any(reason["code"] == "DEPENDENT_COMPLIANCE_UNRESOLVED" for reason in tree["reasons"]))

    def test_a_general_predicate_is_checked_without_fabricating_an_independent_interval(self):
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        self.constraint(holder, trait, call("O03.LE", call("O09", self.rating(trait), quantity("1", "rating_level")),
            quantity("9", "rating_level")), source)
        tree = self.preview(original)
        option = next(option for option in tree["options"] if option["edits"])
        self.assertIn("necessary numeric region", option["description"])
        self.assertTrue(option["unexamined"])
        self.assertTrue(option["downstream_issue_ids"])
        self.assertTrue(any(reason["code"] == "FIXED_FEASIBILITY_UNRESOLVED" for reason in tree["reasons"]))

    def test_explicit_values_are_validated_before_reserving_a_preview(self):
        from .models import WikiRuleWork
        _, _, _, trait, _, _, original, _ = self._repair_fixture()
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        count = WikiRuleWork.objects.count()
        for proposed in ({trait: "10.0000000001"}, {"bad-id": "12"}, {trait: 12}, ["12"]):
            response = self.browser.get(path, {"base_edit": self.edit, "from_tick": 2, "keep_access": True,
                "proposed_ratings": json.dumps(proposed)})
            self.assertEqual(response.status_code, 400, response.json())
        self.assertEqual(WikiRuleWork.objects.count(), count)
        self.assertEqual(self.browser.get(path, {"base_edit": self.edit, "from_tick": 2, "keep_access": True, "view_as": str(uuid4())}).status_code, 400)

    def test_legacy_and_range_preview_identities_and_rollback_keep_their_saved_meanings(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from .models import WikiRuleWork, WikiRuleWorkChunk
        from .wiki_preview_work import start_preview, preview_result
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        self.constraint(holder, trait, call("O03.LE", self.rating(trait), quantity("9", "rating_level")), source)
        request = {"evaluation_id": original["id"], "expected_edit": self.edit, "start": 2, "keep_access": True}
        key = str(uuid4())
        legacy = start_preview(self.world, self.owner.pk, "preview_repairs", request, self.edit, key)
        self.assertTrue(any(option["edits"] and option["fixed_issue_ids"] for option in legacy["options"]))
        current = start_preview(self.world, self.owner.pk, "preview_repair_ranges", request, self.edit, key)
        self.assertTrue(any("No admissible" in option["description"] for option in current["options"]))
        old, new = [WikiRuleWork.objects.get(kind=kind) for kind in ("preview_repairs", "preview_repair_ranges")]
        self.assertNotEqual(old.pk, new.pk)
        self.assertEqual(old.payload["preview_key"], new.payload["preview_key"])
        before = list(WikiRuleWork.objects.order_by("id").values())
        chunks = list(WikiRuleWorkChunk.objects.order_by("id").values())
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0057_canonical_history_indexes")])
            self.assertEqual(list(WikiRuleWork.objects.order_by("id").values()), before)
            self.assertEqual(list(WikiRuleWorkChunk.objects.order_by("id").values()), chunks)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        self.assertEqual(preview_result(self.world, self.owner.pk, old.pk), legacy)
        self.assertEqual(preview_result(self.world, self.owner.pk, new.pk), current)

    def test_read_only_preview_is_reauthorized_after_revocation(self):
        from .models import WikiRuleWork, WorldAccess
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        self.constraint(holder, trait, call("O03.LE", self.rating(trait), quantity("15", "rating_level")), source)
        reader = fixtures.provision("repair-range-reader")
        access = WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", capabilities=[], enabled=True)
        browser, _ = self.sign_in(reader)
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": True}
        response = browser.get(path, params)
        self.assertEqual(response.status_code, 200, response.json())
        work = WikiRuleWork.objects.get(principal=reader, kind="preview_repair_ranges")
        result_path = self.path + "/rule-work/" + str(work.pk) + "/preview"
        self.assertEqual(browser.get(result_path).status_code, 200)
        access.enabled = False; access.save(update_fields=["enabled"])
        self.assertEqual(browser.get(path, params).status_code, 404)
        self.assertEqual(browser.get(result_path).status_code, 404)

    def test_bounded_constraint_inventory_keeps_its_unexamined_scope_visible(self):
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        _, checked = self.constraint(holder, trait, call("O03.LE", self.rating(trait), quantity("15", "rating_level")), source)
        sample = WikiRuleEvaluation.objects.get(pk=checked)
        WikiRuleEvaluation.objects.bulk_create([WikiRuleEvaluation(revision=sample.revision, subject=sample.subject,
            tick=sample.tick, source_edit=sample.source_edit, result=deepcopy(sample.result), snapshots=deepcopy(sample.snapshots),
            dependencies=deepcopy(sample.dependencies)) for _ in range(65)])
        tree = self.preview(original)
        option = next(option for option in tree["options"] if option["edits"])
        self.assertTrue(option["unexamined"])
        self.assertEqual(option["cost"]["minimum"], "incomplete")
        self.assertTrue(option["downstream_issue_ids"])
        self.assertTrue(any(reason["code"] == "FIXED_CONSTRAINT_SCOPE_UNFINISHED" for reason in tree["reasons"]))

    def test_shared_check_budget_retains_an_unresolved_dependent_scope(self):
        from .models import WikiRuleWork
        _, holder, _, trait, source, _, original, _ = self._repair_fixture()
        self.constraint(holder, trait, call("O03.LE", self.rating(trait), quantity("15", "rating_level")), source)
        with override_settings(WIKI_WORK_CHECKS=1):
            tree = self.preview(original)
        self.assertTrue(any(reason["code"] == "REPAIR_CHECK_SCOPE_UNFINISHED" for reason in tree["reasons"]))
        self.assertTrue(next(option for option in tree["options"] if option["edits"])["downstream_issue_ids"])
        self.assertEqual(WikiRuleWork.objects.get(kind="preview_repair_ranges").processed, 1)

    def test_multiple_routes_bound_diagnostics_without_claiming_a_complete_plan(self):
        from .models import WikiRuleRevision
        ability, holder, a, b, source, grant, _, _ = self._repair_fixture()
        self.apply({"op": "record_ability_assignment", "grant_id": grant, "name": "Required practice", "tick": 3, "required": True})
        revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        definition = deepcopy(revision.definition)
        definition["expression"]["operator"] = "O05"
        for node in definition["expression"]["args"]:
            node["args"][1]["value"]["decimal"] = "10"
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": str(revision.pk), "definition": definition, "policy": "flag"})
        original = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        _, checked = self.constraint(holder, b, call("O03.LE", call("O09", self.rating(a), self.rating(b)), quantity("14", "rating_level")), source)
        sample = WikiRuleEvaluation.objects.get(pk=checked)
        WikiRuleEvaluation.objects.bulk_create([WikiRuleEvaluation(revision=sample.revision, subject=sample.subject,
            tick=sample.tick, source_edit=sample.source_edit, result=deepcopy(sample.result), snapshots=deepcopy(sample.snapshots),
            dependencies=deepcopy(sample.dependencies)) for _ in range(63)])
        tree = self.preview(original, keep_access=False)
        self.assertLessEqual(len(tree["issues"]), 100)
        marker = next(reason for reason in tree["reasons"] if reason["code"] == "REPAIR_DIAGNOSTIC_LIMIT")
        self.assertIn("unexamined", marker["actual"]["value"])
        scope = next(issue for issue in tree["issues"] if marker["id"] in issue["reason_ids"])
        self.assertEqual(scope["options"], [], "Unexamined scope cannot be resolved by a later unrelated assignment edit.")
        self.assertTrue(any(option["unexamined"] for option in tree["options"]))
        self.assertTrue(all(option["cost"]["minimum"] == "incomplete" for option in tree["options"]))


class RepairRegionTests(TestCase):
    rating = RepairRangeTests.rating

    def test_regions_agree_with_independent_values_across_comparisons_unions_and_complements(self):
        from .wiki_repair_conditions import project_region
        trait, holder = str(uuid4()), str(uuid4())
        comparisons = {"GE": lambda x, y: x >= y, "GT": lambda x, y: x > y, "LE": lambda x, y: x <= y,
            "LT": lambda x, y: x < y, "EQ": lambda x, y: x == y, "NE": lambda x, y: x != y}
        for relation, expected in comparisons.items():
            for boundary in (-1, 0, 5, 10, 15):
                for reverse in (False, True):
                    operands = [self.rating(trait), quantity(str(boundary), "rating_level")]
                    if reverse: operands.reverse()
                    predicate = call("O03." + relation, *operands)
                    for mode in ("plain", "not", "and", "or"):
                        node = predicate if mode == "plain" else call({"not": "O06", "and": "O04", "or": "O05"}[mode], predicate,
                            *([] if mode == "not" else [call("O03.GE", self.rating(trait), quantity("8", "rating_level"))]))
                        region = project_region(node, trait, holder, {})
                        self.assertIsNotNone(region)
                        for half in range(-4, 35):
                            value = Decimal(half) / 2
                            answer = expected(Decimal(boundary), value) if reverse else expected(value, Decimal(boundary))
                            answer = not answer if mode == "not" else answer and value >= 8 if mode == "and" else answer or value >= 8 if mode == "or" else answer
                            self.assertEqual(any(item.contains(value) for item in region), answer, (relation, boundary, reverse, mode, value))

    def test_representable_examples_respect_precision_and_empty_grid_intervals(self):
        from .wiki_repair_conditions import Interval, example
        self.assertEqual(example([Interval(Decimal(10), Decimal(15), False, False)], Decimal(10)), Decimal("10.000000001"))
        self.assertIsNone(example([Interval(Decimal("10.0000000001"), Decimal("10.0000000002"), True, True)], Decimal(10)))
        self.assertEqual(example([Interval(Decimal("-10.0000000002"), Decimal("-9"), False, True)], Decimal(-11)), Decimal("-10"))
        precise = Decimal("10.0000000000000000000000000001")
        self.assertEqual(example([Interval(precise, Decimal(15), True, True)], precise), Decimal("10.000000001"))
