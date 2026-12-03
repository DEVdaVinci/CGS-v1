"""Independent authority knowledge starts with an explicit reviewed lesson."""
from copy import deepcopy

from django.test import TransactionTestCase, override_settings

from . import test_wiki_authority_grants as grant_fixtures
from .models import WikiArtifactObservation, WikiAssertion, WikiRuleRevision


@override_settings(WIKI_AUTHORITY_KNOWLEDGE_WRITES=True,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ActorAuthorityTests(TransactionTestCase):
    setUp = grant_fixtures.AuthorityGrantTests.setUp
    sign_in = grant_fixtures.AuthorityGrantTests.sign_in
    post = grant_fixtures.AuthorityGrantTests.post
    apply = grant_fixtures.AuthorityGrantTests.apply
    entry = grant_fixtures.AuthorityGrantTests.entry
    fact = grant_fixtures.AuthorityGrantTests.fact
    article = grant_fixtures.AuthorityGrantTests.article
    definition = grant_fixtures.AuthorityGrantTests.definition
    corpus = grant_fixtures.AuthorityGrantTests.corpus
    correct_a = grant_fixtures.AuthorityGrantTests.correct_a
    amend = grant_fixtures.AuthorityGrantTests.amend
    qualification_corpus = grant_fixtures.AuthorityGrantTests.qualification_corpus

    def disclosure(self, revision):
        reply = self.browser.post(self.path + "/artifact-disclosures", {"kind": "authority_definition", "revision": revision},
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(reply.status_code, 200, reply.json())
        return reply.json()

    def teach(self, revision, *, learned=8):
        review = self.disclosure(revision)
        return self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": "authority_definition", "source_id": revision, "learned_at": learned,
            "disclosure_digest": review["digest"]})

    def actor_request(self, lesson, learned=8):
        from .wiki_authority_knowledge import ACTOR_AUTHORITY_PROFILE
        return {"kind": "actor_preview", "version": 2, "actor": self.holder, "definition_observation": lesson,
            "learned_by": learned, "tick": 7, "bindings": {"holder": {"kind": "character", "id": self.holder}},
            "_actor_profile": ACTOR_AUTHORITY_PROFILE, "_authority_source_edit": self.edit}

    def test_independent_question_is_private_until_facts_and_instruments_are_taught(self):
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        unused, question, power, power_definition, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        lesson = self.teach(question)
        unknown = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(unknown["computation"], "complete")
        self.assertEqual(unknown["outcome"]["value"]["kind"], "unknown")
        hidden = deepcopy(power_definition)
        hidden["expression"]["args"] = [literal("boolean", value=False)]
        private_revision = self.amend(power, hidden)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        for identity in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 9})
        root_lesson, waiver_lesson = self.teach(power, learned=9), self.teach(waiver, learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        permitted = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"]
        self.assertEqual(permitted["computation"], "complete", permitted)
        self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": True})
        for identity in (root_lesson, waiver_lesson):
            self.assertIn({"kind": "artifact_observation", "id": identity}, permitted["visible_dependencies"])
        self.assertNotIn("source_edit", str(permitted))
        self.assertNotIn(private_revision, str(permitted))
        self.assertNotIn(self.source, str(permitted))
        self.amend(private_revision, power_definition)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"], permitted)

    def test_instrument_lesson_cannot_be_selected_as_an_independent_question(self):
        from .wiki_actor_preview import evaluate_actor
        unused, unused, power, unused, unused = self.qualification_corpus(retention=False)
        lesson = self.teach(power)
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(result["computation"], "unsupported", result)
        self.assertIsNone(result["outcome"])
        # Already captured .1 work retains its exact executor, even for this
        # previously accepted input. New checks use .2; no saved work is rewritten.
        old_request = self.actor_request(lesson)
        old_request["_actor_profile"] = "actor-authority-v2.1"
        legacy = evaluate_actor(self.world, self.owner.pk, old_request)["public"]
        self.assertEqual(legacy["computation"], "complete")
        self.assertEqual(legacy["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, old_request)["public"], legacy)

    def test_unused_older_question_timing_does_not_change_the_selected_question(self):
        from .wiki_actor_preview import evaluate_actor
        unused,original,power,unused,waiver=self.qualification_corpus(retention=False)
        self.correct_a()
        opening=self.apply({'op':'record_event','name':'Unused historical Opening','date_precision':'exact','tick':4,'changes':[]})
        numeric=deepcopy(WikiRuleRevision.objects.get(pk=original).definition)
        old=deepcopy(numeric)
        old['effective']['terms'].append({'kind':'relative','event':opening,'order':'before'})
        historical=self.amend(original,old)
        selected=self.amend(historical,numeric)
        lesson=self.teach(selected,learned=9)
        for revision in (original,historical,power,waiver):
            self.teach(revision,learned=9)
        for identity in (self.a,self.b):
            fact=WikiAssertion.objects.get(entry_id=self.holder,field='actual_rating',qualifier_id=identity)
            self.apply({'op':'record_observation','observer_id':self.holder,'source_kind':'assertion','source_id':str(fact.pk),'about_tick':7,'learned_at':9})
        before=evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson,9))['public']
        self.assertEqual(before['outcome']['value'],{'kind':'boolean','value':True},before)
        for tick in (4,9):
            self.apply({'op':'record_event_report','event_id':opening,'observer_id':self.holder,'title':'Irrelevant report '+str(tick),'learned_at':9,'reported_tick':tick})
        after=evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson,9))['public']
        self.assertEqual(after,before)
        legacy_request=self.actor_request(lesson,9)
        legacy_request['_actor_profile']='actor-authority-v2.2'
        legacy=evaluate_actor(self.world,self.owner.pk,legacy_request)['public']
        self.assertEqual(legacy['outcome']['value']['kind'],'unknown')
        self.assertEqual(legacy['outcome']['value']['reason'],'Conflicting temporal evidence.')

    def test_reviewed_authority_lesson_keeps_exact_lineage_and_private_audit(self):
        unused, question, power, definition, waiver = self.qualification_corpus(retention=False)
        review = self.disclosure(power)
        row = WikiRuleRevision.objects.get(pk=power)
        self.assertEqual(review["disclosure"]["definition"], row.definition)
        self.assertEqual(review["disclosure"]["lineage"], {"revision": row.revision,
            "supersedes": str(row.supersedes_id) if row.supersedes_id else None})
        command = {"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": "authority_definition", "source_id": power, "learned_at": 8}
        self.assertEqual(self.post(command).status_code, 400)
        lesson = self.apply({**command, "disclosure_digest": review["digest"]})
        captured = WikiArtifactObservation.objects.get(pk=lesson)
        self.assertEqual(captured.format_version, 5)
        self.assertEqual(captured.snapshot["profile"], "cgs.captured-authority-definition-lesson.v1")
        from .wiki_artifact_knowledge import public_artifact
        public = public_artifact(captured)
        self.assertNotIn("_audit", public)
        self.assertNotIn("source_edit", str(public))
        before = deepcopy(captured.snapshot)
        amended = deepcopy(definition)
        amended["effective"]["terms"][0]["tick"] = 1
        self.amend(power, amended)
        captured.refresh_from_db()
        self.assertEqual(captured.snapshot, before)

    def test_real_actor_child_keeps_private_head_out_of_public_results_and_reopens_exactly(self):
        from uuid import uuid4
        from .models import MutationReceipt, WikiRuleWork, WikiWorld
        from .test_wiki_authority import literal
        from .test_wiki_preview_work import PreviewWorkTests
        unused, question, power, definition, waiver = self.qualification_corpus(retention=False)
        lesson = self.teach(question)
        self.inline_preview_adapter.stop()
        works = []
        def preview(learned=8):
            request = {key: value for key, value in self.actor_request(lesson, learned).items() if not key.startswith("_")}
            before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
            key = str(uuid4())
            response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
            self.assertIn(response.status_code, (200, 202), response.json())
            work = WikiRuleWork.objects.filter(wiki_id=self.world, payload__preview_key=key).get()
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            work.refresh_from_db()
            works.append(work)
            self.assertTrue(work.process_attempts.filter(return_code=0).exists())
            stored = work.chunks.get(position=0).outputs
            self.assertEqual(stored["capture"]["authority"]["frame"]["source_edit"], work.source_edit)
            self.assertNotIn("source_edit", str(result))
            self.assertIsNone(work.original_receipt_id)
            attempts = work.process_attempts.count()
            reopened = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
            self.assertEqual(reopened.status_code, 200, reopened.json())
            self.assertEqual(reopened.json(), result)
            self.assertEqual(work.process_attempts.count(), attempts)
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
            return result
        first = preview()
        self.assertEqual(first["computation"], "complete")
        self.assertEqual(first["outcome"]["value"]["kind"], "unknown")
        changed = deepcopy(definition)
        changed["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(power, changed)
        self.assertEqual(preview(), first)
        self.correct_a()
        for identity in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 9})
        self.teach(power, learned=9)
        self.teach(waiver, learned=9)
        self.assertEqual(preview(), first)
        permitted = preview(9)
        self.assertEqual(permitted["computation"], "complete", permitted)
        self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(self.browser.get(self.path + "/rule-work/" + str(works[0].pk) + "/preview").json(), first)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def missing_predecessor_case(self, *, ratings=("5", "5"), unwaivable=False, outside=False):
        from .test_wiki_authority import literal, quantity
        unused, question, power, definition, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        if unwaivable or outside:
            changed = deepcopy(WikiRuleRevision.objects.get(pk=question).definition)
            if unwaivable:
                changed["expression"]["args"][0]["args"][0]["bindings"]["when_waived"] = literal("boolean", value=False)
            if outside:
                changed["effective"]["terms"][0]["tick"] = 8
            question = self.amend(question, changed)
        successor = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        successor.update(format_version=4, revision_intent={"kind": "amendment"},
            enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        successor["effective"]["terms"][0]["tick"] = 6
        successor["expression"]["bindings"]["issued_at"] = quantity("6", "tick")
        successor["expression"]["args"] = [literal("boolean", value=False)]
        amended = self.amend(waiver, successor)
        lesson = self.teach(question)
        self.teach(power)
        self.teach(amended)
        for identity, value in zip((self.a, self.b), ratings):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            if fact.value != value:
                self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": value, "citation_id": self.source})
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 8})
        return lesson, waiver, amended

    def test_missing_taught_predecessor_keeps_adoption_unresolved(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, waiver, amended = self.missing_predecessor_case()
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(result["computation"], "complete", result)
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_learning_the_predecessor_resolves_only_the_later_knowledge_question(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, waiver, amended = self.missing_predecessor_case()
        unknown = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        corrected = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        corrected.update(format_version=4, revision_intent={"kind": "correction", "corrects": waiver},
            enactment={"kind": "universal_scope"})
        corrected["effective"]["terms"][1]["tick"] = 22
        self.amend(amended, corrected)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        self.teach(waiver, learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        known = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"]
        self.assertEqual(known["computation"], "complete", known)
        self.assertEqual(known["outcome"]["value"], {"kind": "boolean", "value": False})

    def test_one_missing_waiver_cannot_repair_two_failed_requirements(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused, unused = self.missing_predecessor_case(ratings=("0", "5"))
        resolved = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))
        self.assertEqual(resolved["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(len(resolved["capture"]["authority"]["alternatives"]), 3)

    def test_successors_target_does_not_constrain_its_untaught_predecessor(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused, unused = self.missing_predecessor_case(ratings=("0", "10"))
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(result["computation"], "complete", result)
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")

    def test_independently_decisive_failure_survives_one_unknown_waiver(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused, unused = self.missing_predecessor_case(ratings=("0", "10"), unwaivable=True)
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(result["computation"], "complete", result)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})

    def test_selected_question_outside_its_period_does_not_need_modifier_lineage(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused, unused = self.missing_predecessor_case(outside=True)
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual((result["computation"], result["applicability"], result["outcome"]), ("complete", "outside", None))

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def relative_authority_case(self):
        from uuid import uuid4
        from .test_wiki_authority import literal, quantity, ref
        unused, question, original_power, power_definition, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        opening = self.apply({"op": "record_event", "name": "Opening", "date_precision": "exact", "tick": 4, "changes": []})
        relative = deepcopy(power_definition)
        relative.update(family=str(uuid4()), entry=self.entry("Power after Opening", "source"))
        relative["effective"]["terms"].append({"kind": "relative", "event": opening, "order": "after"})
        relative_power = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": relative, "policy": "flag"})
        inactive = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        inactive.update(format_version=3, revision_intent={"kind": "amendment"})
        inactive["expression"]["args"] = [literal("boolean", value=False)]
        prior = self.amend(waiver, inactive)
        successor = deepcopy(inactive)
        successor.update(format_version=4, enactment={"kind": "exact_scope", "bindings": {
            "holder": {"kind": "character", "id": self.holder}}})
        successor["expression"]["args"] = [literal("boolean", value=True)]
        successor["expression"]["bindings"]["authority"] = ref("definition_family", relative["family"])
        successor["expression"]["bindings"]["issued_at"] = quantity("5", "tick")
        successor["effective"]["terms"][0]["tick"] = 6
        current = self.amend(prior, successor)
        lesson = self.teach(question)
        for revision in (original_power, relative_power, waiver, prior, current):
            self.teach(revision)
        for identity in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 8})
        return lesson, opening

    def test_relative_authority_uses_reported_time_without_canonical_date_fallback(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, opening = self.relative_authority_case()
        unknown = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(unknown["computation"], "complete", unknown)
        self.assertEqual(unknown["outcome"]["value"]["kind"], "unknown")
        self.apply({"op": "edit_event", "event_id": opening, "name": "Opening", "date_precision": "exact", "tick": 9})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        report = self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Opening reported at4", "learned_at": 9, "reported_tick": 4})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        known = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"]
        self.assertEqual(known["computation"], "complete", known)
        self.assertEqual(known["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn({"kind": "event_report", "id": report}, known["visible_dependencies"])
        self.apply({"op": "edit_event", "event_id": opening, "name": "Opening", "date_precision": "exact", "tick": 2})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"], known)

    def test_reported_range_retains_both_placements_until_explicit_narrowing(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, opening = self.relative_authority_case()
        self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Opening reported between3and7", "learned_at": 9, "earliest_tick": 3, "latest_tick": 7})
        uncertain = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"]
        self.assertEqual(uncertain["computation"], "complete", uncertain)
        self.assertEqual(uncertain["outcome"]["value"]["kind"], "unknown")
        self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Opening reported at4", "learned_at": 10, "reported_tick": 4})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"], uncertain)
        known = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 10))["public"]
        self.assertEqual(known["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_temporal_real_child_reopens_reported_evidence_and_revocation_hides_it(self):
        from uuid import uuid4
        from .models import WikiRuleWork
        from .test_wiki_preview_work import PreviewWorkTests
        lesson, opening = self.relative_authority_case()
        report = self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Opening reported at4", "learned_at": 9, "reported_tick": 4})
        self.inline_preview_adapter.stop()
        request = {key: value for key, value in self.actor_request(lesson, 9).items() if not key.startswith("_")}
        key = str(uuid4())
        response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
        self.assertIn(response.status_code, (200, 202), response.json())
        work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=key)
        result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertTrue(work.process_attempts.filter(return_code=0).exists())
        attempts = work.process_attempts.count()
        self.apply({"op": "edit_event", "event_id": opening, "name": "Opening", "date_precision": "exact", "tick": 9})
        endpoint = self.path + "/rule-work/" + str(work.pk) + "/preview"
        reopened = self.browser.get(endpoint)
        self.assertEqual(reopened.status_code, 200, reopened.json())
        self.assertEqual(reopened.json(), result)
        self.apply({"op": "correct_event_report", "report_id": report, "event_id": opening, "observer_id": self.holder,
            "title": "Opening reported at4", "learned_at": 9, "reported_tick": 4, "author_only": True})
        self.assertEqual(self.browser.get(endpoint).status_code, 404)
        self.assertEqual(work.process_attempts.count(), attempts)

    def test_runtime_mixed_lessons_and_actor_result_survive_older_artifact_rollback(self):
        from uuid import uuid4
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .models import WikiRuleWork
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .test_wiki_preview_work import PreviewWorkTests
        from .wiki_temporal_runtime import retire_runtime_logins
        self.authority_runtime_adapter.stop()
        schema_settings = dict(connection.settings_dict)
        with AuthorityPreviewTests.runtime(self) as (admin, previous, retired), AuthorityPreviewTests.enabled(self):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            unused, question, unused, unused, unused = self.qualification_corpus(retention=False)
            old = self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
                "source_kind": "definition_revision", "source_id": question, "learned_at": 8})
            lesson = self.teach(question)
            self.inline_preview_adapter.stop()
            request = {key: value for key, value in self.actor_request(lesson).items() if not key.startswith("_")}
            key = str(uuid4())
            response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
            self.assertIn(response.status_code, (200, 202), response.json())
            work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=key)
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            work.refresh_from_db()
            saved_work = deepcopy((work.payload, work.result))
            saved_lessons = list(WikiArtifactObservation.objects.filter(pk__in=(old, lesson)).order_by("pk").values(
                "id", "format_version", "snapshot", "source_edit", "public_refs"))
            runtime_settings = dict(connection.settings_dict)
            connection.close()
            connection.settings_dict.update(schema_settings)
            latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
            try:
                MigrationExecutor(connection).migrate([("worlds", "0051_bounded_author_previews")])
                work.refresh_from_db()
                self.assertEqual((work.kind, work.state), ("actor_archived_v2", "rejected"))
                self.assertEqual(work.chunks.get(position=0).outputs["public"], result)
            finally:
                try:
                    MigrationExecutor(connection).migrate(latest)
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime_settings)
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(runtime_settings["USER"])))
            self.assertEqual(list(WikiArtifactObservation.objects.filter(pk__in=(old, lesson)).order_by("pk").values(
                "id", "format_version", "snapshot", "source_edit", "public_refs")), saved_lessons)
            work.refresh_from_db()
            self.assertEqual((work.kind, work.state), ("preview_actor", "complete"))
            self.assertEqual((work.payload, work.result), saved_work)
            self.assertEqual(self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview").json(), result)
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, to_regclass('wiki_authority_target')")
                actual_user, target_index = cursor.fetchone()
                self.assertEqual(actual_user, runtime_settings["USER"])
                self.assertIsNotNone(target_index)
            loader = MigrationExecutor(connection).loader
            leaf = ("worlds", "0067_authority_target_index")
            self.assertEqual(loader.graph.leaf_nodes("worlds"), [leaf])
            self.assertIn(leaf, loader.applied_migrations)
            from .models import WikiGrantTemporalProof, WikiResponseTemporalProof
            with connection.cursor() as cursor:
                for model in (WikiGrantTemporalProof, WikiResponseTemporalProof):
                    cursor.execute("SELECT to_regclass(%s)", [model._meta.db_table])
                    self.assertIsNotNone(cursor.fetchone()[0])
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertEqual(cursor.fetchone()[0], schema_settings["USER"])
