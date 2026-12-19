from unittest.mock import patch
from uuid import uuid4
from django.test import TransactionTestCase, override_settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext
from copy import deepcopy
from . import test_wiki as fixtures, test_wiki_audience as audience
from . import test_wiki_actor_preview as actor_fixtures
from .test_wiki_action_composition import ref, role
from .test_wiki_expressions import call, literal, quantity
from .models import MutationReceipt, WikiArtifactObservation, WikiAssertion, WikiEntry, WikiLearnedAbility, WikiRuleWork, WikiWorld
from .wiki_rule_eligibility import RATING_REGISTRY_V1


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ActorActivationTests(TransactionTestCase):
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    discover = fixtures.WikiTests.discover
    article = fixtures.WikiTests.article
    setup_audience = audience.AudienceDisclosureTests.setup_audience
    teach = actor_fixtures.ActorPreviewTests.teach
    request = actor_fixtures.ActorPreviewTests.request
    preview = actor_fixtures.ActorPreviewTests.preview

    def setUp(self):
        fixtures.WikiTests.setUp(self)
        self.setup_activation()

    def setup_activation(self):
        self.setup_audience()
        self.grant = WikiLearnedAbility.objects.get(character_id=self.holder, ability_id=self.ability)
        self.resource = self.entry("Focus", "resource")
        self.balance = self.fact(self.holder, "resource_amount", "12", qualifier_id=self.resource)
        self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
            "source_id": self.balance, "about_tick": 0, "learned_at": 5})
        definition = {"family": str(uuid4()), "entry": self.ability, "purpose": "use",
            "result_domain": "proposed_effects", "roles": {"holder": "character"}, "source": [],
            "registry": RATING_REGISTRY_V1,
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": call("O16", resource=ref("resource", self.resource), amount=quantity("4", self.resource))}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": None, "policy": "flag"})
        self.lesson = self.teach("definition_revision", revision)

    def disclosure(self, tick=0):
        response = self.browser.post(self.path + "/artifact-disclosures", {"kind": "grant_assessment",
            "grant": str(self.grant.pk), "tick": tick}, content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(response.status_code, 200, response.json())
        return response.json()

    def teach_assessment(self, learned=6, **changes):
        preview = self.disclosure()
        return self.teach("grant_assessment", str(self.grant.pk), learned_at=learned,
            assessment_tick=0, disclosure_digest=preview["digest"], **changes)

    def canon(self):
        return (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count(),
            list(WikiAssertion.objects.order_by("pk").values_list("pk", "value", "from_tick", "until_tick")))

    def test_early_grant_disclosure_pair_never_uses_hidden_canonical_qualification(self):
        unknown = self.preview()
        self.assertEqual(unknown["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(unknown["effects"], [])
        self.assertEqual(unknown["reasons"][0]["code"], "GRANT_KNOWLEDGE_REQUIRED")
        award = self.apply({"op": "record_quest_award", "holder_id": self.holder, "ability_id": self.ability,
            "issuer_id": self.issuer, "source_id": self.private, "from_tick": 0})
        self.assertEqual(self.preview(), unknown)
        self.assertEqual(self.disclosure()["disclosure"]["status"], "passed")
        assessment = self.teach_assessment(learning_source_id=self.private)
        self.assertEqual(self.preview(), unknown)
        before = self.canon()
        with patch("cgs.worlds.wiki_grant_knowledge.capture_grant_assessment", side_effect=AssertionError("Canonical grant read")), patch(
                "cgs.worlds.wiki_action_composition.effective_values", side_effect=AssertionError("Canonical value read")), patch(
                "cgs.worlds.wiki.unit_at", side_effect=AssertionError("Canonical unit read")):
            ready = self.preview(self.request(learned_by=6))
        self.assertEqual(ready["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(ready["reasons"][0]["code"], "ACTIVATION_READY")
        self.assertEqual(ready["effects"][0]["arguments"]["after"]["decimal"], "8")
        self.assertIn({"id": assessment, "kind": "artifact_observation"}, ready["visible_dependencies"])
        self.assertEqual(self.canon(), before)
        self.assertNotIn(award, str(ready)); self.assertNotIn(self.private, str(ready)); self.assertNotIn("_audit", str(ready))
        self.apply({"op": "correct_fact", "assertion_id": self.balance, "value": "2"})
        self.assertEqual(self.preview(self.request(learned_by=6)), ready)
        self.assertEqual(WikiArtifactObservation.objects.get(pk=assessment).format_version, 2)

    def award(self):
        return self.apply({"op": "record_quest_award", "holder_id": self.holder, "ability_id": self.ability,
            "issuer_id": self.issuer, "source_id": self.private, "from_tick": 0})

    def test_failed_record_and_conflicting_disclosures_require_explicit_replacement(self):
        self.assertEqual(self.disclosure()["disclosure"]["status"], "failed")
        earlier = self.teach_assessment(5)
        failed = self.preview()
        self.assertEqual(failed["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(failed["effects"], [])
        self.award()
        self.assertEqual(self.preview(), failed)
        self.teach_assessment(6)
        conflict = self.preview(self.request(learned_by=6))
        self.assertEqual(conflict["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(conflict["reasons"][0]["code"], "GRANT_ASSESSMENT_UNRESOLVED")
        replacement = self.teach_assessment(6, supersedes=earlier)
        self.assertEqual(self.preview(), failed)
        ready = self.preview(self.request(learned_by=6))
        self.assertEqual(ready["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn({"id": replacement, "kind": "artifact_observation"}, ready["visible_dependencies"])
        self.assertEqual(WikiArtifactObservation.objects.get(pk=replacement).snapshot["supersedes"], earlier)

    def test_unresolved_qualification_and_unassessed_time_do_not_authorize_activation(self):
        missing = self.entry("Unmeasured trait", "trait")
        changed = deepcopy(self.definition)
        changed["expression"] = call("O03.GE", call("O02", subject={"kind": "role", "name": "holder"},
            field=literal("text", value="actual_rating"), qualifier=ref("trait", missing)), quantity("5", "rating_level"))
        self.apply({"op": "save_definition_revision", "version": 1, "definition": changed, "supersedes": self.revision, "policy": "flag"})
        self.assertEqual(self.disclosure()["disclosure"]["status"], "unresolved")
        self.teach_assessment(6)
        unresolved = self.preview(self.request(learned_by=6))
        self.assertEqual(unresolved["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(unresolved["effects"], [])
        different_time = self.preview(self.request(learned_by=6, tick=1))
        self.assertEqual(different_time["reasons"][0]["code"], "GRANT_KNOWLEDGE_REQUIRED")

    def test_missing_acquisition_projection_stays_unresolved_without_rewriting_a_lesson(self):
        from .models import WikiGrantEvaluation
        from .wiki_grant_knowledge import capture_grant_assessment

        previous = self.teach_assessment(5)
        retained = deepcopy(WikiArtifactObservation.objects.get(pk=previous).snapshot)
        receipt_count = MutationReceipt.objects.filter(world_id=self.world).count()
        head = WikiGrantEvaluation.objects.filter(grant=self.grant).latest("source_edit")
        before = next(row for row in self.article(self.holder)["learned_abilities"] if row["id"] == str(self.grant.pk))
        self.assertEqual(before["current_acquisition"]["evaluation_id"], str(head.pk))
        self.assertEqual(before["current_acquisition"]["evidence_state"], "verified")
        # Model an incomplete synthetic restore while retaining the expected generation metadata.
        head.delete()

        _, internal = capture_grant_assessment(WikiWorld.objects.get(pk=self.world), self.grant.pk, 0)
        self.assertEqual(internal["_audit"]["acquisition_evidence"], "generation_unavailable")
        preview = self.disclosure()
        self.assertEqual((preview["disclosure"]["acquisition"], preview["disclosure"]["status"]),
            ("unresolved", "unresolved"))
        self.assertNotIn("_audit", str(preview))
        self.assertEqual(MutationReceipt.objects.filter(world_id=self.world).count(), receipt_count)
        self.assertEqual(WikiArtifactObservation.objects.get(pk=previous).snapshot, retained)
        article = next(row for row in self.article(self.holder)["learned_abilities"] if row["id"] == str(self.grant.pk))
        self.assertEqual(article["current_acquisition"]["status"], "unresolved")
        self.assertEqual(article["current_acquisition"]["evidence_state"], "generation_unavailable")
        self.assertIsNone(article["current_acquisition"]["evaluation_id"])

        lesson = self.teach_assessment(6, supersedes=previous)
        self.assertEqual(WikiArtifactObservation.objects.get(pk=lesson).snapshot["status"], "unresolved")
        result = self.preview(self.request(learned_by=6))
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(result["effects"], [])
        self.assertEqual(self.preview(self.request(learned_by=5))["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(WikiArtifactObservation.objects.get(pk=previous).snapshot, retained)

        from .wiki_action_composition import evaluate_action
        use = self.grant.ability.rule_families.get(revisions__definition__purpose="use").revisions.get()
        allowed, code, _, effects, _, _ = evaluate_action(self.world, self.owner.pk, use.definition,
            {"holder": {"id": self.holder, "kind": "character"}}, 0, self.edit)
        self.assertEqual((allowed, code, effects), (None, "GRANT_UNRESOLVED", []))

    def test_grant_phase_preserves_rule_free_and_outside_effective_controls(self):
        from .models import WikiGrantEvaluation
        from .wiki_grant_evidence import current_grant_phase

        ability = self.entry("Unregulated ability", "ability")
        identity = self.apply({"op": "record_learned_ability", "ability_id": ability, "character_id": self.holder,
            "learned_at": 0, "policy": "strict"})
        grant = WikiLearnedAbility.objects.get(pk=identity)
        wiki = WikiWorld.objects.get(pk=self.world)
        assessment = current_grant_phase(wiki, grant, "acquisition", 0)
        self.assertEqual((assessment.evaluation, assessment.status, assessment.availability), (None, "outside", "rule_free"))
        article = next(row for row in self.article(self.holder)["learned_abilities"] if row["id"] == identity)
        self.assertEqual(article["current_acquisition"]["evidence_state"], "rule_free")

        prospective = deepcopy(self.definition)
        prospective.update(entry=ability, family=str(uuid4()), effective={"kind": "constraints",
            "terms": [{"kind": "lower", "tick": 12, "inclusive": True}]})
        self.apply({"op": "save_definition_revision", "version": 1, "definition": prospective,
            "supersedes": None, "policy": "strict"})
        wiki.refresh_from_db()
        current = current_grant_phase(wiki, grant, "acquisition", 0)
        self.assertEqual((current.status, current.availability), ("outside", "verified"))
        self.assertIsNotNone(current.evaluation)
        article = next(row for row in self.article(self.holder)["learned_abilities"] if row["id"] == identity)
        self.assertEqual(article["current_acquisition"]["status"], "outside")
        self.assertEqual(article["current_acquisition"]["evaluation_id"], str(current.evaluation.pk))

        pending = WikiRuleWork.objects.create(wiki=wiki, principal=self.owner, kind="save_validation", state="pending",
            source_edit=wiki.edit_counter + 1, expected_edit=wiki.edit_counter)
        WikiGrantEvaluation.all_objects.create(grant=grant, learned_at=0, source_edit=pending.source_edit,
            status="failed", rules=[], publication=pending)
        pending_assessment = current_grant_phase(wiki, grant, "acquisition", 0)
        self.assertEqual((pending_assessment.evaluation, pending_assessment.status), (current.evaluation, "outside"))

        WikiGrantEvaluation.objects.filter(pk=current.evaluation.pk).update(status="new_fixture")
        unsupported = current_grant_phase(wiki, grant, "acquisition", 0)
        self.assertEqual((unsupported.status, unsupported.availability), ("unresolved", "unsupported"))

    def test_disclosure_preview_is_small_read_only_and_save_requires_the_reviewed_digest(self):
        before = self.canon()
        with CaptureQueriesContext(connection) as queries:
            preview = self.disclosure()
        self.assertEqual(self.canon(), before)
        self.assertLess(len(str(preview)), 2048)
        self.assertFalse(any('."rules"' in row["sql"] for row in queries.captured_queries))
        self.assertNotIn("_audit", str(preview))
        response = self.post({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": "grant_assessment", "source_id": str(self.grant.pk), "learned_at": 6,
            "assessment_tick": 0, "disclosure_digest": "0" * 64})
        self.assertEqual(response.status_code, 409, response.json())
        self.assertFalse(WikiArtifactObservation.objects.filter(ability_grant=self.grant).exists())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before[0])
        private = self.browser.post(self.path + "/artifact-disclosures?view_as=" + self.holder,
            {"kind": "grant_assessment", "grant": str(self.grant.pk), "tick": 0}, content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(private.status_code, 400)

    def test_grant_directory_pages_metadata_and_rejects_perspective_overrides(self):
        abilities = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=self.world, name=f"Ability {index}", kind="ability") for index in range(101)])
        WikiLearnedAbility.objects.bulk_create([WikiLearnedAbility(character_id=self.holder, ability=ability, learned_at=0) for ability in abilities])
        first = self.browser.get(self.path + "/artifact-disclosures", {"holder": self.holder}).json()
        second = self.browser.get(self.path + "/artifact-disclosures", {"holder": self.holder, "offset": first["next_offset"]}).json()
        self.assertEqual((len(first["grants"]), len(second["grants"])), (100, 2))
        self.assertTrue(first["more"]); self.assertFalse(second["more"])
        self.assertEqual(len({item["id"] for page in (first, second) for item in page["grants"]}), 102)
        response = self.browser.get(self.path + "/artifact-disclosures", {"holder": self.holder, "view_as": self.holder})
        self.assertEqual(response.status_code, 400)

    def test_dated_retention_failure_remains_separate_from_successful_acquisition(self):
        self.award()
        trait = self.entry("Maintenance control", "trait")
        fact = self.fact(self.holder, "actual_rating", "5", qualifier_id=trait)
        definition = deepcopy(self.definition)
        definition.update(family=str(uuid4()), purpose="retention", expression=call("O03.GE", call("O02",
            subject=role(), field=literal("text", value="actual_rating"), qualifier=ref("trait", trait)), quantity("10", "rating_level")))
        self.apply({"op": "save_definition_revision", "version": 1, "definition": definition, "supersedes": None, "policy": "flag"})
        disclosure = self.disclosure()["disclosure"]
        self.assertEqual((disclosure["acquisition"], disclosure["retention"], disclosure["status"]), ("passed", "failed", "failed"))
        old = self.teach_assessment()
        failed = self.preview(self.request(learned_by=6))
        self.assertEqual(failed["outcome"]["value"], {"kind": "boolean", "value": False})
        self.apply({"op": "correct_fact", "assertion_id": fact, "value": "10"})
        self.assertEqual(self.preview(self.request(learned_by=6)), failed)
        self.teach_assessment(supersedes=old)
        self.assertEqual(self.preview(self.request(learned_by=6))["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_assessment_learning_cannot_precede_its_observed_time(self):
        preview = self.disclosure(7)
        response = self.post({"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "grant_assessment",
            "source_id": str(self.grant.pk), "learned_at": 6, "assessment_tick": 7, "disclosure_digest": preview["digest"]})
        self.assertEqual(response.status_code, 400, response.json())
        self.assertFalse(WikiArtifactObservation.objects.filter(ability_grant=self.grant).exists())

    def test_private_retention_repair_stays_undisclosed_until_a_reviewed_replacement_assessment(self):
        self.assert_private_retention_repair_disclosure(source_record=False)

    def test_private_source_record_repair_stays_undisclosed_until_a_reviewed_replacement_assessment(self):
        self.assert_private_retention_repair_disclosure(source_record=True)

    def test_private_inherited_source_repair_stays_undisclosed_until_a_reviewed_replacement_assessment(self):
        self.assert_private_retention_repair_disclosure(source_record=True, source_owner='class')

    def assert_private_retention_repair_disclosure(self, *, source_record, source_owner='holder'):
        from .wiki_repair_interval_writes import interval_time
        from .models import WikiRetentionRepairApplication
        self.award()
        trait = self.entry("Private continuing credential", "trait", author_only=True)
        owner = self.entry('Private training class', 'class', author_only=True) if source_owner == 'class' else self.holder
        if source_owner == 'class':
            self.fact(self.holder, 'character_class', owner, author_only=True)
        fact = self.fact(owner, "actual_rating", "5", qualifier_id=trait, author_only=True)
        definition = deepcopy(self.definition)
        definition.update(family=str(uuid4()), purpose="retention", expression=call("O03.GE", call("O02",
            subject=role(), field=literal("text", value="actual_rating"), qualifier=ref("trait", trait)), quantity("10", "rating_level")))
        self.apply({"op": "save_definition_revision", "version": 1, "definition": definition, "supersedes": None, "policy": "flag"})
        assessment = self.teach_assessment(6)
        failed = self.preview(self.request(learned_by=6))
        self.assertEqual(failed["outcome"]["value"], {"kind": "boolean", "value": False})
        base = self.grant.retention_evaluations.latest("source_edit")
        edit = {"subject": {"kind": "character", "id": self.holder}, "field": "actual_rating",
            "qualifier": {"kind": "trait", "id": trait}, "action": "set",
            "value": {"kind": "quantity", "decimal": "10", "unit": "rating_level"},
            "effective": interval_time(base.from_tick, base.until_tick)}
        if source_record:
            from .wiki_retention_source_writes import source_record_scope
            edit.update(action="correct_source", effective=source_record_scope(WikiAssertion.objects.get(pk=fact)))
            if source_owner == 'class':
                edit['subject'] = {'kind': 'class', 'id': owner}
        identity = self.apply({"op": "apply_retention_repair", "version": 2 if source_record else 1, "base_evaluation": str(base.pk),
            "source": {"kind": "source", "id": self.private}, "edits": [edit], "policy": "strict"})
        self.assertEqual(WikiRetentionRepairApplication.objects.get(pk=identity).successor_evaluation.status, "passed")
        self.assertTrue(WikiAssertion.objects.get(pk=fact).author_only)
        self.assertEqual(self.preview(self.request(learned_by=6)), failed)
        self.assertNotIn("retention_repair_history", self.article(self.holder, 6, self.holder))
        disclosed = self.teach_assessment(7, supersedes=assessment)
        with patch("cgs.worlds.wiki_grant_knowledge.capture_grant_assessment", side_effect=AssertionError("Canonical qualification read")):
            ready = self.preview(self.request(learned_by=7))
        self.assertEqual(ready["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn({"kind": "artifact_observation", "id": disclosed}, ready["visible_dependencies"])
        self.assertEqual(self.preview(self.request(learned_by=6)), failed)
        for private in (identity, self.private, trait, fact):
            self.assertNotIn(private, str(ready))
        if source_owner == 'class':
            self.assertNotIn(owner, str(ready))

    def test_replacement_cannot_disclose_a_private_or_later_learned_predecessor(self):
        previous = self.teach_assessment(6, author_only=True)
        preview = self.disclosure()
        command = {"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "grant_assessment",
            "source_id": str(self.grant.pk), "learned_at": 6, "assessment_tick": 0,
            "disclosure_digest": preview["digest"], "supersedes": previous}
        response = self.post(command)
        self.assertEqual(response.status_code, 422, response.json())
        response = self.post({**command, "author_only": True, "learned_at": 5})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(WikiArtifactObservation.objects.filter(ability_grant=self.grant).count(), 1)

    def test_composed_use_requires_separate_child_knowledge_and_accepts_typed_holder_input(self):
        from . import test_wiki_actor_mechanisms as mechanism_fixtures
        self.award()
        self.teach_assessment()
        child = mechanism_fixtures.ActorMechanismTests.definition(self, "Reusable fee",
            {"holder": "character", "amount": "quantity:" + self.resource},
            call("O16", payer=role(), resource=ref("resource", self.resource), amount=role("amount")))
        child_revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": child, "supersedes": None, "policy": "flag"})
        root = deepcopy(child)
        root.update(family=str(uuid4()), entry=self.ability, purpose="use", roles={"holder": "character", "fee": "quantity:" + self.resource},
            expression=call("O24", definition=ref("definition_revision", child_revision), holder=role(), amount=role("fee")))
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": root, "supersedes": None, "policy": "flag"})
        self.lesson = self.teach("definition_revision", revision)
        request = self.request(learned_by=6, bindings={}, inputs={"holder": {"kind": "ref", "ref": {"id": self.holder, "kind": "character"}},
            "fee": quantity("4", self.resource)["value"]})
        missing = self.preview(request)
        self.assertEqual(missing["reasons"][0]["code"], "MECHANISM_KNOWLEDGE_REQUIRED")
        self.assertEqual(missing["effects"], [])
        self.teach("definition_revision", child_revision, learned_at=6)
        result = self.preview(request)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(result["effects"][0]["arguments"]["after"]["decimal"], "8")
        outputs = next(item["actual"] for item in result["reasons"] if item["code"] == "NAMED_OUTPUTS")
        self.assertEqual(outputs["members"][1]["decimal"], "8")

    def test_protected_disclosure_is_not_actor_evidence_and_revocation_hides_prior_use_result(self):
        self.award()
        hidden = self.teach_assessment(author_only=True)
        missing = self.preview(self.request(learned_by=6))
        self.assertEqual(missing["reasons"][0]["code"], "GRANT_KNOWLEDGE_REQUIRED")
        public = self.teach_assessment()
        self.preview(self.request(learned_by=6))
        work = WikiRuleWork.objects.latest("created_at")
        WikiArtifactObservation.objects.filter(pk=public).update(author_only=True)
        response = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(response.status_code, 404)
        projected = self.article(self.holder, 6, self.holder)["artifact_knowledge"]
        self.assertNotIn(hidden, [item["id"] for item in projected])
        self.assertNotIn(public, [item["id"] for item in projected])
        outsider = fixtures.provision("activation-outside")
        browser, token = self.sign_in(outsider)
        denied = browser.post(self.path + "/artifact-disclosures", {"kind": "grant_assessment", "grant": str(self.grant.pk), "tick": 0},
            content_type="application/json", headers={"X-CSRFToken": token})
        self.assertEqual(denied.status_code, 404)

    def test_rollback_archives_and_restores_the_same_grant_knowledge_and_use_artifact(self):
        from .wiki_preview_work import preview_result
        self.award()
        identity = self.teach_assessment()
        ready = self.preview(self.request(learned_by=6))
        work = WikiRuleWork.objects.latest("created_at")
        self.assertEqual(work.kind, "preview_actor_use")
        snapshot = deepcopy(WikiArtifactObservation.objects.get(pk=identity).snapshot)
        payload, result = deepcopy(work.payload), deepcopy(work.result)
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0052_captured_artifact_knowledge")])
            old_model = executor.loader.project_state([("worlds", "0052_captured_artifact_knowledge")]).apps.get_model("worlds", "WikiArtifactObservation")
            self.assertFalse(old_model.objects.filter(pk=identity).exists())
            work.refresh_from_db()
            self.assertEqual((work.kind, work.state), ("actor_grant_v2", "rejected"))
            self.assertEqual(work.result["error"]["code"], "COMPATIBLE_READER_REQUIRED")
            self.assertEqual(work.chunks.get().outputs["public"], ready)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        work.refresh_from_db()
        self.assertEqual((work.kind, work.state), ("preview_actor_use", "complete"))
        self.assertEqual((work.payload, work.result), (payload, result))
        self.assertEqual(WikiArtifactObservation.objects.get(pk=identity).snapshot, snapshot)
        self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), ready)
