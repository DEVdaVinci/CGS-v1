from copy import deepcopy
from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4
from django.core.management import call_command
from django.db import connection
from django.db.models import F
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_discovery as discovery_fixtures
from . import test_wiki_shared_responses as response_fixtures
from .test_wiki_expressions import call, literal, quantity
from .test_wiki_rule_eligibility import ward_step_expression
from .models import (MutationReceipt, WikiAnalysisContext, WikiAnalysisDependency, WikiAssertion, WikiEntry,
    WikiDiscoveryRun, WikiGrantEvaluation, WikiLearnedAbility, WikiResponseEvaluation, WikiRuleEvaluation,
    WikiRuleRevision, WikiRuleWork, WikiWorld, WorldAccess)
from .wiki_grant_evaluations import evaluate_grant_rules
from .wiki_operational_rules import _save_check
from .wiki_responses import preview_shared_response
from .wiki_rule_work import publish_rebuild_batch


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AnalysisIndexTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    declaration = discovery_fixtures.DiscoveryTests.declaration
    rule = discovery_fixtures.DiscoveryTests.rule
    scope = discovery_fixtures.DiscoveryTests.scope
    declare = response_fixtures.SharedResponseTests.declare
    ref = response_fixtures.SharedResponseTests.ref
    property = response_fixtures.SharedResponseTests.property
    value = response_fixtures.SharedResponseTests.value
    setup_response = response_fixtures.SharedResponseTests.setup_response
    preview = response_fixtures.SharedResponseTests.preview
    save_analysis = response_fixtures.SharedResponseTests.save_analysis
    increments = response_fixtures.SharedResponseTests.increments

    def rating_rule(self, ability, a, b, purpose="acquisition"):
        definition = {"family": str(uuid4()), "entry": ability, "purpose": purpose, "result_domain": "eligibility",
            "roles": {"holder": "character"}, "source": [], "registry": "00000000-0000-4000-8000-000000000019",
            "expression": ward_step_expression(a, b), "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        return self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": definition})

    def test_slot_selection_stays_constant_with_unrelated_records_and_matches_recomputation(self):
        ability, a, b = self.entry("Ward", "ability"), self.entry("A", "trait"), self.entry("B", "trait")
        self.rating_rule(ability, a, b)
        holders, grants = [], []
        for name in ("Mira", "Tarin"):
            holder = self.entry(name, "person"); holders.append(holder)
            self.fact(holder, "actual_rating", "5", qualifier_id=a)
            self.fact(holder, "actual_rating", "10", qualifier_id=b)
            grants.append(self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0}))
        fact = WikiAssertion.objects.get(entry_id=holders[0], field="actual_rating", qualifier_id=b)
        original_other = WikiGrantEvaluation.objects.filter(grant_id=grants[1]).latest("source_edit").pk
        with patch("cgs.worlds.wiki_grant_evaluations.evaluate_grant_rules", wraps=evaluate_grant_rules) as evaluate, CaptureQueriesContext(connection) as small:
            self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "5"})
        self.assertEqual(evaluate.call_count, 1)
        unrelated = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=self.world, kind="person", name=f"Unrelated {i}") for i in range(1000)])
        WikiAssertion.objects.bulk_create([WikiAssertion(entry=entry, field="actual_rating", qualifier_id=trait, value=value, from_tick=0)
            for entry in unrelated for trait, value in ((a, "5"), (b, "10"))])
        WikiLearnedAbility.objects.bulk_create([WikiLearnedAbility(character=entry, ability_id=ability, learned_at=0, source="Imported benchmark data") for entry in unrelated])
        # Import/backfill is outside the measured steady-state save, just as an
        # installed world must finish migration setup before using its index.
        WikiWorld.objects.filter(pk=self.world).update(analysis_index_version=0)
        call_command("rebuild_analysis_indexes", self.world, until_ready=True, stdout=StringIO())
        with patch("cgs.worlds.wiki_grant_evaluations.evaluate_grant_rules", wraps=evaluate_grant_rules) as evaluate, CaptureQueriesContext(connection) as large:
            self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "6"})
        self.assertEqual(evaluate.call_count, 1)
        self.assertEqual(len(small), len(large))
        print(f"Indexed recheck benchmark: SQL {len(small)}/{len(large)}, affected evaluations 1/1, unrelated phase contexts 0/2000")
        self.assertEqual(WikiGrantEvaluation.objects.filter(grant_id=grants[1]).latest("source_edit").pk, original_other)
        for grant in WikiLearnedAbility.objects.filter(pk__in=grants).select_related("character", "ability"):
            expected = evaluate_grant_rules(grant, "acquisition", 0)
            current = grant.evaluations.latest("source_edit")
            self.assertEqual((current.status, current.rules), expected)
        with patch("cgs.worlds.wiki_grant_evaluations.evaluate_grant_rules", wraps=evaluate_grant_rules) as evaluate:
            self.fact(str(unrelated[0].pk), "status", "Unrelated")
        self.assertEqual(evaluate.call_count, 0)

    def test_inherited_empty_slots_and_future_retention_boundaries_are_indexed(self):
        ability, a, b = self.entry("Ward", "ability"), self.entry("A", "trait"), self.entry("B", "trait")
        child, parent, later = self.entry("Child", "class"), self.entry("Parent", "class"), self.entry("Later", "class")
        holder = self.entry("Mira", "person")
        self.fact(holder, "character_class", child)
        self.fact(child, "inherits_from", parent)
        self.fact(parent, "actual_rating", "5", qualifier_id=a)
        self.rating_rule(ability, a, b)
        self.rating_rule(ability, a, b, "retention")
        grant_id = self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0, "policy": "flag"})
        self.assertTrue(WikiAnalysisDependency.objects.filter(context__identity=grant_id, key="slot:actual_rating", subject_id=parent).exists())
        acquisition = WikiGrantEvaluation.objects.filter(grant_id=grant_id).latest("source_edit")
        self.fact(later, "actual_rating", "10", qualifier_id=b)
        self.fact(child, "inherits_from", later, 20)
        grant = WikiLearnedAbility.objects.get(pk=grant_id)
        self.assertEqual(grant.evaluations.latest("source_edit").pk, acquisition.pk)
        rows = list(grant.retention_evaluations.filter(source_edit=self.edit).order_by("from_tick"))
        self.assertEqual([(row.from_tick, row.until_tick, row.status) for row in rows], [(0, 20, "unresolved"), (20, None, "passed")])

    def test_unused_branch_empty_read_wakes_then_preserves_old_history(self):
        owner, subject, other = self.entry("Load", "requirement"), self.entry("A", "item"), self.entry("B", "item")
        read = call("O02", subject=literal("ref", ref={"id": other, "kind": "item"}), field=literal("text", value="mass_kg"))
        expression = call("O15", literal("boolean", value=True), literal("boolean", value=True), call("O03.LE", read, quantity("500", "kg")))
        revision, definition = self.declaration(owner, "feasibility", expression, {"subject": "item"})
        checked = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0, "policy": "flag"})
        original = WikiRuleEvaluation.objects.get(pk=checked)
        self.assertEqual(original.dependencies, [])
        self.assertTrue(WikiAnalysisDependency.objects.filter(context__identity=original.check_id, key="slot:mass_kg", subject_id=other).exists())
        with patch("cgs.worlds.wiki_operational_rules._save_check", wraps=_save_check) as evaluate:
            self.fact(other, "mass_kg", "600")
        self.assertEqual(evaluate.call_count, 1)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 1)
        expression["args"][0]["value"]["value"] = False
        self.declaration(owner, "feasibility", expression, {"subject": "item"}, previous=revision, family=definition["family"])
        current = WikiRuleEvaluation.objects.latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=original.pk).result["outcome"]["value"]["value"], True)

    def test_zone_empty_lookup_and_old_new_endpoints_select_only_the_zone_preview(self):
        self.setup_response()
        fireball, beam = self.save_analysis(self.fireball), self.save_analysis(self.beam)
        outside = self.entry("Outside", "place")
        location = WikiAssertion.objects.get(entry_id=self.tile, field="located_in")
        with patch("cgs.worlds.wiki_responses.preview_shared_response", wraps=preview_shared_response) as preview:
            self.apply({"op": "correct_fact", "assertion_id": str(location.pk), "value": outside})
        self.assertEqual(preview.call_count, 1)
        beam_check = WikiResponseEvaluation.objects.get(pk=beam)
        self.assertEqual(WikiResponseEvaluation.objects.filter(check_id=beam_check.check_id).count(), 1)
        visitor = self.entry("Visitor", "person")
        self.value(visitor, self.sensitivity, "0.5"); self.value(visitor, self.warmth, "0")
        with patch("cgs.worlds.wiki_responses.preview_shared_response", wraps=preview_shared_response) as preview:
            self.fact(visitor, "located_in", self.zone)
        self.assertEqual(preview.call_count, 1)
        check = WikiResponseEvaluation.objects.get(pk=fireball)
        latest = WikiResponseEvaluation.objects.filter(check_id=check.check_id).latest("source_edit")
        self.assertIn(visitor, self.increments(latest.result))
        self.assertNotIn(self.tile, self.increments(latest.result))

    def test_new_scope_checks_existing_manual_links_outside_its_facets(self):
        rule = self.rule("Permit")
        actor, facet = self.entry("Traveler", "person"), self.entry("Other activity", "behavior")
        event = self.apply({"op": "record_event", "name": "Manual", "tick": 0, "performer_ids": [actor],
            "manual_rules": [{"family_id": rule[1]["family"], "subject_id": actor}]})
        unrelated = self.apply({"op": "record_event", "name": "Unrelated", "tick": 0, "performer_ids": [actor]})
        other_run = WikiDiscoveryRun.objects.get(event_id=unrelated).pk
        self.scope(rule, [facet])
        run = WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit")
        self.assertTrue(run.candidates.filter(action="remove").exists())
        self.assertEqual(WikiDiscoveryRun.objects.filter(event_id=unrelated).latest("source_edit").pk, other_run)

    def legacy_checks(self, count):
        owner, subject = self.entry("Constant rule", "requirement"), self.entry("Subject", "item")
        revision, _ = self.declaration(owner, "compliance", literal("boolean", value=True), {"subject": "item"})
        result = {"kind": "result", "version": 1, "frame": {"world": self.world, "branch": self.world,
            "source_edit": self.edit, "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}},
            "revisions": [revision], "applicability": "applies", "computation": "complete",
            "outcome": {"type": "compliance", "value": {"kind": "boolean", "value": True}},
            "reasons": [], "effects": [], "coverage": "complete", "outstanding": [], "visible_dependencies": []}
        WikiRuleEvaluation.objects.bulk_create([WikiRuleEvaluation(revision_id=revision, subject_id=subject, tick=0,
            source_edit=self.edit, result=result, dependencies=[], snapshots=[]) for _ in range(count)])
        WikiWorld.objects.filter(pk=self.world).update(analysis_index_version=0)

    @override_settings(WIKI_WORK_CHECKS=64)
    def test_legacy_rebuild_resumes_and_replays_without_changing_canon(self):
        self.legacy_checks(257)
        before = self.edit
        key, command = uuid4(), {"op": "rebuild_analysis_indexes"}
        first = self.post(command, key=key)
        self.assertEqual(first.status_code, 200, first.json())
        work = WikiRuleWork.objects.get(pk=first.json()["record_id"])
        self.assertEqual(work.state, "pending")
        self.assertGreater(work.processed, 0)
        self.assertLessEqual(work.processed, 64)
        first_processed = work.processed
        self.assertEqual(WikiWorld.objects.get(pk=self.world).analysis_index_version, 0)
        replay = self.post(command, expected=before, key=key)
        self.assertEqual(replay.json(), first.json())
        work.refresh_from_db(); self.assertEqual(work.processed, first_processed)
        for _ in range(32):
            previous = work.processed
            self.apply({"op": "rebuild_analysis_indexes", "work_id": str(work.pk), "lease_generation": work.lease_generation})
            work.refresh_from_db()
            self.assertGreater(work.processed, previous)
            if work.state == "complete":
                break
        else:
            self.fail("The bounded rebuild did not complete its 257 captured contexts.")
        self.assertEqual((work.state, work.processed), ("complete", 257))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).analysis_index_version, 2)
        self.assertEqual(self.edit, before)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 257)
        self.assertEqual(WikiAnalysisContext.objects.filter(consumer="operational").count(), 257)
        self.assertEqual(self.post({**command, "work_id": str(work.pk)}, expected=before, key=key).status_code, 409)

    def interrupted_work(self):
        self.legacy_checks(1)
        key = uuid4()
        with patch("cgs.worlds.wiki_rule_work.collect_rebuild_batch", side_effect=RuntimeError("worker interrupted")):
            with self.assertRaises(RuntimeError):
                self.post({"op": "rebuild_analysis_indexes"}, key=key)
        return WikiRuleWork.objects.get(), key

    def test_interrupted_rebuild_recovers_the_same_work_and_pending_receipt(self):
        work, key = self.interrupted_work()
        receipt = MutationReceipt.objects.get(request_key=key)
        self.assertEqual(receipt.response_status, 202)
        self.assertEqual(work.cursor, {})
        response = self.post({"op": "rebuild_analysis_indexes"}, key=key)
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["record_id"], str(work.pk))
        self.assertEqual(response.json()["receipt_id"], str(receipt.pk))
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status, work.lease_generation), ("complete", 200, 2))

    def test_expired_or_replaced_lease_cannot_publish_any_dependency(self):
        work, key = self.interrupted_work()
        receipt = MutationReceipt.objects.get(request_key=key)
        work.lease_generation += 1; work.state = "running"; work.lease_until = timezone.now() + timedelta(seconds=60)
        work.save()
        with self.assertRaises(CgsError):
            publish_rebuild_batch(work.pk, work.lease_generation - 1, [], {"phase": 5}, True, receipt.pk)
        work.lease_until = timezone.now() - timedelta(seconds=1); work.save()
        with self.assertRaises(CgsError):
            publish_rebuild_batch(work.pk, work.lease_generation, [], {"phase": 5}, True, receipt.pk)
        self.assertFalse(WikiAnalysisContext.objects.exists())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).analysis_index_version, 0)

    def test_source_change_and_revoked_principal_fence_index_work(self):
        work, key = self.interrupted_work()
        receipt = MutationReceipt.objects.get(request_key=key)
        work.state = "running"; work.lease_until = timezone.now() + timedelta(seconds=60); work.save()
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=F("edit_counter") + 1)
        with self.assertRaises(CgsError):
            publish_rebuild_batch(work.pk, work.lease_generation, [], {"phase": 5}, True, receipt.pk)
        work.refresh_from_db(); self.assertEqual(work.state, "stale")
        self.assertFalse(WikiAnalysisContext.objects.exists())
        other = fixtures.provision("index-outsider")
        browser, token = self.sign_in(other)
        self.assertEqual(self.post({"op": "rebuild_analysis_indexes", "work_id": str(work.pk)}, browser=browser, token=token).status_code, 404)

    def test_cli_uses_the_same_authorized_resumable_rebuild(self):
        self.legacy_checks(3)
        stream = StringIO()
        call_command("rebuild_analysis_indexes", self.world, until_ready=True, stdout=stream)
        self.assertIn("complete: 3 contexts", stream.getvalue())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).analysis_index_version, 2)

    def test_strict_rejection_keeps_canon_context_and_dependencies_together(self):
        ability, a, b = self.entry("Ward", "ability"), self.entry("A", "trait"), self.entry("B", "trait")
        holder = self.entry("Mira", "person")
        self.fact(holder, "actual_rating", "5", qualifier_id=a)
        value = self.fact(holder, "actual_rating", "10", qualifier_id=b)
        self.rating_rule(ability, a, b)
        grant = self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0})
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        context = WikiAnalysisContext.objects.get(consumer="acquisition", identity=grant)
        before = context.source_edit, context.evaluation_id, set(context.dependencies.values_list("key", "subject_id", "from_tick", "until_tick"))
        key = uuid4()
        rejected = self.post({"op": "correct_fact", "assertion_id": value, "value": "5"}, key=key)
        self.assertEqual(rejected.status_code, 422)
        context.refresh_from_db()
        self.assertEqual((context.source_edit, context.evaluation_id, set(context.dependencies.values_list("key", "subject_id", "from_tick", "until_tick"))), before)
        self.assertEqual(WikiAssertion.objects.get(pk=value).value, "10")
        self.assertFalse(MutationReceipt.objects.filter(request_key=key).exists())

    def test_revoked_principal_must_resubmit_interrupted_index_work(self):
        work, key = self.interrupted_work()
        receipt = MutationReceipt.objects.get(request_key=key)
        command = {"op": "rebuild_analysis_indexes"}
        submitted = deepcopy(work.payload["request"])
        work.state = "running"; work.lease_until = timezone.now() + timedelta(seconds=60); work.save()
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        with self.assertRaises(CgsError) as denied:
            publish_rebuild_batch(work.pk, work.lease_generation, [], {"phase": 5}, True, receipt.pk)
        self.assertEqual(denied.exception.envelope["code"], "PUBLICATION_AUTHORIZATION_CHANGED")
        self.assertFalse(WikiAnalysisContext.objects.exists())
        self.assertEqual(self.post(command, key=key).status_code, 404)
        work.refresh_from_db(); receipt.refresh_from_db()
        self.assertEqual((work.state, receipt.response_status), ("stale", 409))
        self.assertEqual(work.payload["request"], submitted)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        replay = self.post(command, key=key)
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(replay.json(), receipt.result["error"])
        status = self.browser.get(self.path + "/rule-work/" + str(work.pk)).json()
        self.assertEqual(status["save_outcome"], {"kind": "rejected", "status": 409, "error": replay.json()})
        completed = self.post(command, key=uuid4())
        self.assertEqual(completed.status_code, 200, completed.json())
        self.assertNotEqual(completed.json()["record_id"], str(work.pk))

    def test_account_reactivation_preserves_accepted_batch_and_requires_fresh_index_work(self):
        self.legacy_checks(2)
        command = {"op": "rebuild_analysis_indexes"}
        key = uuid4()
        with override_settings(WIKI_WORK_CHECKS=1):
            accepted = self.post(command, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        work = WikiRuleWork.objects.get(pk=accepted.json()["record_id"], state="pending")
        private = WikiAnalysisContext.all_objects.get(publication=work)
        self.assertFalse(WikiAnalysisContext.objects.filter(pk=private.pk).exists())

        self.owner.is_active = False
        self.owner.save(update_fields=["is_active"])
        self.owner.is_active = True
        self.owner.save(update_fields=["is_active"])
        self.assertEqual(self.post(command, key=key).json(), accepted.json())
        continuation = {**command, "work_id": str(work.pk), "lease_generation": work.lease_generation}
        next_key = uuid4()
        rejected = self.post(continuation, key=next_key)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json()["code"], "PUBLICATION_AUTHORIZATION_CHANGED")
        self.assertEqual(self.post(continuation, key=next_key).json(), rejected.json())
        work.refresh_from_db()
        self.assertEqual((work.state, work.processed), ("stale", 1))
        self.assertTrue(WikiAnalysisContext.all_objects.filter(pk=private.pk, publication=work).exists())
        self.assertFalse(WikiAnalysisContext.objects.filter(pk=private.pk).exists())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        newest = self.post(command, key=uuid4())
        self.assertEqual(newest.status_code, 200, newest.json())
        self.assertNotEqual(newest.json()["record_id"], str(work.pk))
        self.assertEqual(WikiAnalysisContext.objects.filter(wiki_id=self.world).count(), 2)

    def test_pre_upgrade_unstamped_rebuild_retains_its_request_for_resubmission(self):
        work, key = self.interrupted_work()
        work.payload.pop("publication_authority")
        work.save(update_fields=["payload"])
        submitted = deepcopy(work.payload["request"])
        command = {"op": "rebuild_analysis_indexes"}
        legacy = self.post(command, key=key)
        self.assertEqual(legacy.status_code, 409)
        self.assertEqual(legacy.json()["code"], "PUBLICATION_AUTHORIZATION_UNVERIFIED")
        self.assertEqual(self.post(command, key=key).json(), legacy.json())
        work.refresh_from_db()
        self.assertEqual((work.state, work.payload["request"]), ("stale", submitted))
        self.assertFalse(WikiAnalysisContext.objects.exists())
        self.assertEqual(self.post(command, key=uuid4()).status_code, 200)

    def test_legacy_foreign_read_cannot_create_a_cross_world_dependency(self):
        self.legacy_checks(1)
        other = fixtures.provision("foreign-index-world")
        _, created = fixtures.create_world(other.pk, uuid4(), "Other")
        other_wiki = WikiWorld.objects.create(world_id=created["world"]["id"])
        foreign = WikiEntry.objects.create(wiki=other_wiki, kind="item", name="Foreign")
        row = WikiRuleEvaluation.objects.get()
        for identity in (str(foreign.pk), "not-a-valid-identifier"):
            row.dependencies = [{"subject": {"id": identity, "kind": "item"}, "field": "status", "empty": True}]
            row.save(update_fields=["dependencies"])
            self.apply({"op": "rebuild_analysis_indexes"})
            context = WikiAnalysisContext.objects.get(wiki_id=self.world, consumer="operational")
            self.assertIn("unavailable subject", context.fallback_reason)
            self.assertEqual(list(context.dependencies.values_list("key", "subject_id")), [("*", None)])

    def test_large_inheritance_read_retains_truth_with_a_conservative_subscription(self):
        owner, holder, trait = self.entry("Rating law", "requirement"), self.entry("Mira", "person"), self.entry("Control", "trait")
        classes = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=self.world, name=f"Class {i}", kind="class") for i in range(600)])
        WikiAssertion.objects.bulk_create([WikiAssertion(entry_id=holder, field="extra_class", value=str(entry.pk), from_tick=0) for entry in classes])
        expression = call("O03.GE", call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="actual_rating"),
            qualifier=literal("ref", ref={"id": trait, "kind": "trait"})), quantity("0", "rating_level"))
        revision, _ = self.declaration(owner, "compliance", expression, {"subject": "character"})
        record = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": holder, "tick": 0, "policy": "flag"})
        check = WikiRuleEvaluation.objects.get(pk=record)
        self.assertEqual(check.result["outcome"]["value"]["kind"], "unknown")
        context = WikiAnalysisContext.objects.get(consumer="operational", identity=check.check_id)
        self.assertIn("inheritance reference read", context.fallback_reason)
        self.assertEqual(list(context.dependencies.values_list("key", "subject_id")), [("*", None)])
        self.fact(str(classes[-1].pk), "actual_rating", "1", qualifier_id=trait)
        latest = WikiRuleEvaluation.objects.filter(check_id=check.check_id).latest("source_edit")
        self.assertEqual(latest.result["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_rebuild_indexes_the_governing_law_when_a_legacy_result_pins_an_older_revision(self):
        self.legacy_checks(1)
        check = WikiRuleEvaluation.objects.select_related("revision__family").get()
        definition = deepcopy(check.revision.definition)
        definition["expression"] = call("O03.EQ", call("O02", subject={"kind": "role", "name": "subject"},
            field=literal("text", value="status")), literal("text", value="Allowed"))
        revision = WikiRuleRevision.objects.create(family=check.revision.family, revision=2,
            source_edit=self.edit, supersedes=check.revision, definition=definition)
        self.apply({"op": "rebuild_analysis_indexes"})
        self.assertTrue(WikiAnalysisDependency.objects.filter(context__identity=check.check_id,
            subject_id=check.subject_id, key="slot:status").exists())
        self.fact(str(check.subject_id), "status", "Blocked")
        current = WikiRuleEvaluation.objects.filter(check_id=check.check_id).latest("source_edit")
        self.assertEqual(current.revision_id, revision.pk)
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=check.pk).result["outcome"]["value"]["value"], True)
