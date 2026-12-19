from copy import deepcopy
import json
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from . import test_wiki_temporal_authoring as authoring_fixtures
from .test_wiki_expressions import call, literal
from .models import MutationReceipt, WikiRuleEvaluation, WikiRuleRevision, WikiRuleWork, WikiWorld
from .wiki_fixed_temporal import FIXED_EXPRESSION_PROFILE
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_wire import rule_validator
from .wiki_temporal_expressions import replay_temporal_expression
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class FixedTemporalConsumerTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article
    runtime = authoring_fixtures.TemporalAuthoringTests.runtime
    corpus = authoring_fixtures.TemporalAuthoringTests.corpus

    def definition(self, expression=None):
        return {"family": str(uuid4()), "entry": self.door, "purpose": "compliance", "result_domain": "compliance",
            "registry": RATING_REGISTRY_V1, "source": [{"id": self.source, "kind": "source"}],
            "roles": {"subject": "place"}, "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": expression or call("O03.EQ", call("O02", subject={"kind": "role", "name": "subject"},
                field=literal("text", value="status")), literal("text", value="Open"))}

    def preview(self, definition, tick=7):
        subject = {"id": self.door, "kind": "place"}
        request = {"kind": "preview", "version": 1, "frame": {"world": self.world, "branch": self.world,
            "source_edit": self.edit, "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}},
            "subject": subject, "purpose": "compliance", "definition": {"kind": "candidate", "definition": definition},
            "bindings": {"subject": subject}, "overlay": []}
        response = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
        self.assertEqual(response.status_code, 200, response.json())
        self.assertTrue(rule_validator("Result").is_valid(response.json()), response.json())
        return response.json()

    def test_standard_exact_time_preview_and_saved_check_use_sourced_history_without_rewriting_the_registry(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            self.apply(command)
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            definition = self.definition()
            self.inline_preview_adapter.stop()
            before = self.edit, MutationReceipt.objects.filter(world_id=self.world).count()
            result = self.preview(definition)
            self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()))
            work = WikiRuleWork.objects.get(wiki_id=self.world, kind="preview_rule")
            attempt = work.process_attempts.get()
            self.assertEqual((attempt.return_code, attempt.receipt_id, work.original_receipt_id), (0, None, None))
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
            original = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door, "tick": 7, "policy": "flag"})
            checked = WikiRuleEvaluation.objects.get(pk=original)
            saved = deepcopy(checked.snapshots[0])
            self.assertEqual((saved["version"], saved["profile"], saved["definition"]["registry"]), (2, FIXED_EXPRESSION_PROFILE, RATING_REGISTRY_V1))
            self.assertEqual(WikiRuleRevision.objects.get(pk=revision).definition, definition)
            self.assertEqual(json.loads(replay_temporal_expression(saved)[0].value_json), {"kind": "boolean", "value": True})
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 9})
            self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": False})
            current = WikiRuleEvaluation.objects.filter(check_id=checked.check_id).order_by("-source_edit").first()
            self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
            checked.refresh_from_db()
            self.assertEqual(checked.snapshots[0], saved)
            self.assertEqual(json.loads(replay_temporal_expression(saved)[0].value_json), {"kind": "boolean", "value": True})
            with override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False):
                historical = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview", {"historical": "true"})
                self.assertEqual((historical.status_code, historical.json()), (200, result))
                self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": False})
                blocked = self.post(command)
                self.assertEqual((blocked.status_code, blocked.json()["code"]), (503, "HISTORY_AUTHORING_UNAVAILABLE"))

    def save_domain_read(self, owner, source, purpose, domain, subject_kind, field):
        definition = {"family": str(uuid4()), "entry": owner, "purpose": purpose, "result_domain": domain,
            "registry": RATING_REGISTRY_V1, "source": [{"id": source, "kind": "source"}], "roles": {"subject": subject_kind},
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value=field))}
        return self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": definition, "policy": "flag"})

    def test_numeric_and_occurrence_backed_formula_have_the_same_quantity_domain(self):
        source = self.entry("Scale ledger", "source")
        correction = self.entry("Verified scale report", "source")
        owner = self.entry("Cargo formula", "requirement")
        direct, historical = [self.entry(name, "item") for name in ("Numeric parcel", "Occurrence parcel")]
        self.fact(direct, "mass_kg", "25", citation_id=source)
        occurrence = self.apply({"op": "record_event", "name": "Weighing", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 6})
        revision = self.save_domain_read(owner, source, "formula", "quantity", "item", "mass_kg")
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            basis = {"basis": "world_authored_canon", "source_id": source, "entry_id": historical, "field": "mass_kg"}
            fact = self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history",
                "event_id": occurrence, "value": "25", "declaration": "value", "persistence": "standing"})
            self.apply({**basis, "op": "record_history_coverage", "selection": "slot", "scope": "all_producers",
                "initial_state_complete": True, "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 12}})
            command = {"op": "record_rule_evaluation", "revision_id": revision, "tick": 10}
            direct_id = self.apply({**command, "subject_id": direct, "policy": "strict"})
            flagged_id = self.apply({**command, "subject_id": historical, "policy": "flag"})
            strict = self.post({**command, "subject_id": historical, "policy": "strict"})
            self.assertEqual(strict.status_code, 200, strict.json())
            self.edit = strict.json()["edit_counter"]
            strict_id = strict.json()["record_id"]
            expected = {"type": "quantity", "value": {"kind": "quantity", "unit": "kg", "decimal": "25"}}
            for identity in (direct_id, flagged_id, strict_id):
                with self.subTest(evaluation=identity):
                    evaluation = WikiRuleEvaluation.objects.get(pk=identity)
                    self.assertEqual(evaluation.result["outcome"], expected)
                    self.assertTrue(rule_validator("Result").is_valid(evaluation.result), evaluation.result)
                    self.assertEqual(evaluation.result["effects"], [])
                    response = self.browser.get(self.path + "/evaluations/" + identity)
                    self.assertEqual(response.status_code, 200, response.json())
                    self.assertEqual(response.json()["evaluation"]["status"], "calculated")
                    self.assertEqual(response.json()["evaluation"]["result"]["outcome"], expected)

            flagged = WikiRuleEvaluation.objects.get(pk=flagged_id)
            capture = deepcopy(flagged.snapshots)
            # Restore only the legacy wire shape for this synthetic historical evaluation.
            old_result = deepcopy(flagged.result)
            old_result["outcome"]["type"] = "formula"
            WikiRuleEvaluation.objects.filter(pk=flagged_id).update(result=old_result)
            self.apply({"op": "correct_fact", "assertion_id": fact, "value": "25", "citation_id": correction})
            current = WikiRuleEvaluation.objects.filter(check_id=flagged.check_id).latest("source_edit")
            self.assertNotEqual(current.pk, flagged.pk)
            self.assertEqual(current.result["outcome"], expected)
            flagged.refresh_from_db()
            self.assertEqual((flagged.result, flagged.snapshots), (old_result, capture))
            archived = self.browser.get(self.path + "/evaluations/" + flagged_id)
            self.assertEqual(archived.status_code, 200, archived.json())
            self.assertEqual(archived.json()["evaluation"]["status"], "unresolved")
            self.assertEqual(archived.json()["evaluation"]["result"], old_result)

    def test_fixed_classification_keeps_evidence_on_citation_only_change_and_reopen(self):
        owner = self.entry("Birthplace classification", "requirement")
        source, correction = [self.entry(name, "source") for name in ("Birth register", "Documented correction")]
        person = self.entry("Archivist", "person")
        origin = self.entry("Ridge")
        fact = self.fact(person, "birthplace", origin, citation_id=source)
        revision = self.save_domain_read(owner, source, "classification", "classification", "character", "birthplace")
        original_id = self.apply({"op": "record_rule_evaluation", "revision_id": revision,
            "subject_id": person, "tick": 10, "policy": "strict"})
        expected = {"type": "classification", "value": {"kind": "ref", "ref": {"id": origin, "kind": "place"}}}
        original = WikiRuleEvaluation.objects.get(pk=original_id)
        self.assertEqual(original.result["outcome"], expected)
        self.assertEqual(original.result["effects"], [])
        self.assertEqual(original.result["visible_dependencies"], [{"id": fact, "kind": "assertion"}])
        self.assertEqual([(row["id"], row["citation_id"]) for row in original.snapshots], [(fact, source)])

        self.apply({"op": "correct_fact", "assertion_id": fact, "value": origin, "citation_id": correction})
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertNotEqual(current.pk, original.pk)
        self.assertEqual(current.source_edit, self.edit)
        self.assertEqual(current.result["outcome"], expected)
        self.assertEqual(current.result["visible_dependencies"], original.result["visible_dependencies"])
        self.assertEqual([(row["id"], row["citation_id"]) for row in current.snapshots], [(fact, correction)])

        self.apply({"op": "correct_fact", "assertion_id": fact, "value": origin, "citation_id": correction})
        self.assertEqual(WikiRuleEvaluation.objects.filter(check_id=original.check_id).count(), 2)
        for evaluation, citation in ((original, source), (current, correction)):
            response = self.browser.get(self.path + "/evaluations/" + str(evaluation.pk))
            self.assertEqual(response.status_code, 200, response.json())
            saved = response.json()["evaluation"]
            self.assertEqual(saved["status"], "classified")
            self.assertEqual(saved["result"]["outcome"], expected)
            self.assertEqual([(row["id"], row["citation_id"]) for row in saved["snapshots"]], [(fact, citation)])

    def test_mixed_joint_scalar_and_complete_numeric_lookup_keep_the_scoped_certificate_meaning(self):
        command = self.corpus()
        hall = self.entry("Hall")
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            self.apply(command)
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            lookup = call("O07", subject={"kind": "role", "name": "subject"}, field=literal("text", value="located_in"),
                target=literal("ref", ref={"id": hall, "kind": "place"}), coverage=literal("boolean", value=True))
            expression = call("O04", self.definition()["expression"], call("O06", lookup))
            definition = self.definition(expression)
            self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": True})
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
            checked = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door, "tick": 7, "policy": "flag"})
            saved = WikiRuleEvaluation.objects.get(pk=checked).snapshots[0]
            self.assertEqual(saved["fixed_reads"][0]["search_disposition"], "searched")
            self.assertTrue(saved["fixed_reads"][0]["dependency"]["empty"])
            trace = saved["diagnostics"][0]["lookups"][0]
            self.assertEqual(trace["search_disposition"], "searched_no_match")
            self.assertEqual(trace["coverage"]["value"], {"kind": "boolean", "value": True})
            missing = deepcopy(definition)
            missing["expression"]["args"][1]["args"][0]["bindings"]["coverage"] = literal("boolean", value=False)
            self.assertEqual(self.preview(missing)["outcome"]["value"]["kind"], "unknown")
            self.fact(self.door, "located_in", hall)
            self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": False})
            self.assertEqual(json.loads(replay_temporal_expression(saved)[0].value_json), {"kind": "boolean", "value": True})

    def test_two_individually_unknown_fields_keep_their_joint_boolean_proof_and_replay(self):
        command = self.corpus()
        other = self.entry("Second door")
        closed = self.fact(other, "status", "Closed")
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "bounded", "tick": None,
                "start_tick": 8, "end_tick": 12})
            earlier = self.apply({"op": "record_event", "name": "Second opening", "date_precision": "bounded", "tick": None,
                "start_tick": 8, "end_tick": 12})
            self.apply(command)
            self.apply({**command, "entry_id": other, "event_id": earlier, "end_assertion_id": closed})
            order = self.apply({**self.basis, "op": "record_event_order", "before_id": earlier, "after_id": self.opening})
            for subject in (self.door, other):
                self.apply({**self.basis, "op": "record_history_coverage", "entry_id": subject, "field": "status",
                    "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                    "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 14}})
            from .wiki_temporal_reads import read_author_direct_temporal_slot
            for subject in (self.door, other):
                self.assertEqual(read_author_direct_temporal_slot(self.world, self.owner.pk, subject, "status", source_edit=self.edit, tick=10)[0].state, "undetermined")
            first_closed = call("O03.EQ", call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="status")), literal("text", value="Closed"))
            second_open = call("O03.EQ", call("O02", subject=literal("ref", ref={"id": other, "kind": "place"}), field=literal("text", value="status")), literal("text", value="Open"))
            definition = self.definition(call("O05", first_closed, second_open))
            self.assertEqual(self.preview(definition, 10)["outcome"]["value"], {"kind": "boolean", "value": True})
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
            checked = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door, "tick": 10, "policy": "flag"})
            saved = deepcopy(WikiRuleEvaluation.objects.get(pk=checked).snapshots[0])
            self.assertGreater(len(saved["regions"]), 1)
            self.assertTrue(all(row["value"] == {"kind": "boolean", "value": True} for row in saved["regions"]))
            self.apply({**self.basis, "op": "record_event_order", "before_id": earlier, "after_id": self.opening, "revision_id": order, "active": False})
            self.assertEqual(self.preview(definition, 10)["outcome"]["value"]["kind"], "unknown")
            self.assertEqual(json.loads(replay_temporal_expression(saved)[0].value_json), {"kind": "boolean", "value": True})

    def test_affected_lookup_certificate_closes_only_its_empty_search_not_standing_persistence(self):
        command = self.corpus()
        hall = self.entry("Hall")
        location = self.fact(self.door, "located_in", hall)
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            self.apply(command)
            self.apply({**command, "field": "located_in", "value": hall, "declaration": "end", "end_assertion_id": location})
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            lookup = call("O07", subject={"kind": "role", "name": "subject"}, field=literal("text", value="located_in"),
                target=literal("ref", ref={"id": hall, "kind": "place"}), coverage=literal("boolean", value=True))
            definition = self.definition(call("O04", self.definition()["expression"], call("O06", lookup)))
            self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": True})
            from .wiki_temporal_reads import read_author_direct_temporal_slot
            self.assertEqual(read_author_direct_temporal_slot(self.world, self.owner.pk, self.door, "located_in", source_edit=self.edit, tick=7)[0].state, "undetermined")
            later = self.apply({"op": "record_event", "name": "Later placement", "tick": 3})
            self.apply({**command, "event_id": later, "field": "located_in", "value": hall, "end_assertion_id": None})
            self.assertEqual(self.preview(definition)["outcome"]["value"]["kind"], "unknown")
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "located_in",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": later}, "through": {"kind": "tick", "tick": 10}})
            self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": False})

    def test_fixed_canonical_rechecks_do_not_disclose_private_history_but_an_explicit_observation_does(self):
        command = self.corpus()
        actor = self.entry("Observer", "person")
        self.apply({"op": "set_discovery", "entry_id": self.door, "observer_id": actor, "learned_at": 0, "source": ""})
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            opened = self.apply(command)
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            definition = {**self.definition(), "source": []}
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
            lesson = self.apply({"op": "record_artifact_observation", "observer_id": actor,
                "source_kind": "definition_revision", "source_id": revision, "learned_at": 1})
            self.inline_preview_adapter.stop()
            def preview(learned_by, key=None):
                before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()
                response = self.browser.post(self.path + "/actor-previews", {"kind": "actor_preview", "version": 2,
                    "actor": actor, "definition_observation": lesson, "learned_by": learned_by, "tick": 7,
                    "bindings": {"subject": {"id": self.door, "kind": "place"}}}, content_type="application/json",
                    headers={"X-CSRFToken": self.token, "Idempotency-Key": str(key or uuid4())})
                self.assertEqual(response.status_code, 200, response.json())
                self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.filter(world_id=self.world).count()))
                for private in ("source_edit", self.source, self.opening, opened, self.closed):
                    self.assertNotIn(private, json.dumps(response.json()))
                return response.json()
            key = uuid4()
            unknown = preview(7, key)
            self.assertEqual(unknown["outcome"]["value"]["kind"], "unknown")
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "source": "Private revised account"})
            self.assertEqual(preview(7), unknown)
            self.assertEqual(preview(7, key), unknown)
            self.apply({"op": "record_observation", "observer_id": actor, "source_kind": "assertion", "source_id": opened,
                "about_tick": 7, "learned_at": 8})
            permitted = preview(8)
            self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": True})
            self.assertEqual(preview(7), unknown)
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 9})
            self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": False})
            self.assertEqual(preview(8), permitted)
            self.assertEqual(preview(7), unknown)

    def test_real_queued_fixed_rechecks_publish_once_and_keep_original_captures(self):
        command = self.corpus()
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 2})
            self.apply(command)
            self.apply({**self.basis, "op": "record_history_coverage", "entry_id": self.door, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": self.definition(), "policy": "flag"})
            originals = [self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": self.door,
                "tick": 7, "policy": "flag"}) for _ in range(3)]
            captures = {str(row.pk): deepcopy(row.snapshots) for row in WikiRuleEvaluation.objects.filter(pk__in=originals)}
            self.inline_work_adapter.stop()
            change = {"op": "edit_event", "event_id": self.opening, "name": "Opening", "date_precision": "exact", "tick": 9}
            head, key = self.edit, uuid4()
            with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=1):
                response = self.post(change, key=key, expected=head)
                self.assertEqual(response.status_code, 202, response.json())
                for _ in range(24):
                    from .models import WikiEvent
                    self.assertEqual(WikiEvent.objects.get(pk=self.opening).tick, 2)
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                    self.assertEqual(WikiRuleEvaluation.objects.count(), 3)
                    response = self.post(change, key=key, expected=head)
                    if response.status_code == 200:
                        break
                    self.assertEqual(response.status_code, 202, response.json())
                else:
                    self.fail("The fixed-time queued recheck did not publish.")
            current = list(WikiRuleEvaluation.objects.filter(source_edit=head + 1))
            self.assertEqual(len(current), 3)
            self.assertTrue(all(row.result["outcome"]["value"] == {"kind": "boolean", "value": False} for row in current))
            self.assertEqual({str(row.pk): row.snapshots for row in WikiRuleEvaluation.objects.filter(pk__in=originals)}, captures)
            self.assertEqual(self.post(change, key=key, expected=head).json(), response.json())

    def test_unrelated_history_and_three_hundred_aliases_preserve_the_numeric_read_path(self):
        command = self.corpus()
        ordinary = self.entry("Ordinary hall")
        fact = self.fact(ordinary, "status", "Ready")
        from .models import WikiAssertion
        WikiAssertion.objects.bulk_create([WikiAssertion(entry_id=ordinary, field="alias", value="Alias " + str(index), from_tick=0) for index in range(300)])
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.apply(command)
            self.door = ordinary
            expression = call("O03.EQ", call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="status")), literal("text", value="Ready"))
            definition = self.definition(expression)
            self.assertEqual(self.preview(definition)["outcome"]["value"], {"kind": "boolean", "value": True})
            revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
            checked = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": ordinary, "tick": 7, "policy": "flag"})
            self.assertEqual([row["id"] for row in WikiRuleEvaluation.objects.get(pk=checked).snapshots], [fact])
            self.assertEqual(WikiAssertion.objects.filter(entry_id=ordinary, field="alias").count(), 300)

    def test_a_numeric_relationship_conflict_does_not_become_false_from_a_complete_lookup(self):
        self.corpus()
        first, second = self.entry("Hall"), self.entry("Court")
        self.fact(self.door, "located_in", first)
        self.fact(self.door, "located_in", second)
        lookup = call("O07", subject={"kind": "role", "name": "subject"}, field=literal("text", value="located_in"),
            target=literal("ref", ref={"id": first, "kind": "place"}), coverage=literal("boolean", value=True))
        self.assertEqual(self.preview(self.definition(lookup))["outcome"]["value"]["kind"], "unknown")
