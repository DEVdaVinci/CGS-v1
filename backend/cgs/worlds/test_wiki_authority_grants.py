"""Authority must govern actual acquisition separately from retention."""
from copy import deepcopy
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from .models import MutationReceipt, WikiLearnedAbility, WikiWorld
from uuid import uuid4
from .test_wiki_authority import AuthorityTests, ref, text
from .test_wiki_expressions import call, quantity


def holder_roles(node):
    if isinstance(node, list):
        return [holder_roles(value) for value in node]
    if isinstance(node, dict):
        if node.get("kind") == "role" and node.get("name") == "subject":
            return {"kind": "role", "name": "holder"}
        return {key: holder_roles(value) for key, value in node.items()}
    return node


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AuthorityGrantTests(TransactionTestCase):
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
    amend = AuthorityTests.amend

    def qualification_corpus(self, *, retention=True):
        self.corpus()
        ability = self.entry("Ward Step", "ability")
        expression = holder_roles(deepcopy(self.rule_definition["expression"]))
        expression["bindings"]["operation"] = text("acquisition")
        acquisition, acquisition_definition = self.definition(ability, "acquisition", expression,
            roles={"holder": "character"}, result_domain="eligibility")
        target = {"target": ref("definition_revision", acquisition), "clause": ref("clause", self.b_clause["clause"]),
            "jurisdiction": ref("place", self.site), "operation": text("acquisition")}
        power_expression = deepcopy(self.power_definition["expression"])
        power_expression["bindings"].update(target)
        power, power_definition = self.definition(self.entry("Acquisition issuing power", "source"), "instrument",
            holder_roles(power_expression), roles={"holder": "character"}, result_domain="issuing_authority")
        waiver_expression = holder_roles(deepcopy(self.waiver_definition["expression"]))
        waiver_expression["args"][0]["args"][1] = ref("character", self.holder)
        waiver_expression["bindings"].update(target)
        waiver_expression["bindings"]["authority"] = ref("definition_family", power_definition["family"])
        waiver, unused = self.definition(self.entry("B acquisition waiver", "source"), "instrument", waiver_expression,
            roles={"holder": "character"}, result_domain="waiver", start=5, end=20)
        if retention:
            retention_expression = holder_roles(deepcopy(expression))
            retention_expression["bindings"]["operation"] = text("retention")
            self.definition(ability, "retention", retention_expression, roles={"holder": "character"}, result_domain="eligibility")
        return ability, acquisition, power, power_definition, waiver

    def test_real_grant_b_waiver_keeps_a_failed_and_does_not_waive_retention(self):
        ability, acquisition, unused, unused, unused = self.qualification_corpus()
        identity = self.apply({"op": "record_learned_ability", "character_id": self.holder,
            "ability_id": ability, "learned_at": 7, "policy": "flag"})
        grant = WikiLearnedAbility.objects.get(pk=identity)
        original = grant.evaluations.latest("source_edit")
        self.assertEqual(original.status, "failed")
        saved = deepcopy((original.rules, original.temporal_proof.snapshot))
        self.correct_a()
        current = grant.evaluations.latest("source_edit")
        self.assertEqual(current.status, "passed")
        self.assertEqual(grant.retention_evaluations.filter(from_tick__lte=7).latest("source_edit").status, "failed")
        original.refresh_from_db()
        self.assertEqual((original.rules, original.temporal_proof.snapshot), saved)
        reopened = next(row for row in self.article(self.holder, at=7)["learned_abilities"] if row["id"] == identity)
        self.assertEqual(reopened["evaluations"][0]["status"], "passed")
        self.assertNotEqual(current.pk, original.pk)
        from .wiki_temporal_grants import grant_answer_intervals
        with CaptureQueriesContext(connection) as queries:
            intervals, replayed = grant_answer_intervals(deepcopy(original.temporal_proof.snapshot))
        self.assertEqual(len(queries), 0)
        self.assertEqual(replayed, original.temporal_proof.snapshot)
        from .wiki_rule_preview import preview_rating_candidate
        request = {"kind": "preview", "version": 1, "purpose": "acquisition", "overlay": [],
            "subject": {"id": self.holder, "kind": "character"},
            "bindings": {"holder": {"id": self.holder, "kind": "character"}},
            "definition": {"kind": "saved", "revision": acquisition},
            "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 7}]}}}
        preview = preview_rating_candidate(self.world, self.owner.pk, request)
        self.assertEqual(preview["outcome"]["value"], {"kind": "boolean", "value": True})
        from unittest.mock import patch
        request["subject"] = {"id": self.bank, "kind": "character"}
        with patch("cgs.worlds.wiki_authority.authority_result", side_effect=AssertionError("Do not substitute the holder")):
            rejected = preview_rating_candidate(self.world, self.owner.pk, request)
        self.assertEqual(rejected["computation"], "unsupported")

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_exact_holder_enactment_changes_only_its_grant_and_preserves_joint_proofs(self):
        from .models import WikiRuleRevision
        from .test_wiki_expressions import literal
        ability, acquisition, unused, power_definition, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        other = self.entry("Tarin", "person")
        self.fact(other, "actual_rating", "5", qualifier_id=self.a)
        self.fact(other, "actual_rating", "5", qualifier_id=self.b)
        universal = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        universal.update(format_version=3, revision_intent={"kind": "amendment"})
        universal["expression"]["args"] = [literal("boolean", value=True)]
        prior = self.amend(waiver, universal)
        grants = [WikiLearnedAbility.objects.get(pk=self.apply({"op": "record_learned_ability", "character_id": holder,
            "ability_id": ability, "learned_at": 7, "policy": "flag"})) for holder in (self.holder, other)]
        original = [grant.evaluations.latest("source_edit") for grant in grants]
        self.assertEqual([row.status for row in original], ["passed", "passed"])
        power = deepcopy(power_definition["expression"])
        power["args"] = [call("O03.EQ", {"kind": "role", "name": "holder"}, ref("character", self.holder))]
        unused, scoped = self.definition(self.entry("Mira qualification issuing scope", "source"), "instrument", power,
            roles={"holder": "character"}, start=6, result_domain="issuing_authority")
        successor = deepcopy(universal)
        successor.update(format_version=4, enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        successor["expression"]["args"] = [literal("boolean", value=False)]
        successor["expression"]["bindings"].update(authority=ref("definition_family", scoped["family"]), issued_at=quantity("6", "tick"))
        successor["effective"]["terms"][0]["tick"] = 6
        self.amend(prior, successor)
        current = [grant.evaluations.latest("source_edit") for grant in grants]
        self.assertEqual([row.status for row in current], ["failed", "passed"])
        from .wiki_temporal_grants import grant_answer_intervals
        for row in [*original, *current]:
            saved = deepcopy(row.temporal_proof.snapshot)
            with CaptureQueriesContext(connection) as queries:
                intervals, replayed = grant_answer_intervals(saved)
            self.assertEqual(len(queries), 0)
            self.assertEqual(replayed, row.temporal_proof.snapshot)
        self.assertEqual(current[0].temporal_proof.snapshot["authorities"][0]["version"], 6)

    def test_interrupted_authority_grant_keeps_completed_family_and_input_prefix(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from .wiki_authority import authority_result
        from .wiki_retention_work import continuing_grant
        from .wiki_temporal_grants import compute_grant_question, grant_answer_intervals
        from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
        ability, acquisition, unused, unused, unused = self.qualification_corpus(retention=False)
        self.correct_a()
        # A second independent question makes completed-family reuse observable.
        from .models import WikiRuleRevision
        definition = deepcopy(WikiRuleRevision.objects.get(pk=acquisition).definition)
        expression = deepcopy(definition["expression"])
        self.definition(ability, "acquisition", expression, roles={"holder": "character"}, result_domain="eligibility")
        identity = self.apply({"op": "record_learned_ability", "character_id": self.holder,
            "ability_id": ability, "learned_at": 7, "policy": "flag"})
        grant = WikiLearnedAbility.objects.get(pk=identity)
        continuation = SimpleNamespace(identity=str(grant.pk), state={}, budget=WorkBudget(profile(worker=True)))
        calls = []
        def interrupted(*args, **kwargs):
            calls.append(args[2]["family"])
            if len(calls) == 2:
                raise WorkBudgetExceeded("nodes")
            return authority_result(*args, **kwargs)
        before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
        with continuing_grant(continuation), work_budget(continuation.budget), patch(
                "cgs.worlds.wiki_authority.authority_result", side_effect=interrupted):
            with self.assertRaises(WorkBudgetExceeded):
                compute_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
        state = continuation.state["temporal_acquisition"]
        self.assertEqual(len(state["authority_families"]), 1)
        saved_family = deepcopy(state["authority_families"][calls[0]])
        continuation.budget = WorkBudget(profile(worker=True))
        resumed = []
        def remaining(*args, **kwargs):
            resumed.append(args[2]["family"])
            return authority_result(*args, **kwargs)
        with continuing_grant(continuation), work_budget(continuation.budget), patch(
                "cgs.worlds.wiki_authority.authority_result", side_effect=remaining):
            intervals, proof = compute_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
        self.assertEqual(resumed, calls[1:])
        self.assertEqual(next(row for row in proof["authorities"] if row["definition"]["family"] == calls[0]), saved_family["capture"])
        self.assertNotIn("authority_families", continuation.state["temporal_acquisition"])
        self.assertEqual(len(proof["authorities"]), 2)
        with CaptureQueriesContext(connection) as queries:
            ignored, reopened = grant_answer_intervals(deepcopy(proof))
        self.assertEqual(len(queries), 0)
        self.assertEqual(reopened, proof)
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)

    def test_interrupted_authority_family_keeps_its_completed_temporal_field(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from .wiki_retention_work import continuing_grant
        from .wiki_temporal_grants import compute_grant_question, grant_answer_intervals
        from .wiki_temporal_inventory import read_author_inherited_temporal_slot
        from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
        ability, unused, unused, unused, unused = self.qualification_corpus(retention=False)
        self.correct_a()
        identity = self.apply({"op": "record_learned_ability", "character_id": self.holder,
            "ability_id": ability, "learned_at": 7, "policy": "flag"})
        grant = WikiLearnedAbility.objects.get(pk=identity)
        continuation = SimpleNamespace(identity=str(grant.pk), state={}, budget=WorkBudget(profile(worker=True)))
        calls = []
        def address(args, kwargs):
            return (str(args[2]), args[3], kwargs.get("qualifier_id"), kwargs.get("tick"), kwargs.get("occurrence_id"))
        def interrupted(*args, **kwargs):
            calls.append(address(args, kwargs))
            if len(calls) == 2:
                raise WorkBudgetExceeded("nodes")
            return read_author_inherited_temporal_slot(*args, **kwargs)
        with continuing_grant(continuation), work_budget(continuation.budget), patch(
                "cgs.worlds.wiki_temporal_inventory.read_author_inherited_temporal_slot", side_effect=interrupted):
            with self.assertRaises(WorkBudgetExceeded):
                compute_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
        families = continuation.state["temporal_acquisition"]["authority_families"]
        self.assertEqual(len(families), 1)
        state = next(iter(families.values()))
        self.assertEqual(len(state["inventory"]["temporal_reads"]), 1)
        continuation.budget = WorkBudget(profile(worker=True))
        resumed = []
        def remaining(*args, **kwargs):
            resumed.append(address(args, kwargs))
            self.assertNotEqual(address(args, kwargs), calls[0])
            return read_author_inherited_temporal_slot(*args, **kwargs)
        with continuing_grant(continuation), work_budget(continuation.budget), patch(
                "cgs.worlds.wiki_temporal_inventory.read_author_inherited_temporal_slot", side_effect=remaining):
            intervals, proof = compute_grant_question(grant, "acquisition", self.owner.pk, self.edit, tick=7)
        self.assertEqual(resumed[0], calls[1])
        with CaptureQueriesContext(connection) as queries:
            ignored, reopened = grant_answer_intervals(deepcopy(proof))
        self.assertEqual(len(queries), 0)
        self.assertEqual(reopened, proof)

    def test_legacy_and_authority_criteria_share_one_uncertain_rating_transition(self):
        from .test_wiki_temporal_authoring import TemporalAuthoringTests
        from .wiki_temporal_runtime import retire_runtime_logins
        from .wiki_temporal_grants import grant_answer_intervals
        from .wiki_rule_eligibility import RATING_REGISTRY_V1
        self.corpus()
        ability = self.entry("Contradictory acquisition", "ability")
        rating = call("O02", subject={"kind": "role", "name": "holder"}, field=text("actual_rating"), qualifier=ref("trait", self.a))
        self.definition(ability, "acquisition", call("O03.GE", rating, quantity("5", "rating_level")),
            roles={"holder": "character"}, registry=RATING_REGISTRY_V1, source=[])
        governed = call("O14.governed", call("O03.LT", rating, quantity("5", "rating_level")),
            issuer=ref("group", self.government), jurisdiction=ref("place", self.site), operation=text("acquisition"))
        self.definition(ability, "acquisition", governed, roles={"holder": "character"}, result_domain="eligibility")
        ceremony = self.apply({"op": "record_event", "name": "Rating transition", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 6})
        from .models import WikiAssertion
        closed = str(WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=self.a).pk)
        with TemporalAuthoringTests.runtime(self) as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            basis = {"basis": "world_authored_canon", "source_id": self.source}
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": ceremony,
                "entry_id": self.holder, "field": "actual_rating", "qualifier_id": self.a, "value": "10",
                "declaration": "value", "persistence": "standing", "end_assertion_id": closed, "end_relation": "same_boundary"})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": self.holder, "field": "actual_rating", "qualifier_id": self.a,
                "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
                "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 10}})
            identity = self.apply({"op": "record_learned_ability", "character_id": self.holder,
                "ability_id": ability, "learned_at": 5, "policy": "flag"})
            evaluation = WikiLearnedAbility.objects.get(pk=identity).evaluations.latest("source_edit")
            self.assertEqual(evaluation.status, "failed")
            self.assertEqual({row["status"] for row in evaluation.rules}, {"unresolved"})
            snapshot = deepcopy(evaluation.temporal_proof.snapshot)
            self.assertEqual(snapshot["intervals"][0]["conclusions"], ["failed"])
            self.assertGreaterEqual(len(snapshot["regions"]), 2)
            with CaptureQueriesContext(connection) as queries:
                intervals, replayed = grant_answer_intervals(snapshot)
            self.assertEqual(len(queries), 0)
            self.assertEqual(replayed, evaluation.temporal_proof.snapshot)

    def test_private_waiver_changes_do_not_disclose_qualification_until_reviewed_assessment_lesson(self):
        self.qualification_knowledge_pair()

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_private_exact_enactment_is_not_disclosed_until_a_reviewed_grant_lesson(self):
        self.qualification_knowledge_pair(enactment=True)

    def qualification_knowledge_pair(self, *, enactment=False):
        from .test_wiki_expressions import literal
        from .wiki_rule_eligibility import RATING_REGISTRY_V1
        ability, acquisition, power, power_definition, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        if enactment:
            from .models import WikiRuleRevision
            scoped = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
            scoped.update(format_version=4, revision_intent={"kind": "amendment"}, enactment={"kind": "exact_scope",
                "bindings": {"holder": {"kind": "character", "id": self.holder}}})
            waiver = self.amend(waiver, scoped)
        identity = self.apply({"op": "record_learned_ability", "character_id": self.holder,
            "ability_id": ability, "learned_at": 7, "policy": "flag"})
        grant = WikiLearnedAbility.objects.get(pk=identity)
        if enactment:
            self.assertEqual(grant.evaluations.latest("source_edit").temporal_proof.snapshot["authorities"][0]["version"], 6)
        resource = self.entry("Focus reserve", "resource")
        balance = self.fact(self.holder, "resource_amount", "12", qualifier_id=resource)
        self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion", "source_id": balance,
            "about_tick": 7, "learned_at": 8})
        use, unused = self.definition(ability, "use", call("O16", resource=ref("resource", resource), amount=quantity("4", resource)),
            roles={"holder": "character"}, registry=RATING_REGISTRY_V1, source=[], result_domain="proposed_effects")
        lesson = self.apply({"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "definition_revision",
            "source_id": use, "learned_at": 8})
        self.inline_preview_adapter.stop()
        def preview(learned):
            before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
            response = self.browser.post(self.path + "/actor-previews", {"kind": "actor_preview", "version": 2,
                "actor": self.holder, "definition_observation": lesson, "learned_by": learned, "tick": 7,
                "bindings": {"holder": {"id": self.holder, "kind": "character"}}}, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": str(uuid4())})
            self.assertEqual(response.status_code, 200, response.json())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
            import json
            for private in ("source_edit", "_audit", acquisition, power, waiver, self.source,
                    *map(str, grant.temporal_proofs.values_list("pk", flat=True))):
                self.assertNotIn(private, json.dumps(response.json()))
            if learned < 9:
                self.assertNotIn(identity, json.dumps(response.json()))
            return response.json()
        unknown = preview(8)
        self.assertEqual(unknown["reasons"][0]["code"], "GRANT_KNOWLEDGE_REQUIRED")
        power_definition.update(format_version=3, revision_intent={"kind": "amendment"})
        withdrawn = deepcopy(power_definition)
        withdrawn["expression"]["args"] = [literal("boolean", value=False)]
        power = self.amend(power, withdrawn)
        self.assertEqual(grant.evaluations.latest("source_edit").status, "failed")
        self.assertEqual(preview(8), unknown)
        power = self.amend(power, power_definition)
        self.assertEqual(grant.evaluations.latest("source_edit").status, "passed")
        disclosure = self.browser.post(self.path + "/artifact-disclosures", {"kind": "grant_assessment", "grant": identity, "tick": 7},
            content_type="application/json", headers={"X-CSRFToken": self.token})
        self.assertEqual(disclosure.status_code, 200, disclosure.json())
        self.assertEqual(disclosure.json()["disclosure"]["status"], "passed")
        self.apply({"op": "record_artifact_observation", "observer_id": self.holder, "source_kind": "grant_assessment",
            "source_id": identity, "assessment_tick": 7, "learned_at": 9, "disclosure_digest": disclosure.json()["digest"]})
        self.assertEqual(preview(8), unknown)
        permitted = preview(9)
        self.assertEqual(permitted["outcome"]["value"], {"kind": "boolean", "value": True})
        power = self.amend(power, withdrawn)
        self.assertEqual(grant.evaluations.latest("source_edit").status, "failed")
        self.assertEqual(preview(9), permitted)
        self.assertEqual(preview(8), unknown)
