from copy import deepcopy
from uuid import uuid4
from unittest.mock import patch
from django.test import TransactionTestCase, override_settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext
from time import perf_counter
import json
from django.core.serializers.json import DjangoJSONEncoder
from cgs.api import CgsError
from . import test_wiki as fixtures, test_wiki_shared_responses as shared
from .models import WikiPropertyValue, WikiResponseEvaluation, WikiWorld, WikiRuleRevision, WikiAssertion, WorldAccess


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class RuleHistoryTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    declare = shared.SharedResponseTests.declare
    ref = shared.SharedResponseTests.ref
    property = shared.SharedResponseTests.property
    value = shared.SharedResponseTests.value
    setup_response = shared.SharedResponseTests.setup_response
    save_analysis = shared.SharedResponseTests.save_analysis
    increments = shared.SharedResponseTests.increments
    _repair_fixture = fixtures.WikiTests._repair_fixture

    def test_byte_bounded_pages_continue_exactly_and_exhaustion_never_looks_empty(self):
        from .wiki_rule_history import read_response_history
        self.setup_response()
        self.save_analysis(self.beam)
        self.save_analysis(self.beam)
        complete = read_response_history(self.world, self.owner.pk, self.beam, self.edit)
        size = len(json.dumps(complete["history"][0], cls=DjangoJSONEncoder, separators=(",", ":")).encode())
        with override_settings(WIKI_INTERACTIVE_BYTES=size + 512):
            first = read_response_history(self.world, self.owner.pk, self.beam, self.edit)
            self.assertEqual(len(first["history"]), 1)
            self.assertTrue(first["more"])
            second = read_response_history(self.world, self.owner.pk, self.beam, self.edit, first["next_after"])
            self.assertFalse(second["more"])
            self.assertEqual(first["history"] + second["history"], complete["history"])
        with override_settings(WIKI_INTERACTIVE_BYTES=100):
            with self.assertRaises(CgsError) as error:
                read_response_history(self.world, self.owner.pk, self.beam, self.edit)
            self.assertEqual((error.exception.status_code, error.exception.envelope["code"]), (413, "HISTORY_RECORD_TOO_LARGE"))
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            timeout = cursor.fetchone()[0]
        with override_settings(WIKI_INTERACTIVE_QUERIES=1):
            with self.assertRaises(CgsError) as error:
                read_response_history(self.world, self.owner.pk, self.beam, self.edit)
            self.assertEqual((error.exception.status_code, error.exception.envelope["code"]), (503, "HISTORY_READ_UNFINISHED"))
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            self.assertEqual(cursor.fetchone()[0], timeout)

    def test_history_pages_reauthorize_scope_and_reject_foreign_cursors_and_overrides(self):
        self.setup_response()
        original = self.save_analysis(self.beam)
        unrelated = self.save_analysis(self.fireball)
        path = self.path + "/entries/" + self.beam + "/response-history"
        params = {"base_edit": self.edit}
        self.assertEqual(self.browser.get(path, params).status_code, 200)
        for cursor in (unrelated, str(uuid4())):
            response = self.browser.get(path, {**params, "after": cursor})
            self.assertEqual(response.status_code, 404, response.json())
            response = self.browser.get(path, {**params, "focus": cursor})
            self.assertEqual(response.status_code, 404, response.json())
        self.assertEqual(self.browser.get(path, {**params, "after": original, "focus": original}).status_code, 400)
        self.assertEqual(self.browser.get(path, {"base_edit": self.edit + 1}).status_code, 409)
        self.assertEqual(self.browser.get(path, {**params, "view_as": self.caster}).status_code, 400)
        _, holder, _, _, _, grant, _, _ = self._repair_fixture()
        routes = [(path, params), (self.path + "/grants/" + grant + "/history", {"base_edit": self.edit, "phase": "acquisition", "at": 2}),
            (self.path + "/entries/" + holder + "/operational-history", {"base_edit": self.edit})]
        for route, options in routes:
            self.assertEqual(self.browser.get(route, {**options, "view_as": holder}).status_code, 400)
        reader = fixtures.provision("history-read-editor")
        access = WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", capabilities=[], enabled=True)
        browser, _ = self.sign_in(reader)
        self.assertEqual(browser.get(path, params).json()["history"][0]["id"], original)
        for route, options in routes:
            self.assertEqual(browser.get(route, options).status_code, 200)
        access.enabled = False; access.save(update_fields=["enabled"])
        for route, options in routes:
            self.assertEqual(browser.get(route, options).status_code, 404)
        outsider = fixtures.provision("history-outside")
        browser, _ = self.sign_in(outsider)
        for route, options in routes:
            self.assertEqual(browser.get(route, options).status_code, 404)

    def test_unrelated_saved_responses_do_not_change_history_payload_or_query_count(self):
        from .wiki_rule_history import read_response_history
        self.setup_response()
        self.save_analysis(self.beam)
        unrelated = self.save_analysis(self.fireball)
        original = WikiResponseEvaluation.objects.get(pk=unrelated)
        def measured():
            started = perf_counter()
            with CaptureQueriesContext(connection) as queries:
                page = read_response_history(self.world, self.owner.pk, self.beam, self.edit)
            return page, len(queries), perf_counter() - started
        before, count, first = measured()
        insert_started = perf_counter()
        WikiResponseEvaluation.objects.bulk_create([WikiResponseEvaluation(check_id=uuid4(), emission=original.emission,
            invocation_id=uuid4(), source_edit=self.edit, tick=original.tick, targets=original.targets,
            result=deepcopy(original.result)) for _ in range(2000)])
        insert_seconds = perf_counter() - insert_started
        after, later_count, later = measured()
        with connection.cursor() as cursor:
            for table in ("worlds_wikiresponseevaluation", "worlds_wikientry", "worlds_wikirulefamily", "worlds_wikirulerevision", "worlds_wikirulework"):
                cursor.execute('ANALYZE ' + table)
        steady, steady_count, steady_seconds = measured()
        self.assertEqual(steady, before)
        self.assertEqual(steady_count, count)
        print(f"History analyzed-statistics benchmark: SQL {steady_count}; seconds {steady_seconds:.6f}")
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_relation_size('wiki_response_receivers'), gin_clean_pending_list('wiki_response_receivers')")
            index_size, pending_pages = cursor.fetchone()
        self.assertEqual(pending_pages, 0, "Direct history-index updates must not accumulate a read-side pending list.")
        maintained, maintained_count, maintained_seconds = measured()
        self.assertEqual(maintained, before)
        self.assertEqual(maintained_count, count)
        print(f"History maintained-index benchmark: bytes {index_size}; cleaned pages {pending_pages}; seconds {maintained_seconds:.6f}; inserted 2000 in {insert_seconds:.6f}")
        self.assertEqual(after, before)
        self.assertEqual(later_count, count)
        self.assertEqual(len(after["history"]), 1)
        print(f"History prepared-row benchmark: SQL {count}/{later_count}; unrelated 0/2000; seconds {first:.6f}/{later:.6f}")

    def test_index_rollback_and_reupgrade_preserve_every_saved_result(self):
        self.setup_response()
        self.save_analysis(self.beam)
        before = list(WikiResponseEvaluation.objects.order_by("pk").values("id", "check_id", "source_edit", "result"))
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0056_actor_response_knowledge")])
            self.assertEqual(list(WikiResponseEvaluation.objects.order_by("pk").values("id", "check_id", "source_edit", "result")), before)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        self.assertEqual(list(WikiResponseEvaluation.objects.order_by("pk").values("id", "check_id", "source_edit", "result")), before)

    def test_grant_and_retention_pages_preserve_the_latest_gate_and_original_evidence(self):
        ability, holder, _, trait, _, grant_id, original, _ = self._repair_fixture()
        revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        retention = deepcopy(revision.definition)
        retention.update(family=str(uuid4()), purpose="retention")
        self.apply({"op": "save_definition_revision", "version": 1, "definition": retention, "supersedes": None, "policy": "flag"})
        rating = WikiAssertion.objects.get(entry_id=holder, field="actual_rating", qualifier_id=trait)
        for number in range(21):
            self.apply({"op": "correct_fact", "assertion_id": str(rating.pk), "value": "10" if number % 2 == 0 else "5"})
        grant = self.article(holder, 2)["learned_abilities"][0]
        self.assertEqual(grant["evaluations"][0]["status"], "passed")
        self.assertEqual(grant["retention_evaluations"][0]["status"], "passed")
        before = self.edit
        for phase, field in (("acquisition", "evaluations"), ("retention", "retention_evaluations")):
            self.assertEqual(len(grant[field]), 20)
            meta = grant["evaluation_history_pages"][phase]
            self.assertTrue(meta["more"])
            response = self.browser.get(self.path + "/grants/" + grant_id + "/history",
                {"phase": phase, "at": 2, "base_edit": meta["base_edit"], "after": meta["next_after"]})
            self.assertEqual(response.status_code, 200, response.json())
            self.assertEqual(len(response.json()["history"]), 2)
            self.assertFalse(response.json()["more"])
            self.assertEqual(len({row["id"] for row in grant[field] + response.json()["history"]}), 22)
            if phase == "acquisition":
                self.assertEqual(response.json()["history"][-1], original)
            oldest = response.json()["history"][-1]
            focused = self.browser.get(self.path + "/grants/" + grant_id + "/history",
                {"phase": phase, "at": 999, "base_edit": self.edit, "focus": oldest["id"]})
            self.assertEqual(focused.status_code, 200, focused.json())
            self.assertEqual(focused.json()["history"], [oldest])
            self.assertFalse(focused.json()["more"])
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)

    def test_an_older_current_operational_finding_survives_another_checks_long_history(self):
        from .test_wiki_expressions import call, literal, quantity
        owner = self.entry("Bridge rule", "group")
        subject = self.entry("Van", "item")
        mass = self.fact(subject, "mass_kg", "500", until_tick=1)
        self.fact(subject, "mass_kg", "1500", start=1)
        expression = call("O03.LE", call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg")), quantity("1000", "kg"))
        revision, _ = self.declare(owner, "feasibility", expression, roles={"subject": "item"})
        # The time-1 check remains current while corrections at time 0 grow a
        # different check's archive. Date it separately through a bounded fact.
        self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 1, "policy": "flag"})
        independent = self.article(subject)["rule_evaluations"][0]
        self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0, "policy": "flag"})
        for number in range(21):
            self.apply({"op": "correct_fact", "assertion_id": mass, "value": str(600 + number)})
        article = self.article(subject)
        rows = article["rule_evaluations"]
        self.assertIn(independent["check_id"], {row["check_id"] for row in rows})
        self.assertIn(independent, rows)
        self.assertEqual(independent["status"], "failed")
        self.assertTrue(article["rule_evaluations_page"]["more"])
        cursor = article["rule_evaluations_page"]["next_after"]
        response = self.browser.get(self.path + "/entries/" + subject + "/operational-history", {"base_edit": self.edit, "after": cursor})
        self.assertEqual(response.status_code, 200, response.json())
        merged = {row["id"] for row in rows + response.json()["history"]}
        self.assertGreater(len(merged), len(rows))
        oldest = response.json()["history"][-1]
        focused = self.browser.get(self.path + "/entries/" + subject + "/operational-history",
            {"base_edit": self.edit, "focus": oldest["id"]})
        self.assertEqual(focused.status_code, 200, focused.json())
        self.assertEqual(focused.json()["history"], [oldest])
        self.assertIn(independent, self.article(subject)["rule_evaluations"])

    def test_early_response_pages_preserve_captured_values_and_all_article_scopes(self):
        self.setup_response()
        original = self.save_analysis(self.beam)
        old = deepcopy(WikiResponseEvaluation.objects.get(pk=original).result)
        value = WikiPropertyValue.objects.get(subject_id=self.moss, property_id=self.sensitivity)
        for number in range(1, 22):
            changed = self.value(self.moss, self.sensitivity, str(number), supersedes=str(value.pk))
            value = WikiPropertyValue.objects.get(pk=changed)
        base = self.edit
        expected = list(WikiResponseEvaluation.objects.filter(emission_id=self.emissions[self.beam][0]).order_by("-source_edit", "id").values_list("id", flat=True))
        self.assertEqual(len(expected), 22)
        self.assertEqual(self.increments(old)[self.moss], "3.0")
        for entry in (self.beam, self.response, self.moss):
            article = self.article(entry)
            self.assertEqual(len(article["response_history"]), 20)
            self.assertTrue(article["response_history_page"]["more"])
            cursor = article["response_history_page"]["next_after"]
            url = self.path + "/entries/" + entry + "/response-history"
            with patch("cgs.worlds.wiki_response_steps.response_piece", side_effect=AssertionError("History recomputed")):
                second = self.browser.get(url, {"base_edit": base, "after": cursor})
            self.assertEqual(second.status_code, 200, second.json())
            page = second.json()
            ids = [row["id"] for row in article["response_history"] + page["history"]]
            self.assertEqual(ids, list(map(str, expected)))
            self.assertFalse(page["more"])
            self.assertIsNone(page["next_after"])
            self.assertEqual(page["history"][-1]["resource"], old)
            focused = self.browser.get(url, {"base_edit": base, "focus": original})
            self.assertEqual(focused.status_code, 200, focused.json())
            self.assertEqual(focused.json()["history"], [{**page["history"][-1], "archived": True}])
            self.assertFalse(focused.json()["more"])
            self.assertEqual(self.browser.get(url, {"base_edit": base, "view_as": self.moss}).status_code, 400)
        before = self.browser.get(url, {"base_edit": base, "after": cursor}).json()
        self.value(self.moss, self.sensitivity, "30", supersedes=str(value.pk))
        self.assertEqual(self.browser.get(url, {"base_edit": base, "after": cursor}).json(), before)
        self.assertEqual(WikiResponseEvaluation.objects.get(pk=original).result, old)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, base + 1)
