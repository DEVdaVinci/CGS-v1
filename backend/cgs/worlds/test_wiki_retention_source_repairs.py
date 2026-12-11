"""Source correction hypotheses retain the source's actual temporal scope."""
from copy import deepcopy
import json

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki_temporal_grants as fixtures
from .models import WikiAssertion
from .wiki_retention_source_questions import source_hypothesis, source_hypothesis_intervals
from .wiki_temporal_grants import capture_grant_question, grant_answer_intervals, read_grant_proof
from .wiki_temporal_runtime import retire_runtime_logins
from .test_wiki import repair_preview_post


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class RetentionSourceRepairTests(TransactionTestCase):
    setUp = fixtures.TemporalGrantTests.setUp
    sign_in = fixtures.TemporalGrantTests.sign_in
    post = fixtures.TemporalGrantTests.post
    apply = fixtures.TemporalGrantTests.apply
    entry = fixtures.TemporalGrantTests.entry
    fact = fixtures.TemporalGrantTests.fact
    runtime = fixtures.TemporalGrantTests.runtime
    corpus = fixtures.TemporalGrantTests.corpus
    definition = fixtures.TemporalGrantTests.definition
    grant = fixtures.TemporalGrantTests.grant

    def source_case(self, *, finite=True, later="10"):
        from .wiki_retention_source_writes import source_record_scope
        self.corpus(history=False)
        self.declaration["value"] = later
        self.apply(self.declaration)
        self.apply(self.coverage)
        definition = self.definition("retention")
        if finite:
            definition["effective"]["terms"].append({"kind": "upper", "tick": 11, "inclusive": False})
        grant = self.grant(definition, 0)
        base = grant.retention_evaluations.filter(from_tick=0).latest("source_edit")
        fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=self.trait, from_tick=0)
        edit = {"subject": {"kind": "character", "id": self.holder}, "field": "actual_rating",
            "qualifier": {"kind": "trait", "id": self.trait}, "action": "correct_source",
            "value": {"kind": "quantity", "decimal": "10", "unit": "rating_level"},
            "effective": source_record_scope(fact)}
        command = {"op": "apply_retention_repair", "version": 2, "base_evaluation": str(base.pk),
            "source": {"kind": "source", "id": self.source}, "edits": [edit], "policy": "strict",
            "goal": "continuing_eligibility"}
        return grant, base, fact, command

    def test_version2_source_write_keeps_boundaries_and_negotiates_saved_history(self):
        from .models import WikiAssertionEventBoundary, WikiRetentionRepairApplication
        from .wiki_retention_repair_history import read_repair_history
        from .wiki_rule_wire import retention_repair_validator
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case()
            original = deepcopy(read_grant_proof(self.world, self.owner.pk, base.temporal_proof_id))
            boundaries = list(WikiAssertionEventBoundary.objects.filter(assertion=fact).values())
            retention_repair_validator("RetentionRepairSaveV2", 2).validate({"expected_edit": self.edit, "command": command})
            identity = self.apply(command)
            fact.refresh_from_db()
            self.assertEqual(fact.value, "10")
            self.assertEqual(list(WikiAssertionEventBoundary.objects.filter(assertion=fact).values()), boundaries)
            self.assertEqual(read_grant_proof(self.world, self.owner.pk, base.temporal_proof_id), original)
            app = WikiRetentionRepairApplication.objects.get(pk=identity)
            self.assertEqual(app.before_state[0]["version"], 2)
            self.assertEqual(app.before_state[1]["source_scope"], command["edits"][0]["effective"])
            self.assertEqual(app.successor_evaluation.status, "passed")
            older = read_repair_history(self.world, self.owner.pk, grant.pk, self.edit)
            self.assertEqual(older["state"], "compatible_reader_required")
            current = read_repair_history(self.world, self.owner.pk, grant.pk, self.edit, reader_version=2)
            self.assertEqual(current["repairs"][0]["version"], 2)
            self.assertEqual(current["repairs"][0]["edits"], command["edits"])

    def source_tree(self, base):
        from .wiki_rule_wire import retention_repair_validator
        reply = repair_preview_post(self.browser, self.path + "/retention-evaluations/" + str(base.pk) + "/repairs",
            {"base_edit": self.edit, "from_tick": 0, "keep_access": True, "repair_version": 2})
        self.assertEqual(reply.status_code, 200, reply.json())
        tree = reply.json()
        retention_repair_validator("RetentionRepairTreeV2", 2).validate(tree)
        return tree

    def test_source_preview_preserves_v1_reads_and_requires_v2_before_read_or_resume(self):
        from .models import MutationReceipt, WikiRetentionRepairApplication, WikiRuleWork, WikiWorld
        from .wiki_rule_wire import retention_repair_validator
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case()
            before = (WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values()))
            tree = self.source_tree(base)
            option = next(row for row in tree["options"] if tree["root_issue_ids"][0] in row["fixed_issue_ids"])
            self.assertEqual(option["edits"], command["edits"])
            work = WikiRuleWork.objects.get(wiki_id=self.world, payload__request__repair_version=2)
            path = self.path + "/rule-work/" + str(work.pk) + "/preview"
            attempts = work.process_attempts.count()
            self.assertEqual(self.browser.get(path).status_code, 426)
            read = self.browser.get(path, headers={"X-CGS-Retention-Repair-Version": "2"})
            self.assertEqual(read.status_code, 200, read.json())
            self.assertEqual(read.json(), tree)
            denied = self.browser.post(path, {}, content_type="application/json", headers={"X-CSRFToken": self.token})
            self.assertEqual(denied.status_code, 426, denied.json())
            self.assertEqual(work.process_attempts.count(), attempts)
            legacy = repair_preview_post(self.browser, self.path + "/retention-evaluations/" + str(base.pk) + "/repairs",
                {"base_edit": self.edit, "from_tick": 0, "keep_access": True})
            self.assertEqual(legacy.status_code, 200, legacy.json())
            retention_repair_validator("RetentionRepairTree").validate(legacy.json())
            self.assertEqual(legacy.json()["version"], 1)
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values())), before)
            self.assertFalse(WikiRetentionRepairApplication.objects.exists())

    def test_source_preview_needs_both_distinct_producers_for_the_complete_failed_interval(self):
        from .models import WikiRetentionRepairApplication
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case(later="5")
            # The saved findings retain the uncertain transition boundaries.
            # Review the segment where either distinct producer can apply.
            base = grant.retention_evaluations.filter(from_tick=4).latest("source_edit")
            self.assertEqual(base.until_tick, 8)
            command["base_evaluation"] = str(base.pk)
            tree = self.source_tree(base)
            fixed = [row for row in tree["options"] if tree["root_issue_ids"][0] in row["fixed_issue_ids"]]
            self.assertTrue(fixed)
            self.assertTrue(all(len(row["edits"]) == 2 for row in fixed))
            self.assertTrue(any(len(row["edits"]) == 1 and not row["fixed_issue_ids"] for row in tree["options"]))
            self.assertTrue(any(edit["effective"]["canonical_anchor"] is not None for edit in fixed[0]["edits"]))
            identity = self.apply({**command, "edits": fixed[0]["edits"]})
            self.assertEqual(WikiRetentionRepairApplication.objects.get(pk=identity).successor_evaluation.status, "passed")

    def test_wrong_source_scope_and_older_command_reject_without_partial_canon(self):
        from .models import MutationReceipt, WikiRetentionRepairApplication, WikiWorld
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case()
            before = (WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values()))
            wrong = deepcopy(command)
            wrong["edits"][0]["effective"]["boundaries"][0]["event"]["start_tick"] = 3
            for invalid, status in ((wrong, 422), ({**command, "version": 1}, 400),
                    ({**command, "edits": command["edits"] * 2}, 422)):
                reply = self.post(invalid)
                self.assertEqual(reply.status_code, status, reply.json())
                self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,
                    MutationReceipt.objects.filter(world_id=self.world).count(),
                    list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values())), before)
            self.assertFalse(WikiRetentionRepairApplication.objects.exists())

    def test_actual_source_preview_resumes_private_progress_and_reauthorizes_saved_reads(self):
        from unittest.mock import patch
        from .models import MutationReceipt, WikiRuleWork, WikiWorld, WorldAccess
        from .tests import provision
        from .wiki_temporal_work import TemporalContinuation
        from .wiki_work_budget import WorkBudgetExceeded
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case()
            reader = provision("source-repair-reader")
            access = WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", capabilities=[], enabled=True)
            browser, token = self.sign_in(reader)
            before = (WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values()))
            original, interrupted = TemporalContinuation.store, []
            def checkpoint(cache, key, value):
                original(cache, key, value)
                regions = value.get("regions", {}) if key == "active_source" else {}
                if regions.get("complete") and regions.get("pending") and not interrupted:
                    interrupted.append(True)
                    raise WorkBudgetExceeded("test restart after a retained source hypothesis region")
            with patch.object(TemporalContinuation, "store", new=checkpoint):
                reply = repair_preview_post(browser, self.path + "/retention-evaluations/" + str(base.pk) + "/repairs",
                    {"base_edit": self.edit, "from_tick": 0, "keep_access": True, "repair_version": 2})
                self.assertEqual(reply.status_code, 202, reply.json())
            self.assertTrue(interrupted)
            self.inline_preview_adapter.stop()
            with override_settings(WIKI_WORK_CHECKS=4):
                work = WikiRuleWork.objects.get(pk=reply.json()["id"])
                path = self.path + "/rule-work/" + str(work.pk) + "/preview"
                self.assertTrue(work.cursor.get("temporal"))
                retained = deepcopy(work.cursor)
                attempts = work.process_attempts.count()
                self.assertEqual(browser.get(path).status_code, 426)
                self.assertEqual(browser.get(path, headers={"X-CGS-Retention-Repair-Version": "2"}).status_code, 202)
                work.refresh_from_db()
                self.assertEqual(work.cursor, retained)
                self.assertEqual(work.process_attempts.count(), attempts)
                for step in range(32):
                    reply = browser.post(path, {}, content_type="application/json",
                        headers={"X-CSRFToken": token, "X-CGS-Retention-Repair-Version": "2"})
                    if reply.status_code != 202:
                        break
            self.assertEqual(reply.status_code, 200, reply.json())
            work.refresh_from_db()
            self.assertTrue(work.process_attempts.filter(pid__isnull=False, return_code=0, receipt__isnull=True).exists())
            self.assertTrue(any(row["edits"] for row in reply.json()["options"]))
            self.assertEqual(browser.get(path, headers={"X-CGS-Retention-Repair-Version": "2"}).json(), reply.json())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values())), before)
            access.enabled = False
            access.save(update_fields=["enabled"])
            self.assertEqual(browser.get(path, headers={"X-CGS-Retention-Repair-Version": "2"}).status_code, 404)

    def test_strict_source_repair_keeps_an_unresolved_tail_blocking_and_flag_preserves_it(self):
        from .models import MutationReceipt, WikiRetentionRepairApplication, WikiWorld
        from .wiki_retention import retention_assessment
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case(finite=False)
            before = (WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values()))
            reply = self.post(command)
            self.assertEqual(reply.status_code, 422, reply.json())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values())), before)
            self.assertFalse(WikiRetentionRepairApplication.objects.exists())
            identity = self.apply({**command, "policy": "flag"})
            self.assertEqual(WikiRetentionRepairApplication.objects.get(pk=identity).successor_evaluation.status, "passed")
            self.assertEqual(retention_assessment(grant, 3)[1], "passed")
            self.assertEqual(retention_assessment(grant, 11)[1], "unresolved")

    def test_queued_source_correction_revalidates_the_original_scope_and_receipt(self):
        from uuid import uuid4
        from .models import WikiRetentionRepairApplication, WikiWorld
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case()
            key, head = uuid4(), self.edit
            with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=4):
                reply = self.post(command, key=key)
                self.assertEqual(reply.status_code, 202, reply.json())
                receipt = reply.json()["receipt_id"]
                for step in range(32):
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                    self.assertEqual(WikiAssertion.objects.get(pk=fact.pk).value, "5")
                    reply = self.post(command, key=key)
                    if reply.status_code != 202:
                        break
            self.assertEqual(reply.status_code, 200, reply.json())
            app = WikiRetentionRepairApplication.objects.get(pk=reply.json()["record_id"])
            self.assertEqual(str(app.receipt_id), receipt)
            self.assertEqual(app.successor_evaluation.status, "passed")
            self.assertEqual(self.post(command, key=key).json(), reply.json())

    def test_populated_source_application_and_pending_save_restore_under_intended_roles(self):
        from uuid import uuid4
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .models import WikiRetentionRepairApplication, WikiRuleWork, WikiWorld
        from .wiki_retention_repair_history import read_repair_history
        from .wiki_retention_source_writes import source_record_scope
        administrator = dict(connection.settings_dict)
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            grant, base, fact, command = self.source_case()
            identity = self.apply(command)
            saved_app = WikiRetentionRepairApplication.objects.filter(pk=identity).values().get()
            self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "5"})
            base = grant.retention_evaluations.filter(from_tick=0).latest("source_edit")
            fact.refresh_from_db()
            command["base_evaluation"] = str(base.pk)
            command["edits"][0]["effective"] = source_record_scope(fact)
            self.inline_work_adapter.stop()
            key, head = uuid4(), self.edit
            with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=4):
                reply = self.post(command, key=key)
                self.assertEqual(reply.status_code, 202, reply.json())
                receipt = reply.json()["receipt_id"]
                work = WikiRuleWork.objects.get(pk=reply.json()["record_id"])
                stored = deepcopy((work.payload, work.result, work.cursor))
                runtime = dict(connection.settings_dict)
                try:
                    connection.close(); connection.settings_dict.update(administrator)
                    MigrationExecutor(connection).migrate([("worlds", "0067_authority_target_index")])
                    connection.close(); connection.settings_dict.update(runtime)
                    page = read_repair_history(self.world, self.owner.pk, grant.pk, head, reader_version=2)
                    self.assertEqual(page["state"], "compatible_reader_required")
                    work.refresh_from_db()
                    self.assertEqual((work.kind, work.state), ("retention_archived_v1", "rejected"))
                    self.assertEqual(work.payload["request"]["command"], command)
                    self.assertEqual(WikiAssertion.objects.get(pk=fact.pk).value, "5")
                finally:
                    connection.close(); connection.settings_dict.update(administrator)
                    executor = MigrationExecutor(connection)
                    executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
                    admin.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(runtime["USER"])))
                    admin.execute(sql.SQL("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(sql.Identifier(runtime["USER"])))
                    connection.close(); connection.settings_dict.update(runtime)
                self.assertEqual(WikiRetentionRepairApplication.objects.filter(pk=identity).values().get(), saved_app)
                page = read_repair_history(self.world, self.owner.pk, grant.pk, head, reader_version=2)
                self.assertEqual(page["repairs"][0]["id"], identity)
                work.refresh_from_db()
                self.assertEqual((work.kind, work.state), ("save_validation", "pending"))
                self.assertEqual((work.payload, work.result, work.cursor), stored)
                for step in range(48):
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                    reply = self.post(command, key=key)
                    if reply.status_code != 202:
                        break
            self.assertEqual(reply.status_code, 200, reply.json())
            app = WikiRetentionRepairApplication.objects.get(pk=reply.json()["record_id"])
            self.assertEqual(str(app.receipt_id), receipt)
            self.assertEqual(app.successor_evaluation.status, "passed")
            self.assertTrue(work.process_attempts.filter(pid__isnull=False, return_code=0, receipt_id=receipt).exists())
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertEqual(cursor.fetchone()[0], administrator["USER"])

    def assert_source_case(self, later, expected):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus(history=False)
            self.declaration["value"] = later
            self.apply(self.declaration)
            self.apply(self.coverage)
            grant = self.grant(self.definition("retention"), 0)
            original = grant.retention_evaluations.filter(from_tick=0).latest("source_edit")
            proof = deepcopy(read_grant_proof(self.world, self.owner.pk, original.temporal_proof_id))
            snapshot = capture_grant_question(grant, "retention", self.owner.pk, self.edit)
            saved = deepcopy(snapshot)
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=self.trait, from_tick=0)
            question = source_hypothesis(snapshot, {str(fact.pk): "10"})
            self.assertEqual(snapshot, saved)
            question = json.loads(json.dumps(question))
            with self.assertNumQueries(0):
                predicted = source_hypothesis_intervals(question)
                original_intervals, unused = grant_answer_intervals(saved)
            def answers(rows, tick):
                return next(row["conclusions"] for row in rows if row["from_tick"] <= tick
                    and (row["until_tick"] is None or tick < row["until_tick"]))
            self.assertEqual(answers(original_intervals, 3), ["failed"])
            for tick, conclusions in expected:
                self.assertEqual(answers(predicted, tick), conclusions)
            self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "10",
                "citation_id": self.source, "source": "Explicit whole-record source correction"})
            actual, unused = grant_answer_intervals(capture_grant_question(grant, "retention", self.owner.pk, self.edit))
            shape = lambda rows: [(row["from_tick"], row["until_tick"], row["conclusions"]) for row in rows]
            self.assertEqual(shape(predicted), shape(actual))
            self.assertEqual(read_grant_proof(self.world, self.owner.pk, original.temporal_proof_id), proof)
            with self.assertNumQueries(0):
                self.assertEqual(grant_answer_intervals(saved)[0], original_intervals)

    def test_source_hypothesis_matches_actual_correction_and_preserves_original_proof(self):
        self.assert_source_case("10", [(3, ["passed"]), (7, ["passed"]), (10, ["passed"]), (11, ["unresolved"])])

    def test_correcting_one_source_does_not_change_the_distinct_later_producer(self):
        self.assert_source_case("5", [(3, ["passed"]), (7, ["failed", "passed"]), (8, ["failed"]), (11, ["unresolved"])])
