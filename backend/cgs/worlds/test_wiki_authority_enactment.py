"""One beneficiary's enactment must not silently amend another's instrument."""
from copy import deepcopy

from django.test import TransactionTestCase, override_settings

from .models import WikiRuleEvaluation
from .test_wiki_authority import AuthorityTests, call, literal, quantity, ref, text
from .test_wiki_authority_preview import AuthorityPreviewTests


@override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AuthorityEnactmentTests(TransactionTestCase):
    setUp = AuthorityTests.setUp
    sign_in = AuthorityTests.sign_in
    post = AuthorityTests.post
    apply = AuthorityTests.apply
    entry = AuthorityTests.entry
    fact = AuthorityTests.fact
    article = AuthorityTests.article
    definition = AuthorityTests.definition
    corpus = AuthorityTests.corpus
    correct_a = AuthorityTests.correct_a
    check = AuthorityTests.check
    amend = AuthorityTests.amend
    withdraw_waiver = AuthorityTests.withdraw_waiver

    def extended_successor(self):
        prior, successor, other, unused = self.scoped_case()
        successor["expression"]["args"] = [literal("boolean", value=True)]
        successor["expression"]["bindings"]["authority"] = ref("definition_family", self.power_definition["family"])
        successor["effective"]["terms"][1]["tick"] = 30
        return prior, successor, other

    def test_expired_prior_cannot_apply_another_beneficiarys_successor(self):
        prior, successor, other = self.extended_successor()
        enacted = self.amend(prior, successor)
        for tick, expected in ((19, True), (20, False), (21, False)):
            finding = self.check(tick=tick, holder=other)
            self.assertEqual(finding.result["outcome"]["value"], {"kind": "boolean", "value": expected})
        self.assertEqual(self.check(tick=21).result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertTrue(finding.snapshots[0]["precedence"]["enactments"][enacted]["outside_scope"])
        self.assertIn(prior, finding.result["revisions"])
        self.assertTrue(any(row["code"] == "INSTRUMENT_OUTSIDE_EFFECTIVE_TIME" and
            {"kind": "definition_revision", "id": prior} in row["evidence"] for row in finding.result["reasons"]))
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .wiki_authority import replay_authority_question
        with CaptureQueriesContext(connection) as queries:
            replayed = replay_authority_question(finding.snapshots[0])
        self.assertEqual(len(queries), 0)
        self.assertEqual(replayed, (finding.result, finding.dependencies))
        # An explicit withdrawal may name an absent endpoint but cannot revive it.
        self.withdraw_waiver(enacted, successor)
        self.assertEqual(self.check(tick=21, holder=other).result["outcome"]["value"], {"kind": "boolean", "value": False})

    def test_absent_predecessor_retains_rejected_and_uncertain_adoption_branches(self):
        prior, successor, other = self.extended_successor()
        # Explicit universal scope also exercises the selection guard.
        successor["enactment"] = {"kind": "universal_scope"}
        successor["expression"]["bindings"]["issuer"] = ref("group", self.entry("Unempowered enactment office", "group"))
        self.amend(prior, successor)
        self.assertEqual(self.check(tick=21).result["outcome"]["value"], {"kind": "boolean", "value": False})
        # Independent power is now unresolved at issuance and query time.
        power = deepcopy(self.power_definition)
        office = self.entry("Enactment evidence register", "group")
        power["expression"]["args"] = [call("O03.EQ", call("O02", subject=ref("group", office), field=text("status")), text("Authorized"))]
        self.amend(self.power, power)
        from .models import WikiRuleRevision
        current = WikiRuleRevision.objects.filter(family_id=successor["family"]).latest("revision")
        successor["expression"]["bindings"]["issuer"] = ref("group", self.bank)
        self.amend(str(current.pk), successor)
        uncertain = self.check(tick=21)
        self.assertEqual(uncertain.result["outcome"]["value"]["kind"], "unknown")

    def test_preserved_version5_expiry_result_replays_without_rewriting_history(self):
        import json
        from pathlib import Path
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .wiki_authority import replay_authority_question
        saved = json.loads((Path(__file__).parent / "testdata" / "authority_enactment_v5_expiry.json").read_text())
        with CaptureQueriesContext(connection) as queries:
            original = replay_authority_question(saved["capture"])
            corrected = deepcopy(saved["capture"])
            corrected.update(version=6, profile="cgs.selected-enactment-authority.v1")
            current = replay_authority_question(corrected)
        self.assertEqual(len(queries), 0)
        self.assertEqual(original, (saved["result"], saved["dependencies"]))
        self.assertEqual(original[0]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(current[0]["outcome"]["value"], {"kind": "boolean", "value": False})

    def test_older_universal_amendment_cannot_gain_force_after_rejected_adoption(self):
        prior, successor, other = self.extended_successor()
        successor.update(format_version=3)
        successor.pop("enactment")
        successor["expression"]["bindings"]["issuer"] = ref("group", self.entry("Unempowered universal office", "group"))
        self.amend(prior, successor)
        finding = self.check(tick=21)
        self.assertEqual(finding.snapshots[0]["version"], 6)
        self.assertEqual(finding.result["outcome"]["value"], {"kind": "boolean", "value": False})

    def scoped_case(self):
        self.corpus()
        self.correct_a()
        other = self.entry("Tarin", "person")
        self.fact(other, "actual_rating", "5", qualifier_id=self.a)
        self.fact(other, "actual_rating", "5", qualifier_id=self.b)
        universal = deepcopy(self.waiver_definition)
        universal.update(format_version=3, revision_intent={"kind": "amendment"})
        universal["expression"]["args"] = [literal("boolean", value=True)]
        prior = self.amend(self.waiver, universal)
        original = [self.check(), self.check(holder=other)]
        self.assertTrue(all(row.result["outcome"]["value"] == {"kind": "boolean", "value": True} for row in original))
        power = deepcopy(self.power_definition["expression"])
        power["args"] = [call("O03.EQ", {"kind": "role", "name": "subject"}, ref("person", self.holder))]
        unused, scoped_power = self.definition(self.entry("Mira-only issuing grant", "source"), "instrument",
            power, start=6, result_domain="issuing_authority")
        # The old continuing authority stays universal and independently valid.
        self.assertEqual(self.check(holder=other).result["outcome"]["value"], {"kind": "boolean", "value": True})
        successor = deepcopy(universal)
        successor.update(format_version=4, enactment={"kind": "exact_scope", "bindings": {
            "subject": {"kind": "person", "id": self.holder}}})
        successor["effective"]["terms"][0]["tick"] = 6
        successor["expression"]["bindings"]["issued_at"] = quantity("6", "tick")
        successor["expression"]["bindings"]["authority"] = ref("definition_family", scoped_power["family"])
        successor["expression"]["args"] = [literal("boolean", value=False)]
        self.enactment_power = scoped_power
        return prior, successor, other, original

    def test_exact_enactment_scope_cannot_remove_another_beneficiarys_prior_waiver(self):
        prior, successor, other, original = self.scoped_case()
        self.amend(prior, successor)
        current = self.check()
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual((current.snapshots[0]["version"], current.snapshots[0]["profile"]), (6, "cgs.selected-enactment-authority.v1"))
        tarin = self.check(holder=other)
        self.assertEqual(tarin.result["outcome"]["value"], {"kind": "boolean", "value": True})
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .wiki_authority import replay_authority_question
        for row in [*original, current, tarin]:
            saved = WikiRuleEvaluation.objects.get(pk=row.pk)
            with CaptureQueriesContext(connection) as queries:
                result, dependencies = replay_authority_question(saved.snapshots[0])
            self.assertEqual(len(queries), 0)
            self.assertEqual((result, dependencies), (saved.result, saved.dependencies))

    def test_wrong_exact_beneficiary_cannot_borrow_miras_issuing_power(self):
        prior, successor, other, unused = self.scoped_case()
        successor["enactment"]["bindings"]["subject"]["id"] = other
        attempted = self.amend(prior, successor)
        self.assertEqual(self.check().result["outcome"]["value"], {"kind": "boolean", "value": True})
        tarin = self.check(holder=other)
        self.assertEqual(tarin.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIs(tarin.snapshots[0]["precedence"]["enactments"][attempted]["adopted"], False)

    def test_missing_adoption_evidence_changes_only_the_declared_beneficiary(self):
        prior, successor, other, unused = self.scoped_case()
        office = self.entry("Enactment register", "group")
        power = deepcopy(self.enactment_power)
        power["expression"]["args"] = [call("O04", power["expression"]["args"][0],
            call("O03.EQ", call("O02", subject=ref("group", office), field=text("status")), text("Authorized")))]
        from .models import WikiRuleRevision
        current_power = WikiRuleRevision.objects.filter(family_id=power["family"]).latest("revision")
        self.amend(str(current_power.pk), power)
        attempted = self.amend(prior, successor)
        mira = self.check()
        self.assertEqual(mira.result["outcome"]["value"]["kind"], "unknown")
        tarin = self.check(holder=other)
        self.assertEqual(tarin.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertTrue(tarin.snapshots[0]["precedence"]["enactments"][attempted]["outside_scope"])
        self.fact(office, "status", "Authorized")
        self.assertEqual(self.check().result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(self.check(holder=other).result["outcome"]["value"], {"kind": "boolean", "value": True})
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .wiki_authority import replay_authority_question
        for row in (mira, tarin):
            with CaptureQueriesContext(connection) as queries:
                result, dependencies = replay_authority_question(row.snapshots[0])
            self.assertEqual(len(queries), 0)
            self.assertEqual((result, dependencies), (row.result, row.dependencies))

    def test_interleaved_other_beneficiary_does_not_become_miras_predecessor(self):
        prior, successor, other, unused = self.scoped_case()
        mira = self.amend(prior, successor)
        office = self.entry("Unempowered office", "group")
        interleaved = deepcopy(successor)
        interleaved["enactment"]["bindings"]["subject"]["id"] = other
        interleaved["expression"]["bindings"]["issuer"] = ref("group", office)
        interleaved["expression"]["bindings"]["issued_at"] = quantity("7", "tick")
        interleaved["effective"]["terms"][0]["tick"] = 7
        attempted = self.amend(mira, interleaved)
        restored = deepcopy(successor)
        restored["expression"]["args"] = [literal("boolean", value=True)]
        restored["expression"]["bindings"]["issued_at"] = quantity("8", "tick")
        restored["effective"]["terms"][0]["tick"] = 8
        latest = self.amend(attempted, restored)
        current = self.check(tick=8)
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(current.snapshots[0]["precedence"]["enactments"][latest]["predecessor"], mira)
        self.assertEqual(self.check(tick=8, holder=other).result["outcome"]["value"], {"kind": "boolean", "value": True})


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AuthorityEnactmentPreviewTests(TransactionTestCase):
    setUp = AuthorityPreviewTests.setUp
    runtime = AuthorityPreviewTests.runtime
    enabled = AuthorityPreviewTests.enabled
    sign_in = AuthorityTests.sign_in
    post = AuthorityTests.post
    apply = AuthorityTests.apply
    entry = AuthorityTests.entry
    fact = AuthorityTests.fact
    article = AuthorityTests.article
    definition = AuthorityTests.definition
    corpus = AuthorityTests.corpus
    correct_a = AuthorityTests.correct_a
    check = AuthorityTests.check
    amend = AuthorityTests.amend
    scoped_case = AuthorityEnactmentTests.scoped_case

    def test_admin_index_rollback_restores_runtime_and_exact_version6_finding(self):
        import os
        from unittest.mock import patch
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .wiki_temporal_runtime import retire_runtime_logins
        schema_settings = dict(connection.settings_dict)
        with self.runtime() as (admin, previous, retired), self.enabled(), override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True), patch.dict(os.environ, {"CGS_AUTHORITY_ENACTMENT_WRITES": "1"}):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            prior, successor, other, unused = self.scoped_case()
            self.amend(prior, successor)
            finding = self.check()
            saved = deepcopy((finding.result, finding.snapshots, finding.dependencies))
            self.assertEqual(finding.snapshots[0]["version"], 6)
            runtime_settings = dict(connection.settings_dict)
            connection.close()
            connection.settings_dict.update(schema_settings)
            latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
            try:
                MigrationExecutor(connection).migrate([("worlds", "0066_response_temporal_proofs")])
            finally:
                try:
                    MigrationExecutor(connection).migrate(latest)
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime_settings)
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(runtime_settings["USER"])))
            finding.refresh_from_db()
            self.assertEqual((finding.result, finding.snapshots, finding.dependencies), saved)
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, to_regclass('wiki_authority_target')")
                user, index = cursor.fetchone()
                self.assertEqual(user, runtime_settings["USER"])
                self.assertIsNotNone(index)

    def test_real_child_reopens_exact_enactment_and_predecessor_without_new_attempt(self):
        import os
        from unittest.mock import patch
        from uuid import uuid4
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .models import MutationReceipt, WikiRuleWork, WikiWorld
        from .test_wiki_preview_work import PreviewWorkTests
        from .wiki_authority import replay_authority_question
        from .wiki_temporal_runtime import retire_runtime_logins
        with self.runtime() as (admin, previous, retired), self.enabled(), override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True), patch.dict(os.environ, {"CGS_AUTHORITY_ENACTMENT_WRITES": "1"}):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            prior, successor, other, unused = self.scoped_case()
            enacted = self.amend(prior, successor)
            self.inline_preview_adapter.stop()
            request = {"kind": "preview", "version": 1, "purpose": "compliance", "overlay": [],
                "subject": {"id": self.holder, "kind": "person"}, "bindings": {"subject": {"id": self.holder, "kind": "person"}},
                "definition": {"kind": "saved", "revision": self.rule},
                "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                    "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 7}]}}}
            before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
            key = str(uuid4())
            response = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
            self.assertIn(response.status_code, (200, 202), response.content)
            work = WikiRuleWork.objects.get(wiki_id=self.world, kind="preview_rule")
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            work.refresh_from_db()
            captured = work.cursor["temporal"]["capture"]
            self.assertEqual(captured["version"], 6)
            self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})
            self.assertEqual(captured["precedence"]["enactments"][enacted]["predecessor"], prior)
            self.assertEqual(captured["precedence"]["enactments"][enacted]["scope"], successor["enactment"])
            self.assertTrue(work.process_attempts.filter(return_code=0).exists())
            attempts = work.process_attempts.count()
            endpoint = self.path + "/authority-preview-keys/" + key + "/evidence"
            packet = self.browser.get(endpoint)
            self.assertEqual(packet.status_code, 200, packet.content)
            self.assertEqual(packet.json()["profile"], "cgs.selected-enactment-authority.v1")
            self.assertEqual(packet.json()["items"][0]["details"]["precedence"]["enactments"][enacted]["scope"], successor["enactment"])
            with CaptureQueriesContext(connection) as queries:
                replayed, dependencies = replay_authority_question(captured)
            self.assertEqual(len(queries), 0)
            self.assertEqual(replayed, result)
            self.assertEqual(self.browser.get(endpoint).json(), packet.json())
            self.assertEqual(work.process_attempts.count(), attempts)
            self.assertIsNone(work.original_receipt_id)
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
