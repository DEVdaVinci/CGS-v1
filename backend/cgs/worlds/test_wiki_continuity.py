"""Use the actual Wiki writer for identity, grant and destination evidence."""

from copy import deepcopy
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from . import test_wiki as wiki, test_wiki_world_law as laws
from .models import WikiGrantEvaluation, WikiLearnedAbility, WikiRuleEvaluation, WikiRuleRevision, WikiWorld
from .test_wiki_authority import ref, text
from .test_wiki_expressions import call, literal, quantity
from .test_wiki_rule_eligibility import ward_step_expression
from .wiki_continuity import REGISTRY, ROLES, capture_continuity, replay_continuity
from .wiki_preview_profiles import PREVIEW_RUNTIME_EPOCH
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    WIKI_WORLD_LAW_WRITES=True, WIKI_SCOPED_AUTHORITY_WRITES=True, WIKI_CONTINUITY_WRITES=True,
    WIKI_AUTHORITY_RUNTIME_EPOCH=PREVIEW_RUNTIME_EPOCH)
class ContinuityTests(TransactionTestCase):
    setUp = wiki.WikiTests.setUp
    sign_in = wiki.WikiTests.sign_in
    post = wiki.WikiTests.post
    apply = wiki.WikiTests.apply
    entry = wiki.WikiTests.entry
    fact = wiki.WikiTests.fact
    event = wiki.WikiTests.event
    article = wiki.WikiTests.article
    disclosure = laws.WorldLawTests.disclosure
    teach = laws.WorldLawTests.teach
    definition = laws.WorldLawTests.definition
    revise = laws.WorldLawTests.revise
    runtime = laws.WorldLawTests.runtime

    def law(self, operation, answer, kind="person", start=0):
        entry = self.entry(operation, "source")
        return self.definition(entry, "feasibility", call("O14.governed",
            call("O14.requirement", literal("boolean", value=answer), when_waived=literal("boolean", value=True)),
            governing_basis=text("world_law"), jurisdiction=ref("place", self.destination), operation=text(operation)),
            start=start, format_version=6, roles={"subject": kind}, result_domain="feasibility",
            revision_intent={"kind": "initial"})[1]["family"]

    def corpus(self):
        self.source = self.entry("Restoration charter", "source")
        original, derived = [self.entry(name, "person") for name in ("Original", "Identical traits")]
        origin, self.destination = [self.entry(name) for name in ("Origin", "Arrival")]
        a, b = [self.entry(name, "trait") for name in ("Focus", "Technique")]
        ability = self.entry("Ward Step", "ability")
        for subject in (original, derived):
            self.fact(subject, "actual_rating", "5", qualifier_id=a)
            self.fact(subject, "actual_rating", "10", qualifier_id=b)
        self.fact(original, "located_in", origin)
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict",
            "definition": {"family": str(uuid4()), "entry": ability, "purpose": "acquisition",
                "roles": {"holder": "character"}, "registry": RATING_REGISTRY_V1, "source": [],
                "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
                "expression": ward_step_expression(a, b)}})
        self.grant = self.apply({"op": "record_learned_ability", "character_id": original,
            "ability_id": ability, "learned_at": 5, "policy": "strict"})
        return {"transition": "relocation", "occurrence": self.event("Destructive relocation", 8),
            "subject": original, "derived_subject": derived, "origin": origin, "destination": self.destination,
            "old_body": str(uuid4()), "new_body": str(uuid4()), "ability": ability, "source": self.source,
            "identity_law": None, "destination_law": None, "inheritance_law": None, "register_complete": True}

    def assess(self, inputs, **changes):
        with transaction.atomic():
            snapshot = capture_continuity(WikiWorld.objects.get(pk=self.world), self.owner.pk, {**inputs, **changes})
        with CaptureQueriesContext(connection) as queries:
            result = replay_continuity(deepcopy(snapshot))
        self.assertEqual(len(queries), 0)
        return result

    def question(self, inputs, **laws):
        revision, unused = self.definition(inputs["ability"], "feasibility", call("O14.continuity",
            transition=text(inputs["transition"]), **{role: ref("definition_family", family) for role, family in laws.items()}),
            registry=REGISTRY, roles=ROLES, result_domain="feasibility")
        bindings = {key: {"kind": kind, "id": inputs[key]} for key, kind in ROLES.items()}
        bindings["register_source"] = bindings["source"]
        return {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": inputs["subject"],
            "occurrence_id": inputs["occurrence"], "bindings": bindings, "policy": "flag"}

    def test_saved_distinct_grant_wakes_on_new_holder_evidence_without_transfer(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            inputs = self.corpus()
            command = self.question(inputs, identity_law=self.law("Distinct at restoration", False))
            rejected = self.post({**command, "policy": "strict"})
            self.assertEqual(rejected.status_code, 422, rejected.content)
            self.assertFalse(WikiRuleEvaluation.objects.exists())
            before = WikiRuleEvaluation.objects.get(pk=self.apply(command))
            self.assertEqual(before.result["outcome"]["value"], {"kind": "boolean", "value": False})
            archived = deepcopy(before.snapshots)
            successor = self.apply({"op": "record_learned_ability", "character_id": inputs["derived_subject"],
                "ability_id": inputs["ability"], "learned_at": 8, "policy": "strict"})
            after = WikiRuleEvaluation.objects.filter(check_id=before.check_id).latest("source_edit")
            self.assertNotEqual(after.pk, before.pk)
            self.assertEqual(after.result["outcome"]["value"], {"kind": "boolean", "value": True})
            self.assertEqual(after.snapshots[0]["decision"]["alternatives"][0]["direct_grant"], successor)
            before.refresh_from_db()
            self.assertEqual(before.snapshots, archived)
            with self.assertNumQueries(0):
                for row in (before, after):
                    self.assertEqual(replay_continuity(row.snapshots[0]), row.snapshots[0]["decision"])
            history = self.article(inputs["subject"], 8)["rule_evaluations"]
            self.assertIn(str(after.pk), {row["id"] for row in history})
            self.assertEqual(next(row for row in history if row["id"] == str(after.pk))["snapshots"],
                [after.snapshots[0]["summary"]])
            for article in ("ability", "derived_subject", "subject"):
                link = self.browser.get(self.path + "/entries/" + inputs[article]).json()
                self.assertNotIn("continuity_assessments", link)
                self.assertEqual([row["id"] for row in link["article"]["rule_evaluations"]], [str(after.pk), str(before.pk)])
                page = self.browser.get(self.path + "/entries/" + inputs[article] + "/operational-history",
                    {"base_edit": self.edit}).json()
                self.assertEqual([row["id"] for row in page["history"]], [str(after.pk), str(before.pk)])
                self.assertNotIn(command["revision_id"], [row["id"] for row in link["operational_rules"]])

    def test_queued_assessment_is_private_until_published_once_and_reopens_both_branches(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            inputs = self.corpus()
            command = self.question(inputs)
            key = uuid4()
            with override_settings(WIKI_INTERACTIVE_NODES=1):
                reply = self.post(command, key=key)
            self.assertEqual(reply.status_code, 202, reply.content)
            self.assertFalse(WikiRuleEvaluation.objects.exists())
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
            for _ in range(12):
                reply = self.post(command, key=key)
                if reply.status_code != 202:
                    break
            self.assertEqual(reply.status_code, 200, reply.content)
            self.assertEqual(self.post(command, key=key).json(), reply.json())
            check = WikiRuleEvaluation.objects.get()
            self.assertEqual(str(check.pk), reply.json()["record_id"])
            self.assertEqual(check.source_edit, self.edit + 1)
            self.assertEqual(check.result["outcome"]["value"]["kind"], "unknown")
            self.assertEqual([case["use"] for case in check.snapshots[0]["decision"]["alternatives"]], [True, False])

    @override_settings(WIKI_AUTHORITY_KNOWLEDGE_WRITES=True)
    def test_private_identity_assessment_and_permitted_governing_lesson(self):
        from .wiki_actor_preview import evaluate_actor
        from .wiki_authority_knowledge import ACTOR_WORLD_LAW_PROFILE
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            inputs = self.corpus()
            self.holder = inputs["subject"]
            family = self.law("Original identity continues", True)
            command = self.question(inputs, identity_law=family)
            def read():
                response = self.browser.get(self.path + "/entries/" + self.holder, {"view_as": self.holder, "at": 8})
                self.assertEqual(response.status_code, 200, response.content)
                return response.json()
            hidden = read()
            saved = self.apply(command)
            self.assertEqual(hidden, read())
            self.assertNotIn("continuity_assessments", hidden)
            self.assertNotIn("continuity_questions", hidden)
            revision = WikiRuleRevision.objects.get(family_id=family)
            lesson = self.teach(str(revision.pk), learned=9)
            request = {"kind": "actor_preview", "version": 2, "actor": self.holder, "definition_observation": lesson,
                "learned_by": 9, "tick": 8, "bindings": {"subject": {"id": self.holder, "kind": "person"}},
                "_actor_profile": ACTOR_WORLD_LAW_PROFILE, "_authority_source_edit": self.edit}
            permitted = evaluate_actor(self.world, self.owner.pk, request)["public"]
            self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": True})
            self.assertIn({"kind": "artifact_observation", "id": lesson}, permitted["visible_dependencies"])
            for private in (saved, self.grant, inputs["old_body"], inputs["new_body"], inputs["derived_subject"], "source_edit"):
                self.assertNotIn(private, str(permitted))

    def test_identity_access_and_destination_are_independent(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            inputs = self.corpus()
            archived = WikiGrantEvaluation.objects.filter(grant_id=self.grant).values().get()
            self.assertEqual(archived["status"], "passed")
            continues = self.law("Subject continues", True)
            distinct = self.law("Separate subject", False)
            barred = self.law("Use at destination", False, kind="place")
            future = self.law("Future continuity", True, start=9)
            inherited = self.law("Admit derived holder", True)
            for law in (None, future):
                result = self.assess(inputs, identity_law=law)
                self.assertEqual(result["identity"], "unresolved")
                self.assertEqual([case["use"] for case in result["alternatives"]], [True, False])
            kept, = self.assess(inputs, identity_law=continues, destination_law=barred)["alternatives"]
            self.assertEqual((kept["subject"], kept["direct_grant"], kept["ends_body"]),
                (inputs["subject"], self.grant, inputs["old_body"]))
            self.assertEqual((kept["access"], kept["use"]), (True, False))
            copy, = self.assess(inputs, identity_law=distinct)["alternatives"]
            self.assertEqual((copy["subject"], copy["derived_from"], copy["access"]),
                (inputs["derived_subject"], inputs["subject"], False))
            incomplete, = self.assess(inputs, identity_law=distinct, register_complete=False)["alternatives"]
            self.assertIsNone(incomplete["access"])
            clone, = self.assess(inputs, transition="clone", inheritance_law=inherited)["alternatives"]
            self.assertEqual((clone["ends_body"], clone["direct_grant"], clone["inherited_access"]), (None, None, True))
            restored, = self.assess(inputs, transition="restoration", identity_law=continues)["alternatives"]
            self.assertEqual(restored["direct_grant"], self.grant)
            self.assertEqual(WikiGrantEvaluation.objects.filter(pk=archived["id"]).values().get(), archived)
            self.assertEqual(list(WikiLearnedAbility.objects.values_list("character_id", flat=True)),
                [WikiLearnedAbility.objects.get(pk=self.grant).character_id])
            self.assertEqual(str(WikiLearnedAbility.objects.get(pk=self.grant).character_id), inputs["subject"])

    def test_rejected_self_adoption_preserves_distinct_identity_until_independent_adoption(self):
        with self.runtime() as (operator, previous, retired):
            retire_runtime_logins(operator, retired_roles=[retired], database=connection.settings_dict["NAME"])
            inputs = self.corpus()
            family = self.law("Continue subject", False)
            original = WikiRuleRevision.objects.get(family_id=family)
            command = self.question(inputs, identity_law=family)
            saved = WikiRuleEvaluation.objects.get(pk=self.apply(command))
            prior = deepcopy(saved.snapshots)
            findings = WikiRuleEvaluation.objects.filter(check_id=saved.check_id)
            office = self.entry("Assembly", "group")
            def enact(previous, *, circular):
                power = str(uuid4())
                chain = {"authority": ref("definition_family", power), "chain_policy": text("issuance")} if circular else {}
                self.definition(self.entry("Contested power" if circular else "Independent power", "source"), "instrument",
                    call("O14.delegation" if circular else "O14.root", literal("boolean", value=True),
                        issuer=ref("group", office), recipient=ref("group", office), issued_at=quantity("4", "tick"),
                        target=ref("definition_revision", original.pk), clause=ref("clause", original.definition["expression"]["clause"]),
                        jurisdiction=ref("place", self.destination), operation=text("Continue subject"), permission=text("enact"),
                        can_delegate=literal("boolean", value=True), **chain),
                    roles=original.definition["roles"], family=power, result_domain="issuing_authority", policy="flag")
                draft = deepcopy(original.definition)
                draft["effective"]["terms"][0]["tick"] = 6
                draft["revision_intent"] = {"kind": "amendment"}
                draft["expression"]["args"][0]["args"][0] = literal("boolean", value=True)
                draft["expression"]["bindings"].update(enacted_by=ref("group", office),
                    adoption_target=ref("definition_revision", original.pk), adoption_authority=ref("definition_family", power),
                    adopted_at=quantity("6", "tick"), adoption_policy=text("issuance"))
                return self.revise(str(previous), draft)
            rejected = enact(original.pk, circular=True)
            retained = findings.latest("source_edit").snapshots[0]
            self.assertEqual(retained["decision"]["identity"], "distinct")
            self.assertEqual(retained["summary"]["identity_law"]["governing"], [str(original.pk)])
            self.assertIn("LAW_ADOPTION_REJECTED", retained["summary"]["identity_law"]["reasons"])
            approved = enact(rejected, circular=False)
            current = findings.latest("source_edit").snapshots[0]
            self.assertEqual(current["decision"]["identity"], "continuing")
            self.assertEqual(current["decision"]["alternatives"][0]["direct_grant"], self.grant)
            self.assertEqual(current["summary"]["identity_law"]["governing"], [approved])
            saved.refresh_from_db()
            self.assertEqual(saved.snapshots, prior)
