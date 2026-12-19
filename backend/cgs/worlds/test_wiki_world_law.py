"""Class scope, impersonal governing law and captured history through the writer."""

from copy import deepcopy
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from . import test_wiki as wiki_fixtures, test_wiki_actor_authority as actor_fixtures
from . import test_wiki_authority as authority_fixtures, test_wiki_preview_work as preview_fixtures
from . import test_wiki_temporal_authoring as temporal_fixtures
from .models import MutationReceipt, WikiLearnedAbility, WikiRuleEvaluation, WikiRuleRevision, WikiRuleWork, WikiWorld
from .test_wiki_authority import ref, text
from .test_wiki_expressions import call, literal, quantity
from .wiki_authority import replay_authority_question
from .wiki_operational_rules import check_status
from .wiki_preview_profiles import PREVIEW_RUNTIME_EPOCH
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    WIKI_WORLD_LAW_WRITES=True, WIKI_SCOPED_AUTHORITY_WRITES=True,
    WIKI_AUTHORITY_RUNTIME_EPOCH=PREVIEW_RUNTIME_EPOCH)
class WorldLawTests(TransactionTestCase):
    setUp = wiki_fixtures.WikiTests.setUp
    sign_in = wiki_fixtures.WikiTests.sign_in
    post = wiki_fixtures.WikiTests.post
    apply = wiki_fixtures.WikiTests.apply
    entry = wiki_fixtures.WikiTests.entry
    fact = wiki_fixtures.WikiTests.fact
    article = wiki_fixtures.WikiTests.article
    definition = authority_fixtures.AuthorityTests.definition
    runtime = temporal_fixtures.TemporalAuthoringTests.runtime
    disclosure = actor_fixtures.ActorAuthorityTests.disclosure
    teach = actor_fixtures.ActorAuthorityTests.teach
    finish = preview_fixtures.PreviewWorkTests.finish

    def check(self, revision, subject, tick=7):
        identity = self.apply({"op": "record_rule_evaluation", "revision_id": revision,
            "subject_id": subject, "tick": tick, "policy": "flag"})
        return WikiRuleEvaluation.objects.get(pk=identity)

    def law(self, target, *, cutoff=None, field="character_class", ability=None, satisfied=False):
        terms = [{"kind": "lower", "tick": 0, "inclusive": True}]
        if cutoff is not None:
            terms.append({"kind": "relative", "event": cutoff, "order": "before"})
        purpose = "acquisition" if ability else "compliance"
        roles = {"holder": "character"} if ability else {"subject": "person"}
        return self.definition(ability or self.site, purpose, call("O14.governed",
            call("O14.requirement", literal("boolean", value=satisfied), when_waived=literal("boolean", value=True)),
            governing_basis=text("world_law"), scope_field=text(field), scope_class=ref("class", target),
            jurisdiction=ref("place", self.site), operation=text("acquisition" if ability else "entry")),
            format_version=6, roles=roles, result_domain="eligibility" if ability else "compliance", revision_intent={"kind": "initial"},
            effective={"kind": "constraints", "terms": terms})

    def revise(self, previous, definition):
        return self.apply({"op": "save_definition_revision", "version": 1, "supersedes": previous,
            "definition": definition, "policy": "flag"})

    def test_saved_impersonal_law_joins_class_scope_to_the_same_cutoff(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.source = self.entry("Original law text", "source")
            self.site = self.entry("Gate")
            target = self.entry("Covered Class", "class")
            other_class = self.entry("Other Class", "class")
            member, nonmember, unclassified, changing = [self.entry(name, "person") for name in
                ("Member", "Other Class member", "Unclassified", "Changing Class")]
            self.fact(member, "character_class", target)
            self.fact(nonmember, "character_class", other_class)
            prior = self.fact(changing, "character_class", other_class)
            revision, definition = self.law(target)
            self.assertEqual(WikiRuleRevision.objects.get(pk=revision).definition, definition)
            self.assertNotIn("issuer", definition["expression"]["bindings"])

            first, second, third = [self.check(revision, subject) for subject in (member, nonmember, unclassified)]
            self.assertEqual([check_status(row.result) for row in (first, second, third)], ["failed", "outside", "unresolved"])
            self.assertEqual(third.result["applicability"], "undetermined")
            self.assertIn("LAW_CLASS_SCOPE_UNRESOLVED", [row["code"] for row in third.result["reasons"]])
            self.assertEqual(first.snapshots[0]["version"], 7)
            original = deepcopy((first.result, first.snapshots))

            cutoff = self.apply({"op": "record_event", "name": "Conversion and cutoff", "date_precision": "bounded",
                "tick": None, "start_tick": 4, "end_tick": 8})
            basis = {"basis": "world_authored_canon", "source_id": self.source}
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": cutoff,
                "entry_id": changing, "field": "character_class", "qualifier_id": None, "value": target,
                "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": changing, "field": "character_class",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": cutoff}, "through": {"kind": "tick", "tick": 10}})
            temporary, unused = self.law(target, cutoff=cutoff)
            bound = self.check(temporary, changing)
            self.assertEqual(check_status(bound.result), "outside")
            self.assertGreaterEqual(len(bound.snapshots[0]["regions"]), 2)
            self.assertEqual({row["details"]["result"]["applicability"] for row in bound.snapshots[0]["regions"]}, {"outside"})

            first.refresh_from_db()
            self.assertEqual((first.result, first.snapshots), original)
            with CaptureQueriesContext(connection) as queries:
                for check in (first, bound):
                    result, dependencies = replay_authority_question(check.snapshots[0])
                    self.assertEqual((result, dependencies), (check.result, check.dependencies))
            self.assertEqual(len(queries), 0)
            article = self.article(member, 7)
            self.assertIn(str(first.pk), {row["id"] for row in article["rule_evaluations"]})
            history = self.browser.get(self.path + f"/entries/{member}/operational-history", {"base_edit": self.edit})
            self.assertEqual(history.status_code, 200, history.content)
            self.assertIn(str(first.pk), {row["id"] for row in history.json()["history"]})

    def test_additional_class_rechecks_unknown_and_proved_absence(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.source = self.entry("Additional Class law text", "source")
            self.site = self.entry("Gate")
            target = self.entry("Covered Class", "class")
            member = self.entry("Potential additional Class member", "person")
            revision, unused = self.law(target, field="extra_class")
            original = self.check(revision, member)
            self.assertEqual(check_status(original.result), "unresolved")
            saved = deepcopy((original.result, original.snapshots))
            self.apply({"op": "record_history_coverage", "basis": "world_authored_canon", "source_id": self.source,
                "entry_id": member, "field": "extra_class", "member_value": target, "selection": "slot",
                "scope": "all_producers", "initial_state_complete": True,
                "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 10}})
            checks = WikiRuleEvaluation.objects.filter(check_id=original.check_id)
            self.assertEqual(check_status(checks.latest("source_edit").result), "outside")
            self.fact(member, "extra_class", target)
            self.assertEqual(check_status(checks.latest("source_edit").result), "failed")
            original.refresh_from_db()
            self.assertEqual((original.result, original.snapshots), saved)

    def test_grounded_lawmaking_preserves_prior_qualification_and_rejects_self_adoption(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.source = self.entry("Original Class law", "source")
            self.site = self.entry("Jurisdiction")
            target = self.entry("Guard Class", "class")
            true_office, false_office = [self.entry(name, "group") for name in ("Assembly", "Self-appointed office")]
            ability = self.entry("Ward Step", "ability")
            holders = [self.entry(name, "person") for name in ("Earlier holder", "Later holder")]
            for holder in holders:
                self.fact(holder, "character_class", target)
            original, definition = self.law(target, ability=ability, satisfied=True)

            grants = [WikiLearnedAbility.objects.get(pk=self.apply({"op": "record_learned_ability", "character_id": holder,
                "ability_id": ability, "learned_at": tick, "policy": "flag"})) for holder, tick in zip(holders, (4, 7))]
            findings = [grant.evaluations.latest("source_edit") for grant in grants]
            self.assertEqual([row.status for row in findings], ["passed", "passed"])
            saved = [deepcopy((row.rules, row.temporal_proof.snapshot)) for row in findings]
            target_metadata = {"target": ref("definition_revision", original),
                "clause": ref("clause", definition["expression"]["clause"]),
                "jurisdiction": ref("place", self.site), "operation": text("acquisition"),
                "permission": text("enact"), "can_delegate": literal("boolean", value=True)}

            def issuing_power(name, office, op, **metadata):
                family = metadata.pop("family", str(uuid4()))
                return self.definition(self.entry(name, "source"), "instrument", call(op, literal("boolean", value=True),
                    issuer=ref("group", office), recipient=ref("group", office), issued_at=quantity("0", "tick"),
                    **target_metadata, **metadata), roles=definition["roles"], family=family, result_domain="issuing_authority")[1]

            def amendment(office, family, tick):
                draft = deepcopy(definition)
                draft["revision_intent"] = {"kind": "amendment"}
                draft["effective"]["terms"][0]["tick"] = tick
                draft["expression"]["args"][0]["args"][0] = literal("boolean", value=False)
                draft["expression"]["bindings"].update(enacted_by=ref("group", office),
                    adoption_target=ref("definition_revision", original), adoption_authority=ref("definition_family", family),
                    adopted_at=quantity(str(tick), "tick"), adoption_policy=text("issuance"))
                return draft

            cyclic = str(uuid4())
            issuing_power("Self-authorizing adoption", false_office, "O14.delegation", family=cyclic,
                authority=ref("definition_family", cyclic), chain_policy=text("issuance"))
            rejected = self.revise(original, amendment(false_office, cyclic, 5))
            retained = grants[1].evaluations.latest("source_edit")
            self.assertEqual(retained.status, "passed")
            self.assertEqual(retained.rules[0]["revision_id"], original)
            self.assertIn("LAW_ADOPTION_REJECTED", {row["code"] for case in retained.rules[0]["authority"]["cases"]
                for row in case["reasons"]})

            grounded = issuing_power("Independent Class lawmaking", true_office, "O14.root")
            enacted = self.revise(rejected, amendment(true_office, grounded["family"], 6))
            current = [grant.evaluations.latest("source_edit") for grant in grants]
            self.assertEqual([row.status for row in current], ["passed", "failed"])
            self.assertEqual([row.rules[0]["revision_id"] for row in current], [original, enacted])
            self.assertIn("LAW_ADOPTION_PROVEN", {row["code"] for case in current[1].rules[0]["authority"]["cases"]
                for row in case["reasons"]})
            corrected = deepcopy(definition)
            corrected["source"] = [{"kind": "source", "id": self.entry("Corrected original citation", "source")}]
            corrected["revision_intent"] = {"kind": "correction", "corrects": original}
            correction = self.revise(enacted, corrected)
            reopened = [grant.evaluations.latest("source_edit") for grant in grants]
            self.assertEqual([row.status for row in reopened], ["passed", "failed"])
            self.assertEqual([row.rules[0]["revision_id"] for row in reopened], [correction, enacted])
            for finding, original_packet in zip(findings, saved):
                finding.refresh_from_db()
                self.assertEqual((finding.rules, finding.temporal_proof.snapshot), original_packet)

    @override_settings(WIKI_AUTHORITY_KNOWLEDGE_WRITES=True)
    def test_lawmaking_power_requires_its_issuance_at_adoption(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.site = self.entry("Jurisdiction")
            self.source = self.entry("Contemporary legal record", "source")
            target = self.entry("Covered Class", "class")
            holder = self.entry("Class member", "person")
            self.holder = holder
            issuer = self.entry("Lawmaker", "group")
            membership = self.fact(holder, "character_class", target)

            def scenario(issued, token):
                original, law = self.law(target)
                power_id, power = self.definition(self.entry("Lawmaking power " + token, "source"), "instrument",
                    call("O14.root", literal("boolean", value=True), issuer=ref("group", issuer), recipient=ref("group", issuer),
                        jurisdiction=ref("place", self.site), operation=text("entry"), target=ref("definition_revision", original),
                        clause=ref("clause", law["expression"]["clause"]), permission=text("enact"), issued_at=issued),
                    start=0, result_domain="issuing_authority")

                def adopt(previous, tick):
                    amended = deepcopy(law)
                    amended["revision_intent"] = {"kind": "amendment"}
                    amended["effective"]["terms"][0]["tick"] = tick
                    amended["expression"]["args"][0]["args"][0] = literal("boolean", value=True)
                    amended["expression"]["bindings"].update(enacted_by=ref("group", issuer),
                        adoption_target=ref("definition_revision", original), adoption_authority=ref("definition_family", power["family"]),
                        adopted_at=quantity(str(tick), "tick"), adoption_policy=text("issuance"))
                    return self.revise(previous, amended)

                return original, power_id, adopt

            original, power, adopt = scenario(quantity("9", "tick"), "at nine")
            prior = self.check(original, holder, 7)
            frozen = deepcopy((prior.result, prior.snapshots))
            rejected = adopt(original, 6)
            rejected_checks = [self.check(rejected, holder, tick) for tick in (7, 10)]
            self.assertEqual([check_status(row.result) for row in rejected_checks], ["failed", "failed"])
            self.assertIn("LAW_POWER_NOT_YET_ISSUED", [reason["code"] for reason in rejected_checks[0].result["reasons"]])
            self.teach(original, learned=8)
            lesson = self.teach(rejected, learned=8)
            self.apply({"op": "record_observation", "observer_id": holder, "source_kind": "assertion",
                "source_id": membership, "about_tick": 7, "learned_at": 8})

            def actor(learned):
                from .wiki_actor_preview import evaluate_actor
                return evaluate_actor(self.world, self.owner.pk, {"kind": "actor_preview", "version": 2, "actor": holder,
                    "definition_observation": lesson, "learned_by": learned, "tick": 7,
                    "bindings": {"subject": {"id": holder, "kind": "person"}},
                    "_actor_profile": "actor-authority-v2.11", "_authority_source_edit": self.edit})["public"]

            before_lesson = actor(8)
            self.assertEqual(before_lesson["outcome"]["value"]["kind"], "unknown")
            authorized = adopt(rejected, 9)
            self.assertEqual(check_status(self.check(authorized, holder, 9).result), "passed")
            self.assertEqual(check_status(self.check(authorized, holder, 7).result), "failed")
            self.assertEqual(actor(8), before_lesson)
            power_lesson = self.teach(power, learned=9)
            permitted = actor(9)
            self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": False})
            self.assertIn("LAW_POWER_NOT_YET_ISSUED", [reason["code"] for reason in permitted["reasons"]])
            self.assertIn({"kind": "artifact_observation", "id": power_lesson}, permitted["visible_dependencies"])
            self.assertEqual(actor(8), before_lesson)
            self.assertNotIn(authorized, str(permitted))
            self.assertNotIn("source_edit", str(permitted))
            prior.refresh_from_db()
            self.assertEqual((prior.result, prior.snapshots), frozen)

            occurrence = self.apply({"op": "record_event", "name": "Issuance between five and eight", "date_precision": "bounded",
                "tick": None, "start_tick": 5, "end_tick": 8})
            original, unused, adopt = scenario(ref("occurrence", occurrence), "at an uncertain occurrence")
            amended = adopt(original, 6)
            conditional = self.check(amended, holder, 7)
            self.assertEqual(check_status(conditional.result), "unresolved")
            self.assertEqual({row["value"]["value"]["value"] for row in conditional.snapshots[0]["regions"]}, {True, False})
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(replay_authority_question(conditional.snapshots[0]), (conditional.result, conditional.dependencies))
            self.assertEqual(len(queries), 0)

    @override_settings(WIKI_AUTHORITY_KNOWLEDGE_WRITES=True)
    def test_actor_real_child_needs_permitted_class_knowledge(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.source = self.entry("Original Class law", "source")
            self.site = self.entry("Jurisdiction")
            target = self.entry("Covered Class", "class")
            self.holder = self.entry("Mira", "person")
            revision, unused = self.law(target)
            lesson = self.teach(revision, learned=5)
            self.inline_preview_adapter.stop()

            def canon():
                return WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()

            def preview(learned):
                before = canon()
                key = str(uuid4())
                request = {"kind": "actor_preview", "version": 2, "actor": self.holder, "definition_observation": lesson,
                    "learned_by": learned, "tick": 7, "bindings": {"subject": {"id": self.holder, "kind": "person"}}}
                response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
                    headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
                self.assertIn(response.status_code, (200, 202), response.json())
                work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=key)
                result = response.json() if response.status_code == 200 else self.finish(work)
                work.refresh_from_db()
                self.assertTrue(work.process_attempts.filter(return_code=0).exists())
                self.assertIsNone(work.original_receipt_id)
                self.assertEqual(work.payload["request"]["_actor_profile"], "actor-authority-v2.11")
                self.assertEqual(work.chunks.get(position=0).outputs["capture"]["authority"]["version"], 7)
                attempts = work.process_attempts.count()
                reopened = self.browser.get(self.path + f"/rule-work/{work.pk}/preview")
                self.assertEqual(reopened.status_code, 200, reopened.json())
                self.assertEqual(reopened.json(), result)
                self.assertEqual(work.process_attempts.count(), attempts)
                self.assertEqual(canon(), before)
                return result

            unknown = preview(5)
            self.assertEqual(unknown["outcome"]["value"]["kind"], "unknown")
            private_class = self.fact(self.holder, "character_class", target, author_only=True)
            self.assertEqual(preview(5), unknown)
            belief = self.apply({"op": "record_proposition", "holder_id": self.holder, "entry_id": self.holder,
                "field": "character_class", "value": target, "about_tick": 7, "from_tick": 6})
            self.assertEqual(preview(5), unknown)
            permitted = preview(6)
            self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": False})
            self.assertIn({"kind": "artifact_observation", "id": lesson}, permitted["visible_dependencies"])
            self.assertIn({"kind": "belief", "id": belief}, permitted["visible_dependencies"])
            for identity in (private_class, self.source, "source_edit", "_audit"):
                self.assertNotIn(identity, str(permitted))
