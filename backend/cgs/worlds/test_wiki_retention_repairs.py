"""A continuing assessment is repaired over its explicit interval, not a sample."""
from copy import deepcopy
from django.test import TransactionTestCase, override_settings

from .models import WikiAssertion, WikiWorld
from .test_wiki_repair_replacements import RepairReplacementTests
from .wiki_repair_interval_writes import interval_time, write_rating_interval
from .wiki_retention import record_retention_evaluations
from .test_wiki import repair_preview_post


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class RetentionRepairTests(TransactionTestCase):
    setUp = RepairReplacementTests.setUp
    sign_in = RepairReplacementTests.sign_in
    post = RepairReplacementTests.post
    apply = RepairReplacementTests.apply
    entry = RepairReplacementTests.entry
    fact = RepairReplacementTests.fact
    article = RepairReplacementTests.article
    _repair_fixture = RepairReplacementTests._repair_fixture
    replacement_case = RepairReplacementTests.replacement_case

    def interval_case(self, start=0, end=None, status="failed", rule_end=None):
        case = self.replacement_case(status, retention_until=rule_end)
        grant = case["candidate"]
        from .models import WikiRuleRevision
        definition = WikiRuleRevision.objects.filter(family__entry=grant.ability, definition__purpose="retention").latest("source_edit").definition
        trait = definition["expression"]["args"][0]["bindings"]["qualifier"]["value"]["ref"]["id"]
        fact = WikiAssertion.objects.filter(entry=grant.character, field="actual_rating", qualifier_id=trait).first()
        source = self.entry("Continuing qualification ledger", "source")
        edit = {"subject": {"kind": "character", "id": str(grant.character_id)}, "field": "actual_rating",
            "qualifier": {"kind": "trait", "id": trait}, "action": "set",
            "value": {"kind": "quantity", "decimal": "1", "unit": "rating_level"}, "effective": interval_time(start, end)}
        return case, grant, fact, source, edit

    def test_bounded_real_interval_repair_preserves_future_rating_and_outside_assessment(self):
        case, grant, fact, source, edit = self.interval_case(0, 6, rule_end=6)
        base = grant.retention_evaluations.filter(status="failed").latest("source_edit")
        self.assertEqual((base.from_tick, base.until_tick), (0, 6))
        edit["effective"]["terms"].reverse()
        self.apply({"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
            "edits": [edit], "source": {"kind": "source", "id": source}, "policy": "strict"})
        rows = list(WikiAssertion.objects.filter(entry=grant.character, field="actual_rating", qualifier_id=fact.qualifier_id)
            .order_by("from_tick").values_list("from_tick", "until_tick", "value"))
        self.assertEqual(rows, [(0, 6, "1"), (6, None, "0")])
        for tick, expected in ((5, "passed"), (6, "outside"), (7, "outside")):
            learned = next(row for row in self.article(str(grant.character_id), tick)["learned_abilities"] if row["id"] == str(grant.pk))
            self.assertEqual(learned["retention_evaluations"][0]["status"], expected)

    def test_event_backed_rating_is_not_presented_as_an_applicable_interval_rewrite(self):
        from .wiki_retention import retention_assessment
        from .models import MutationReceipt, WikiEvent
        case, grant, fact, source, edit = self.interval_case()
        event = self.apply({"op": "record_event", "name": "Continuing credential review", "tick": 1,
            "changes": [{"entry_id": str(grant.character_id), "field": "actual_rating", "qualifier_id": edit["qualifier"]["id"], "value": "0"}]})
        base, unused = retention_assessment(grant, 1)
        self.assertIsNotNone(base)
        before = (self.edit, MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values()), WikiEvent.objects.filter(pk=event).values().get())
        response = repair_preview_post(self.browser, self.path + "/retention-evaluations/" + str(base.pk) + "/repairs",
            {"base_edit": self.edit, "from_tick": 1, "keep_access": True})
        self.assertEqual(response.status_code, 200, response.json())
        tree = response.json()
        root = tree["root_issue_ids"][0]
        self.assertFalse(any(root in row["fixed_issue_ids"] for row in tree["options"]))
        self.assertTrue(any(reason["code"] in ("RETENTION_REPAIR_INTERVAL_UNEXAMINED", "RETENTION_REPAIR_HISTORY_UNEXAMINED") for reason in tree["reasons"]))
        edit["effective"] = interval_time(base.from_tick, base.until_tick)
        rejected = self.post({"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
            "source": {"kind": "source", "id": source}, "edits": [edit], "policy": "flag"})
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values()), WikiEvent.objects.filter(pk=event).values().get()), before)

    def test_saved_retention_repairs_page_without_duplicate_rows_or_stale_source(self):
        from unittest.mock import patch
        case, grant, fact, source, edit = self.interval_case()
        identities = []
        for index in range(3):
            if index:
                self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "0"})
            base = grant.retention_evaluations.latest("source_edit")
            identities.append(self.apply({"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
                "edits": [edit], "source": {"kind": "source", "id": source}, "policy": "strict"}))
        with patch("cgs.worlds.wiki_retention_repair_history.PAGE_SIZE", 1):
            learned = next(row for row in self.article(str(grant.character_id), 4)["learned_abilities"] if row["id"] == str(grant.pk))
            page = learned["retention_repair_history"]
            seen = [row["id"] for row in page["repairs"]]
            path = self.path + "/grants/" + str(grant.pk) + "/retention-repairs"
            while page["next"]:
                response = self.browser.get(path, {"base_edit": page["base_edit"], "after": page["next"]})
                self.assertEqual(response.status_code, 200, response.json())
                page = response.json()
                seen.extend(row["id"] for row in page["repairs"])
            self.assertEqual(seen, list(reversed(identities)))
            old_head = page["base_edit"]
            self.entry("Later history note", "source")
            self.assertEqual(self.browser.get(path, {"base_edit": old_head, "after": identities[-1]}).status_code, 409)

    def test_retention_review_reauthorizes_unknown_and_read_only_editor_entry_points(self):
        from uuid import uuid4
        from .models import WikiRuleWork, WorldAccess, WikiRetentionRepairApplication
        from .tests import provision
        case, grant, fact, source, edit = self.interval_case()
        base = grant.retention_evaluations.latest("source_edit")
        stranger, viewer = provision("retention-stranger"), provision("retention-read-editor")
        denied, unused = self.sign_in(stranger)
        WorldAccess.objects.create(world_id=self.world, account=viewer, role="editor", capabilities=[], enabled=True)
        reader, token = self.sign_in(viewer)
        params = {"base_edit": self.edit, "from_tick": 0, "keep_access": True}
        before = WikiRuleWork.objects.count()
        replies = [repair_preview_post(denied, self.path + "/retention-evaluations/" + identity + "/repairs", params)
            for identity in (str(base.pk), str(uuid4()))]
        self.assertEqual([reply.status_code for reply in replies], [404, 404])
        self.assertEqual(replies[0].content, replies[1].content)
        self.assertEqual(WikiRuleWork.objects.count(), before)
        reviewed = repair_preview_post(reader, self.path + "/retention-evaluations/" + str(base.pk) + "/repairs", params)
        self.assertEqual(reviewed.status_code, 200, reviewed.json())
        command = {"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
            "source": {"kind": "source", "id": source}, "edits": [edit], "policy": "strict"}
        response = self.post(command, browser=reader, token=token)
        self.assertEqual(response.status_code, 403, response.json())
        self.assertEqual(WikiRetentionRepairApplication.objects.count(), 0)

    def test_whole_failed_interval_real_writer_links_receipt_without_rewriting_acquisition(self):
        self.assert_real_interval_repair("failed")

    def test_read_only_retention_preview_proposes_the_whole_actual_interval_then_saves_and_reopens(self):
        from .models import MutationReceipt, WikiRetentionRepairApplication
        case, grant, fact, source, edit = self.interval_case()
        base = grant.retention_evaluations.latest("source_edit")
        before = (self.edit, MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values()))
        response = repair_preview_post(self.browser, self.path + "/retention-evaluations/" + str(base.pk) + "/repairs",
            {"base_edit": self.edit, "from_tick": 0, "keep_access": True})
        self.assertEqual(response.status_code, 200, response.json())
        tree = response.json()
        from .wiki_rule_wire import retention_repair_validator
        retention_repair_validator("RetentionRepairTree").validate(tree)
        self.assertEqual((tree["kind"], tree["base_evaluation"], tree["interval"]),
            ("retention_repair_tree", str(base.pk), interval_time(0, None)))
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,
            MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values())), before)
        option = next(row for row in tree["options"] if row["edits"] and tree["root_issue_ids"][0] in row["fixed_issue_ids"])
        self.assertEqual(option["edits"], [edit])
        self.assertTrue(any("other times" in item for item in option["unexamined"]))
        identity = self.apply({"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
            "edits": option["edits"], "source": {"kind": "source", "id": source}, "policy": "strict"})
        self.assertEqual(WikiRetentionRepairApplication.objects.get(pk=identity).successor_evaluation.status, "passed")

    def test_actual_retention_preview_child_reopens_its_typed_interval_without_canonical_writes(self):
        from uuid import uuid4
        from django.db import connection
        from .models import MutationReceipt, WikiRetentionRepairApplication, WikiRuleWork
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .test_wiki_preview_work import PreviewWorkTests
        from .wiki_preview_work import preview_result
        from .wiki_rule_wire import retention_repair_validator
        from .wiki_temporal_runtime import retire_runtime_logins
        with AuthorityPreviewTests.runtime(self) as (admin, previous, retired), AuthorityPreviewTests.enabled(self):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            case, grant, fact, source, edit = self.interval_case()
            base = grant.retention_evaluations.latest("source_edit")
            before = (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values()), WikiRetentionRepairApplication.objects.count())
            self.inline_preview_adapter.stop()
            key = uuid4()
            response = repair_preview_post(self.browser, self.path + "/retention-evaluations/" + str(base.pk) + "/repairs",
                {"base_edit": self.edit, "from_tick": 0, "keep_access": True}, headers={"Idempotency-Key": str(key)})
            self.assertIn(response.status_code, (200, 202), response.json())
            work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=str(key))
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            retention_repair_validator("RetentionRepairTree").validate(result)
            work.refresh_from_db()
            self.assertEqual(result["interval"], interval_time(0, None))
            self.assertEqual(work.payload["request"]["assessment_kind"], "retention")
            self.assertIsNone(work.original_receipt_id)
            self.assertTrue(work.process_attempts.filter(pid__isnull=False, return_code=0, receipt__isnull=True).exists())
            attempts = work.process_attempts.count()
            self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), result)
            self.assertEqual(work.process_attempts.count(), attempts)
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values()), WikiRetentionRepairApplication.objects.count()), before)

    def test_missing_interval_real_writer_records_evidenced_value_without_inventing_prior_evidence(self):
        self.assert_real_interval_repair("unresolved")

    def assert_real_interval_repair(self, status):
        from .models import MutationReceipt, WikiRetentionRepairApplication
        case, grant, fact, source, edit = self.interval_case(status=status)
        acquisition = list(grant.evaluations.order_by("pk").values())
        base = grant.retention_evaluations.latest("source_edit")
        original = grant.retention_evaluations.filter(pk=base.pk).values().get()
        head, receipts = self.edit, MutationReceipt.objects.filter(world_id=self.world).count()
        identity = self.apply({"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
            "edits": [edit], "source": {"kind": "source", "id": source}, "policy": "strict"})
        application = WikiRetentionRepairApplication.objects.get(pk=identity)
        self.assertEqual(self.edit, head + 1)
        self.assertEqual(MutationReceipt.objects.filter(world_id=self.world).count(), receipts + 1)
        self.assertEqual(application.receipt.result["record_id"], identity)
        self.assertEqual((application.base_evaluation_id, application.from_tick, application.until_tick), (base.pk, 0, None))
        self.assertEqual(application.successor_evaluation.status, "passed")
        self.assertEqual(list(grant.evaluations.order_by("pk").values()), acquisition)
        self.assertEqual(grant.retention_evaluations.filter(pk=base.pk).values().get(), original)
        self.assertEqual(len(application.before_state), 2 if fact else 1)
        reopened = next(row for row in self.article(str(grant.character_id), 4)["learned_abilities"] if row["id"] == str(grant.pk))
        self.assertEqual(reopened["retention_evaluations"][0]["status"], "passed")
        self.assertEqual(reopened["retention_repair_history"]["state"], "ready")
        self.assertEqual(reopened["retention_repair_history"]["repairs"][0]["id"], identity)

    def test_wrong_interval_and_missing_source_reject_without_partial_rating_or_application(self):
        from .models import MutationReceipt, WikiRetentionRepairApplication
        case, grant, fact, source, edit = self.interval_case()
        base = grant.retention_evaluations.latest("source_edit")
        command = {"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
            "edits": [edit], "policy": "strict"}
        def state():
            return (self.edit, WikiWorld.objects.get(pk=self.world).edit_counter,
                MutationReceipt.objects.filter(world_id=self.world).count(), WikiRetentionRepairApplication.objects.count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by("pk").values()),
                list(grant.retention_evaluations.order_by("pk").values()))
        before = deepcopy(state())
        self.assertEqual(self.post(command).status_code, 422)
        self.assertEqual(state(), before)
        point = {**edit, "effective": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 4}]}}
        self.assertEqual(self.post({**command, "source": {"kind": "source", "id": source}, "edits": [point]}).status_code, 422)
        self.assertEqual(state(), before)

    def test_equivalent_object_key_order_cannot_submit_two_final_interval_values(self):
        from .models import MutationReceipt, WikiRetentionRepairApplication
        case, grant, fact, source, edit = self.interval_case()
        duplicate = deepcopy(edit)
        duplicate["qualifier"] = dict(reversed(list(duplicate["qualifier"].items())))
        before = (self.edit, MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values()))
        response = self.post({"op": "apply_retention_repair", "version": 1, "base_evaluation": str(grant.retention_evaluations.latest("source_edit").pk),
            "edits": [edit, duplicate], "source": {"kind": "source", "id": source}, "policy": "strict"})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,
            MutationReceipt.objects.filter(world_id=self.world).count(),
            list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values())), before)
        self.assertFalse(WikiRetentionRepairApplication.objects.exists())

    def test_existing_point_repair_uses_logical_slot_identity_across_object_key_order(self):
        case = self.replacement_case()
        command = deepcopy(case["command"])
        duplicate = deepcopy(command["edits"][0])
        duplicate["qualifier"] = dict(reversed(list(duplicate["qualifier"].items())))
        command["edits"].append(duplicate)
        response = self.post(command)
        self.assertEqual(response.status_code, 422, response.json())

    def test_queued_whole_interval_repair_keeps_canon_private_then_links_the_original_receipt(self):
        from uuid import uuid4
        from .models import WikiRetentionRepairApplication
        case, grant, fact, source, edit = self.interval_case()
        base = grant.retention_evaluations.latest("source_edit")
        command = {"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
            "edits": [edit], "source": {"kind": "source", "id": source}, "policy": "strict"}
        key, head = uuid4(), self.edit
        before = list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values())
        with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=4):
            response = self.post(command, key=key)
            self.assertEqual(response.status_code, 202, response.json())
            receipt = response.json()["receipt_id"]
            for step in range(32):
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                self.assertEqual(list(WikiAssertion.objects.filter(entry=grant.character).order_by("pk").values()), before)
                self.assertEqual(WikiRetentionRepairApplication.objects.count(), 0)
                response = self.post(command, key=key)
                if response.status_code != 202:
                    break
        self.assertEqual(response.status_code, 200, response.json())
        application = WikiRetentionRepairApplication.objects.get(pk=response.json()["record_id"])
        self.assertEqual(str(application.receipt_id), receipt)
        self.assertEqual(application.successor_evaluation.status, "passed")
        self.assertEqual(self.post(command, key=key).json(), response.json())
        self.assertEqual(WikiRetentionRepairApplication.objects.count(), 1)

    def test_pending_retention_save_preserves_evidence_and_requires_resubmit_after_epoch_rollback(self):
        from uuid import uuid4
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .models import WikiRetentionRepairApplication, WikiRuleWork
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .wiki_temporal_runtime import retire_runtime_logins
        administrator = dict(connection.settings_dict)
        with AuthorityPreviewTests.runtime(self) as (admin, previous, retired), AuthorityPreviewTests.enabled(self):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            case, grant, fact, source, edit = self.interval_case()
            base = grant.retention_evaluations.latest("source_edit")
            command = {"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk),
                "edits": [edit], "source": {"kind": "source", "id": source}, "policy": "strict"}
            key, head = uuid4(), self.edit
            self.inline_work_adapter.stop()
            with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=4):
                response = self.post(command, key=key)
                self.assertEqual(response.status_code, 202, response.json())
                receipt_id = response.json()["receipt_id"]
                work = WikiRuleWork.objects.get(pk=response.json()["record_id"])
                stored = deepcopy((work.payload, work.result, work.cursor))
                runtime = dict(connection.settings_dict)
                try:
                    connection.close(); connection.settings_dict.update(administrator)
                    MigrationExecutor(connection).migrate([("worlds", "0067_authority_target_index")])
                    connection.close(); connection.settings_dict.update(runtime)
                    work.refresh_from_db()
                    self.assertEqual((work.kind, work.state), ("retention_archived_v1", "rejected"))
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                    self.assertEqual(work.original_receipt.response_status, 202)
                finally:
                    connection.close(); connection.settings_dict.update(administrator)
                    executor = MigrationExecutor(connection)
                    executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
                    admin.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(runtime["USER"])))
                    admin.execute(sql.SQL("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(sql.Identifier(runtime["USER"])))
                    connection.close(); connection.settings_dict.update(runtime)
                work.refresh_from_db()
                self.assertEqual((work.kind, work.state), ("save_validation", "pending"))
                self.assertEqual((work.payload, work.result, work.cursor), stored)
                stopped = self.post(command, key=key)
                self.assertEqual(stopped.status_code, 409, stopped.json())
                self.assertEqual(stopped.json()["code"], "PUBLICATION_AUTHORIZATION_CHANGED")
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                self.assertFalse(WikiRetentionRepairApplication.objects.exists())
                old = WikiRuleWork.objects.get(pk=work.pk)
                self.assertEqual(old.payload, stored[0])
                self.assertEqual(old.cursor.get("phase"), stored[2].get("phase"))
                key = uuid4()
                for step in range(32):
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                    self.assertFalse(WikiRetentionRepairApplication.objects.exists())
                    response = self.post(command, key=key)
                    if response.status_code != 202:
                        break
            self.assertEqual(response.status_code, 200, response.json())
            application = WikiRetentionRepairApplication.objects.get(pk=response.json()["record_id"])
            self.assertNotEqual(str(application.receipt_id), receipt_id)
            self.assertEqual(application.successor_evaluation.status, "passed")
            self.assertTrue(WikiRuleWork.objects.get(original_receipt_id=application.receipt_id).process_attempts
                .filter(pid__isnull=False, return_code=0, receipt_id=application.receipt_id).exists())
            self.assertEqual(self.post(command, key=key).json(), response.json())
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertEqual(cursor.fetchone()[0], administrator["USER"])

    def test_existing_acquisition_repair_queue_revalidates_its_original_published_finding(self):
        from uuid import uuid4
        from .models import WikiRepairApplication
        case = self.replacement_case("passed")
        command, key, head = case["command"], uuid4(), self.edit
        with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=4):
            response = self.post(command, key=key)
            self.assertEqual(response.status_code, 202, response.json())
            for step in range(32):
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                self.assertEqual(WikiRepairApplication.objects.count(), 0)
                response = self.post(command, key=key)
                if response.status_code != 202:
                    break
        self.assertEqual(response.status_code, 200, response.json())
        application = WikiRepairApplication.objects.get(pk=response.json()["record_id"])
        self.assertEqual(application.successor_evaluation.status, "passed")
        self.assertEqual(str(application.receipt_id), response.json()["receipt_id"])

    def ending_case(self):
        from .models import WikiLearnedAbility
        case, grant, fact, source, edit = self.interval_case()
        holder = self.entry("Sora", "person")
        for check in grant.evaluations.latest("source_edit").rules[0]["checks"]:
            self.fact(holder, "actual_rating", "10", qualifier_id=check["trait_id"])
        self.fact(holder, "actual_rating", "1", qualifier_id=edit["qualifier"]["id"])
        replacement = self.apply({"op": "record_learned_ability", "character_id": holder,
            "ability_id": str(grant.ability_id), "learned_at": 0, "policy": "strict"})
        assignment = self.apply({"op": "record_ability_assignment", "grant_id": str(grant.pk),
            "name": "Required continuing practice", "tick": 4, "required": True})
        return grant, grant.retention_evaluations.latest("source_edit"), source, replacement, assignment

    def retention_tree(self, evaluation, *, goal="continuing_eligibility", start=0):
        response = repair_preview_post(self.browser, self.path + "/retention-evaluations/" + str(evaluation.pk) + "/repairs",
            {"base_edit": self.edit, "from_tick": start, "keep_access": False, "goal": goal})
        self.assertEqual(response.status_code, 200, response.json())
        from .wiki_rule_wire import retention_repair_validator
        retention_repair_validator("RetentionRepairTree").validate(response.json())
        return response.json()

    def test_ending_retention_access_requires_reassignment_and_preserves_the_failed_assessment(self):
        from .models import WikiAbilityAssignment, WikiRetentionRepairApplication
        grant, base, source, replacement, assignment = self.ending_case()
        original = grant.retention_evaluations.filter(pk=base.pk).values().get()
        tree = self.retention_tree(base)
        ending = next(row for row in tree["options"] if row["description"].startswith("End access from time"))
        command = {"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk), "edits": ending["edits"], "policy": "strict"}
        self.assertEqual(self.post(command).status_code, 422)
        grant.refresh_from_db(); self.assertIsNone(grant.ended_at)
        option = next(row for row in tree["options"] if row["description"] == "Reassign to Sora")
        identity = self.apply({**command, "edits": option["edits"]})
        grant.refresh_from_db(); self.assertEqual(grant.ended_at, 0)
        self.assertEqual(str(WikiAbilityAssignment.objects.get(pk=assignment).grant_id), replacement)
        self.assertEqual(grant.retention_evaluations.filter(pk=base.pk).values().get(), original)
        self.assertEqual(WikiRetentionRepairApplication.objects.get(pk=identity).successor_evaluation.status, "outside")

    def test_flagged_replacement_evidence_requires_a_compatible_history_reader(self):
        from .models import WikiLearnedAbility
        from .test_wiki_repair_ranges import RepairRangeTests, call, quantity
        grant, base, source, replacement, assignment = self.ending_case()
        who = str(WikiLearnedAbility.objects.get(pk=replacement).character_id)
        trait = self.entry("Available hours", "trait")
        self.fact(who, "actual_rating", "0", qualifier_id=trait)
        _, check = RepairRangeTests.constraint(self, who, trait, call("O03.GE", RepairRangeTests.rating(self, trait),
            quantity("1", "rating_level")), source, purpose="compliance", policy="flag", tick=4)
        option = next(row for row in self.retention_tree(base)["options"] if row["description"] == "Reassign to Sora")
        command = {"op": "apply_retention_repair", "version": 3, "base_evaluation": str(base.pk),
            "edits": option["edits"], "policy": "strict", "replacement_checks": [
                {"assignment": assignment, "grant": replacement, "evaluation": check, "role": "availability"}]}
        self.assertEqual(self.post({**command, "version": 2}).status_code, 400)
        result = self.post(command)
        self.assertEqual(result.status_code, 422, result.json())
        grant.refresh_from_db()
        self.assertIsNone(grant.ended_at)
        saved = self.apply({**command, "policy": "flag"})
        path = self.path + "/grants/" + str(grant.pk) + "/retention-repairs"
        for reader in (1, 2):
            page = self.browser.get(path, {"base_edit": self.edit, "reader_version": reader}).json()
            self.assertEqual(page["state"], "compatible_reader_required")
            self.assertEqual(page["repairs"], [])
        page = self.browser.get(path, {"base_edit": self.edit, "reader_version": 3}).json()
        repair = page["repairs"][0]
        self.assertEqual((repair["id"], repair["version"]), (saved, 3))
        self.assertEqual(repair["replacement_checks"][0]["status"], "failed")
        self.assertEqual(repair["replacement_checks"][0]["after"], check)

    def test_flagged_retention_cancellation_reopens_a_distinct_current_dependents_goal(self):
        from .models import WikiAbilityAssignment, WikiRetentionRepairApplication
        grant, base, source, replacement, assignment = self.ending_case()
        cancel = next(row for row in self.retention_tree(base)["options"] if row["description"] == "Cancel assignment")
        command = {"op": "apply_retention_repair", "version": 1, "base_evaluation": str(base.pk), "edits": cancel["edits"], "policy": "flag"}
        self.apply(command)
        self.assertTrue(WikiAbilityAssignment.objects.get(pk=assignment).cancelled)
        current = grant.retention_evaluations.latest("source_edit")
        self.assertEqual(current.status, "outside")
        tree = self.retention_tree(current, goal="access_dependents")
        choice = next(row for row in tree["options"] if row["description"] == "Keep the assignment and reassign to Sora")
        identity = self.apply({**command, "base_evaluation": str(current.pk), "goal": "access_dependents", "policy": "strict", "edits": choice["edits"]})
        application = WikiRetentionRepairApplication.objects.get(pk=identity)
        self.assertEqual(application.before_state[0], {"kind": "retention_repair_goal", "goal": "access_dependents"})
        assignment = WikiAbilityAssignment.objects.get(pk=assignment)
        self.assertEqual(str(assignment.grant_id), replacement)
        self.assertFalse(assignment.cancelled)

    def test_whole_interval_service_correction_preserves_acquisition_and_original_retention(self):
        case, grant, fact, source, edit = self.interval_case()
        acquisition = list(grant.evaluations.order_by("pk").values())
        old = grant.retention_evaluations.latest("source_edit")
        original = deepcopy((old.pk, old.from_tick, old.until_tick, old.status, old.rules))
        wiki = WikiWorld.objects.get(pk=self.world)
        from .wiki import entry_for
        before = []
        write_rating_interval(wiki, edit, entry_for(wiki, source, "source"), before, 0, None)
        record_retention_evaluations(wiki, grant, "strict", account_id=self.owner.pk)
        self.assertEqual(grant.retention_evaluations.latest("source_edit").status, "passed")
        self.assertEqual(list(grant.evaluations.order_by("pk").values()), acquisition)
        old.refresh_from_db()
        self.assertEqual((old.pk, old.from_tick, old.until_tick, old.status, old.rules), original)
        self.assertEqual(before[0]["id"], str(fact.pk))

    def test_interval_primitive_preserves_both_neighbors_and_requires_whole_interval_evidence(self):
        case, grant, fact, source, edit = self.interval_case(4, 6)
        wiki = WikiWorld.objects.get(pk=self.world)
        from .wiki import entry_for
        before = []
        write_rating_interval(wiki, edit, entry_for(wiki, source, "source"), before, 4, 6)
        rows = list(WikiAssertion.objects.filter(entry=grant.character, field="actual_rating", qualifier_id=fact.qualifier_id)
            .order_by("from_tick").values_list("from_tick", "until_tick", "value"))
        self.assertEqual(rows, [(0, 4, "0"), (4, 6, "1"), (6, None, "0")])
        self.assertEqual(before[0]["value"], "0")

    def test_populated_retention_application_and_typed_preview_restore_under_intended_roles(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .models import WikiRetentionRepairApplication, WikiRuleWork, WikiRuleWorkChunk
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .wiki_preview_work import preview_result
        from .wiki_temporal_runtime import retire_runtime_logins
        administrator = dict(connection.settings_dict)
        with AuthorityPreviewTests.runtime(self) as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            case, grant, fact, source, edit = self.interval_case()
            base = grant.retention_evaluations.latest("source_edit")
            row = WikiRetentionRepairApplication.objects.create(base_evaluation=base, source_id=source,
                source_edit=self.edit + 1, from_tick=base.from_tick, until_tick=base.until_tick,
                edits=[edit], before_state=[{"kind": "retention_evaluation", "id": str(base.pk)}], policy="strict")
            stored = WikiRetentionRepairApplication.objects.filter(pk=row.pk).values().get()
            output = {"kind": "retention_repair_tree", "version": 1, "base_evaluation": str(base.pk), "goal": "continuing_eligibility",
                "interval": interval_time(base.from_tick, base.until_tick), "base_edit": self.edit, "root_issue_ids": [], "issues": [], "options": [], "reasons": []}
            work = WikiRuleWork.objects.create(wiki_id=self.world, principal=self.owner, kind="preview_repair_ranges",
                state="complete", source_edit=self.edit, expected_edit=self.edit,
                payload={"request": {"assessment_kind": "retention"}}, result={"computed": True})
            WikiRuleWorkChunk.objects.create(work=work, position=0, outputs=output)
            saved = deepcopy((work.payload, work.result, work.cursor))
            runtime = dict(connection.settings_dict)
            archive = row._meta.db_table + "_archive_v1"
            try:
                connection.close(); connection.settings_dict.update(administrator)
                MigrationExecutor(connection).migrate([("worlds", "0067_authority_target_index")])
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL("SELECT id,base_evaluation_id,edits,before_state FROM {} WHERE id=%s").format(sql.Identifier(archive)), [row.pk])
                    restored = cursor.fetchone()
                    import json
                    decoded = lambda value: json.loads(value) if isinstance(value, str) else value
                    self.assertEqual((restored[0], restored[1], decoded(restored[2]), decoded(restored[3])),
                        (row.pk, base.pk, stored["edits"], stored["before_state"]))
                connection.close(); connection.settings_dict.update(runtime)
                # The scoped repair reader is available on the rollback schema.
                # The full article requires the current assertion and unit columns.
                path = self.path + "/grants/" + str(grant.pk) + "/retention-repairs"
                history = self.browser.get(path, {"base_edit": self.edit})
                self.assertEqual(history.status_code, 200, history.json())
                self.assertEqual(history.json(), {
                    "state": "compatible_reader_required", "base_edit": self.edit, "repairs": [], "next": None,
                })
                work.refresh_from_db()
                self.assertEqual((work.kind, work.state), ("retention_archived_v1", "rejected"))
                self.assertEqual(work.chunks.get(position=0).outputs, output)
            finally:
                connection.close(); connection.settings_dict.update(administrator)
                executor = MigrationExecutor(connection)
                executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
                admin.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(runtime["USER"])))
                admin.execute(sql.SQL("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(sql.Identifier(runtime["USER"])))
                connection.close(); connection.settings_dict.update(runtime)
            self.assertEqual(WikiRetentionRepairApplication.objects.filter(pk=row.pk).values().get(), stored)
            work.refresh_from_db()
            self.assertEqual((work.kind, work.state), ("preview_repair_ranges", "complete"))
            self.assertEqual((work.payload, work.result, work.cursor), saved)
            self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), output)
            self.assertEqual(work.process_attempts.count(), 0)
            loader = MigrationExecutor(connection).loader
            self.assertTrue(all(leaf in loader.applied_migrations for leaf in loader.graph.leaf_nodes("worlds")))
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertEqual(cursor.fetchone()[0], administrator["USER"])
