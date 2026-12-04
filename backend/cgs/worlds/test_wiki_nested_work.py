from collections import Counter
from io import StringIO
from unittest.mock import patch
from uuid import uuid4
from django.core.management import call_command
from django.db import transaction
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from . import test_wiki_discovery as discovery_fixtures
from . import test_wiki_shared_responses as response_fixtures
from .models import (WikiAnalysisContext, WikiAssertion, WikiDiscoveryRun, WikiEntry, WikiEvent,
    WikiEventLink, WikiLearnedAbility, WikiRetentionEvaluation, WikiRuleWork, WikiWorld, WorldAccess)
from .test_wiki_rule_eligibility import ward_step_expression
from .test_wiki_expressions import literal
from .wiki_grant_evaluations import evaluate_grant_rules
from .wiki_retention import _record_retention_evaluations
from .wiki_discovery import advance_discovery
from .wiki_operational_rules import operational_result
from .wiki_responses import preview_shared_response
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, work_budget


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class NestedWorkTests(TransactionTestCase):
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

    def setup_retention(self, cuts=10, future=False, missing=False):
        self.holder = self.entry("Mira", "person")
        self.ability = self.entry("Ward Step", "ability")
        self.a, self.b = self.entry("A", "trait"), self.entry("B", "trait")
        self.extra = self.entry("Additional class", "class")
        self.fact(self.holder, "actual_rating", "5", qualifier_id=self.a)
        self.b_fact = None if missing else self.fact(self.holder, "actual_rating", "10", qualifier_id=self.b, until_tick=5 if future else None)
        if future:
            self.b_fact = self.fact(self.holder, "actual_rating", "12", start=5, qualifier_id=self.b)
        for phase in ("acquisition", "retention"):
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": {
                "family": str(uuid4()), "entry": self.ability, "purpose": phase, "result_domain": "eligibility", "roles": {"holder": "character"},
                "source": [], "registry": "00000000-0000-4000-8000-000000000019", "expression": ward_step_expression(self.a, self.b),
                "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}})
        self.grant = self.apply({"op": "record_learned_ability", "character_id": self.holder, "ability_id": self.ability, "learned_at": 0, "policy": "flag" if missing else "strict"})
        self.original = list(WikiRetentionEvaluation.objects.filter(grant_id=self.grant).order_by("from_tick"))
        WikiAssertion.objects.bulk_create([WikiAssertion(entry_id=self.holder, field="extra_class", value=self.extra,
            from_tick=tick, until_tick=tick + 1) for tick in range(1, cuts + 1)])
        self.apply({"op": "rebuild_analysis_indexes"})
        self.apply({"op": "set_rule_policy", "policy": "strict"})

    def queue(self, command):
        key, before = uuid4(), self.edit
        response = self.post(command, key=key)
        self.assertEqual(response.status_code, 202, response.json())
        work = WikiRuleWork.objects.get(pk=response.json()["record_id"])
        return key, before, work

    def finish(self, command, key, before, limit=12):
        for _ in range(limit):
            response = self.post(command, key=key, expected=before)
            if response.status_code != 202:
                return response
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        self.fail("The bounded continuation did not reach a terminal result: " + str(response.json()))

    @override_settings(WIKI_INTERACTIVE_CHECKS=4, WIKI_WORK_CHECKS=3)
    def test_strict_continuation_keeps_missing_prefix_when_later_rating_arrives(self):
        self.setup_retention(cuts=10, missing=True)
        command = {"op": "record_fact", "entry_id": self.holder, "field": "actual_rating",
                   "qualifier_id": self.b, "value": "10", "from_tick": 6}
        key, before, work = self.queue(command)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        rows = WikiRetentionEvaluation.objects.filter(grant_id=self.grant)
        self.assertEqual(list(rows.values_list("pk", flat=True)), [self.original[0].pk])
        final = self.finish(command, key, before)
        self.assertEqual(final.status_code, 200, final.json())
        work.refresh_from_db()
        self.assertEqual(work.state, "complete")
        self.assertEqual(list(rows.filter(source_edit=before + 1).order_by("from_tick").values_list(
            "from_tick", "until_tick", "status")), [(0, 6, "unresolved"), (6, None, "passed")])
        self.assertEqual(rows.get(pk=self.original[0].pk).rules, self.original[0].rules)
        self.assertEqual(self.post(command, key=key, expected=before).json(), final.json())

    def test_more_than_256_retention_cuts_resume_without_rechecking_the_prefix(self):
        self.setup_retention(cuts=300)
        command = {"op": "correct_fact", "assertion_id": self.b_fact, "value": "11"}
        with patch("cgs.worlds.wiki_grant_evaluations.evaluate_grant_rules", wraps=evaluate_grant_rules) as initial:
            key, before, work = self.queue(command)
        self.assertEqual(initial.call_count, 0)
        calls = []
        def evaluate(grant, phase, tick, **kwargs):
            result = evaluate_grant_rules(grant, phase, tick, **kwargs)
            if phase == "retention":
                calls.append(tick)
            return result
        with patch("cgs.worlds.wiki_grant_evaluations.evaluate_grant_rules", side_effect=evaluate):
            first = self.post(command, key=key)
            self.assertEqual(first.status_code, 202, first.json())
            self.assertEqual(first.json()["pending"]["processed"], 0)
            self.assertGreater(first.json()["pending"]["checks"], 0)
            self.assertEqual(WikiAssertion.objects.get(pk=self.b_fact).value, "10")
            self.assertEqual(WikiRetentionEvaluation.objects.filter(grant_id=self.grant).count(), 1)
            final = self.finish(command, key, before)
        self.assertEqual(final.status_code, 200, final.json())
        self.assertEqual(Counter(calls), Counter(range(302)))
        work.refresh_from_db()
        self.assertEqual((work.state, work.processed, work.cursor["checks"]), ("complete", 1, 303))
        for chunk in work.chunks.all():
            self.assertLessEqual(chunk.outputs["budget"]["checks"], 256)
        current = WikiRetentionEvaluation.objects.filter(grant_id=self.grant, source_edit=before + 1).get()
        self.assertEqual((current.from_tick, current.until_tick, current.status), (0, None, "passed"))
        self.assertEqual(current.rules[0]["checks"][1]["actual"], "11")
        self.assertEqual(WikiRetentionEvaluation.objects.get(pk=self.original[0].pk).rules[0]["checks"][1]["actual"], "10")
        context = WikiAnalysisContext.objects.get(consumer="retention", identity=self.grant)
        self.assertEqual(context.evaluation_id, current.pk)
        # The ordinary complete recomputation agrees exactly and appends nothing.
        wiki = WikiWorld.objects.get(pk=self.world)
        _record_retention_evaluations(wiki, WikiLearnedAbility.objects.get(pk=self.grant), "flag")
        self.assertEqual(WikiRetentionEvaluation.objects.filter(grant_id=self.grant).count(), 2)

    @override_settings(WIKI_INTERACTIVE_CHECKS=4, WIKI_WORK_CHECKS=4)
    def test_unchanged_generation_merges_across_checkpoints_and_keeps_old_identity(self):
        self.setup_retention(cuts=10)
        command = {"op": "record_fact", "entry_id": self.holder, "field": "extra_class", "value": self.extra, "from_tick": 12}
        key, before, work = self.queue(command)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        work.refresh_from_db()
        self.assertEqual(work.processed, 0)
        output = StringIO()
        call_command("process_rule_work", str(work.pk), until_complete=True, stdout=output)
        self.assertIn("checking steps", output.getvalue())
        final = self.post(command, key=key, expected=before)
        self.assertEqual(final.status_code, 200, final.json())
        self.assertEqual(list(WikiRetentionEvaluation.objects.filter(grant_id=self.grant).values_list("pk", flat=True)), [self.original[0].pk])
        context = WikiAnalysisContext.objects.get(consumer="retention", identity=self.grant)
        self.assertEqual((context.evaluation_id, context.source_edit), (self.original[0].pk, before + 1))
        self.assertGreater(work.chunks.count(), 1)

    @override_settings(WIKI_INTERACTIVE_CHECKS=4, WIKI_WORK_CHECKS=3)
    def test_late_strict_failure_keeps_every_private_interval_outside_canon(self):
        self.setup_retention(cuts=10, future=True)
        command = {"op": "correct_fact", "assertion_id": self.b_fact, "value": "5"}
        key, before, work = self.queue(command)
        first = self.post(command, key=key)
        self.assertEqual(first.status_code, 202, first.json())
        self.assertGreater(first.json()["pending"]["checks"], 0)
        final = self.finish(command, key, before)
        self.assertEqual(final.status_code, 422, final.json())
        self.assertEqual(WikiAssertion.objects.get(pk=self.b_fact).value, "12")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        self.assertEqual(set(WikiRetentionEvaluation.objects.filter(grant_id=self.grant).values_list("pk", flat=True)), {row.pk for row in self.original})
        work.refresh_from_db(); self.assertEqual(work.state, "rejected")

    @override_settings(WIKI_INTERACTIVE_CHECKS=4, WIKI_WORK_CHECKS=3)
    def test_source_change_fences_a_partly_checked_grant(self):
        self.setup_retention(cuts=10)
        command = {"op": "correct_fact", "assertion_id": self.b_fact, "value": "11"}
        key, before, work = self.queue(command)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        self.entry("Intervening source", "source")
        stale = self.post(command, key=key, expected=before)
        self.assertEqual(stale.status_code, 409, stale.json())
        self.assertEqual(stale.json()["code"], "STALE_VALIDATION_WORK")
        self.assertEqual(WikiAssertion.objects.get(pk=self.b_fact).value, "10")
        self.assertEqual(WikiRetentionEvaluation.objects.filter(grant_id=self.grant).count(), 1)

    def test_event_bindings_share_one_parent_quota_and_resume_the_remaining_scope(self):
        owner = self.entry("Rule", "requirement")
        rule = self.declaration(owner, "compliance", literal("boolean", value=True), {"subject": "character"})
        self.scope(rule, [])
        people = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=self.world, name=f"Person {i}", kind="person") for i in range(3)])
        events = [WikiEvent.objects.create(wiki_id=self.world, name=name, tick=0) for name in ("First", "Second")]
        WikiEventLink.objects.bulk_create([WikiEventLink(event=event, entry=person, role="performer") for event in events for person in people])
        runs = [WikiDiscoveryRun.objects.create(event=event, source_edit=self.edit + 1, last_edit=self.edit + 1) for event in events]
        budget = WorkBudget({"checks": 4, "nodes": 65536, "queries": 32768, "bytes": 16 * 1024 * 1024, "seconds": 30})
        with transaction.atomic(), work_budget(budget):
            for run in runs:
                advance_discovery(WikiWorld.objects.get(pk=self.world), run, self.owner.pk)
        self.assertEqual(budget.checks, 4)
        self.assertEqual([run.checked for run in runs], [3, 1])
        self.assertEqual([run.complete for run in runs], [True, False])
        with transaction.atomic(), work_budget(WorkBudget(budget.limits)):
            advance_discovery(WikiWorld.objects.get(pk=self.world), runs[1], self.owner.pk)
        self.assertTrue(runs[1].complete)
        self.assertEqual(runs[1].candidates.count(), 3)

    def test_grants_operational_checks_and_response_invocations_use_one_quota(self):
        self.setup_retention(cuts=1)
        self.setup_response()
        owner = self.entry("Independent operating rule", "requirement")
        revision, definition = self.declaration(owner, "compliance", literal("boolean", value=True), {"subject": "character"})
        grant = WikiLearnedAbility.objects.get(pk=self.grant)
        budget = WorkBudget({"checks": 4, "nodes": 65536, "queries": 32768, "bytes": 16 * 1024 * 1024, "seconds": 30})
        frame = {"world": self.world, "branch": self.world, "source_edit": self.edit, "perspective": {"kind": "canon"},
            "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}}
        with transaction.atomic(), work_budget(budget):
            self.assertEqual(evaluate_grant_rules(grant, "acquisition", 0)[0], "passed")
            self.assertEqual(evaluate_grant_rules(grant, "retention", 0)[0], "passed")
            operational_result(self.world, self.owner.pk, definition, {"subject": {"id": self.holder, "kind": "character"}}, frame, [revision])
            with self.assertRaises(WorkBudgetExceeded):
                preview_shared_response(self.world, self.owner.pk, self.emissions[self.fireball][0], [self.tile], 0, self.edit, uuid4())
        self.assertEqual((budget.checks, budget.completed_checks), (4, 4))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    @override_settings(WIKI_INTERACTIVE_CHECKS=4, WIKI_WORK_CHECKS=4)
    def test_absent_rating_becomes_available_without_replacing_the_old_unknown_history(self):
        self.setup_retention(cuts=10, missing=True)
        command = {"op": "record_fact", "entry_id": self.holder, "field": "actual_rating", "qualifier_id": self.b, "value": "10", "from_tick": 0}
        key, before, work = self.queue(command)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        self.assertFalse(WikiAssertion.objects.filter(entry_id=self.holder, field="actual_rating", qualifier_id=self.b).exists())
        final = self.finish(command, key, before)
        self.assertEqual(final.status_code, 200, final.json())
        old = WikiRetentionEvaluation.objects.get(pk=self.original[0].pk)
        current = WikiRetentionEvaluation.objects.get(grant_id=self.grant, source_edit=before + 1)
        self.assertEqual((old.status, old.rules[0]["checks"][1]["actual"]), ("unresolved", None))
        self.assertEqual((current.status, current.rules[0]["checks"][1]["actual"]), ("passed", "10"))

    @override_settings(WIKI_INTERACTIVE_CHECKS=4, WIKI_WORK_CHECKS=3)
    def test_revocation_preserves_the_inner_cursor_and_blocks_its_publication(self):
        self.setup_retention(cuts=10)
        command = {"op": "correct_fact", "assertion_id": self.b_fact, "value": "11"}
        key, before, work = self.queue(command)
        self.assertEqual(self.post(command, key=key).status_code, 202)
        work.refresh_from_db(); cursor = work.cursor
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.post(command, key=key).status_code, 404)
        work.refresh_from_db(); self.assertEqual(work.cursor, cursor)
        self.assertEqual(WikiAssertion.objects.get(pk=self.b_fact).value, "10")
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        self.assertEqual(self.finish(command, key, before).status_code, 200)
