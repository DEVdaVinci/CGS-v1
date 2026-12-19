"""Small vertical actor cases precede the broader integration matrix."""
from copy import deepcopy
from uuid import uuid4
from unittest.mock import patch
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures, test_wiki_audience as audience
from .models import MutationReceipt, WikiArtifactObservation, WikiEntry, WikiObservation, WikiRuleWork, WikiWorld, WorldAccess
from .wiki_rule_wire import actor_validator, rule_validator


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ActorPreviewTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    discover = fixtures.WikiTests.discover
    article = fixtures.WikiTests.article
    setup_audience = audience.AudienceDisclosureTests.setup_audience

    def teach(self, kind, identity, **changes):
        return self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": kind, "source_id": identity, "learned_at": 5, **changes})

    def setup_actor(self):
        self.setup_audience()
        self.lesson = self.teach("definition_revision", self.revision)

    def request(self, **changes):
        return {"kind": "actor_preview", "version": 2, "actor": self.holder, "definition_observation": self.lesson,
            "learned_by": 5, "tick": 0, "bindings": {"holder": {"id": self.holder, "kind": "character"}}, **changes}

    def preview(self, body=None, key=None, status=200):
        response = self.browser.post(self.path + "/actor-previews", body or self.request(), content_type="application/json",
            headers={"X-CSRFToken": self.token, "Idempotency-Key": str(key or uuid4())})
        self.assertEqual(response.status_code, status, response.json())
        if status == 200:
            actor_validator("ActorResult").validate(response.json())
        return response.json()

    def test_classification_uses_dated_permitted_evidence_without_revealing_private_rating(self):
        from .test_wiki_expressions import call, literal, quantity
        self.setup_audience()
        trait = self.entry("Survey proficiency", "trait")
        qualified = self.entry("Qualified surveyor", "role")
        apprentice = self.entry("Apprentice surveyor", "role")
        for entry in (trait, qualified, apprentice):
            self.discover(entry, self.holder)
        subject = {"id": self.holder, "kind": "character"}
        read = call("O02", subject={"kind": "role", "name": "subject"},
            field=literal("text", value="actual_rating"), qualifier=literal("ref", ref={"id": trait, "kind": "trait"}))
        expression = call("O15", call("O03.GE", read, quantity("5", "rating_level")),
            literal("ref", ref={"id": qualified, "kind": "role"}), literal("ref", ref={"id": apprentice, "kind": "role"}))
        definition = {"family": str(uuid4()), "entry": self.ability, "purpose": "classification",
            "result_domain": "classification", "roles": {"subject": "character"}, "registry": self.definition["registry"],
            "source": [], "effective": self.definition["effective"], "expression": expression}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "policy": "strict", "definition": definition})
        self.lesson = self.teach("definition_revision", revision)
        request = self.request(bindings={"subject": subject})
        before = self.preview(request)
        self.assertEqual(before["outcome"]["value"]["kind"], "unknown")
        secret = self.fact(self.holder, "actual_rating", "99", qualifier_id=trait, author_only=True)
        self.assertEqual(self.preview(request), before)
        rated = self.fact(self.holder, "actual_rating", "5", qualifier_id=trait)
        learned = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
            "source_id": rated, "learned_at": 7, "about_tick": 0})
        self.assertEqual(self.preview(request), before)
        permitted = self.preview({**request, "learned_by": 7})
        self.assertEqual(permitted["outcome"], {"type": "classification",
            "value": {"kind": "ref", "ref": {"id": qualified, "kind": "role"}}})
        self.assertIn({"id": learned, "kind": "observation"}, permitted["visible_dependencies"])
        self.assertNotIn(secret, str(permitted))

    def test_restricted_reader_reopens_every_reason_at_display_boundaries(self):
        from .test_wiki_expressions import call, quantity
        from .tests import provision
        self.setup_audience()
        reader = provision("boundary-reader")
        WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", enabled=True, capabilities=[])
        requests = []
        for count in (99, 100, 101, 111):
            for passed in (True, False):
                leaves = [call("O03.EQ", quantity("1", "kg"), quantity("1", "kg")) for _ in range(count - 11)]
                if not passed:
                    leaves[-1]["args"][1]["value"]["decimal"] = "2"
                groups = [call("O04", *leaves[i:i + 9]) for i in range(0, 81, 9)]
                groups.append(call("O04", *leaves[81:]))
                root = call("O04", *groups)
                definition = {"family": str(uuid4()), "entry": self.ability, "purpose": "feasibility",
                    "result_domain": "feasibility", "roles": {"subject": "person"}, "registry": self.definition["registry"],
                    "source": [], "effective": self.definition["effective"], "expression": root}
                self.lesson = self.teach("definition_revision", self.apply({"op": "save_definition_revision",
                    "version": 1, "supersedes": None, "policy": "flag", "definition": definition}))
                clauses = [node["clause"] for group in groups for node in [*group["args"], group]] + [root["clause"]]
                requests.append((self.request(bindings={"subject": {"id": self.holder, "kind": "person"}}), clauses, passed))
        self.browser, self.token = self.sign_in(reader)
        for request, clauses, passed in requests:
            with self.subTest(count=len(clauses), passed=passed):
                key = str(uuid4())
                first = self.preview(request, key=key)
                self.assertEqual(first["outcome"]["value"], {"kind": "boolean", "value": passed})
                self.assertEqual(first["computation"], "complete")
                self.assertEqual(self.preview(request, key=key), first)
                reasons = list(first["reasons"])
                self.assertEqual(len(reasons), min(100, len(clauses)))
                query = {"request_key": key, "page": 2}
                page = self.browser.get(self.path + "/actor-previews", query)
                if len(clauses) > 100:
                    self.assertEqual(page.status_code, 200)
                    self.assertFalse(page.json()["more"])
                    self.assertEqual(self.browser.get(self.path + "/actor-previews", query).json(), page.json())
                    reasons.extend(page.json()["reasons"])
                else:
                    self.assertEqual(page.status_code, 404)
                self.assertEqual([row["clause"] for row in reasons], clauses)
                self.assertEqual(len({row["id"] for row in reasons}), len(clauses))
                self.assertEqual(reasons[-1]["code"], "CONDITION_MET" if passed else "CONDITION_UNMET")

    def test_actor_repeated_evidence_is_counted_once_per_reason_at_the_reader_limit(self):
        from .test_wiki_expressions import call, literal
        self.setup_audience()
        place = self.entry("Observatory", "place")
        self.discover(place, self.holder)
        fact = self.fact(self.holder, "located_in", place)

        def observed():
            return call("O07", subject={"kind": "role", "name": "subject"},
                field=literal("text", value="located_in"), target=literal("ref", ref={"id": place, "kind": "place"}),
                coverage=literal("boolean", value=True))

        definition = {"family": str(uuid4()), "entry": self.ability, "purpose": "feasibility", "result_domain": "feasibility",
            "roles": {"subject": "person"}, "registry": self.definition["registry"], "source": [],
            "effective": self.definition["effective"], "expression": call("O04", observed(), observed())}
        self.lesson = self.teach("definition_revision", self.apply({"op": "save_definition_revision", "version": 1,
            "supersedes": None, "policy": "flag", "definition": definition}))
        rows = WikiObservation.objects.bulk_create([WikiObservation(observer_id=self.holder, assertion_id=fact,
            value=place, about_tick=0, learned_at=tick) for tick in [7] * 511 + [8, 9]])
        bindings = {"subject": {"id": self.holder, "kind": "person"}}
        captured = self.preview(self.request(learned_by=7, bindings=bindings))
        self.assertEqual(captured["computation"], "complete", captured["outstanding"])
        self.assertEqual(len(captured["visible_dependencies"]), 512)  # The taught definition is also evidence.
        self.assertEqual(captured["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(len(captured["reasons"]), 3)
        for reason in captured["reasons"]:
            self.assertEqual(len(reason["evidence"]), 511)
            self.assertEqual({item["id"] for item in reason["evidence"]}, {str(row.pk) for row in rows[:511]})
        self.assertNotIn(fact, str(captured))
        self.assertNotIn(str(rows[-1].pk), str(captured))
        projected = self.preview(self.request(learned_by=8, bindings=bindings))
        self.assertEqual(projected["computation"], "exhausted")
        self.assertEqual(projected["coverage"], "partial")
        self.assertIsNone(projected["outcome"])
        over = self.preview(self.request(learned_by=9, bindings=bindings))
        self.assertEqual(over["computation"], "unsupported")
        self.assertIsNone(over["outcome"])
        self.assertTrue(over["outstanding"])
        self.assertNotIn(fact, str(over))

    def test_paged_actor_reasons_are_captured_and_reauthorized(self):
        from .test_wiki_expressions import call, literal, quantity
        from .tests import provision
        self.setup_audience()
        place = self.entry("Sky gate", "place")
        self.discover(place, self.holder)
        fact = self.fact(self.holder, "located_in", place)
        groups = [call("O04", *(call("O03.EQ", quantity("1", "kg"), quantity("1", "kg"))
                                for _ in range(10))) for _ in range(10)]
        groups[-1]["args"][-1] = call("O07", subject={"kind": "role", "name": "subject"},
            field=literal("text", value="located_in"), target=literal("ref", ref={"id": place, "kind": "place"}),
            coverage=literal("boolean", value=True))
        definition = {"family": str(uuid4()), "entry": self.ability, "purpose": "feasibility", "result_domain": "feasibility",
            "roles": {"subject": "person"}, "registry": self.definition["registry"], "source": [],
            "effective": self.definition["effective"], "expression": call("O04", *groups)}
        self.lesson = self.teach("definition_revision", self.apply({"op": "save_definition_revision", "version": 1,
            "supersedes": None, "policy": "flag", "definition": definition}))
        observation = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                                  "source_id": fact, "learned_at": 7, "about_tick": 0})
        reader = provision("page-reader")
        access = WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", enabled=True, capabilities=[])
        owner = self.browser
        self.browser, self.token = self.sign_in(reader)
        path = self.path + "/actor-previews"
        for learned_by in (5, 7):
            key = str(uuid4())
            request = self.request(learned_by=learned_by, bindings={"subject": {"id": self.holder, "kind": "person"}})
            result = self.preview(request, key=key)
            self.assertEqual(result["computation"], "complete")
            self.assertEqual(len(result["reasons"]), 100)
            query = {"request_key": key, "page": 2}
            page = self.browser.get(path, query).json()
            self.assertEqual(page["evidence_version"], result["context"]["evidence_version"])
            self.assertFalse(page["more"])
            self.assertEqual(len({r["id"] for r in result["reasons"] + page["reasons"]}), 111)
            self.assertNotIn("source_edit", str(page))
            self.assertNotIn(fact, str(page))
            self.assertEqual(observation in str(page), learned_by == 7)
            self.assertEqual(result["outcome"]["value"]["kind"], "boolean" if learned_by == 7 else "unknown")
            self.assertEqual(self.browser.get(path, query).json(), page)
            self.assertEqual(owner.get(path, query).status_code, 404)
            self.assertEqual(self.browser.get(path, {**query, "page": 3}).status_code, 404)
        access.enabled = False
        access.save(update_fields=["enabled"])
        self.assertEqual(self.browser.get(path, query).status_code, 404)

    def test_hidden_award_is_indistinguishable_but_explicit_disclosure_changes_only_after_learning(self):
        self.setup_actor()
        before = self.preview()
        self.assertEqual(before["outcome"]["value"]["kind"], "unknown")
        self.assertFalse(rule_validator("Result").is_valid(before))
        original_work = WikiRuleWork.objects.latest("created_at")
        award = self.apply({"op": "record_quest_award", "holder_id": self.holder, "ability_id": self.ability,
            "issuer_id": self.issuer, "source_id": self.private, "from_tick": 0})
        self.assertEqual(before, self.preview())
        resource = self.browser.get(self.path + "/rule-work/" + str(original_work.pk) + "/preview")
        self.assertEqual(resource.status_code, 200)
        self.assertEqual(before, resource.json())
        disclosed = self.teach("quest_award", award, learned_at=6)
        self.assertEqual(before, self.preview())
        canon = (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count())
        after = self.preview(self.request(learned_by=6))
        self.assertEqual(after["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn({"id": disclosed, "kind": "artifact_observation"}, after["visible_dependencies"])
        self.assertNotEqual(before["context"]["evidence_version"], after["context"]["evidence_version"])
        self.assertNotIn(self.private, str(after)); self.assertNotIn(award, str(after)); self.assertNotIn("source_edit", str(after))
        self.assertEqual(canon, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()))
        self.assertTrue(WikiRuleWork.objects.filter(wiki_id=self.world, original_receipt__isnull=True).exists())

    def test_unknown_private_foreign_lessons_and_wrong_reader_reject_without_leaking_a_head(self):
        self.setup_actor()
        hidden = self.teach("definition_revision", self.revision, author_only=True)
        missing = self.preview(self.request(definition_observation=str(uuid4())), status=404)
        self.assertEqual(missing, self.preview(self.request(definition_observation=hidden), status=404))
        self.assertEqual(missing, self.preview(self.request(learned_by=4), status=404))
        self.assertEqual(missing, self.preview(self.request(actor=self.peer), status=404))
        legacy = self.browser.post(self.path + "/evaluations/preview", self.request(), content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(legacy.status_code, 422)
        key = uuid4(); self.preview(key=key)
        self.preview(self.request(tick=1), key=key, status=409)
        work = WikiRuleWork.objects.filter(wiki_id=self.world, state="complete").latest("created_at")
        WikiEntry.objects.filter(pk=self.issuer).update(author_only=True)
        response = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(response.status_code, 404)

    def test_heard_claim_does_not_become_a_belief_or_a_canonical_rating(self):
        from .test_wiki_expressions import call, literal
        self.setup_audience()
        trait = self.entry("Testimony trait", "trait")
        claim = self.apply({"op": "record_claim", "entry_id": self.holder, "field": "actual_rating", "value": "20",
            "qualifier_id": trait, "tick": 0, "speaker_id": self.peer})
        observation = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "claim", "source_id": claim, "learned_at": 3})
        definition = deepcopy(self.definition)
        definition["family"] = str(uuid4())
        definition["expression"] = call("O03.GE", call("O02", subject={"kind": "role", "name": "holder"},
            field=literal("text", value="actual_rating"), qualifier=literal("ref", ref={"id": trait, "kind": "trait"})),
            literal("quantity", decimal="10", unit="rating_level"))
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": definition})
        self.lesson = self.teach("definition_revision", revision)
        self.assertEqual(self.preview()["outcome"]["value"]["kind"], "unknown")
        belief = self.apply({"op": "record_proposition", "holder_id": self.holder, "entry_id": self.holder,
            "field": "actual_rating", "value": "20", "qualifier_id": trait, "about_tick": 0,
            "from_tick": 4, "evidence_id": observation})
        result = self.preview()
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn({"id": belief, "kind": "belief"}, result["visible_dependencies"])
        self.assertEqual(self.preview(self.request(learned_by=3), status=404)["code"], "RESOURCE_UNAVAILABLE")

    def test_pending_actor_work_survives_a_private_head_edit_and_pins_its_permitted_capture(self):
        from .wiki_preview_work import preview_result, run_claimed_preview
        self.setup_actor()
        expected = self.preview()
        claims = []
        def hold(claim):
            claims.append(claim)
            return preview_result(self.world, self.owner.pk, claim.work_id)
        with patch("cgs.worlds.wiki_work_process.resume_isolated_preview", side_effect=hold):
            pending = self.preview(status=202)
        self.assertEqual(pending["kind"], "actor_work")
        self.assertNotIn("source_edit", pending)
        self.assertNotIn("completed", str(pending))
        source = WikiWorld.objects.get(pk=self.world).edit_counter
        self.apply({"op": "record_quest_award", "holder_id": self.holder, "ability_id": self.ability,
            "issuer_id": self.issuer, "source_id": self.private, "from_tick": 0})
        self.assertGreater(WikiWorld.objects.get(pk=self.world).edit_counter, source)
        result = run_claimed_preview(claims[0])
        self.assertEqual(result, expected)
        work = WikiRuleWork.objects.get(pk=pending["id"])
        self.assertEqual(work.source_edit, source)
        self.assertIsNone(work.original_receipt_id)
        self.assertEqual(self.browser.get(self.path + "/rule-work/" + pending["id"]).json()["kind"], "actor_work")

    def test_changed_captured_values_reject_replay_without_exposing_canonical_version(self):
        self.setup_actor()
        self.preview()
        work = WikiRuleWork.objects.latest("created_at")
        observation = WikiObservation.objects.filter(observer_id=self.holder, assertion__isnull=False).first()
        WikiObservation.objects.filter(pk=observation.pk).update(value="50")
        response = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(response.status_code, 409, response.json())
        self.assertEqual(response.json()["code"], "ACTOR_EVIDENCE_CHANGED")
        self.assertNotIn("source_edit", response.json())

    def test_a_permitted_belief_corrected_after_reservation_cannot_enter_the_captured_question(self):
        from cgs.api import CgsError
        from .wiki_preview_work import preview_result, run_claimed_preview
        self.setup_actor()
        observation = WikiObservation.objects.filter(observer_id=self.holder, assertion__isnull=False).first()
        command = {"holder_id": self.holder, "entry_id": self.holder, "field": "actual_rating", "value": "5",
            "qualifier_id": str(observation.assertion.qualifier_id), "from_tick": 0, "about_tick": 0}
        belief = self.apply({"op": "record_proposition", **command})
        claims = []
        def hold(claim):
            claims.append(claim)
            return preview_result(self.world, self.owner.pk, claim.work_id)
        with patch("cgs.worlds.wiki_work_process.resume_isolated_preview", side_effect=hold):
            self.preview(status=202)
        self.apply({**command, "op": "correct_proposition", "proposition_id": belief, "value": "20"})
        with self.assertRaises(CgsError) as error:
            run_claimed_preview(claims[0])
        self.assertEqual(error.exception.envelope["code"], "ACTOR_EVIDENCE_CHANGED")
        self.assertFalse(WikiRuleWork.objects.get(pk=claims[0].work_id).chunks.exists())

    def test_public_result_read_does_not_transfer_the_retained_private_input_snapshot(self):
        from django.db.models import JSONField
        self.setup_actor()
        expected = self.preview()
        work = WikiRuleWork.objects.latest("created_at")
        chunk = work.chunks.get(position=0)
        marker = "private-actor-capture-padding:"
        chunk.outputs["capture"]["opaque_padding"] = marker + "x" * (1024 * 1024)
        chunk.save(update_fields=["outputs"])
        original = JSONField.from_db_value
        def inspect(field, value, expression, db):
            if isinstance(value, str) and marker in value:
                self.fail("A public result caller transferred the private capture body.")
            return original(field, value, expression, db)
        with patch.object(JSONField, "from_db_value", inspect):
            response = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json(), expected)

    def test_a_later_stance_change_does_not_invalidate_an_earlier_knowledge_question(self):
        from .wiki_preview_work import preview_result, run_claimed_preview
        self.setup_actor()
        observation = WikiObservation.objects.filter(observer_id=self.holder, assertion__isnull=False).first()
        command = {"holder_id": self.holder, "entry_id": self.holder, "field": "actual_rating", "value": "5",
            "qualifier_id": str(observation.assertion.qualifier_id), "from_tick": 0, "about_tick": 0}
        belief = self.apply({"op": "record_proposition", **command})
        expected = self.preview()
        original = WikiRuleWork.objects.latest("created_at")
        claims = []
        def hold(claim):
            claims.append(claim)
            return preview_result(self.world, self.owner.pk, claim.work_id)
        with patch("cgs.worlds.wiki_work_process.resume_isolated_preview", side_effect=hold):
            self.preview(status=202)
        self.apply({**command, "op": "change_belief", "previous_belief_id": belief, "from_tick": 6, "value": "20"})
        self.assertEqual(run_claimed_preview(claims[0]), expected)
        self.assertEqual(self.browser.get(self.path + "/rule-work/" + str(original.pk) + "/preview").json(), expected)
        self.assertEqual(self.preview(), expected)

    def test_observed_positive_link_is_known_but_unobserved_absence_and_later_persistence_are_open(self):
        from .test_wiki_expressions import call, literal
        self.setup_audience()
        place = self.entry("North gate", "place")
        self.discover(place, self.holder)
        fact = self.fact(self.holder, "located_in", place)
        definition = {"family": str(uuid4()), "entry": self.ability, "purpose": "feasibility", "result_domain": "feasibility",
            "roles": {"subject": "person"}, "registry": self.definition["registry"], "source": [], "effective": self.definition["effective"],
            "expression": call("O07", subject={"kind": "role", "name": "subject"}, field=literal("text", value="located_in"),
                target=literal("ref", ref={"id": place, "kind": "place"}), coverage=literal("boolean", value=True))}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": definition})
        self.lesson = self.teach("definition_revision", revision)
        request = self.request(bindings={"subject": {"id": self.holder, "kind": "person"}})
        self.assertEqual(self.preview(request)["outcome"]["value"]["kind"], "unknown")
        observation = self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion", "source_id": fact, "learned_at": 7, "about_tick": 0})
        result = self.preview({**request, "learned_by": 7})
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn({"id": observation, "kind": "observation"}, result["visible_dependencies"])
        self.assertEqual(self.preview({**request, "learned_by": 7, "tick": 1})["outcome"]["value"]["kind"], "unknown")

    def test_unrelated_private_evidence_cannot_change_result_counts_versions_or_public_frontier(self):
        from .models import WikiProposition
        self.setup_actor()
        before = self.preview()
        observation = WikiObservation.objects.filter(observer_id=self.holder, assertion__isnull=False).first()
        WikiObservation.objects.bulk_create([WikiObservation(observer_id=self.holder, assertion_id=observation.assertion_id,
            value="999", about_tick=0, learned_at=0, author_only=True) for _ in range(1000)])
        WikiProposition.objects.bulk_create([WikiProposition(holder_id=self.holder, subject_id=self.holder,
            field="actual_rating", qualifier_id=observation.assertion.qualifier_id, value="999", about_tick=0,
            from_tick=0, author_only=True) for _ in range(1000)])
        self.assertEqual(self.preview(), before)

    def test_read_only_editor_can_compute_but_revocation_hides_existing_artifact(self):
        from .tests import provision
        self.setup_actor()
        reader = provision("actor-reader")
        membership = WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", enabled=True, capabilities=[])
        self.browser, self.token = self.sign_in(reader)
        self.preview()
        work = WikiRuleWork.objects.filter(principal=reader).latest("created_at")
        response = self.post({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": "definition_revision", "source_id": self.revision, "learned_at": 5})
        self.assertEqual(response.status_code, 403)
        membership.enabled = False; membership.save(update_fields=["enabled"])
        response = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
        self.assertEqual(response.status_code, 404)

    def test_rollback_requires_a_compatible_reader_and_restores_actor_result_without_recomputing(self):
        from .wiki_preview_work import preview_result
        self.setup_actor()
        result = self.preview()
        work = WikiRuleWork.objects.latest("created_at")
        original_payload, original_result = deepcopy(work.payload), deepcopy(work.result)
        try:
            MigrationExecutor(connection).migrate([("worlds", "0051_bounded_author_previews")])
            work.refresh_from_db()
            self.assertEqual((work.kind, work.state), ("actor_archived_v2", "rejected"))
            self.assertEqual(work.result["error"]["code"], "COMPATIBLE_READER_REQUIRED")
            self.assertEqual(work.chunks.get(position=0).outputs["public"], result)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        work.refresh_from_db()
        self.assertEqual((work.kind, work.state), ("preview_actor", "complete"))
        self.assertEqual((work.payload, work.result), (original_payload, original_result))
        self.assertEqual(preview_result(self.world, self.owner.pk, work.pk), result)
