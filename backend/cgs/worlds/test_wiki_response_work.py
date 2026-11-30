from collections import Counter
import json
from unittest.mock import patch
from uuid import uuid4
from django.test import TransactionTestCase, override_settings
from cgs.api import CgsError
from . import test_wiki_shared_responses as fixtures
from .models import WikiAnalysisContext, WikiPropertyValue, WikiResponseEvaluation, WikiRuleWork, WikiRuleWorkChunk, WikiWorld, WorldAccess
from .test_wiki_expressions import call, literal, quantity
from .wiki_responses import property_read, preview_shared_response
from .wiki_response_steps import response_piece


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ResponseWorkTests(TransactionTestCase):
    setUp = fixtures.SharedResponseTests.setUp
    sign_in = fixtures.SharedResponseTests.sign_in
    post = fixtures.SharedResponseTests.post
    apply = fixtures.SharedResponseTests.apply
    entry = fixtures.SharedResponseTests.entry
    fact = fixtures.SharedResponseTests.fact
    declare = fixtures.SharedResponseTests.declare
    ref = fixtures.SharedResponseTests.ref
    property = fixtures.SharedResponseTests.property
    value = fixtures.SharedResponseTests.value
    setup_response = fixtures.SharedResponseTests.setup_response
    save_analysis = fixtures.SharedResponseTests.save_analysis

    def command(self):
        return {"op": "record_response_evidence", "emission_revision": self.emissions[self.fireball][0],
            "targets": [self.tile], "tick": 0, "expected_edit": self.edit, "invocation_id": str(uuid4())}

    def queue(self, command, *, output_bytes=None):
        self.before, self.pending_command, self.key = self.edit, command, uuid4()
        limits = {"WIKI_INTERACTIVE_CHECKS": 1, "WIKI_WORK_CHECKS": 1}
        if output_bytes is not None:
            limits["WIKI_WORK_BYTES"] = output_bytes
        with override_settings(**limits):
            response = self.post(command, key=self.key)
        self.assertEqual(response.status_code, 202, response.json())
        self.work = WikiRuleWork.objects.get(pk=response.json()["record_id"])
        self.receipt = response.json()["receipt_id"]

    def step(self):
        response = self.post(self.pending_command, key=self.key, expected=self.before)
        if response.status_code in (200, 202):
            self.assertEqual(response.json()["receipt_id"], self.receipt)
        return response

    def finish(self):
        for _ in range(16):
            response = self.step()
            if response.status_code != 202:
                return response
        self.fail("Response pieces did not finish: " + str(response.json()))

    def test_explicit_evidence_resumes_without_repeating_captured_formulas_or_property_reads(self):
        self.setup_response()
        self.declare(self.screen, "interception", call("O24", emitter=self.ref(self.fireball, "ability"),
            stimulus=self.ref(self.stimulus, "stimulus"), receiver=self.ref(self.moss, "organism"),
            amount=quantity("2", self.stimulus), order=quantity("0", "scalar"), profile=literal("text", value="one_hop")))
        command = self.command()
        self.queue(command)
        completed = []
        def evaluate(*args, **kwargs):
            piece = response_piece(*args, **kwargs)
            completed.append(args[3])
            return piece
        with patch("cgs.worlds.wiki_response_steps.response_piece", side_effect=evaluate), patch("cgs.worlds.wiki_responses.property_read", wraps=property_read) as reads:
            first = self.step()
            self.assertEqual(first.status_code, 202, first.json())
            self.assertEqual((first.json()["pending"]["processed"], first.json()["pending"]["checks"]), (0, 1))
            self.assertFalse(WikiResponseEvaluation.objects.exists())
            self.assertFalse(WikiAnalysisContext.objects.filter(consumer="response").exists())
            final = self.finish()
            read_keys = Counter((str(item.args[1].pk), item.args[2]) for item in reads.call_args_list)
        self.assertEqual(final.status_code, 200, final.json())
        expected = {self.tile, self.moss, self.caster, self.screen}
        self.assertEqual(Counter(completed), Counter(expected))
        self.assertEqual(read_keys, Counter((identity, prop) for identity in expected for prop in (self.warmth, self.sensitivity)))
        saved = WikiResponseEvaluation.objects.get(pk=final.json()["record_id"])
        full = preview_shared_response(self.world, self.owner.pk, command["emission_revision"], command["targets"], 0,
            self.before + 1, command["invocation_id"])
        self.assertEqual(saved.result, full)
        self.assertEqual(saved.result["emitted_known"], saved.result["delivered_known"])
        self.assertEqual(saved.result["emitted_known"]["decimal"], "12")
        self.assertTrue(all(row.value["decimal"] == "0" for row in WikiPropertyValue.objects.filter(property_id=self.warmth)))
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.before + 1)
        self.assertEqual(WikiAnalysisContext.objects.get(consumer="response").evaluation_id, saved.pk)

    def test_unchanged_recheck_keeps_the_old_evaluation_id(self):
        self.setup_response()
        original = self.save_analysis(self.fireball)
        context = WikiAnalysisContext.objects.get(consumer="response")
        self.assertTrue(context.dependencies.filter(key="meta:name", subject_id=self.source).exists())
        self.queue({"op": "rename_entry", "entry_id": self.source, "name": "Property ledger"})
        self.assertEqual(self.step().status_code, 202)
        self.assertEqual(self.finish().status_code, 200)
        self.assertEqual(list(WikiResponseEvaluation.objects.values_list("pk", flat=True)), [WikiResponseEvaluation.objects.get(pk=original).pk])
        context = WikiAnalysisContext.objects.get(consumer="response")
        self.assertEqual((str(context.evaluation_id), context.source_edit), (original, self.before + 1))

    def test_strict_late_conflict_keeps_property_and_response_history_outside_canon(self):
        self.setup_response()
        original = self.save_analysis(self.fireball)
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        last = sorted((self.tile, self.moss, self.caster))[-1]
        count = WikiPropertyValue.objects.count()
        self.queue({"op": "record_property_value", "subject_id": last, "property_id": self.warmth,
            "source_id": self.source, "value": {"kind": "quantity", "decimal": "5", "unit": self.warmth}, "from_tick": 0})
        self.assertEqual(self.step().status_code, 202)
        final = self.finish()
        self.assertEqual(final.status_code, 422, final.json())
        self.assertIn("RESPONSE_CHECK_UNRESOLVED", [error["code"] for error in final.json()["field_errors"]])
        self.assertEqual(WikiPropertyValue.objects.count(), count)
        self.assertEqual(WikiResponseEvaluation.objects.get().pk, WikiResponseEvaluation.objects.get(pk=original).pk)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.before)

    def test_crash_after_final_checkpoint_publishes_without_evaluating_again(self):
        self.setup_response()
        self.queue(self.command())
        with patch("cgs.worlds.wiki_pending_saves.publish_pending_save", side_effect=RuntimeError("publication interrupted")):
            with self.assertRaises(RuntimeError):
                self.finish()
        self.work.refresh_from_db()
        self.assertEqual(self.work.cursor["phase"], 4)
        self.assertFalse(WikiResponseEvaluation.objects.exists())
        with patch("cgs.worlds.wiki_responses.preview_shared_response", side_effect=AssertionError("Completed preview must not run again")):
            final = self.step()
        self.assertEqual(final.status_code, 200, final.json())
        self.assertEqual(WikiResponseEvaluation.objects.count(), 1)

    def test_revocation_and_source_change_fence_captured_response_pieces(self):
        self.setup_response()
        self.queue(self.command())
        self.assertEqual(self.step().status_code, 202)
        self.work.refresh_from_db(); cursor = self.work.cursor
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        self.assertEqual(self.step().status_code, 404)
        self.work.refresh_from_db(); self.assertEqual(self.work.cursor, cursor)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=True)
        self.entry("Intervening source", "source")
        self.assertEqual(self.step().status_code, 409)
        self.assertFalse(WikiResponseEvaluation.objects.exists())

    def test_final_rejection_rolls_back_the_staged_immutable_response(self):
        self.setup_response()
        self.queue(self.command())
        with patch("cgs.worlds.wiki_writes.finish_candidate", side_effect=CgsError(422, "CONFLICT", "Final conflict")):
            final = self.finish()
        self.assertEqual(final.status_code, 422)
        self.assertFalse(WikiResponseEvaluation.objects.exists())
        self.assertFalse(WikiAnalysisContext.objects.filter(consumer="response").exists())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.before)

    def test_private_response_cache_cannot_grow_past_its_pinned_output_ceiling(self):
        self.setup_response()
        self.queue(self.command(), output_bytes=800)
        self.assertEqual(self.step().status_code, 202)
        self.work.refresh_from_db()
        state = self.work.cursor["inner"]["state"]
        self.assertLessEqual(state["retained_bytes"], 800)
        self.assertLessEqual(len(json.dumps(state, separators=(",", ":")).encode("utf-8")), 800)
        again = self.step()
        self.assertEqual(again.status_code, 202, again.json())
        self.assertIn("response output bytes", again.json()["pending"]["outstanding"])
        self.work.refresh_from_db()
        self.assertEqual(self.work.cursor["inner"]["state"], state)
        self.assertFalse(WikiResponseEvaluation.objects.exists())

    def test_missing_staged_evidence_cannot_publish_a_phantom_record_receipt(self):
        self.setup_response()
        self.queue(self.command())
        with patch("cgs.worlds.wiki_pending_saves.publish_pending_save", side_effect=RuntimeError("publication interrupted")):
            with self.assertRaises(RuntimeError):
                self.finish()
        WikiRuleWorkChunk.objects.filter(work=self.work).update(outputs={"records": [], "contexts": []})
        with self.assertRaisesMessage(ValueError, "validated response evidence is unavailable"):
            self.step()
        self.assertFalse(WikiResponseEvaluation.objects.exists())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.before)
