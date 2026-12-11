from copy import deepcopy
from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4
from django.core.management import call_command
from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_discovery as discovery_fixtures
from . import test_wiki_shared_responses as response_fixtures
from .test_wiki_expressions import call, literal, quantity
from .test_wiki_rule_eligibility import ward_step_expression
from .models import (MutationReceipt, WikiAnalysisContext, WikiAssertion, WikiRuleEvaluation,
    WikiDiscoveryRun, WikiEvent, WikiLearnedAbility, WikiResponseEvaluation,
    WikiRuleRevision, WikiRuleWork, WikiWorld, WorldAccess)
from .wiki_pending_saves import collect_validation_batch, store_validation_batch
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, work_budget
from .wiki_expressions import evaluate_expression


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class PendingSaveTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    declaration = discovery_fixtures.DiscoveryTests.declaration
    scope = discovery_fixtures.DiscoveryTests.scope
    declare = response_fixtures.SharedResponseTests.declare
    ref = response_fixtures.SharedResponseTests.ref
    property = response_fixtures.SharedResponseTests.property
    value = response_fixtures.SharedResponseTests.value
    setup_response = response_fixtures.SharedResponseTests.setup_response

    def setup_checks(self, count=3):
        owner, subject = self.entry("Load law", "requirement"), self.entry("Vehicle", "item")
        fact = self.fact(subject, "mass_kg", "10")
        expression = call("O03.LE", call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg")), quantity("100", "kg"))
        revision, definition = self.declaration(owner, "feasibility", expression, {"subject": "item"})
        ids = [self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0, "policy": "flag"}) for _ in range(count)]
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        return fact, revision, definition, ids

    def queue(self, command):
        key = uuid4()
        response = self.post(command, key=key)
        self.assertEqual(response.status_code, 202, response.json())
        work = WikiRuleWork.objects.get(pk=response.json()["record_id"])
        receipt = MutationReceipt.objects.get(pk=response.json()["receipt_id"])
        return key, work, receipt

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_pending_candidate_stays_outside_canon_then_publishes_all_results_once(self):
        fact, revision, definition, ids = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, receipt = self.queue(command)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        step = self.post(command, key=key)
        self.assertEqual(step.status_code, 202, step.json())
        self.assertEqual(step.json()["pending"]["processed"], 2)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 3)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(work.chunks.count(), 1)
        accepted = self.post(command, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(accepted.json()["receipt_id"], str(receipt.pk))
        self.assertEqual(accepted.json()["record_id"], fact)
        self.assertEqual(accepted.json()["edit_counter"], self.edit + 1)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertEqual(WikiRuleEvaluation.objects.count(), 6)
        self.assertEqual(set(WikiRuleEvaluation.objects.filter(pk__in=ids).values_list("snapshots__0__value", flat=True)), {"10"})
        for context in WikiAnalysisContext.objects.filter(wiki_id=self.world):
            self.assertEqual(context.source_edit, self.edit + 1)
            self.assertEqual(WikiRuleEvaluation.objects.get(pk=context.evaluation_id).snapshots[0]["value"], "20")
        self.assertEqual(self.post(command, key=key).json(), accepted.json())
        work.refresh_from_db(); self.assertEqual((work.state, work.processed), ("complete", 3))

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_receipt_arriving_after_first_lookup_returns_pending_under_lock(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, receipt = self.queue(command)
        with patch("cgs.worlds.wiki_pending_saves.existing_pending_save", return_value=None):
            duplicate = self.post(command, key=key)
        self.assertEqual(duplicate.status_code, 202, duplicate.json())
        self.assertEqual(duplicate.json()["receipt_id"], str(receipt.pk))
        self.assertEqual(duplicate.json()["pending"]["id"], str(work.pk))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(MutationReceipt.objects.filter(request_key=key, world_id=self.world).count(), 1)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_receipt_rejected_after_first_lookup_returns_stored_error_under_lock(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "200"}
        key, _, _ = self.queue(command)
        rejected = self.post(command, key=key)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        with patch("cgs.worlds.wiki_pending_saves.existing_pending_save", return_value=None):
            duplicate = self.post(command, key=key)
        self.assertEqual(duplicate.status_code, rejected.status_code)
        self.assertEqual(duplicate.json(), rejected.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_rejected_candidate_retains_old_facts_results_and_same_error_receipt(self):
        fact, _, _, ids = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "200"}
        key, work, receipt = self.queue(command)
        rejected = self.post(command, key=key)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(set(map(str, WikiRuleEvaluation.objects.values_list("pk", flat=True))), set(ids))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(self.post(command, key=key).json(), rejected.json())
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status, work.chunks.count()), ("rejected", 422, 0))

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_new_definition_keeps_its_candidate_identity_across_batches_and_publication(self):
        _, revision, definition, _ = self.setup_checks()
        changed = deepcopy(definition)
        changed["expression"]["args"][1] = quantity("50", "kg")
        command = {"op": "save_definition_revision", "version": 1, "supersedes": revision, "policy": "strict", "definition": changed}
        key, work, _ = self.queue(command)
        self.assertEqual(WikiRuleRevision.objects.count(), 1)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        self.assertEqual(WikiRuleRevision.objects.count(), 1)
        accepted = self.post(command, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(WikiRuleRevision.objects.count(), 2)
        governing = WikiRuleRevision.objects.get(pk=accepted.json()["record_id"])
        self.assertEqual(governing.supersedes_id, WikiRuleRevision.objects.get(pk=revision).pk)
        self.assertEqual(WikiRuleEvaluation.objects.filter(revision=governing).count(), 3)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_worker_restart_recovers_same_candidate_and_cli_finishes_its_receipt(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, receipt = self.queue(command)
        with patch("cgs.worlds.wiki_pending_saves.store_validation_batch", side_effect=RuntimeError("worker interrupted")):
            with self.assertRaises(RuntimeError):
                self.post(command, key=key)
        work.refresh_from_db()
        self.assertEqual((work.state, work.cursor, work.chunks.count()), ("pending", {}, 0))
        stream = StringIO()
        call_command("process_rule_work", str(work.pk), until_complete=True, stdout=stream)
        self.assertIn("complete: 3 contexts", stream.getvalue())
        self.assertEqual(self.post(command, key=key).status_code, 200)
        receipt.refresh_from_db(); self.assertEqual(receipt.response_status, 200)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 6)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_source_change_after_computation_fences_batch_and_all_canon(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        def advance_source(*args):
            self.entry("Intervening source", "source")
            return store_validation_batch(*args)
        with patch("cgs.worlds.wiki_pending_saves.store_validation_batch", side_effect=advance_source):
            stale = self.post(command, key=key)
        self.assertEqual(stale.status_code, 409, stale.json())
        self.assertEqual(stale.json()["code"], "STALE_VALIDATION_WORK")
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiRuleEvaluation.objects.count(), 3)
        work.refresh_from_db(); self.assertEqual((work.state, work.chunks.count()), ("stale", 0))

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_revoked_writer_and_changed_payload_cannot_resume_or_replay(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, original_receipt = self.queue(command)
        self.assertEqual(self.post({**command, "value": "30"}, key=key).status_code, 409)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.post(command, key=key).status_code, 404)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        stopped = self.post(command, key=key)
        self.assertEqual(stopped.status_code, 409)
        self.assertEqual(stopped.json()["code"], "PUBLICATION_AUTHORIZATION_CHANGED")
        self.assertEqual(self.post(command, key=key).json(), stopped.json())
        work.refresh_from_db()
        self.assertEqual(work.state, "stale")
        self.assertEqual(work.payload["request"]["command"]["value"], "20")
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        new_key, _, new_receipt = self.queue(command)
        self.assertNotEqual(new_receipt.pk, original_receipt.pk)
        self.assertEqual(self.post(command, key=new_key).status_code, 202)
        self.assertEqual(self.post(command, key=new_key).status_code, 200)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.post(command, key=key).status_code, 404)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_suspension_and_restoration_require_explicit_new_submission(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, receipt = self.queue(command)
        account = type(self.owner).objects.filter(pk=self.owner.pk)
        account.update(is_active=False)
        account.update(is_active=True)
        stopped = self.post(command, key=key)
        self.assertEqual(stopped.status_code, 409)
        self.assertEqual(stopped.json()["code"], "PUBLICATION_AUTHORIZATION_CHANGED")
        receipt.refresh_from_db()
        self.assertEqual(receipt.result["error"], stopped.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, work.source_edit)
        new_key, _, _ = self.queue(command)
        self.assertEqual(self.post(command, key=new_key).status_code, 202)
        self.assertEqual(self.post(command, key=new_key).status_code, 200)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_replaced_or_expired_worker_cannot_store_outputs(self):
        fact, _, _, _ = self.setup_checks()
        _, work, receipt = self.queue({"op": "correct_fact", "assertion_id": fact, "value": "20"})
        work.state = "running"; work.lease_generation = 1; work.lease_until = timezone.now() + timedelta(seconds=60); work.save()
        outputs, cursor, consumed, _ = collect_validation_batch(work.pk, 1)
        work.lease_generation = 2; work.save()
        with self.assertRaises(CgsError):
            store_validation_batch(work.pk, 1, receipt.pk, outputs, cursor, consumed)
        work.lease_until = timezone.now() - timedelta(seconds=1); work.save()
        with self.assertRaises(CgsError):
            store_validation_batch(work.pk, 2, receipt.pk, outputs, cursor, consumed)
        self.assertEqual(work.chunks.count(), 0)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_one_boundary_spans_grant_operational_response_and_event_consumers(self):
        self.setup_response()
        outside = self.entry("Outside the exposure zone", "place")
        location = WikiAssertion.objects.get(entry_id=self.caster, field="located_in")
        self.apply({"op": "correct_fact", "assertion_id": str(location.pk), "value": outside})
        a, b = self.entry("A", "trait"), self.entry("B", "trait")
        self.fact(self.caster, "actual_rating", "5", qualifier_id=a)
        self.fact(self.caster, "actual_rating", "10", qualifier_id=b)
        ability = self.entry("Ward Step", "ability")
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict", "definition": {
            "family": str(uuid4()), "entry": ability, "purpose": "acquisition", "result_domain": "eligibility", "roles": {"holder": "character"},
            "source": [], "registry": "00000000-0000-4000-8000-000000000019", "expression": ward_step_expression(a, b),
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}})
        grant = self.apply({"op": "record_learned_ability", "character_id": self.caster, "ability_id": ability, "learned_at": 0})
        old_grant = WikiLearnedAbility.objects.get(pk=grant).evaluations.get().pk
        owner = self.entry("Operational rating rule", "requirement")
        expression = call("O03.GE", call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="actual_rating"),
            qualifier=literal("ref", ref={"id": b, "kind": "trait"})), quantity("10", "rating_level"))
        revision, definition = self.declaration(owner, "compliance", expression, {"subject": "character"})
        self.scope((revision, definition), [])
        old_check = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.caster, "tick": 1, "policy": "strict"})
        old_response = self.apply({"op": "record_response_evidence", "emission_revision": self.emissions[self.fireball][0],
            "targets": [self.tile], "tick": 1, "expected_edit": self.edit, "invocation_id": str(uuid4())})
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        command = {"op": "record_event", "name": "Entry with changed rating", "tick": 1, "performer_ids": [self.caster],
            "changes": [{"entry_id": self.caster, "field": "actual_rating", "qualifier_id": b, "value": "12"},
                {"entry_id": self.caster, "field": "located_in", "value": self.zone}]}
        key, work, _ = self.queue(command)
        self.assertFalse(WikiEvent.objects.exists())
        step = self.post(command, key=key)
        self.assertEqual(step.status_code, 202, step.json())
        self.assertEqual(step.json()["pending"]["processed"], 2)
        self.assertFalse(WikiEvent.objects.exists())
        self.assertEqual(WikiRuleEvaluation.objects.count(), 1)
        self.assertEqual(WikiResponseEvaluation.objects.count(), 1)
        final = self.post(command, key=key)
        self.assertEqual(final.status_code, 200, final.json())
        event = WikiEvent.objects.get(pk=final.json()["record_id"])
        self.assertEqual(WikiDiscoveryRun.objects.get(event=event).candidates.get().action, "add")
        history = WikiLearnedAbility.objects.get(pk=grant).evaluations.order_by("source_edit")
        self.assertEqual(history.count(), 2)
        self.assertEqual(history.first().pk, old_grant)
        self.assertEqual((history.last().learned_at, history.last().status), (0, "passed"))
        self.assertEqual(history.last().rules[0]["checks"][1]["actual"], "10")
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=old_check).snapshots[0]["value"], "10")
        self.assertEqual(WikiRuleEvaluation.objects.exclude(pk=old_check).get().snapshots[0]["value"], "12")
        previous = WikiResponseEvaluation.objects.get(pk=old_response)
        latest = WikiResponseEvaluation.objects.exclude(pk=old_response).get()
        self.assertNotIn(self.caster, [row["receiver"]["id"] for row in previous.result["contacts"]])
        self.assertIn(self.caster, [row["receiver"]["id"] for row in latest.result["contacts"]])
        work.refresh_from_db(); self.assertEqual((work.state, work.processed), ("complete", 4))

    def test_nested_evaluations_share_one_node_budget(self):
        budget = WorkBudget({"nodes": 3, "queries": 100, "bytes": 1000, "seconds": 30})
        expression = literal("boolean", value=True)
        with work_budget(budget):
            for _ in range(3):
                with work_budget(WorkBudget({"nodes": 100, "queries": 100, "bytes": 1000, "seconds": 30})):
                    evaluate_expression(expression, {}, None)
            with self.assertRaises(WorkBudgetExceeded):
                evaluate_expression(expression, {}, None)
        self.assertEqual(budget.nodes, 3)

    @override_settings(WIKI_VALIDATION_BATCH=2, WIKI_WORK_QUERIES=1)
    def test_exhausted_query_budget_is_pending_without_advancing_or_publishing(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        pending = self.post(command, key=key)
        self.assertEqual(pending.status_code, 202, pending.json())
        self.assertEqual(pending.json()["pending"]["processed"], 0)
        self.assertIn("queries", pending.json()["pending"]["outstanding"])
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiRuleEvaluation.objects.count(), 3)
        work.refresh_from_db(); self.assertEqual(work.cursor, {"phase": 0, "after": None})
        self.assertLessEqual(work.chunks.get().outputs["budget"]["queries"], 1)

    @override_settings(WIKI_VALIDATION_BATCH=2, WIKI_WORK_BYTES=100)
    def test_output_budget_rolls_back_the_unfinished_context(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        pending = self.post(command, key=key)
        self.assertEqual(pending.status_code, 202, pending.json())
        self.assertEqual(pending.json()["pending"]["processed"], 0)
        self.assertIn("bytes", pending.json()["pending"]["outstanding"])
        self.assertFalse(work.chunks.get().outputs["records"])
        self.assertEqual(WikiRuleEvaluation.objects.count(), 3)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_work_resource_is_private_source_fenced_and_tracks_the_original_receipt(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, receipt = self.queue(command)
        path = self.path + "/rule-work/" + str(work.pk)
        resource = self.browser.get(path).json()
        self.assertEqual(resource["kind"], "work_status")
        self.assertEqual((resource["state"], resource["receipt"], resource["continuation_available"]), ("queued", str(receipt.pk), True))
        self.assertEqual(set(resource), {"kind", "version", "id", "state", "source_edit", "continuation_available", "outstanding", "receipt"})
        other = fixtures.provision("other-work-reader")
        browser, _ = self.sign_in(other)
        self.assertEqual(browser.get(path).status_code, 404)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        completed = self.post(command, key=key)
        self.assertEqual(completed.status_code, 200)
        published = self.browser.get(path).json()
        self.assertEqual((published["state"], published["receipt"], published["outstanding"]), ("published", str(receipt.pk), []))
        self.assertEqual(published["save_outcome"], {"kind": "published", "status": 200, "result": completed.json()})
        stream = StringIO()
        call_command("process_rule_work", str(work.pk), stdout=stream)
        self.assertIn("complete", stream.getvalue())

        self.edit = completed.json()["edit_counter"]
        excessive = {**command, "value": "200"}
        bad_key, bad_work, bad_receipt = self.queue(excessive)
        rejected = self.post(excessive, key=bad_key)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        rejected_status = self.browser.get(self.path + "/rule-work/" + str(bad_work.pk)).json()
        self.assertEqual((rejected_status["state"], rejected_status["receipt"], rejected_status["continuation_available"]),
            ("failed", str(bad_receipt.pk), False))
        self.assertEqual(rejected_status["save_outcome"],
            {"kind": "rejected", "status": 422, "error": rejected.json()})
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")

        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.browser.get(path).status_code, 404)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_two_pending_writers_publish_one_head_and_fence_the_other(self):
        fact, _, _, _ = self.setup_checks()
        first = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        second = {**first, "value": "30"}
        a, work_a, _ = self.queue(first)
        b, work_b, _ = self.queue(second)
        self.assertEqual(self.post(first, key=a).status_code, 202)
        self.assertEqual(self.post(second, key=b).status_code, 202)
        self.assertEqual(self.post(first, key=a).status_code, 200)
        stale = self.post(second, key=b)
        self.assertEqual(stale.status_code, 409, stale.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")
        self.assertEqual(WikiRuleEvaluation.objects.count(), 6)
        work_a.refresh_from_db(); work_b.refresh_from_db()
        self.assertEqual((work_a.state, work_b.state), ("complete", "stale"))

    def test_stale_status_can_settle_the_original_receipt_without_executing_work(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        source = self.edit
        with override_settings(WIKI_INTERACTIVE_QUERIES=1):
            key, work, receipt = self.queue(command)
        self.entry("Competing saved place")
        path = self.path + "/rule-work/" + str(work.pk)
        projected = self.browser.get(path).json()
        self.assertEqual((projected["state"], projected["continuation_available"], projected["receipt_pending"]),
                         ("stale", False, True))
        self.assertNotIn("save_outcome", projected)
        receipt.refresh_from_db()
        self.assertEqual(receipt.response_status, 202)
        self.assertFalse(work.process_attempts.exists())

        lookup = self.post(command, key=key, expected=source)
        self.assertEqual(lookup.status_code, 409)
        self.assertEqual(lookup.json()["code"], "STALE_VALIDATION_WORK")
        self.assertEqual(self.post(command, key=key, expected=source).json(), lookup.json())
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status), ("stale", 409))
        self.assertFalse(work.process_attempts.exists())
        settled = self.browser.get(path).json()
        self.assertNotIn("receipt_pending", settled)
        self.assertEqual(settled["save_outcome"], {"kind": "rejected", "status": 409, "error": lookup.json()})
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")

        accepted = self.post(command, key=uuid4())
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(accepted.json()["edit_counter"], source + 2)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "20")

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_restart_after_the_last_checkpoint_only_replays_publication(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        with patch("cgs.worlds.wiki_pending_saves.publish_pending_save", side_effect=RuntimeError("interrupted before publication")):
            with self.assertRaises(RuntimeError):
                self.post(command, key=key)
        work.refresh_from_db()
        self.assertEqual((work.processed, work.cursor["phase"], work.chunks.count()), (3, 4, 2))
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        with patch("cgs.worlds.wiki_pending_saves.collect_validation_batch", side_effect=AssertionError("completed work must not recompute")):
            self.assertEqual(self.post(command, key=key).status_code, 200)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 6)

    @override_settings(WIKI_VALIDATION_BATCH=2)
    def test_final_rejection_rolls_back_already_inserted_staged_outputs(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, receipt = self.queue(command)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        with patch("cgs.worlds.wiki_writes.finish_candidate", side_effect=CgsError(422, "VALIDATION_FAILED", "Final consistency conflict.")):
            rejected = self.post(command, key=key)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(WikiRuleEvaluation.objects.count(), 3)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        receipt.refresh_from_db(); work.refresh_from_db()
        self.assertEqual((receipt.response_status, work.state), (422, "rejected"))

    @override_settings(WIKI_VALIDATION_BATCH=2, WIKI_WORK_NODES=22)
    def test_resource_boundary_checkpoints_prior_contexts_and_resumes_the_rest(self):
        fact, _, _, _ = self.setup_checks()
        command = {"op": "correct_fact", "assertion_id": fact, "value": "20"}
        key, work, _ = self.queue(command)
        first = self.post(command, key=key)
        self.assertEqual(first.status_code, 202, first.json())
        self.assertEqual(first.json()["pending"]["processed"], 1)
        self.assertIn("nodes", first.json()["pending"]["outstanding"])
        self.assertEqual(WikiRuleEvaluation.objects.count(), 3)
        self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "10")
        self.assertEqual(self.post(command, key=key).status_code, 202)
        final = self.post(command, key=key)
        self.assertEqual(final.status_code, 200, final.json())
        self.assertEqual(WikiRuleEvaluation.objects.count(), 6)
        work.refresh_from_db(); self.assertEqual(work.processed, 3)

    def test_postgresql_timeout_interrupts_a_query_and_allows_safe_rollback(self):
        budget = WorkBudget({"nodes": 10, "queries": 10, "bytes": 1000, "seconds": 0.1})
        with transaction.atomic():
            with self.assertRaises(WorkBudgetExceeded):
                with transaction.atomic(), work_budget(budget), connection.cursor() as cursor:
                    cursor.execute("SELECT pg_sleep(0.5)")
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                self.assertEqual(cursor.fetchone()[0], 1)
