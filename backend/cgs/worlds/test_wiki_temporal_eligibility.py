from copy import deepcopy
from uuid import UUID, uuid4, uuid5
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki_temporal_grants as fixtures
from .models import MutationReceipt, WikiEntry, WikiLearnedAbility, WikiRuleRevision, WikiRuleWork, WikiRuleWorkChunk, WikiWorld
from .services import digest_json
from .wiki_preview_profiles import AUTHOR_RATING_PROFILE
from .wiki_rule_preview import preview_rating_candidate
from .wiki_work_budget import profile
from .wiki_work_queue import process_profile
from .wiki_rule_reads import evaluate_author_rating_requirements
from .wiki_temporal_eligibility import (LEGACY_AUTHOR_RATING_PROFILE, capture_rating_question,
    replay_rating_expression)
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalEligibilityTests(TransactionTestCase):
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

    def request(self, definition, tick, revision=None):
        subject = {"id": self.holder, "kind": "character"}
        return {"kind": "preview", "version": 1, "purpose": definition["purpose"], "subject": subject,
            "bindings": {"holder": subject}, "overlay": [],
            "definition": {"kind": "saved", "revision": revision} if revision else {"kind": "candidate", "definition": definition},
            "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit, "perspective": {"kind": "canon"},
                "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}}}

    def evaluate(self, definition, tick, **options):
        return evaluate_author_rating_requirements(self.world, self.owner.pk, self.holder, tick, definition["expression"],
            expected_edit=self.edit, ability_id=self.ability, definition=definition, **options)

    def corrected(self):
        self.corpus()
        self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
            "tick": 2, "start_tick": None, "end_tick": None})
        return self.definition("acquisition")

    def legacy_work(self, definition, *, complete=True, cursor=None):
        request = self.request(definition, 7)
        digest = digest_json(request)
        key = str(uuid5(UUID(self.world), f"{self.owner.pk}:preview_rule:{digest}"))
        work = WikiRuleWork.objects.create(wiki_id=self.world, principal_id=self.owner.pk, kind="preview_rule",
            source_edit=self.edit, expected_edit=self.edit, state="complete" if complete else "pending", cursor=cursor or {},
            processed=(cursor or {}).get("checks", 0),
            payload={"request": request, "preview_key": key, "preview_digest": digest,
                "profile": profile(worker=True), "process_profile": process_profile()})
        original = None
        if complete:
            original = preview_rating_candidate(self.world, self.owner.pk, request, author_rating_profile=LEGACY_AUTHOR_RATING_PROFILE)
            WikiRuleWorkChunk.objects.create(work=work, position=0, outputs=original)
        return work, key, request, original

    def http_preview(self, request, key=None):
        headers = {"X-CSRFToken": self.token}
        if key is not None:
            headers["Idempotency-Key"] = key
        return self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json", headers=headers)

    def test_default_provider_generation_is_fresh_while_explicit_replay_and_historical_read_keep_the_old_artifact(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            definition = self.corrected()
            old, key, request, original = self.legacy_work(definition)
            self.assertFalse(original["outcome"]["value"]["value"])
            first, repeated = self.http_preview(request), self.http_preview(request)
            self.assertEqual((first.status_code, repeated.status_code), (200, 200))
            self.assertTrue(first.json()["outcome"]["value"]["value"])
            self.assertEqual(first.json(), repeated.json())
            self.assertEqual(WikiRuleWork.objects.filter(kind="preview_rule").count(), 2)
            current = WikiRuleWork.objects.exclude(pk=old.pk).get(kind="preview_rule")
            self.assertEqual(current.payload["provider_profile"], AUTHOR_RATING_PROFILE)
            self.assertEqual(self.http_preview(request, key).json(), original)
            path = self.path + "/rule-work/" + str(old.pk)
            self.assertEqual(self.browser.get(path).json()["state"], "historical")
            self.assertEqual(self.browser.get(path + "/preview").json()["code"], "PREVIEW_PROVIDER_CHANGED")
            historical = self.browser.get(path + "/preview", {"historical": "true"})
            self.assertEqual((historical.status_code, historical.json()), (200, original))
            self.assertEqual(WikiRuleWorkChunk.objects.get(work=old, position=0).outputs, original)
            old.refresh_from_db()
            self.assertNotIn("provider_profile", old.payload)
            changed = deepcopy(request)
            changed["frame"]["time"]["terms"][0]["tick"] = 8
            self.assertEqual(self.http_preview(changed, key).json()["code"], "KEY_REUSED")

    def test_unpinned_legacy_pending_task_uses_its_numeric_compatible_executor_and_new_work_uses_shared_history(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            definition = self.corrected()
            old, key, request, _ = self.legacy_work(definition, complete=False, cursor={"checks": 3})
            self.inline_preview_adapter.stop()
            replay = self.http_preview(request, key)
            self.assertEqual(replay.status_code, 200, replay.json())
            self.assertFalse(replay.json()["outcome"]["value"]["value"])
            old.refresh_from_db()
            self.assertEqual(old.payload["provider_profile"], LEGACY_AUTHOR_RATING_PROFILE)
            self.assertEqual(old.payload["legacy_provider_adoption"], 1)
            self.assertEqual(old.state, "complete")
            self.assertGreaterEqual(old.processed, 3)
            fresh = self.http_preview(request)
            self.assertEqual(fresh.status_code, 200, fresh.json())
            self.assertTrue(fresh.json()["outcome"]["value"]["value"])
            self.assertEqual(WikiRuleWork.objects.filter(kind="preview_rule").count(), 2)

    def test_unestablished_temporal_prefix_is_retained_without_running_the_corrected_provider_under_its_old_id(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            definition = self.corrected()
            cursor = {"checks": 4, "temporal": {"version": 1, "input": "unestablished-provider", "retained": [1, 2]}}
            old, key, request, _ = self.legacy_work(definition, complete=False, cursor=cursor)
            result = self.http_preview(request, key)
            self.assertEqual((result.status_code, result.json()["code"]), (409, "PREVIEW_PROVIDER_UNAVAILABLE"))
            old.refresh_from_db()
            self.assertEqual((old.state, old.cursor, old.lease_generation), ("pending", cursor, 0))
            self.assertFalse(WikiRuleWorkChunk.objects.filter(work=old).exists())
            status = self.browser.get(self.path + "/rule-work/" + str(old.pk)).json()
            self.assertFalse(status["continuation_available"])
            self.assertIn("compatible reader", " ".join(status["outstanding"]))
            self.assertTrue(self.http_preview(request).json()["outcome"]["value"]["value"])
            old.refresh_from_db()
            self.assertEqual(old.cursor, cursor)

    def test_provider_change_after_computation_cannot_finalize_a_result(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            definition = self.corrected()
            request = self.request(definition, 7)
            before = self.edit, MutationReceipt.objects.count()
            def drift(*args, **kwargs):
                result = preview_rating_candidate(*args, **kwargs)
                work = WikiRuleWork.objects.get(kind="preview_rule")
                work.payload["provider_profile"] = LEGACY_AUTHOR_RATING_PROFILE
                work.save(update_fields=["payload"])
                return result
            with patch("cgs.worlds.wiki_rule_preview.preview_rating_candidate", side_effect=drift):
                response = self.http_preview(request)
            self.assertEqual((response.status_code, response.json()["code"]), (409, "PREVIEW_PROVIDER_CHANGED"))
            self.assertFalse(WikiRuleWorkChunk.objects.filter(work__kind="preview_rule").exists())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)

    def test_durable_input_prefix_resumes_only_missing_fields_and_completes_in_a_new_real_child(self):
        from .wiki_temporal_inventory import read_author_inherited_temporal_slot
        from .wiki_temporal_work import TemporalContinuation, continuing_temporal
        from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, work_budget

        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            other = self.entry("Ward control", "trait")
            self.apply({"op": "record_fact", "entry_id": self.holder, "field": "actual_rating", "qualifier_id": other,
                "value": "10", "from_tick": 0})
            definition = self.definition("acquisition", [self.trait, other], "O05")
            request, key = self.request(definition, 7), str(uuid4())
            before = self.edit, MutationReceipt.objects.count(), WikiLearnedAbility.objects.count()
            calls = []
            def interrupted(*args, **kwargs):
                calls.append(kwargs["qualifier_id"])
                if len(calls) == 2:
                    raise WorkBudgetExceeded("nodes")
                return read_author_inherited_temporal_slot(*args, **kwargs)
            with patch("cgs.worlds.wiki_temporal_eligibility.read_author_inherited_temporal_slot", side_effect=interrupted):
                response = self.http_preview(request, key)
            self.assertEqual(response.status_code, 202, response.json())
            work = WikiRuleWork.objects.get(kind="preview_rule")
            retained = deepcopy(work.cursor)
            prefix = retained["temporal"]["question_inputs"]
            self.assertEqual(len(prefix["reads"]), 1)
            with self.assertRaisesRegex(ValueError, "prefix is not a complete"):
                replay_rating_expression(prefix)
            for _ in range(2):
                polled = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
                self.assertEqual(polled.status_code, 202, polled.json())
            work.refresh_from_db()
            self.assertEqual(work.cursor, retained)
            budget = WorkBudget(profile(worker=True))
            cache = TemporalContinuation(retained["temporal"], budget)
            resumed = []
            def read_remaining(*args, **kwargs):
                resumed.append(kwargs["qualifier_id"])
                return read_author_inherited_temporal_slot(*args, **kwargs)
            with work_budget(budget), continuing_temporal(cache), patch(
                    "cgs.worlds.wiki_temporal_eligibility.read_author_inherited_temporal_slot", side_effect=read_remaining):
                self.assertEqual(self.evaluate(definition, 7).status, "passed")
            self.assertEqual(resumed, calls[1:])
            self.inline_preview_adapter.stop()
            completed = self.http_preview(request, key)
            self.assertEqual(completed.status_code, 200, completed.json())
            self.assertTrue(completed.json()["outcome"]["value"]["value"])
            work.refresh_from_db()
            capture = work.cursor["temporal"]["capture"]
            self.assertEqual(capture["reads"][0], prefix["reads"][0])
            self.assertNotIn("question_inputs", work.cursor["temporal"])
            attempt = work.process_attempts.order_by("generation").last()
            self.assertEqual(attempt.return_code, 0)
            self.assertEqual(attempt.profile["memory_bytes"], 536870912)
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(),
                WikiLearnedAbility.objects.count()), before)

    def test_real_http_saved_and_candidate_previews_agree_with_the_captured_grant_without_creating_another(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 2, "start_tick": None, "end_tick": None})
            definition = self.definition("acquisition")
            grant = self.grant(definition, 7)
            revision = str(WikiRuleRevision.objects.get(family_id=definition["family"]).pk)
            self.assertEqual(grant.evaluations.order_by("-source_edit").first().status, "passed")
            self.inline_preview_adapter.stop()
            before = self.edit, MutationReceipt.objects.count(), WikiLearnedAbility.objects.count()
            for selected in (revision, None):
                response = self.browser.post(self.path + "/evaluations/preview", self.request(definition, 7, selected),
                    content_type="application/json", headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
                self.assertEqual(response.status_code, 200, response.json())
                result = response.json()
                self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
                check = next(row for row in result["reasons"] if row["code"] == "MINIMUM_MET")
                self.assertEqual(check["actual"]["decimal"], "10")
                self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(),
                    WikiLearnedAbility.objects.count()), before)
            for work in WikiRuleWork.objects.filter(kind="preview_rule"):
                self.assertEqual(work.cursor["temporal"]["capture"]["kind"], "canonical_rating_expression_question")
                self.assertNotIn("grant", work.cursor["temporal"]["capture"])
            legacy = self.evaluate(definition, 7, provider_profile=LEGACY_AUTHOR_RATING_PROFILE)
            self.assertEqual((legacy.status, str(legacy.checks[0].actual)), ("failed", "5"))

    def test_bounded_answers_and_varying_actuals_keep_their_independent_conclusions_and_replay(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            definition = self.definition("acquisition")
            self.assertEqual(self.evaluate(definition, 7).status, "unresolved")
            self.assertEqual(self.evaluate(definition, 8).status, "passed")
            enough = deepcopy(definition)
            enough["expression"]["args"][0]["args"][1]["value"]["decimal"] = "5"
            result = self.evaluate(enough, 7)
            self.assertEqual((result.status, result.checks[0].status, result.checks[0].actual), ("passed", "passed", None))
            holder = WikiEntry.objects.get(pk=self.holder)
            snapshot = capture_rating_question(holder, self.owner.pk, self.edit, 7, enough["expression"], None, definition=enough)
            original, captured = replay_rating_expression(snapshot)
            saved = deepcopy(captured)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Training completion", "date_precision": "exact",
                "tick": 9, "start_tick": None, "end_tick": None})
            reopened, recaptured = replay_rating_expression(saved)
            self.assertEqual(reopened, original)
            self.assertEqual(recaptured, saved)

    def test_either_rating_is_jointly_proven_only_when_the_exchange_shares_one_occurrence(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            for shared in (True, False):
                self.corpus()
                other = self.entry("Ward control", "trait")
                prior = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "actual_rating", "qualifier_id": other,
                    "value": "10", "from_tick": 0})
                occurrence = self.opening if shared else self.apply({"op": "record_event", "name": "Separate loss",
                    "date_precision": "bounded", "tick": None, "start_tick": 4, "end_tick": 8})
                self.apply({**self.basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": occurrence,
                    "entry_id": self.holder, "field": "actual_rating", "qualifier_id": other, "value": "5",
                    "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
                self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.holder, "field": "actual_rating",
                    "qualifier_id": other, "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                    "from": {"kind": "event", "event_id": occurrence}, "through": {"kind": "tick", "tick": 10}})
                result = self.evaluate(self.definition("acquisition", [self.trait, other], "O05"), 7)
                self.assertEqual(result.status, "passed" if shared else "unresolved")
                self.assertTrue(all(check.actual is None for check in result.checks))
                self.assertEqual(WikiLearnedAbility.objects.count(), 0)
