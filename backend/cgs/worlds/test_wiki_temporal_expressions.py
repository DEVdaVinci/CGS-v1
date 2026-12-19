from copy import deepcopy
from dataclasses import replace
import json
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from cgs.api import CgsError
from . import test_wiki as fixtures
from . import test_wiki_temporal_reads as temporal_fixtures
from .models import MutationReceipt, WikiAssertion, WikiAssertionAnchor, WikiAssertionEventBoundary, WikiEvent, WikiFinding, WikiRuleEvaluation, WikiRuleWork, WikiSlotHistoryCoverage, WikiWorld
from .wiki_rule_preview import preview_rating_candidate
from .wiki_rule_wire import rule_validator
from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1, replay_temporal_expression, temporal_operational_result
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile
from .wiki_temporal_work import TemporalContinuation, continuing_temporal
from .wiki_schema import FIELDS


def call(op, *args, **bindings):
    return {"kind": "call", "operator": op, "clause": str(uuid4()), "args": list(args), "bindings": bindings}


def text(value):
    return {"kind": "const", "value": {"kind": "text", "value": value}}


def role(name):
    return {"kind": "role", "name": name}


def status(name="subject"):
    return call("O02", subject=role(name), field=text("status"))


def scoped(child, name="departure"):
    return call("O13", child, occurrence=role(name))


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalExpressionTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    corpus = temporal_fixtures.TemporalSourceReadTests.corpus

    def request(self, expression=None):
        definition = {"family": str(uuid4()), "entry": self.door, "purpose": "compliance", "result_domain": "compliance",
            "registry": TEMPORAL_REGISTRY_V1, "source": [{"id": self.source, "kind": "source"}],
            "roles": {"subject": "place", "departure": "occurrence"},
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": expression or scoped(call("O03.EQ", status(), text("Open")))}
        subject = {"id": self.door, "kind": "place"}
        return {"kind": "preview", "version": 1, "frame": {"world": self.world, "branch": self.world,
                "source_edit": self.edit, "perspective": {"kind": "canon"}, "time": {"kind": "undefined"}},
            "subject": subject, "purpose": "compliance", "definition": {"kind": "candidate", "definition": definition},
            "bindings": {"subject": subject, "departure": {"id": self.departure, "kind": "occurrence"}}, "overlay": []}

    def evaluate(self, request):
        return temporal_operational_result(self.world, self.owner.pk, request["definition"]["definition"],
            request["bindings"], request["frame"], [])

    def test_first_undated_door_preview_keeps_outer_time_and_captured_replay(self):
        self.corpus()
        WikiEvent.objects.filter(pk=self.departure).update(requires_exact_date=True)
        request = self.request()
        self.assertTrue(rule_validator("Preview").is_valid(request))
        before = MutationReceipt.objects.filter(world_id=self.world).count()
        result, snapshots, dependencies = self.evaluate(request)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(result["applicability"], "applies")
        self.assertEqual(result["frame"]["time"], {"kind": "undefined"})
        self.assertTrue(rule_validator("Result").is_valid(result), list(rule_validator("Result").iter_errors(result)))
        self.assertEqual(preview_rating_candidate(self.world, self.owner.pk, request), result)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(MutationReceipt.objects.filter(world_id=self.world).count(), before)
        self.assertTrue(result["outstanding"][0].startswith("EXACT_DATE_REQUIRED:"))
        self.assertTrue(dependencies[0]["temporal"])
        captured = snapshots[0]
        original = replay_temporal_expression(captured)
        self.coverage.active = False
        self.coverage.save(update_fields=["active"])
        self.edit += 1
        WikiWorld.objects.filter(pk=self.world).update(edit_counter=self.edit)
        request["frame"]["source_edit"] = self.edit
        current, _, _ = self.evaluate(request)
        self.assertEqual(current["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(replay_temporal_expression(captured), original)

    def test_correlated_fields_share_one_placement_instead_of_two_unknown_values(self):
        self.corpus()
        self.order.active = False
        self.order.save(update_fields=["active"])
        other = self.entry("Other door")
        previous = self.fact(other, "status", "Closed")
        newer = WikiAssertion.objects.create(entry_id=other, field="status", value="Open", from_tick=None, opened_by_id=self.opening)
        WikiAssertionAnchor.objects.create(assertion=newer, source_id=self.source, basis="world_authored_canon",
            persistence="standing", source_edit=self.edit)
        WikiAssertionEventBoundary.objects.create(assertion_id=previous, event_id=self.opening, source_id=self.source,
            basis="world_authored_canon", source_edit=self.edit)
        for entry in (self.door, other):
            WikiSlotHistoryCoverage.objects.create(entry_id=entry, field="status", source_id=self.source,
                from_tick=0, through_event_id=self.departure, initial_state_complete=True,
                basis="world_authored_canon", scope="all_producers", source_edit=self.edit)
        request = self.request(scoped(call("O03.EQ", status(), status("other"))))
        request["definition"]["definition"]["roles"]["other"] = "place"
        request["bindings"]["other"] = {"id": other, "kind": "place"}
        result, snapshots, _ = self.evaluate(request)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
        resolution, _, _ = replay_temporal_expression(snapshots[0])
        self.assertEqual(len(resolution.alternatives), 2)
        self.assertEqual(len(snapshots[0]["reads"]), 2)
        # A different occurrence identity can vary independently.
        WikiAssertion.objects.filter(pk=newer.pk).update(opened_by_id=self.closing)
        WikiAssertionEventBoundary.objects.filter(assertion_id=previous).update(event_id=self.closing)
        current, _, _ = self.evaluate(request)
        self.assertEqual(current["outcome"]["value"]["kind"], "unknown")

    def test_exact_outer_query_and_inner_occurrence_are_distinct_points(self):
        self.corpus()
        request = self.request(call("O04", call("O03.EQ", status(), text("Closed")),
            scoped(call("O03.EQ", status(), text("Open")))))
        request["frame"]["time"] = {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}
        result, _, _ = self.evaluate(request)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_effective_revision_is_not_assumed_applicable_at_an_unknown_phase(self):
        self.corpus()
        request = self.request()
        request["definition"]["definition"]["effective"]["terms"] = [{"kind": "exact", "tick": 5}]
        result, _, _ = self.evaluate(request)
        self.assertEqual(result["applicability"], "undetermined")
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")
        WikiEvent.objects.filter(pk=self.departure).update(date_precision="exact", tick=7)
        result, _, _ = self.evaluate(request)
        self.assertEqual(result["applicability"], "outside")
        self.assertIsNone(result["outcome"])

    def test_conflict_authority_and_budget_are_not_successful_unknown_fallbacks(self):
        self.corpus()
        WikiAssertion.objects.create(entry_id=self.door, field="status", value="Blocked", from_tick=0)
        result, _, _ = self.evaluate(self.request())
        self.assertEqual(result["reasons"][0]["code"], "TEMPORAL_INPUT_CONFLICT")
        stranger = fixtures.provision("temporal-expression-stranger")
        with self.assertRaises(CgsError) as denied:
            preview_rating_candidate(self.world, stranger.pk, self.request())
        self.assertEqual(denied.exception.status_code, 404)
        with override_settings(WIKI_INTERACTIVE_NODES=1):
            with self.assertRaises(WorkBudgetExceeded):
                self.evaluate(self.request())

    def test_saved_occurrence_check_refreshes_atomically_and_reopens_original_capture(self):
        self.corpus()
        request = self.request()
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": request["definition"]["definition"], "policy": "flag"})
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        check_id = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door,
            "occurrence_id": self.departure, "bindings": request["bindings"], "policy": "strict"})
        original = WikiRuleEvaluation.objects.get(pk=check_id)
        self.assertIsNone(original.tick)
        self.assertEqual(str(original.occurrence_id), self.departure)
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(original.result["frame"]["source_edit"], self.edit)
        self.assertEqual(original.snapshots[0]["source_edit"], self.edit)
        replay = replay_temporal_expression(original.snapshots[0])
        # Unrelated publication advances the head without duplicating a finding.
        self.entry("Unrelated catalog record")
        self.assertEqual(WikiRuleEvaluation.objects.filter(check_id=original.check_id).count(), 1)
        self.apply({"op": "edit_event", "event_id": self.departure, "name": "Departure", "date_precision": "exact", "tick": 0})
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertNotEqual(current.pk, original.pk)
        self.assertEqual(current.result["reasons"][0]["code"], "TEMPORAL_INPUT_CONFLICT")
        self.assertEqual(current.result["frame"]["source_edit"], self.edit)
        original.refresh_from_db()
        self.assertEqual(replay_temporal_expression(original.snapshots[0]), replay)
        self.assertTrue(rule_validator("Result").is_valid(current.result))

    def test_ordinary_fact_write_stores_a_symbolic_conflict_scope_without_inventing_a_tick(self):
        self.corpus()
        blocked = self.fact(self.door, "status", "Blocked")
        findings = list(WikiFinding.objects.filter(entry_id=self.door, resolved_at_edit__isnull=True))
        self.assertEqual(len(findings), 2)
        self.assertTrue(all(str(blocked) in row.record_ids for row in findings))
        self.assertTrue(all(row.from_tick is None and row.details["kind"] == "temporal_finding_scope" for row in findings))
        self.assertTrue(all(row.details["conditions"] and row.details["graph"] for row in findings))

    def test_amendment_selects_each_governing_revision_in_its_actual_feasible_phase(self):
        self.corpus()
        request = self.request()
        definition = request["definition"]["definition"]
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": definition, "policy": "flag"})
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        identity = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door,
            "occurrence_id": self.departure, "bindings": request["bindings"], "policy": "strict"})
        original = WikiRuleEvaluation.objects.get(pk=identity)
        amendment = deepcopy(definition)
        amendment["effective"]["terms"] = [{"kind": "lower", "tick": 10, "inclusive": True}]
        amendment["expression"] = scoped(call("O03.EQ", status(), text("Closed")))
        command = {"op": "save_definition_revision", "version": 1, "supersedes": revision,
                   "definition": amendment, "policy": "strict"}
        rejected = self.post(command)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(WikiRuleEvaluation.objects.filter(check_id=original.check_id).count(), 1)
        command["policy"] = "flag"
        newer_revision = self.apply(command)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(current.result["applicability"], "applies")
        self.assertEqual(set(current.result["revisions"]), {revision, newer_revision})
        region, _, _ = replay_temporal_expression(current.snapshots[0])
        self.assertEqual({row.value.value_json for row in region.alternatives},
                         {'{"kind":"boolean","value":true}', '{"kind":"boolean","value":false}'})
        self.apply({"op": "edit_event", "event_id": self.departure, "name": "Departure", "date_precision": "exact", "tick": 5})
        earlier = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(earlier.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.apply({"op": "correct_event_date", "event_id": self.departure, "tick": 20})
        later = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(later.result["outcome"]["value"], {"kind": "boolean", "value": False})
        original.refresh_from_db()
        self.assertEqual(replay_temporal_expression(original.snapshots[0])[0].value_json, '{"kind":"boolean","value":true}')

    def test_expression_checkpoint_reopens_without_rereading_captured_slots_or_accepting_a_prefix(self):
        self.corpus()
        self.order.active = False
        self.order.save(update_fields=["active"])
        WikiSlotHistoryCoverage.objects.create(entry_id=self.door, field="status", source_id=self.source,
            from_tick=0, through_event_id=self.departure, initial_state_complete=True,
            basis="world_authored_canon", scope="all_producers", source_edit=self.edit)
        request = self.request()
        cache = TemporalContinuation(None, WorkBudget(profile(worker=True)))
        store = cache.store
        def interrupt(key, value):
            store(key, value)
            if key == "regions" and len(value["complete"]) == 1 and value["pending"]:
                raise WorkBudgetExceeded("simulated process interruption after private checkpoint")
        with continuing_temporal(cache), patch.object(cache, "store", side_effect=interrupt):
            with self.assertRaises(WorkBudgetExceeded):
                self.evaluate(request)
        self.assertEqual(len(cache.state["regions"]["complete"]), 1)
        reopened = TemporalContinuation(json.loads(json.dumps(cache.state)), WorkBudget(profile(worker=True)))
        with continuing_temporal(reopened), patch("cgs.worlds.wiki_temporal_expressions.read_author_inherited_temporal_slot",
                side_effect=AssertionError("A source-pinned captured slot must not be fetched again.")):
            result, snapshots, _ = self.evaluate(request)
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(len(snapshots[0]["regions"]), 2)
        self.assertEqual(len(snapshots[0]["diagnostics"]), 2)
        self.assertEqual(reopened.state["regions"]["pending"], [])
        self.assertEqual(reopened.state["capture"], snapshots[0])
        with self.assertRaisesRegex(ValueError, "cannot cross"):
            reopened.bind({"principal": "different-principal"})

    def unknown_departure(self):
        self.corpus()
        self.order.active = False
        self.order.save(update_fields=["active"])
        WikiSlotHistoryCoverage.objects.create(entry_id=self.door, field="status", source_id=self.source,
            from_tick=0, through_event_id=self.departure, initial_state_complete=True,
            basis="world_authored_canon", scope="all_producers", source_edit=self.edit)

    def interrupt_one_leaf(self):
        original, interrupted = TemporalContinuation.store, []
        def store(cache, key, value):
            original(cache, key, value)
            if key == "regions" and len(value["complete"]) == 1 and value["pending"] and not interrupted:
                interrupted.append(True)
                raise WorkBudgetExceeded("test restart after a durable private region")
        return patch.object(TemporalContinuation, "store", new=store)

    def test_queued_root_occurrence_check_keeps_placeholder_private_and_publishes_once_after_restart(self):
        self.unknown_departure()
        request = self.request()
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": request["definition"]["definition"], "policy": "flag"})
        command = {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door,
            "occurrence_id": self.departure, "bindings": request["bindings"], "policy": "flag"}
        key = uuid4()
        with override_settings(WIKI_INTERACTIVE_NODES=1):
            first = self.post(command, key=key)
        self.assertEqual(first.status_code, 202, first.json())
        work = WikiRuleWork.objects.get(pk=first.json()["record_id"])
        with self.interrupt_one_leaf():
            prefix = self.post(command, key=key)
        self.assertEqual(prefix.status_code, 202, prefix.json())
        work.refresh_from_db()
        self.assertEqual(len(work.cursor["inner"]["state"]["regions"]["complete"]), 1)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 0)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        for _ in range(12):
            done = self.post(command, key=key)
            if done.status_code != 202:
                break
        self.assertEqual(done.status_code, 200, done.json())
        saved = WikiRuleEvaluation.objects.get()
        self.assertEqual(str(saved.pk), done.json()["record_id"])
        self.assertEqual(saved.result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(len(saved.snapshots[0]["regions"]), 2)
        self.assertEqual(saved.source_edit, self.edit + 1)
        self.assertEqual(self.post(command, key=key).json(), done.json())
        self.assertEqual(WikiRuleEvaluation.objects.count(), 1)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit + 1)

    def test_preview_worker_persists_temporal_checkpoint_and_final_capture_without_a_canonical_write(self):
        from .wiki_preview_work import run_claimed_preview
        from .wiki_work_queue import claim_next_save
        self.unknown_departure()
        request = self.request()
        receipts = MutationReceipt.objects.count()
        with self.interrupt_one_leaf():
            first = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json",
                headers={"X-CSRFToken": self.token})
        self.assertEqual(first.status_code, 202, first.json())
        work = WikiRuleWork.objects.get(pk=first.json()["id"])
        self.assertEqual(len(work.cursor["temporal"]["regions"]["complete"]), 1)
        waiting = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(waiting.status_code, 202)
        claim = claim_next_save(work.pk, manual=True)
        self.assertIsNotNone(claim)
        completed = run_claimed_preview(claim)
        self.assertEqual(completed["outcome"]["value"]["kind"], "unknown")
        work.refresh_from_db()
        self.assertEqual(work.state, "complete")
        self.assertEqual(len(work.cursor["temporal"]["capture"]["regions"]), 2)
        self.assertEqual(MutationReceipt.objects.count(), receipts)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 0)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    def test_exact_member_lookup_keeps_positive_absent_and_incomplete_history_distinct(self):
        self.corpus()
        holder, extra = self.entry("Mira", "person"), self.entry("Training", "class")
        prior = self.fact(holder, "extra_class", extra)
        WikiAssertionEventBoundary.objects.create(assertion_id=prior, event_id=self.opening, source_id=self.source,
            basis="world_authored_canon", source_edit=self.edit)
        lookup = call("O07", subject=role("subject"), field=text("extra_class"),
            target={"kind": "const", "value": {"kind": "ref", "ref": {"id": extra, "kind": "class"}}},
            coverage={"kind": "const", "value": {"kind": "boolean", "value": True}})
        request = self.request(scoped(lookup))
        request["definition"]["definition"]["roles"]["subject"] = "person"
        request["subject"] = request["bindings"]["subject"] = {"id": holder, "kind": "person"}
        missing, _, _ = self.evaluate(request)
        self.assertEqual(missing["outcome"]["value"]["kind"], "unknown")
        WikiSlotHistoryCoverage.objects.create(entry_id=holder, field="extra_class", member_value=extra,
            source_id=self.source, from_event_id=self.opening, through_event_id=self.departure,
            basis="world_authored_canon", scope="all_producers", source_edit=self.edit)
        absent, snapshots, _ = self.evaluate(request)
        self.assertEqual(absent["outcome"]["value"], {"kind": "boolean", "value": False})
        captured = replay_temporal_expression(snapshots[0])
        with patch.dict(FIELDS, {"extra_class": replace(FIELDS["extra_class"], many=False)}):
            self.assertEqual(replay_temporal_expression(snapshots[0]), captured)
        request["frame"]["time"] = {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}
        request["definition"]["definition"]["expression"] = lookup
        present, _, _ = self.evaluate(request)
        self.assertEqual(present["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_fixed_profile_exhaustion_is_an_explicit_rejection_instead_of_an_endless_retry(self):
        self.corpus()
        receipts = MutationReceipt.objects.count()
        with patch("cgs.worlds.wiki_temporal_expressions.MAX_READS", 0):
            response = self.browser.post(self.path + "/evaluations/preview", self.request(), content_type="application/json",
                headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 413, response.json())
        self.assertEqual(response.json()["code"], "TEMPORAL_PROFILE_LIMIT")
        work = WikiRuleWork.objects.get(kind="preview_rule")
        self.assertEqual(work.state, "rejected")
        self.assertEqual(MutationReceipt.objects.count(), receipts)
        self.assertEqual(WikiRuleEvaluation.objects.count(), 0)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    def test_occurrence_check_runs_in_a_real_worker_child_and_keeps_its_private_capture(self):
        self.unknown_departure()
        request = self.request()
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": request["definition"]["definition"], "policy": "flag"})
        self.inline_work_adapter.stop()
        command = {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door,
            "occurrence_id": self.departure, "bindings": request["bindings"], "policy": "flag"}
        key = uuid4()
        with override_settings(WIKI_INTERACTIVE_NODES=1):
            first = self.post(command, key=key)
        self.assertEqual(first.status_code, 202, first.json())
        work = WikiRuleWork.objects.get(pk=first.json()["record_id"])
        for _ in range(12):
            done = self.post(command, key=key)
            if done.status_code != 202:
                break
        self.assertEqual(done.status_code, 200, done.json())
        self.assertGreaterEqual(work.process_attempts.count(), 1)
        saved = WikiRuleEvaluation.objects.get()
        self.assertEqual(saved.result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(len(saved.snapshots[0]["regions"]), 2)
        self.assertEqual(str(saved.occurrence_id), self.departure)
        self.assertEqual(saved.source_edit, self.edit + 1)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit + 1)
