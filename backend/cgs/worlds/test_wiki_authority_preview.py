from contextlib import contextmanager
from copy import deepcopy
import os
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings

from cgs.api import CgsError
from . import test_wiki as fixtures
from .models import MutationReceipt, WikiRuleWork, WikiWorld
from .test_wiki_authority import AuthorityTests, AUTHORITY_REGISTRY, ref, text
from .test_wiki_expressions import call, literal
from .test_wiki_temporal_authoring import TemporalAuthoringTests
from .wiki_temporal_runtime import retire_runtime_logins
from .wiki_preview_profiles import PREVIEW_RUNTIME_EPOCH


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AuthorityPreviewTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    definition = AuthorityTests.definition
    corpus = AuthorityTests.corpus
    correct_a = AuthorityTests.correct_a
    runtime = TemporalAuthoringTests.runtime

    @contextmanager
    def enabled(self):
        with override_settings(WIKI_SCOPED_AUTHORITY_WRITES=True, WIKI_AUTHORITY_RUNTIME_EPOCH=PREVIEW_RUNTIME_EPOCH), patch.dict(os.environ, {
                "CGS_SCOPED_AUTHORITY_WRITES": "1", "CGS_AUTHORITY_RUNTIME_EPOCH": PREVIEW_RUNTIME_EPOCH}):
            yield

    def test_default_off_and_live_old_login_block_new_authority_without_partial_canon(self):
        source = self.entry("Law account", "source")
        issuer = self.entry("Issuing party", "group")
        site = self.entry("Scope")
        definition = {"family": str(uuid4()), "entry": site, "purpose": "compliance", "roles": {"subject": "person"},
            "registry": AUTHORITY_REGISTRY, "source": [{"id": source, "kind": "source"}], "result_domain": "compliance",
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": call("O14.governed", literal("boolean", value=True), issuer=ref("group", issuer),
                jurisdiction=ref("place", site), operation=text("entry"))}
        command = {"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"}
        before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
        with override_settings(WIKI_SCOPED_AUTHORITY_WRITES=False):
            response = self.post(command)
        self.assertEqual(response.status_code, 503, response.json())
        self.assertEqual(response.json()["code"], "AUTHORITY_AUTHORING_UNAVAILABLE")
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
        with self.runtime() as (admin, previous, retired), self.enabled():
            response = self.post(command)
            self.assertEqual((response.status_code, response.json()["code"]), (503, "AUTHORITY_RUNTIME_NOT_FENCED"))
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply(command)
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before[0] + 1)

    def test_unknown_authority_provider_preserves_cursor_and_old_operational_work_stays_unversioned(self):
        from .wiki_preview_work import _execution_provider
        self.entry("Work context")
        cursor = {"checks": 3, "temporal": {"version": 1, "opaque_future": {"preserve": "exact"}}}
        work = WikiRuleWork.objects.create(wiki_id=self.world, principal=self.owner, kind="preview_rule", source_edit=self.edit, expected_edit=self.edit,
            payload={"authority_scope": True, "provider_profile": "unknown-authority-provider",
                "request": {"purpose": "compliance"}}, cursor=cursor)
        with self.assertRaises(CgsError) as caught:
            _execution_provider(work)
        self.assertEqual(caught.exception.envelope["code"], "PREVIEW_PROVIDER_UNAVAILABLE")
        work.refresh_from_db()
        self.assertEqual(work.cursor, cursor)
        work.payload["provider_profile"] = "cgs.author-scoped-authority.v1"
        work.save(update_fields=["payload"])
        with self.assertRaises(CgsError):
            _execution_provider(work)
        work.refresh_from_db()
        self.assertEqual(work.cursor, cursor)
        from .wiki_preview_work import resume_preview, preview_status
        self.assertFalse(preview_status(self.world, self.owner.pk, work.pk)["continuation_available"])
        with self.assertRaises(CgsError):
            resume_preview(self.world, self.owner.pk, work.pk)
        work.refresh_from_db()
        self.assertEqual((work.state, work.cursor), ("pending", cursor))
        legacy = WikiRuleWork.objects.create(wiki_id=self.world, principal=self.owner, kind="preview_rule", source_edit=self.edit, expected_edit=self.edit,
            payload={"request": {"purpose": "compliance"}}, cursor=deepcopy(cursor))
        self.assertIsNone(_execution_provider(legacy, adopt=True))
        legacy.refresh_from_db()
        self.assertEqual(legacy.cursor, cursor)
        self.assertNotIn("provider_profile", legacy.payload)

    def test_future_authority_capture_reader_is_preserved_before_a_parent_claim(self):
        from .wiki_preview_work import preview_status, resume_preview, _execution_provider
        self.entry("Retained authority work")
        headers = (
            {"kind": "canonical_authority_question_snapshot", "version": 999, "profile": "future-reader", "opaque": ["preserve"]},
            {"kind": "canonical_authority_question_snapshot", "version": 5, "profile": "cgs.explicit-enactment-authority.v1"},
            {"kind": "canonical_authority_question_snapshot", "version": 5, "profile": "cgs.explicit-enactment-authority.v1", "temporal": 0},
        )
        headers += tuple({"kind": "canonical_authority_question_snapshot", "version": 6, "profile": "cgs.selected-enactment-authority.v1", **extra} for extra in ({}, {"temporal": 0}))
        for part, header in ((part, header) for part in ("inventory", "capture") for header in headers):
            cursor = {"checks": 3, "temporal": {"version": 1, part: deepcopy(header)}}
            work = WikiRuleWork.objects.create(wiki_id=self.world, principal=self.owner, kind="preview_rule", source_edit=self.edit, expected_edit=self.edit,
                payload={"authority_scope": True, "preview_key": str(uuid4()), "provider_profile": "cgs.author-scoped-authority.v1",
                    "request": {"purpose": "compliance"}}, cursor=deepcopy(cursor))
            self.assertFalse(preview_status(self.world, self.owner.pk, work.pk)["continuation_available"])
            with self.assertRaises(CgsError):
                _execution_provider(work)
            with self.assertRaises(CgsError):
                resume_preview(self.world, self.owner.pk, work.pk)
            work.refresh_from_db()
            self.assertEqual((work.state, work.cursor, work.process_attempts.count()), ("pending", cursor, 0))
            recovered = self.browser.get(self.path + "/authority-preview-keys/" + work.payload["preview_key"] + "/evidence")
            self.assertEqual(recovered.status_code, 202, recovered.content)
            self.assertEqual((recovered.json()["id"], recovered.json()["continuation_available"]), (str(work.pk), False))
            work.refresh_from_db()
            self.assertEqual((work.state, work.cursor, work.process_attempts.count()), ("pending", cursor, 0))

    def test_real_authority_preview_pins_provider_and_reopens_without_canon_or_recomputation(self):
        from .test_wiki_preview_work import PreviewWorkTests
        with self.runtime() as (admin, previous, retired), self.enabled():
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.correct_a()
            self.inline_preview_adapter.stop()
            request = {"kind": "preview", "version": 1, "purpose": "compliance", "overlay": [],
                "subject": {"id": self.holder, "kind": "person"}, "bindings": {"subject": {"id": self.holder, "kind": "person"}},
                "definition": {"kind": "saved", "revision": self.rule},
                "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                    "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 7}]}}}
            before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
            response = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
            self.assertIn(response.status_code, (200, 202), response.json())
            work = WikiRuleWork.objects.get(wiki_id=self.world, kind="preview_rule")
            self.assertEqual(work.payload.get("provider_profile"), "cgs.author-scoped-authority.v1")
            self.assertIs(work.payload.get("authority_scope"), True)
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            work.refresh_from_db()
            self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
            self.assertIn("capture", work.cursor["temporal"])
            self.assertIsNone(work.original_receipt_id)
            self.assertTrue(work.process_attempts.filter(return_code=0).exists())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
            attempts = work.process_attempts.count()
            self.entry("Later private edit")
            reopened = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview", {"historical": "true"})
            self.assertEqual(reopened.status_code, 200, reopened.json())
            self.assertEqual(reopened.json(), result)
            self.assertEqual(work.process_attempts.count(), attempts)
            evidence_url = self.path + "/rule-work/" + str(work.pk) + "/authority-evidence"
            stale = self.browser.get(evidence_url)
            self.assertEqual(stale.status_code, 409, stale.content)
            with patch("cgs.worlds.wiki_authority.authority_result", side_effect=AssertionError("A saved evidence read must not compute")):
                evidence = self.browser.get(evidence_url, {"historical": "true", "section": "revisions", "limit": 1})
            self.assertEqual(evidence.status_code, 200, evidence.content)
            packet = evidence.json()
            self.assertEqual(packet["source_edit"], work.source_edit)
            self.assertEqual(packet["result"], result)
            self.assertEqual(packet["total"], len(work.cursor["temporal"]["capture"]["revisions"]))
            self.assertEqual(packet["items"], work.cursor["temporal"]["capture"]["revisions"][:1])
            self.assertEqual(packet["question"]["bindings"], work.cursor["temporal"]["capture"]["bindings"])
            by_key = self.browser.get(self.path + "/authority-preview-keys/" + work.payload["preview_key"] + "/evidence",
                {"historical": "true", "section": "revisions", "limit": 1})
            self.assertEqual(by_key.status_code, 200, by_key.content)
            self.assertEqual(by_key.json(), packet)
            self.assertEqual(packet["next_offset"], 1)
            cases = self.browser.get(evidence_url, {"historical": "true", "section": "cases"})
            self.assertEqual(cases.status_code, 200, cases.content)
            self.assertEqual(cases.json()["items"][0]["details"]["result"], result)
            self.assertIn("graph", cases.json()["items"][0]["details"]["precedence"])
            refused = self.browser.get(evidence_url, {"historical": "true", "view_as": self.holder})
            self.assertEqual(refused.status_code, 400, refused.content)
            missing = self.browser.get(self.path + "/rule-work/" + str(uuid4()) + "/authority-evidence")
            self.assertEqual(missing.status_code, 404, missing.content)
            from .models import WorldAccess
            from .tests import provision
            reader = provision("authority-evidence-reader")
            WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", capabilities=[], enabled=True)
            other, unused = self.sign_in(reader)
            self.assertEqual(other.get(evidence_url, {"historical": "true"}).status_code, 404)
            self.assertEqual(other.get(self.path + "/authority-preview-keys/" + work.payload["preview_key"] + "/evidence", {"historical": "true"}).status_code, 404)
            self.assertEqual(other.get(self.path + "/rule-work/" + str(uuid4()) + "/authority-evidence").status_code, 404)
            frozen = deepcopy(work.cursor)
            work.cursor["temporal"]["capture"]["version"] = 999
            work.save(update_fields=["cursor"])
            future = self.browser.get(evidence_url, {"historical": "true"})
            self.assertEqual(future.status_code, 426, future.content)
            work.cursor = frozen
            work.save(update_fields=["cursor"])
            after_reads = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
            self.assertEqual(after_reads, (before[0] + 1, before[1] + 1))
            self.assertEqual(work.process_attempts.count(), attempts)

    def test_real_current_preview_reopens_its_owned_adoption_evidence(self):
        corpus = self.corpus
        def amended_corpus():
            corpus()
            definition = deepcopy(self.waiver_definition)
            definition.update(format_version=3, revision_intent={"kind": "amendment"})
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": self.waiver,
                "definition": definition, "policy": "flag"})
        with patch.object(self, "corpus", side_effect=amended_corpus):
            self.test_real_authority_preview_pins_provider_and_reopens_without_canon_or_recomputation()
        work = WikiRuleWork.objects.get(wiki_id=self.world, kind="preview_rule")
        self.assertEqual(work.cursor["temporal"]["capture"]["version"], 6)

    def test_saved_conditional_cases_keep_the_captured_occurrence_after_name_and_date_correction(self):
        from .test_wiki_preview_work import PreviewWorkTests
        with self.runtime() as (admin, previous, retired), self.enabled():
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.correct_a()
            occurrence = self.apply({"op": "record_event", "name": "Deposit at uncertain time", "date_precision": "bounded",
                "tick": None, "start_tick": 19, "end_tick": 21})
            definition = deepcopy(self.rule_definition)
            definition.update(format_version=3, revision_intent={"kind": "amendment"})
            definition["expression"]["bindings"]["occurrence"] = ref("occurrence", occurrence)
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": self.rule,
                "definition": definition, "policy": "flag"})
            self.inline_preview_adapter.stop()
            request = {"kind": "preview", "version": 1, "purpose": "compliance", "overlay": [],
                "subject": {"id": self.holder, "kind": "person"}, "bindings": {"subject": {"id": self.holder, "kind": "person"}},
                "definition": {"kind": "saved", "revision": revision},
                "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                    "perspective": {"kind": "canon"}, "time": {"kind": "undefined"}}}
            key = str(uuid4())
            before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
            response = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
            self.assertIn(response.status_code, (200, 202), response.content)
            work = WikiRuleWork.objects.get(wiki_id=self.world, kind="preview_rule")
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            self.assertEqual(result["outcome"]["value"]["kind"], "unknown")
            endpoint = self.path + "/authority-preview-keys/" + key + "/evidence"
            captured = self.browser.get(endpoint)
            self.assertEqual(captured.status_code, 200, captured.content)
            packet = captured.json()
            self.assertEqual({row["value"]["value"]["value"] for row in packet["items"]}, {False, True})
            self.assertTrue(any(row["conditions"] for row in packet["items"]))
            self.assertEqual({row["name"] for row in packet["events"] if row["id"] == occurrence}, {"Deposit at uncertain time"})
            self.assertTrue(all(row["details"]["precedence"]["raw_value"] is False for row in packet["items"]))
            attempts = work.process_attempts.count()
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
            self.apply({"op": "edit_event", "event_id": occurrence, "name": "Renamed deposit", "date_precision": "exact", "tick": 19})
            self.assertEqual(self.browser.get(endpoint).status_code, 409)
            reopened = self.browser.get(endpoint, {"historical": "true"})
            self.assertEqual(reopened.status_code, 200, reopened.content)
            self.assertEqual(reopened.json(), packet)
            self.assertEqual(work.process_attempts.count(), attempts)

    def test_interrupted_authority_input_capture_resumes_without_refetching_the_completed_field(self):
        from .wiki_authority import capture_numeric_read, replay_authority_question
        from .wiki_preview_work import preview_result, run_claimed_preview
        from .wiki_work_budget import WorkBudgetExceeded
        from .wiki_work_queue import claim_next_save
        from django.test.utils import CaptureQueriesContext
        with self.runtime() as (admin, previous, retired), self.enabled():
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.correct_a()
            request = {"kind": "preview", "version": 1, "purpose": "compliance", "overlay": [],
                "subject": {"id": self.holder, "kind": "person"}, "bindings": {"subject": {"id": self.holder, "kind": "person"}},
                "definition": {"kind": "saved", "revision": self.rule},
                "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                    "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 7}]}}}
            before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
            calls = []
            def interrupted(*args):
                calls.append(args[3]["id"])
                if len(calls) == 2:
                    raise WorkBudgetExceeded("nodes")
                return capture_numeric_read(*args)
            with patch("cgs.worlds.wiki_authority.capture_numeric_read", side_effect=interrupted):
                response = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json",
                    headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
            self.assertEqual(response.status_code, 202, response.json())
            work = WikiRuleWork.objects.get(wiki_id=self.world, kind="preview_rule")
            first = deepcopy(work.cursor["temporal"]["inventory"]["reads"])
            self.assertEqual(len(first), 1)
            self.assertEqual(work.state, "pending")
            resumed = []
            def remaining(*args):
                resumed.append(args[3]["id"])
                self.assertNotEqual(args[3]["id"], calls[0])
                return capture_numeric_read(*args)
            with patch("cgs.worlds.wiki_authority.capture_numeric_read", side_effect=remaining):
                claim = claim_next_save(work.pk, manual=True)
                self.assertIsNotNone(claim)
                run_claimed_preview(claim)
            work.refresh_from_db()
            self.assertEqual(work.state, "complete")
            self.assertEqual(resumed, calls[1:])
            self.assertEqual(work.cursor["temporal"]["inventory"]["reads"][:1], first)
            result = preview_result(self.world, self.owner.pk, work.pk)
            with CaptureQueriesContext(connection) as queries:
                replayed, dependencies = replay_authority_question(work.cursor["temporal"]["capture"])
            self.assertEqual(len(queries), 0)
            self.assertEqual(replayed, result)
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
