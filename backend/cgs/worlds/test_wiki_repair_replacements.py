"""Active-access assignment repairs preserve separate qualification history."""
from copy import deepcopy
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from unittest.mock import patch

from . import test_wiki as fixtures
from .models import (MutationReceipt, WikiAbilityAssignment, WikiGrantEvaluation, WikiLearnedAbility,
    WikiRepairApplication, WikiRuleWork, WikiWorld, WorldAccess)
from .test_wiki_authority import call, literal, quantity
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .test_wiki import repair_preview_post


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class RepairReplacementTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    _repair_fixture = fixtures.WikiTests._repair_fixture

    def replacement_case(self, status="failed", *, assignments=1, retention_until=None):
        ability, holder, a, b, source, grant, original, command = self._repair_fixture()
        continuing = self.entry("Continuing credential", "trait")
        self.fact(holder, "actual_rating", "1", qualifier_id=continuing)
        definition = {"family": str(uuid4()), "entry": ability, "purpose": "retention", "roles": {"holder": "character"},
            "registry": RATING_REGISTRY_V1, "source": [],
            "expression": call("O03.GE", call("O02", subject={"kind": "role", "name": "holder"},
                field=literal("text", value="actual_rating"), qualifier=literal("ref", ref={"kind": "trait", "id": continuing})),
                quantity("1", "rating_level")),
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        if retention_until is not None:
            definition["effective"]["terms"].append({"kind": "upper", "tick": retention_until, "inclusive": False})
        self.apply({"op": "save_definition_revision", "version": 1, "definition": definition, "supersedes": None, "policy": "flag"})
        replacement = self.entry("Tarin", "person")
        for trait in (a, b):
            self.fact(replacement, "actual_rating", "10", qualifier_id=trait)
        if status != "unresolved":
            self.fact(replacement, "actual_rating", "1" if status == "passed" else "0", qualifier_id=continuing)
        candidate = WikiLearnedAbility.objects.get(pk=self.apply({"op": "record_learned_ability", "character_id": replacement,
            "ability_id": ability, "learned_at": 0, "policy": "flag"}))
        self.assertEqual(candidate.evaluations.latest("source_edit").status, "passed")
        self.assertEqual(candidate.retention_evaluations.filter(from_tick=0).latest("source_edit").status, status)
        uses = [self.apply({"op": "record_ability_assignment", "grant_id": grant, "name": "Required practice " + str(index + 1),
            "tick": 4 + index, "required": True}) for index in range(assignments)]
        return dict(ability=ability, holder=holder, source=source, grant=grant, original=original,
            command=command, candidate=candidate, assignments=uses, status=status)

    def candidate_history(self, case):
        candidate = case["candidate"]
        return (list(candidate.evaluations.order_by("pk").values()),
            list(candidate.retention_evaluations.order_by("pk").values()))

    def state(self, case):
        return (WikiWorld.objects.get(pk=self.world).edit_counter,
            MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiLearnedAbility.objects.filter(pk=case["grant"]).values()),
            list(WikiAbilityAssignment.objects.filter(pk__in=case["assignments"]).order_by("pk").values()),
            WikiRepairApplication.objects.count(), self.candidate_history(case))

    def preview(self, case):
        before = self.state(case)
        response = repair_preview_post(self.browser, self.path + "/grant-evaluations/" + case["original"]["id"] + "/repairs",
            {"base_edit": self.edit, "from_tick": 3, "keep_access": False})
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.state(case), before)
        return response.json()

    def reassign(self, case, tree, assignment=None, *, followup=False):
        identity = assignment or case["assignments"][0]
        prefix = "Keep the assignment and reassign" if followup else "Reassign to"
        choices = [option for option in tree["options"] if option["description"].startswith(prefix)
            and any(edit["field"] == "assigned_grant" and edit["subject"]["id"] == identity
                and edit["value"]["ref"]["id"] == str(case["candidate"].pk) for edit in option["edits"])]
        self.assertEqual(len(choices), 1)
        return choices[0]

    def test_cancellation_and_reassignment_are_one_final_slot_even_with_a_flag(self):
        case = self.replacement_case()
        tree = self.preview(case)
        ending, target = self.reassign(case, tree)["edits"]
        cancel = next(row for row in tree["options"] if row["description"] == "Cancel assignment")["edits"][-1]
        before = self.state(case)
        for edits in ([ending, cancel, target], [ending, target, cancel]):
            result = self.post({**case["command"], "edits": edits, "policy": "flag"})
            self.assertEqual(result.status_code, 422, result.json())
            self.assertIn("DUPLICATE_REPAIR_EDIT", str(result.json()))
            self.assertEqual(self.state(case), before)

    def test_reassignment_uses_only_current_selected_checks_for_the_replacement_and_time(self):
        from .test_wiki_repair_ranges import RepairRangeTests
        case = self.replacement_case()
        who = str(case["candidate"].character_id)
        trait = self.entry("Roster capacity", "trait")
        self.fact(who, "actual_rating", "1", qualifier_id=trait)
        def assessment(threshold, tick=4):
            return RepairRangeTests.constraint(self, who, trait, call("O03.GE", RepairRangeTests.rating(self, trait),
                quantity(threshold, "rating_level")), case["source"], purpose="compliance", policy="flag", tick=tick)[1]
        available, authorized, failed, wrong_time = assessment("1"), assessment("0"), assessment("2"), assessment("1", 5)
        tree = self.preview(case)
        choice = self.reassign(case, tree)
        self.assertIn(available, str(tree["reasons"]))
        self.assertNotIn(wrong_time, str(tree))
        target = {"assignment": case["assignments"][0], "grant": str(case["candidate"].pk)}
        def plan(check):
            return {**case["command"], "version": 2, "edits": choice["edits"],
                "replacement_checks": [{**target, "role": "availability", "evaluation": check},
                    {**target, "role": "authorization", "evaluation": authorized}]}
        before = self.state(case)
        for check, expected in ((wrong_time, 404), (failed, 422)):
            result = self.post(plan(check))
            self.assertEqual(result.status_code, expected, result.json())
            self.assertEqual(self.state(case), before)
        mismatch = plan(available)
        mismatch["replacement_checks"][0]["grant"] = case["grant"]
        self.assertEqual(self.post(mismatch).status_code, 422)
        self.assertEqual(self.state(case), before)
        saved = self.apply(plan(available))
        repair = next(row for row in self.article(case["holder"], 4)["learned_abilities"][0]["repairs"] if row["id"] == saved)
        self.assertEqual({(row["role"], row["after"], row["status"]) for row in repair["replacement_checks"]},
            {("availability", available, "passed"), ("authorization", authorized, "passed")})
        self.assertEqual(str(WikiAbilityAssignment.objects.get(pk=case["assignments"][0]).grant_id), target["grant"])

    def test_failed_retention_does_not_redefine_an_active_access_assignment(self):
        self.assert_active_reassignment("failed")

    def test_unknown_retention_does_not_redefine_an_active_access_assignment(self):
        self.assert_active_reassignment("unresolved")

    def test_passing_retention_remains_an_admissible_assignment_replacement(self):
        self.assert_active_reassignment("passed")

    def assert_active_reassignment(self, status):
        case = self.replacement_case(status)
        history = self.candidate_history(case)
        original = deepcopy(WikiGrantEvaluation.objects.filter(pk=case["original"]["id"]).values().get())
        option = self.reassign(case, self.preview(case))
        self.apply({**case["command"], "edits": option["edits"]})
        assignment = WikiAbilityAssignment.objects.get(pk=case["assignments"][0])
        self.assertEqual(assignment.grant_id, case["candidate"].pk)
        self.assertFalse(assignment.cancelled)
        self.assertEqual(WikiLearnedAbility.objects.get(pk=case["grant"]).ended_at, 3)
        self.assertEqual(self.candidate_history(case), history)
        self.assertEqual(WikiGrantEvaluation.objects.filter(pk=case["original"]["id"]).values().get(), original)
        reopened = self.article(str(case["candidate"].character_id), 4)
        grant = next(row for row in reopened["learned_abilities"] if row["id"] == str(case["candidate"].pk))
        self.assertEqual(grant["retention_evaluations"][0]["status"], status)

    def test_restored_reassignment_still_rejects_a_second_uncovered_required_assignment_atomically(self):
        case = self.replacement_case(assignments=2)
        tree = self.preview(case)
        first = self.reassign(case, tree, case["assignments"][0])
        before = self.state(case)
        rejected = self.post({**case["command"], "edits": first["edits"]})
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(rejected.json()["field_errors"][0]["code"], "DEPENDENT_ASSIGNMENT_UNRESOLVED")
        self.assertEqual(self.state(case), before)
        second = self.reassign(case, tree, case["assignments"][1])
        edits = [*first["edits"], *(edit for edit in second["edits"] if edit["field"] == "assigned_grant")]
        self.apply({**case["command"], "edits": edits})
        self.assertEqual(set(WikiAbilityAssignment.objects.filter(pk__in=case["assignments"]).values_list("grant_id", flat=True)),
            {case["candidate"].pk})

    def test_cancellation_followup_can_restore_required_assignment_with_preexisting_failed_retention(self):
        case = self.replacement_case()
        history = self.candidate_history(case)
        tree = self.preview(case)
        cancel = next(option for option in tree["options"] if option["description"] == "Cancel assignment")
        self.apply({**case["command"], "edits": cancel["edits"], "policy": "flag"})
        self.assertTrue(WikiAbilityAssignment.objects.get(pk=case["assignments"][0]).cancelled)
        choice = self.reassign(case, self.preview(case), followup=True)
        self.assertEqual(len(choice["edits"]), 1)
        self.apply({**case["command"], "edits": choice["edits"]})
        assignment = WikiAbilityAssignment.objects.get(pk=case["assignments"][0])
        self.assertFalse(assignment.cancelled)
        self.assertEqual(assignment.grant_id, case["candidate"].pk)
        self.assertEqual(self.candidate_history(case), history)

    def test_both_repair_routes_share_saved_qualification_context_without_a_new_blocking_goal(self):
        case = self.replacement_case()
        tree = self.preview(case)
        notes = [reason for reason in tree["reasons"] if reason["code"] == "REPLACEMENT_CONTINUING_CONTEXT"]
        self.assertEqual(len(notes), 1)
        note = notes[0]
        self.assertIn("is failed", note["actual"]["value"])
        self.assertIn("existing assessment unchanged", note["actual"]["value"])
        self.assertIn({"kind": "retention_evaluation", "id": str(case["candidate"].retention_evaluations.latest("source_edit").pk)}, note["evidence"])
        self.assertIn({"kind": "ability_assignment", "id": case["assignments"][0]}, note["evidence"])
        self.assertFalse(any(note["id"] in issue["reason_ids"] for issue in tree["issues"]))
        for followup in (False, True):
            option = self.reassign(case, tree, followup=followup)
            self.assertTrue(any("availability" in item for item in option["unexamined"]))
            self.assertTrue(any("authorization" in item for item in option["unexamined"]))
            self.assertEqual(option["cost"]["minimum"], "incomplete")

    def test_omitted_qualification_context_is_explicit_at_the_diagnostic_limit(self):
        case = self.replacement_case()
        with patch("cgs.worlds.wiki_repair_context.MAX_REPAIR_DIAGNOSTICS", 3):
            tree = self.preview(case)
        self.assertEqual(len(tree["reasons"]), 3)
        self.assertFalse(any(reason["code"] == "REPLACEMENT_CONTINUING_CONTEXT" for reason in tree["reasons"]))
        for followup in (False, True):
            self.assertTrue(any("qualification context is outside" in item
                for item in self.reassign(case, tree, followup=followup)["unexamined"]))

    def test_reassignment_retry_and_stale_command_preserve_qualification_history(self):
        case = self.replacement_case()
        history = self.candidate_history(case)
        option = self.reassign(case, self.preview(case))
        command = {**case["command"], "edits": option["edits"]}
        key = uuid4()
        first = self.post(command, key=key)
        self.assertEqual(first.status_code, 200, first.json())
        after = self.state(case)
        self.assertEqual(self.post(command, key=key).json(), first.json())
        self.assertEqual(self.state(case), after)
        self.assertEqual(self.post(command).status_code, 409)
        self.assertEqual(self.state(case), after)
        self.assertEqual(self.candidate_history(case), history)

    def test_unrelated_reader_cannot_observe_replacement_context_or_create_preview_work(self):
        case = self.replacement_case()
        reader = fixtures.provision("repair-replacement-stranger")
        browser, unused = self.sign_in(reader)
        before = (self.state(case), WikiRuleWork.objects.count())
        replies = [repair_preview_post(browser, self.path + "/grant-evaluations/" + identity + "/repairs",
            {"base_edit": self.edit, "from_tick": 3, "keep_access": False}) for identity in (case["original"]["id"], str(uuid4()))]
        self.assertEqual([reply.status_code for reply in replies], [404, 404])
        self.assertEqual(replies[0].json(), replies[1].json())
        self.assertEqual((self.state(case), WikiRuleWork.objects.count()), before)

    def test_authorized_read_only_editor_cannot_apply_a_reassignment(self):
        case = self.replacement_case()
        reader = fixtures.provision("repair-replacement-read-editor")
        WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", capabilities=[], enabled=True)
        browser, token = self.sign_in(reader)
        response = repair_preview_post(browser, self.path + "/grant-evaluations/" + case["original"]["id"] + "/repairs",
            {"base_edit": self.edit, "from_tick": 3, "keep_access": False})
        self.assertEqual(response.status_code, 200, response.json())
        option = self.reassign(case, response.json())
        before = self.state(case)
        rejected = self.post({**case["command"], "edits": option["edits"]}, browser=browser, token=token)
        self.assertEqual(rejected.status_code, 403, rejected.json())
        self.assertEqual(self.state(case), before)

    def test_actual_unprivileged_replacement_preview_child_reopens_without_authored_changes(self):
        self.assert_real_replacement_preview()

    def test_populated_replacement_preview_survives_repair_queue_rollback_under_intended_roles(self):
        self.assert_real_replacement_preview(rollback=True)

    def assert_real_replacement_preview(self, *, rollback=False):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .test_wiki_preview_work import PreviewWorkTests
        from .wiki_preview_work import preview_result
        from .wiki_temporal_runtime import retire_runtime_logins
        administrator = dict(connection.settings_dict)
        with AuthorityPreviewTests.runtime(self) as (admin, previous, retired), AuthorityPreviewTests.enabled(self):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            case = self.replacement_case()
            before = self.state(case)
            self.inline_preview_adapter.stop()
            key = uuid4()
            response = repair_preview_post(self.browser, self.path + "/grant-evaluations/" + case["original"]["id"] + "/repairs",
                {"base_edit": self.edit, "from_tick": 3, "keep_access": False}, headers={"Idempotency-Key": str(key)})
            self.assertIn(response.status_code, (200, 202), response.json())
            work = WikiRuleWork.objects.get(wiki_id=self.world, kind="preview_repair_ranges", payload__preview_key=str(key))
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            work.refresh_from_db()
            self.assertTrue(work.process_attempts.filter(return_code=0, receipt__isnull=True, pid__isnull=False).exists())
            self.assertIsNone(work.original_receipt_id)
            self.assertEqual(self.state(case), before)
            output = deepcopy(work.chunks.get(position=0).outputs)
            stored = deepcopy((work.payload, work.result))
            attempts = work.process_attempts.count()
            self.assertEqual(output, result)
            self.assertTrue(any(reason["code"] == "REPLACEMENT_CONTINUING_CONTEXT" for reason in result["reasons"]))
            runtime = dict(connection.settings_dict)
            if rollback:
                try:
                    connection.close()
                    connection.settings_dict.update(administrator)
                    MigrationExecutor(connection).migrate([("worlds", "0057_canonical_history_indexes")])
                    connection.close()
                    connection.settings_dict.update(runtime)
                    self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), result)
                    self.assertEqual(work.chunks.get(position=0).outputs, output)
                finally:
                    connection.close()
                    connection.settings_dict.update(administrator)
                    executor = MigrationExecutor(connection)
                    executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
                    admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                        sql.Identifier(runtime["USER"])))
                    admin.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
                        sql.Identifier(runtime["USER"])))
                    connection.close()
                    connection.settings_dict.update(runtime)
            self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), result)
            self.assertEqual(work.process_attempts.count(), attempts)
            work.refresh_from_db()
            self.assertEqual((work.payload, work.result), stored)
            self.assertEqual(work.chunks.get(position=0).outputs, output)
            self.assertEqual(self.state(case), before)
            with connection.cursor() as cursor:
                cursor.execute('SELECT current_user,rolsuper FROM pg_roles WHERE rolname=current_user')
                self.assertEqual(cursor.fetchone(), (runtime["USER"], False))
                cursor.execute("SELECT to_regclass('wiki_authority_target')")
                self.assertIsNotNone(cursor.fetchone()[0])
            self.assertIn(("worlds", "0067_authority_target_index"), MigrationExecutor(connection).loader.applied_migrations)
            loader = MigrationExecutor(connection).loader
            self.assertTrue(all(leaf in loader.applied_migrations for leaf in loader.graph.leaf_nodes("worlds")))
            choice = self.reassign(case, result)
            self.apply({**case["command"], "edits": choice["edits"]})
            self.assertEqual(work.chunks.get(position=0).outputs, output)
            self.assertEqual(self.candidate_history(case), before[-1])
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertEqual(cursor.fetchone()[0], administrator["USER"])
