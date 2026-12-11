from copy import deepcopy
from uuid import uuid4
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch
import json
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from .test_wiki_expressions import call, literal, quantity
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .models import WikiWorld, WikiAssertion, WikiRuleEvaluation, MutationReceipt, WikiRuleWork
from .test_wiki import repair_preview_post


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

    @override_settings(WIKI_REPAIR_PREVIEWS_PER_MINUTE=1)
    def test_repair_preview_read_never_reserves_and_post_replays_under_meter(self):
        _, _, _, _, _, _, original, _ = self._repair_fixture()
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        options = {"base_edit": self.edit, "from_tick": 2, "keep_access": True}
        work = WikiRuleWork.objects.filter(wiki_id=self.world, kind="preview_repair_ranges")
        key = str(uuid4())
        headers = {"Idempotency-Key": key}
        self.assertEqual(self.browser.get(path, options, headers=headers).status_code, 404)
        self.assertEqual(self.browser.post(path, options, content_type="application/json", headers=headers).status_code, 403)
        self.assertEqual(work.count(), 0)
        created = repair_preview_post(self.browser, path, options, headers=headers)
        self.assertEqual(created.status_code, 200, created.json())
        job = work.get()
        self.assertEqual(self.browser.get(path, options, headers=headers).json(), created.json())
        self.assertEqual(repair_preview_post(self.browser, path, options, headers=headers).json(), created.json())
        mismatch = self.browser.get(path, {**options, "keep_access": False}, headers=headers)
        self.assertEqual(mismatch.status_code, 409)
        limited = repair_preview_post(self.browser, path, options, headers={"Idempotency-Key": str(uuid4())})
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.json()["code"], "REPAIR_PREVIEW_RATE_LIMIT")
        status = self.browser.get(self.path + "/rule-work/" + str(job.pk) + "/preview")
        self.assertEqual(status.json(), created.json())
        self.assertEqual(work.count(), 1)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        job.payload["repair_expires_at"] = 1
        job.save(update_fields=["payload"])
        expired = self.browser.get(self.path + "/rule-work/" + str(job.pk) + "/preview")
        self.assertEqual(expired.status_code, 410, expired.json())
        historical = self.browser.get(self.path + "/rule-work/" + str(job.pk) + "/preview", {"historical": True})
        self.assertEqual(historical.json(), created.json())
        self.assertEqual(repair_preview_post(self.browser, path, options, headers=headers).status_code, 410)

    def test_cancel_pending_repair_keeps_request_and_prevents_resume(self):
        _, _, _, _, _, _, original, _ = self._repair_fixture()
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        options = {"base_edit": self.edit, "from_tick": 2, "keep_access": True}
        headers = {"Idempotency-Key": str(uuid4())}
        with patch("cgs.worlds.wiki_work_process.resume_isolated_preview",
                side_effect=lambda claim: {"kind": "work_status", "id": str(claim.work_id)}):
            first = repair_preview_post(self.browser, path, options, headers=headers)
        self.assertEqual(first.status_code, 202, first.json())
        identity = first.json()["id"]
        job_url = self.path + "/rule-work/" + identity + "/preview"
        for _ in range(2):
            result = self.browser.delete(job_url, headers={"X-CSRFToken": self.token})
            self.assertEqual(result.status_code, 204)
        replay = repair_preview_post(self.browser, path, options, headers=headers)
        self.assertEqual(replay.status_code, 409, replay.json())
        self.assertEqual(replay.json()["code"], "REPAIR_PREVIEW_CANCELLED")
        self.assertEqual(WikiRuleWork.objects.filter(wiki_id=self.world, kind="preview_repair_ranges").count(), 1)
        self.assertFalse(WikiRuleWork.objects.get(pk=identity).chunks.exists())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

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
        response = repair_preview_post(self.browser, self.path + "/grant-evaluations/" + original["id"] + "/repairs",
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

    def test_joint_edits_reach_one_compliance_check_by_both_rating_paths(self):
        from .models import WikiRuleRevision
        ability, holder, a, b, source, _, _, _ = self._repair_fixture()
        revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        definition = deepcopy(revision.definition)
        definition["expression"]["args"][0]["args"][1]["value"]["decimal"] = "10"
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": str(revision.pk),
            "definition": definition, "policy": "flag"})
        _, checked = self.constraint(holder, b, call("O03.LE", call("O09", self.rating(a), self.rating(b)),
            quantity("15", "rating_level")), source, purpose="compliance")
        original = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        tree = self.preview(original)
        option = tree["options"][0]
        self.assertEqual(len(option["edits"]), 2)
        self.assertEqual(len(option["downstream_issue_ids"]), 1)
        issue = next(row for row in tree["issues"] if row["id"] == option["downstream_issue_ids"][0])
        reasons = [row for row in tree["reasons"] if row["id"] in issue["reason_ids"]]
        self.assertIn(checked, str(reasons))
        self.assertEqual({ref["id"] for row in reasons for ref in row["evidence"] if ref["kind"] == "trait"}, {a, b})
        self.assertEqual(option["cost"]["minimum"], "incomplete")

    def test_both_alternatives_prove_one_edit_only_in_the_declared_rating_scope(self):
        from .models import WikiRuleRevision
        ability, holder, a, b, source, _, _, _ = self._repair_fixture()
        revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        definition = deepcopy(revision.definition)
        definition["expression"]["operator"] = "O05"
        for node in definition["expression"]["args"]:
            node["args"][1]["value"]["decimal"] = "10"
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": str(revision.pk),
            "definition": definition, "policy": "flag"})
        original = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": True, "operational_goals": "[]"}
        tree = repair_preview_post(self.browser, path, params).json()
        self.assertEqual({row["edits"][0]["qualifier"]["id"] for row in tree["options"]}, {a, b})
        for option in tree["options"]:
            self.assertEqual(option["cost"]["minimum"], "proved")
            self.assertIn("exact-time rating", str(option["cost"]["assumptions"]))
        with_access = repair_preview_post(self.browser, path, {**params, "keep_access": False}).json()
        self.assertTrue(all(row["cost"]["minimum"] == "incomplete" for row in with_access["options"]))
        self.constraint(holder, b, call("O03.LE", call("O09", self.rating(a), self.rating(b)),
            quantity("14", "rating_level")), source, purpose="compliance")
        blocked = repair_preview_post(self.browser, path, {**params, "base_edit": self.edit}).json()
        self.assertTrue(all(row["downstream_issue_ids"] and row["cost"]["minimum"] == "incomplete"
                            for row in blocked["options"]))

    def test_selected_combined_rating_repair_matches_an_independent_cost_oracle(self):
        from itertools import product
        from .models import WikiRuleRevision

        ability, holder, a, b, source, _, original, command = self._repair_fixture()
        revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        definition = deepcopy(revision.definition)
        definition["expression"]["operator"] = "O05"
        for node in definition["expression"]["args"]:
            node["args"][1]["value"]["decimal"] = "10"
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": str(revision.pk),
            "definition": definition, "policy": "flag"})
        _, check_id = self.constraint(holder, b, call("O04",
            call("O03.LE", call("O09", self.rating(a), self.rating(b)), quantity("14", "rating_level")),
            call("O03.GE", self.rating(a), quantity("0", "rating_level")),
            call("O03.GE", self.rating(b), quantity("0", "rating_level"))), source, purpose="compliance")
        original = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        old_check = WikiRuleEvaluation.objects.get(pk=check_id)
        original_facts = list(WikiAssertion.objects.filter(entry_id=holder).values())
        before = self.edit
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": before, "from_tick": 2, "keep_access": True,
            "operational_goals": json.dumps([check_id])}

        # This independent integer enumeration provides the expected alternatives.
        # The continuous bound also gives them exactly: if a >= 10 then b <= 4,
        # so movement is at least 5 + 1, and only (10, 4) attains it on that route.
        pairs = [(left, right) for left, right in product(range(15), repeat=2)
            if max(left, right) >= 10 and left + right <= 14]
        def cost(pair):
            return (sum(value != 5 for value in pair), sum(abs(value - 5) for value in pair))
        best = min(map(cost, pairs))
        expected = {pair for pair in pairs if cost(pair) == best}
        self.assertEqual(expected, {(10, 4), (4, 10)})

        def complete_options(response):
            self.assertEqual(response.status_code, 200, response.json())
            tree = response.json()
            root = tree["root_issue_ids"][0]
            completed = {}
            for option in tree["options"]:
                if root not in option["fixed_issue_ids"] or option["downstream_issue_ids"]:
                    continue
                edits = {edit["qualifier"]["id"]: Decimal(edit["value"]["decimal"]) for edit in option["edits"]}
                self.assertEqual(set(edits), {a, b})
                completed[edits[a], edits[b]] = option
            return completed

        options = complete_options(repair_preview_post(self.browser, path, params))
        self.assertEqual(set(options), expected)
        for option in options.values():
            self.assertEqual(option["cost"]["distinct_edits"], 2)
            self.assertEqual(option["cost"]["minimum"], "incomplete")
            self.assertIn(check_id, str(option["requirements"]))
            self.assertTrue(any("bounded" in detail.lower() for detail in option["cost"]["assumptions"]))

        protected = complete_options(repair_preview_post(self.browser, path, {**params, "proposed_ratings": json.dumps({a: "11"})}))
        self.assertEqual(set(protected), {(11, 3)})
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=holder).values()), original_facts)

        selected = {**command, "version": 2, "base_evaluation": original["id"], "operational_goals": [check_id]}
        tampered = [edit for edit in options[10, 4]["edits"] if edit["qualifier"]["id"] == a]
        response = self.post({**selected, "edits": tampered}, expected=before)
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=holder).values()), original_facts)

        saved = self.apply({**selected, "edits": options[10, 4]["edits"]})
        self.assertEqual(self.edit, before + 1)
        current = WikiRuleEvaluation.objects.filter(check_id=old_check.check_id).latest("source_edit")
        self.assertTrue(current.result["outcome"]["value"]["value"])
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=old_check.pk).result, old_check.result)
        grant = self.article(holder, 2)["learned_abilities"][0]
        self.assertEqual(grant["evaluations"][0]["status"], "passed")
        self.assertIn(original, grant["evaluations"])
        completed = next(row for row in grant["repairs"] if row["id"] == saved)
        self.assertEqual(completed["operational_goals"], [{"before": check_id, "after": str(current.pk), "status": "passed"}])
        points = dict(WikiAssertion.objects.filter(entry_id=holder, field="actual_rating",
            qualifier_id__in=[a, b], from_tick=2, until_tick=3).values_list("qualifier_id", "value"))
        self.assertEqual({str(trait): value for trait, value in points.items()}, {a: "10", b: "4"})
        for tick in (1, 3):
            active = WikiAssertion.objects.filter(entry_id=holder, field="actual_rating",
                qualifier_id__in=[a, b], from_tick__lte=tick, until_tick__gt=tick)
            self.assertCountEqual(active.values_list("value", flat=True), ["5", "5"])

    def test_recursive_repairs_carry_protected_traits_and_recheck_the_selected_joint_plan(self):
        _, holder, a, b, source, _, original, command = self._repair_fixture()
        c, d = self.entry("Balance", "trait"), self.entry("Endurance", "trait")
        for trait in (c, d):
            self.fact(holder, "actual_rating", "5", qualifier_id=trait, until_tick=10)
        _, capacity = self.constraint(holder, b, call("O03.LE",
            call("O09", self.rating(b), self.rating(c)), quantity("14", "rating_level")), source)
        _, stability = self.constraint(holder, c, call("O03.LE", self.rating(d), self.rating(c)), source,
            purpose="compliance")
        prior = {row.pk: deepcopy(row.result) for row in WikiRuleEvaluation.objects.filter(pk__in=[capacity, stability])}
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": True, "operational_goals": [stability]}
        beginning = self.edit
        # B >= 10 forces C <= 4; selected D <= C then forces D <= 4.
        # Holding all other known facts fixed makes B=10, C=4, D=4 the closest solution.
        response = repair_preview_post(self.browser, path, params)
        self.assertEqual(response.status_code, 200, response.json())
        tree = response.json()
        root = tree["root_issue_ids"][0]
        option = next(row for row in tree["options"] if root in row["fixed_issue_ids"] and not row["downstream_issue_ids"])
        self.assertEqual({edit["qualifier"]["id"]: edit["value"]["decimal"] for edit in option["edits"]},
            {b: "10", c: "4", d: "4"})
        self.assertIn(stability, str(option["requirements"]))
        self.assertEqual(option["cost"]["minimum"], "incomplete")
        protected = repair_preview_post(self.browser, path, {**params, "allowed_ratings": [a, b, c]})
        self.assertEqual(protected.status_code, 200, protected.json())
        self.assertFalse(any(row["fixed_issue_ids"] and not row["downstream_issue_ids"] for row in protected.json()["options"]))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, beginning)

        final = {**command, "version": 2, "operational_goals": [stability]}
        missing_companion = [edit for edit in option["edits"] if edit["qualifier"]["id"] != d]
        self.assertEqual(self.post({**final, "edits": missing_companion}).status_code, 422)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, beginning)
        self.apply({**final, "edits": option["edits"]})
        self.assertEqual(self.edit, beginning + 1)
        for identity in (capacity, stability):
            earlier = WikiRuleEvaluation.objects.get(pk=identity)
            current = WikiRuleEvaluation.objects.filter(check_id=earlier.check_id).latest("source_edit")
            self.assertEqual(earlier.result, prior[earlier.pk])
            self.assertTrue(current.result["outcome"]["value"]["value"])
        learned = self.article(holder, 2)["learned_abilities"][0]["evaluations"]
        self.assertEqual(learned[0]["status"], "passed")
        self.assertIn(original, learned)
        self.assertEqual(WikiAssertion.objects.get(entry_id=holder, qualifier_id=a).value, "5")

    def test_joint_search_resolves_a_conjunctive_branch_that_needs_two_companions(self):
        _, holder, _, b, source, _, original, _ = self._repair_fixture()
        c, d = self.entry("Balance", "trait"), self.entry("Endurance", "trait")
        for trait in (c, d):
            self.fact(holder, "actual_rating", "5", qualifier_id=trait, until_tick=10)
        low = call("O03.LE", self.rating(b), quantity("5", "rating_level"))
        joint = call("O04", call("O03.GE", self.rating(c), quantity("6", "rating_level")),
            call("O03.GE", self.rating(d), quantity("6", "rating_level")))
        self.constraint(holder, b, call("O05", low, joint), source)
        tree = self.preview(original)
        option = next(row for row in tree["options"] if row["fixed_issue_ids"] and not row["downstream_issue_ids"])
        self.assertEqual({edit["qualifier"]["id"]: edit["value"]["decimal"] for edit in option["edits"]},
            {b: "10", c: "6", d: "6"})
        self.assertEqual(option["cost"]["minimum"], "incomplete")

    def test_joint_search_keeps_explicit_value_referenced_only_by_advisory_check(self):
        _, holder, _, b, source, _, original, _ = self._repair_fixture()
        c, d = self.entry("Balance", "trait"), self.entry("Endurance", "trait")
        for trait in (c, d):
            self.fact(holder, "actual_rating", "5", qualifier_id=trait, until_tick=10)
        self.constraint(holder, b, call("O03.LE", call("O09", self.rating(b), self.rating(c)), quantity("14", "rating_level")), source)
        self.constraint(holder, c, call("O03.LE", self.rating(c), self.rating(d)), source, purpose="compliance")
        tree = self.preview(original, {d: "7"})
        option = next(row for row in tree["options"] if row["fixed_issue_ids"] and not row["downstream_issue_ids"])
        self.assertEqual({edit["qualifier"]["id"]: edit["value"]["decimal"] for edit in option["edits"]},
            {b: "10", c: "4", d: "7"})
        self.assertIn(d, tree["rating_scope"])

    def test_strict_apply_requires_a_passing_mandatory_feasibility_result(self):
        from .models import WikiRepairApplication
        _, holder, _, b, source, _, original, command = self._repair_fixture()
        missing = self.entry("Missing balance reading", "trait")
        _, check = self.constraint(holder, b, call("O05",
            call("O03.LE", self.rating(b), quantity("5", "rating_level")),
            call("O03.GE", self.rating(missing), quantity("10", "rating_level"))), source)
        earlier = WikiRuleEvaluation.objects.get(pk=check)
        prior = deepcopy(earlier.result)
        expected_edit = self.edit
        facts = list(WikiAssertion.objects.filter(entry_id=holder).values())
        response = self.post(command)
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(response.json()["field_errors"][0]["code"], "REPAIR_FEASIBILITY_UNRESOLVED")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, expected_edit)
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=holder).values()), facts)
        self.assertFalse(WikiRepairApplication.objects.filter(base_evaluation_id=original["id"]).exists())
        application = WikiRepairApplication.objects.get(pk=self.apply({**command, "policy": "flag"}))
        checks = next(row["checks"] for row in application.before_state if row["kind"] == "mandatory_rating_checks")
        self.assertEqual(checks[0]["status"], "unresolved")
        reviewed = self.article(holder, 2)["learned_abilities"][0]["repairs"][0]["feasibility_review"]
        self.assertEqual(reviewed, {"complete": True, "checks": [
            {key: checks[0][key] for key in ("before", "after", "status")}]})
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=check).result, prior)


    def test_recursive_repair_stops_a_repeated_rating_frame_and_preserves_the_draft(self):
        _, holder, _, b, source, _, original, _ = self._repair_fixture()
        c = self.entry("Balance", "trait")
        self.fact(holder, "actual_rating", "5", qualifier_id=c, until_tick=10)
        self.constraint(holder, b, call("O03.LE", self.rating(b), self.rating(c)), source)
        self.constraint(holder, c, call("O03.LE",
            call("O09", self.rating(b), self.rating(c)), quantity("10", "rating_level")), source)
        before = list(WikiAssertion.objects.filter(entry_id=holder).values())
        tree = self.preview(original)
        self.assertTrue(any("cycle was stopped" in text for row in tree["options"] for text in row["unexamined"]))
        self.assertFalse(any(row["fixed_issue_ids"] and not row["downstream_issue_ids"] for row in tree["options"]))
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=holder).values()), before)


    def test_companion_adjustment_cannot_break_a_required_acquisition_rating(self):
        _, holder, a, b, source, _, original, _ = self._repair_fixture()
        _, checked = self.constraint(holder, b, call("O03.LE",
            call("O09", self.rating(a), self.rating(b)), quantity("14", "rating_level")), source)
        tree = self.preview(original)
        self.assertEqual(tree["options"][0]["edits"][0]["qualifier"]["id"], b)
        self.assertEqual(len(tree["options"][0]["edits"]), 1)
        self.assertTrue(tree["options"][0]["downstream_issue_ids"])
        self.assertIn(checked, str(tree["options"][0]["requirements"]))
        self.assertTrue(all("Combined rating repair" not in option["description"] for option in tree["options"]))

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
        self.assertEqual(repair_preview_post(self.browser, path, params).status_code, 422)
        self.entry("Later change", "source")
        self.assertEqual(repair_preview_post(self.browser, path, {**params, "route_page": 2}).status_code, 409)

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

    def test_selected_operational_goal_changes_the_joint_range_and_reopens_both_results(self):
        _, holder, _, trait, source, _, original, command = self._repair_fixture()
        _, checked = self.constraint(holder, trait, call("O03.GE", self.rating(trait), quantity("12", "rating_level")),
            source, purpose="compliance", policy="flag")
        prior = WikiRuleEvaluation.objects.get(pk=checked)
        self.assertEqual(self.article(holder, 2)["rule_evaluations"][0]["repair_traits"], [trait])
        self.assertNotIn("rule_evaluations", self.article(holder, 2, observer=holder))
        self.assertEqual(self.preview(original)["options"][0]["edits"][0]["value"]["decimal"], "10")
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": True, "route_page": 1,
            "operational_goals": json.dumps([checked])}
        response = repair_preview_post(self.browser, path, params)
        self.assertEqual(response.status_code, 200, response.json())
        option = response.json()["options"][0]
        self.assertEqual(Decimal(option["edits"][0]["value"]["decimal"]), Decimal("12"))
        self.assertFalse(option["downstream_issue_ids"])
        self.assertIn(checked, str(option["requirements"]))
        selected = {**command, "version": 2, "operational_goals": [checked]}
        before = self.edit, MutationReceipt.objects.filter(world_id=self.world).count()
        rejected = self.post(selected, expected=self.edit)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()))
        saved = self.apply({**selected, "edits": option["edits"]})
        current = WikiRuleEvaluation.objects.filter(check_id=prior.check_id).latest("source_edit")
        self.assertNotEqual(current.pk, prior.pk)
        self.assertTrue(current.result["outcome"]["value"]["value"])
        self.assertFalse(WikiRuleEvaluation.objects.get(pk=prior.pk).result["outcome"]["value"]["value"])
        grant = self.article(holder, 2)["learned_abilities"][0]
        repair = next(row for row in grant["repairs"] if row["id"] == saved)
        self.assertEqual(repair["operational_goals"], [{"before": checked, "after": str(current.pk), "status": "passed"}])
        self.assertNotIn("repair_traits", next(row for row in self.article(holder, 2)["rule_evaluations"] if row["id"] == checked))
        restricted = self.article(holder, 2, observer=holder)
        for hidden in (checked, str(current.pk), saved, "operational_goals"):
            self.assertNotIn(hidden, str(restricted))

    def test_joint_repair_rechecks_a_previously_missing_rating_and_preserves_the_unknown(self):
        from .models import WikiRuleRevision
        ability, holder, _, _, source, _, _, command = self._repair_fixture()
        missing = self.entry("Standing", "trait")
        revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        extra = deepcopy(revision.definition)
        extra["family"] = str(uuid4())
        extra["expression"] = deepcopy(extra["expression"]["args"][1])
        extra["expression"]["args"][0]["bindings"]["qualifier"]["value"]["ref"]["id"] = missing
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": extra, "policy": "flag"})
        _, checked = self.constraint(holder, missing, call("O03.GE", self.rating(missing), quantity("12", "rating_level")),
            source, purpose="compliance", policy="flag")
        article = self.article(holder, 2)
        self.assertEqual(article["rule_evaluations"][0]["status"], "unresolved")
        original = article["learned_abilities"][0]["evaluations"][0]
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        result = repair_preview_post(self.browser, path, {"base_edit": self.edit, "from_tick": 2, "keep_access": True,
            "operational_goals": json.dumps([checked])})
        self.assertEqual(result.status_code, 200, result.json())
        plan = result.json()["options"][0]
        self.assertEqual(len(plan["edits"]), 2)
        self.assertEqual(plan["cost"]["minimum"], "proved")
        self.apply({**command, "base_evaluation": original["id"], "version": 2, "operational_goals": [checked],
            "edits": plan["edits"]})
        reopened = self.article(holder, 2)
        self.assertEqual([row["status"] for row in reopened["rule_evaluations"]], ["passed", "unresolved"])
        self.assertEqual(reopened["learned_abilities"][0]["evaluations"][0]["status"], "passed")
        self.assertFalse(WikiAssertion.objects.filter(entry_id=holder, qualifier_id=missing, from_tick__lt=2).exists())

    def test_ending_access_cannot_silently_resolve_a_selected_check(self):
        _, holder, _, trait, source, _, original, command = self._repair_fixture()
        _, checked = self.constraint(holder, trait, call("O03.GE", self.rating(trait), quantity("12", "rating_level")),
            source, purpose="compliance", policy="flag")
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": False}
        legacy = repair_preview_post(self.browser, path, {**params, "route_page": 1}).json()
        self.assertNotIn("AVAILABLE_COMPLIANCE_GOAL", str(legacy))
        available = repair_preview_post(self.browser, path, {**params, "operational_goals": "[]"}).json()
        self.assertIn("AVAILABLE_COMPLIANCE_GOAL", str(available))
        tree = repair_preview_post(self.browser, path, {**params, "operational_goals": json.dumps([checked])}).json()
        end = next(row for row in tree["options"] if row["description"].startswith("End access"))
        self.assertTrue(end["downstream_issue_ids"])
        selected = {**command, "version": 2, "operational_goals": [checked], "edits": end["edits"]}
        before = self.edit, MutationReceipt.objects.filter(world_id=self.world).count()
        rejected = self.post(selected, expected=self.edit)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertIn("OPERATIONAL_GOAL_UNRESOLVED", str(rejected.json()))
        self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()))
        self.assertIsNone(self.article(holder, 2)["learned_abilities"][0]["ended_at"])
        saved = self.apply({**selected, "policy": "flag"})
        grant = self.article(holder, 2)["learned_abilities"][0]
        self.assertEqual(grant["ended_at"], 2)
        repair = next(row for row in grant["repairs"] if row["id"] == saved)
        self.assertEqual(repair["operational_goals"], [{"before": checked, "after": checked, "status": "failed"}])

    def test_superseded_compliance_cannot_enter_a_current_plan(self):
        _, holder, _, trait, source, _, _, command = self._repair_fixture()
        _, checked = self.constraint(holder, trait, call("O03.GE", self.rating(trait), quantity("12", "rating_level")),
            source, purpose="compliance", policy="flag")
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        fact = WikiAssertion.objects.get(entry_id=holder, field="actual_rating", qualifier_id=trait)
        self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "6"})
        current = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        successor = WikiRuleEvaluation.objects.get(pk=checked).check_id
        latest = WikiRuleEvaluation.objects.filter(check_id=successor).latest("source_edit")
        self.assertNotEqual(str(latest.pk), checked)
        path = self.path + "/grant-evaluations/" + current["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": True}
        self.assertEqual(repair_preview_post(self.browser, path, {**params, "operational_goals": json.dumps([checked])}).status_code, 404)
        selected = {**command, "version": 2, "base_evaluation": current["id"], "operational_goals": [checked]}
        self.assertEqual(self.post(selected, expected=self.edit).status_code, 404)
        outside, token = self.sign_in(fixtures.provision("outside-selected-goals"))
        params["operational_goals"] = json.dumps([str(latest.pk)])
        self.assertEqual(repair_preview_post(outside, path, params).status_code, 404)
        self.assertEqual(self.post({**selected, "operational_goals": [str(latest.pk)]}, browser=outside, token=token).status_code, 404)
        self.assertEqual(repair_preview_post(self.browser, path, params).status_code, 200)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    def test_unrelated_checks_cannot_enter_a_reviewed_plan(self):
        _, holder, _, trait, source, _, original, command = self._repair_fixture()
        expression = call("O03.GE", self.rating(trait), quantity("12", "rating_level"))
        _, checked = self.constraint(holder, trait, expression, source, purpose="compliance", policy="flag", tick=3)
        path = self.path + "/grant-evaluations/" + original["id"] + "/repairs"
        params = {"base_edit": self.edit, "from_tick": 2, "keep_access": True}
        self.assertEqual(repair_preview_post(self.browser, path, {**params, "operational_goals": json.dumps([checked])}).status_code, 404)
        self.assertEqual(repair_preview_post(self.browser, path, {**params, "operational_goals": json.dumps([checked, checked])}).status_code, 400)
        for version, expected in ((1, 400), (2, 404)):
            result = self.post({**command, "version": version, "operational_goals": [checked]}, expected=self.edit)
            self.assertEqual(result.status_code, expected, result.json())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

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
            response = repair_preview_post(self.browser, path, {"base_edit": self.edit, "from_tick": 2, "keep_access": True,
                "proposed_ratings": json.dumps(proposed)})
            self.assertEqual(response.status_code, 400, response.json())
        self.assertEqual(WikiRuleWork.objects.count(), count)
        self.assertEqual(repair_preview_post(self.browser, path, {"base_edit": self.edit, "from_tick": 2, "keep_access": True, "view_as": str(uuid4())}).status_code, 400)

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
        response = repair_preview_post(browser, path, params)
        self.assertEqual(response.status_code, 200, response.json())
        work = WikiRuleWork.objects.get(principal=reader, kind="preview_repair_ranges")
        result_path = self.path + "/rule-work/" + str(work.pk) + "/preview"
        self.assertEqual(browser.get(result_path).status_code, 200)
        access.enabled = False; access.save(update_fields=["enabled"])
        self.assertEqual(repair_preview_post(browser, path, params).status_code, 404)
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

    def test_unfinished_search_cannot_certify_missing_compliance_or_change_dated_facts(self):
        from .models import WikiGrantEvaluation, WikiRepairApplication
        _, holder, _, trait, source, grant, original, command = self._repair_fixture()
        absent = self.entry("Independent qualification", "trait")
        _, checked = self.constraint(holder, trait, call("O04",
            call("O03.GE", self.rating(trait), quantity("10", "rating_level")),
            call("O03.GE", self.rating(absent), quantity("1", "rating_level"))),
            source, purpose="compliance", policy="flag")

        def snapshot():
            return (WikiWorld.objects.get(pk=self.world).edit_counter,
                list(WikiAssertion.objects.filter(entry_id=holder).order_by("pk").values()),
                list(WikiRuleEvaluation.objects.filter(subject_id=holder).order_by("pk").values()),
                list(WikiGrantEvaluation.objects.filter(grant_id=grant).order_by("pk").values()),
                WikiRepairApplication.objects.filter(base_evaluation_id=original["id"]).count(),
                MutationReceipt.objects.filter(world_id=self.world).count())

        before = snapshot()
        with override_settings(WIKI_WORK_CHECKS=1):
            response = repair_preview_post(self.browser, self.path + "/grant-evaluations/" + original["id"] + "/repairs",
                {"base_edit": self.edit, "from_tick": 2, "keep_access": True,
                 "operational_goals": json.dumps([checked])})
        self.assertEqual(response.status_code, 200, response.json())
        tree = response.json()
        unfinished = {r["id"] for r in tree["reasons"] if r["code"] == "REPAIR_CHECK_SCOPE_UNFINISHED"}
        self.assertTrue(unfinished)
        issue = next(i for i in tree["issues"] if unfinished.intersection(i["reason_ids"]))
        self.assertFalse(issue["options"])
        option = next(o for o in tree["options"] if o["edits"])
        self.assertIn(issue["id"], option["downstream_issue_ids"])
        self.assertEqual(option["cost"]["minimum"], "incomplete")
        self.assertEqual(snapshot(), before)
        rejected = self.post({**command, "version": 2, "operational_goals": [checked], "edits": option["edits"]})
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(rejected.json()["field_errors"][0]["code"], "OPERATIONAL_GOAL_UNRESOLVED")
        self.assertEqual(snapshot(), before)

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

    def test_conditioned_addition_and_subtraction_agree_with_independent_decimal_bounds(self):
        from .wiki_repair_conditions import _closest_writer_value, project_region

        a, b, holder = str(uuid4()), str(uuid4()), str(uuid4())
        ceiling = call("O03.LT", call("O09", self.rating(a), self.rating(b)), quantity("11.75", "rating_level"))
        difference = call("O03.GT", call("O10", self.rating(a), self.rating(b)), quantity("1.25", "rating_level"))
        fixed = {a: Decimal("6.5")}
        for comparison in (ceiling, difference):
            self.assertIsNone(project_region(comparison, b, holder, fixed))
            self.assertIsNone(project_region(comparison, b, holder, {}, arithmetic=True))
            region = project_region(comparison, b, holder, fixed, arithmetic=True)
            self.assertIsNotNone(region)
            for candidate in map(Decimal, ("-1", "5.249999999", "5.25", "6")):
                self.assertEqual(any(row.contains(candidate) for row in region), candidate < Decimal("5.25"))
            self.assertEqual(_closest_writer_value(region, Decimal("6")), Decimal("5.249999999"))

    def test_representable_examples_respect_precision_and_empty_grid_intervals(self):
        from .wiki_repair_conditions import Interval, example
        self.assertEqual(example([Interval(Decimal(10), Decimal(15), False, False)], Decimal(10)), Decimal("10.000000001"))
        self.assertIsNone(example([Interval(Decimal("10.0000000001"), Decimal("10.0000000002"), True, True)], Decimal(10)))
        self.assertEqual(example([Interval(Decimal("-10.0000000002"), Decimal("-9"), False, True)], Decimal(-11)), Decimal("-10"))
        precise = Decimal("10.0000000000000000000000000001")
        self.assertEqual(example([Interval(precise, Decimal(15), True, True)], precise), Decimal("10.000000001"))
