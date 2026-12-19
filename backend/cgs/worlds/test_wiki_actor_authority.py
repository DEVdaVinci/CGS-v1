"""Independent authority knowledge starts with an explicit reviewed lesson."""
from copy import deepcopy
from unittest.mock import patch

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

    def test_permission_decision_requires_permitted_facts_and_issuing_evidence(self):
        from .wiki_actor_preview import evaluate_actor
        self.corpus(purpose="decision")
        self.correct_a()
        lesson = self.teach(self.rule)
        def evaluate(learned):
            request = self.actor_request(lesson, learned)
            request["bindings"] = {"subject": {"kind": "person", "id": self.holder}}
            return evaluate_actor(self.world, self.owner.pk, request)["public"]
        hidden = evaluate(8)
        self.assertEqual(hidden["outcome"]["type"], "decision")
        self.assertEqual(hidden["outcome"]["value"]["kind"], "unknown")
        for qualifier in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=qualifier)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 9})
        disclosed = [self.teach(revision, learned=9) for revision in (self.power, self.waiver)]
        self.assertEqual(evaluate(8), hidden)
        decision = evaluate(9)
        self.assertEqual(decision["outcome"], {"type": "decision", "value": {"kind": "boolean", "value": True}})
        for lesson_id in disclosed:
            self.assertIn({"kind": "artifact_observation", "id": lesson_id}, decision["visible_dependencies"])
        self.assertNotIn("source_edit", str(decision))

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
        retained_request=self.actor_request(lesson,9)
        retained_request['_actor_profile']='actor-authority-v2.3'
        retained_before=evaluate_actor(self.world,self.owner.pk,retained_request)['public']
        for tick in (4,9):
            self.apply({'op':'record_event_report','event_id':opening,'observer_id':self.holder,'title':'Irrelevant report '+str(tick),'learned_at':9,'reported_tick':tick})
        after=evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson,9))['public']
        self.assertEqual(after,before)
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,retained_request)['public'],retained_before)
        self.assertEqual(retained_before['outcome']['value'],{'kind':'boolean','value':True})
        legacy_request=self.actor_request(lesson,9)
        legacy_request['_actor_profile']='actor-authority-v2.2'
        legacy=evaluate_actor(self.world,self.owner.pk,legacy_request)['public']
        self.assertEqual(legacy['outcome']['value']['kind'],'unknown')
        self.assertEqual(legacy['outcome']['value']['reason'],'Conflicting temporal evidence.')

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def initial_correction_case(self, *, amendment_from=6):
        from .test_wiki_authority import literal, quantity
        unused,question,power,power_definition,waiver=self.qualification_corpus(retention=False)
        self.correct_a()
        original=deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        amendment=deepcopy(original)
        amendment.update(format_version=4,revision_intent={'kind':'amendment'},enactment={'kind':'exact_scope','bindings':{'holder':{'kind':'character','id':self.holder}}})
        amendment['effective']['terms'][0]['tick']=amendment_from
        amendment['expression']['bindings']['issued_at']=quantity(str(amendment_from),'tick')
        amendment['expression']['args']=[literal('boolean',value=False)]
        intervening=self.amend(waiver,amendment)
        correction=deepcopy(original)
        correction.update(format_version=4,revision_intent={'kind':'correction','corrects':waiver},enactment={'kind':'universal_scope'})
        correction['effective']['terms'][1]['tick']=22
        corrected=self.amend(intervening,correction)
        lesson=self.teach(question)
        self.teach(power)
        correction_lesson=self.teach(corrected)
        for identity in (self.a,self.b):
            fact=WikiAssertion.objects.get(entry_id=self.holder,field='actual_rating',qualifier_id=identity)
            self.apply({'op':'record_observation','observer_id':self.holder,'source_kind':'assertion','source_id':str(fact.pk),'about_tick':7,'learned_at':8})
        return dict(question=question,power=power,power_definition=power_definition,waiver=waiver,original=original,
            intervening=intervening,corrected=corrected,lesson=lesson,correction_lesson=correction_lesson)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_correction_anchor_is_derived_without_the_erroneous_body(self):
        from uuid import uuid4
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_lineage import replay_derived_authority
        from .test_wiki_authority import literal, quantity
        case=self.initial_correction_case()
        question,power,power_definition,waiver=(case[key] for key in ('question','power','power_definition','waiver'))
        intervening,lesson,correction_lesson=(case[key] for key in ('intervening','lesson','correction_lesson'))
        request={'kind':'preview','version':1,'purpose':'acquisition','overlay':[],
            'subject':{'id':self.holder,'kind':'character'},'bindings':{'holder':{'id':self.holder,'kind':'character'}},
            'definition':{'kind':'saved','revision':question},
            'frame':{'world':self.world,'branch':self.world,'source_edit':self.edit,'perspective':{'kind':'canon'},'time':{'kind':'constraints','terms':[{'kind':'exact','tick':7}]}}}
        reply=self.browser.post(self.path+'/evaluations/preview',request,content_type='application/json',headers={'X-CSRFToken':self.token,'Idempotency-Key':str(uuid4())})
        self.assertEqual(reply.status_code,200,reply.json())
        canon=reply.json()
        self.assertEqual(canon['outcome']['value'],{'kind':'boolean','value':False},canon)
        before=evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson))['public']
        private=deepcopy(power_definition)
        private['expression']['args']=[literal('boolean',value=False)]
        self.amend(power,private)
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson))['public'],before)
        amendment_lesson=self.teach(intervening,learned=9)
        permitted_capture=evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson,9))
        permitted=permitted_capture['public']
        captured=permitted_capture['capture']['authority']
        self.assertEqual(captured['kind'],'actor_derived_authority_snapshot')
        anchor=captured['lineage']['initial_anchors'][waiver]
        self.assertEqual(anchor['ordinal'],1)
        self.assertEqual(set(anchor['evidence']),{correction_lesson,amendment_lesson})
        self.assertNotIn(waiver,{row['id'] for row in captured['authority']['revisions']})
        with self.assertNumQueries(0):
            replayed,unused=replay_derived_authority(captured)
        self.assertEqual(replayed['outcome']['value'],{'kind':'boolean','value':False})
        legacy_request=self.actor_request(lesson,9)
        legacy_request['_actor_profile']='actor-authority-v2.3'
        legacy=evaluate_actor(self.world,self.owner.pk,legacy_request)['public']
        self.assertEqual(legacy['computation'],'unsupported')
        self.assertIsNone(legacy['outcome'])
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson))['public'],before)
        self.teach(waiver,learned=10)
        full=evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson,10))['public']
        self.assertEqual(full['outcome']['value'],{'kind':'boolean','value':False},full)
        self.assertEqual(before['computation'],'complete',before)
        self.assertEqual(before['outcome']['value']['kind'],'unknown',before)
        self.assertEqual(permitted['computation'],'complete',permitted)
        self.assertEqual(permitted['outcome']['value'],{'kind':'boolean','value':False},permitted)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def noninitial_correction_case(self, *, hole_correction=False, later_correction=False, chain=False,
            ratings=("5", "5"), office_prior=False, legacy_hole=False, teach_second=True, teach_original=True, second_correction=False):
        from uuid import uuid4
        from .test_wiki_authority import literal, quantity, ref
        unused, question, power, power_definition, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        original = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        second = deepcopy(original)
        second.update(format_version=4, revision_intent={"kind": "amendment"},
            enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        second["effective"]["terms"][0]["tick"] = 6
        second["expression"]["bindings"]["issued_at"] = quantity("6", "tick")
        second["expression"]["args"] = [literal("boolean", value=False)]
        if second_correction:
            second["revision_intent"] = {"kind": "correction", "corrects": waiver}
        office_power = None
        if office_prior:
            office = self.entry("Office", "group")
            independent = deepcopy(power_definition)
            independent.update(family=str(uuid4()), entry=self.entry("Office issuing power", "source"))
            independent["expression"]["bindings"]["recipient"] = ref("group", office)
            office_power = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                "definition": independent, "policy": "flag"})
            second["expression"]["bindings"].update(issuer=ref("group", office),
                authority=ref("definition_family", independent["family"]))
        if legacy_hole:
            for key in ("format_version", "revision_intent", "enactment"):
                second.pop(key, None)
            two = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": waiver,
                "definition": second, "policy": "flag"})
        else:
            two = self.amend(waiver, second)
        third = deepcopy(second)
        if not legacy_hole:
            third["revision_intent"] = {"kind": "amendment"}
        third["expression"]["args"] = [literal("boolean", value=True)]
        if hole_correction:
            third["revision_intent"] = {"kind": "correction", "corrects": waiver}
        if office_prior:
            third["revision_intent"] = {"kind": "correction", "corrects": two}
            for key in ("issuer", "authority"):
                third["expression"]["bindings"][key] = deepcopy(original["expression"]["bindings"][key])
        three = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": two,
            "definition": third, "policy": "flag"}) if legacy_hole else self.amend(two, third)
        fourth = deepcopy(second)
        fourth.update(format_version=4, revision_intent={"kind": "amendment"},
            enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        fourth["effective"]["terms"][0]["tick"] = 8
        fourth["expression"]["bindings"]["issued_at"] = quantity("8", "tick")
        if later_correction:
            fourth["revision_intent"] = {"kind": "correction", "corrects": waiver}
        four = self.amend(three, fourth)
        correction = deepcopy(third)
        correction.update(format_version=4, revision_intent={"kind": "correction", "corrects": three},
            enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        correction["effective"]["terms"][1]["tick"] = 22
        five = self.amend(four, correction)
        last = five
        if chain:
            successor = deepcopy(correction)
            successor["revision_intent"] = {"kind": "correction", "corrects": five}
            successor["effective"]["terms"][1]["tick"] = 24
            last = self.amend(five, successor)
        lesson = self.teach(question)
        for revision in dict.fromkeys((power, *([waiver] if teach_original else []), *([two] if teach_second else []),
                four, five, last, *([office_power] if office_power else []))):
            self.teach(revision)
        for identity, value in zip((self.a, self.b), ratings):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            if fact.value != value:
                self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": value, "citation_id": self.source})
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 8})
        return dict(question=question, power=power, power_definition=power_definition, waiver=waiver, original=original,
            two=two, three=three, four=four, five=five, last=last, lesson=lesson, hole_definition=third)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def multiple_journal_case(self, *, second_correction=False, hole_correction=False, missing_initial=False,
            later_correction=False, ratings=("5", "5")):
        case = self.noninitial_correction_case(teach_second=False, teach_original=not missing_initial,
            second_correction=second_correction, hole_correction=hole_correction,
            later_correction=later_correction or missing_initial, ratings=ratings)
        sixth = deepcopy(WikiRuleRevision.objects.get(pk=case["two"]).definition)
        sixth["revision_intent"] = {"kind": "correction", "corrects": case["two"]}
        sixth["effective"]["terms"][1]["tick"] = 24
        case["six"] = self.amend(case["five"], sixth)
        self.teach(case["six"])
        return case

    def prior_root_body_case(self, *, root_start=6, later_start=6, later_permission=True, teach_initial=True):
        from .test_wiki_authority import literal, quantity
        unused, question, power, original, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        second = deepcopy(original)
        second.update(format_version=3, revision_intent={"kind": "amendment"})
        second["effective"]["terms"][0]["tick"] = root_start
        second["expression"]["bindings"]["issued_at"] = quantity(str(root_start), "tick")
        second["expression"]["args"] = [literal("boolean", value=False)]
        two = self.amend(power, second)
        third = deepcopy(second)
        third["effective"]["terms"][0]["tick"] = later_start
        third["expression"]["bindings"]["issued_at"] = quantity(str(later_start), "tick")
        third["expression"]["args"] = [literal("boolean", value=later_permission)]
        three = self.amend(two, third)
        fourth = deepcopy(second)
        fourth["effective"]["terms"][0]["tick"] = 8
        fourth["expression"]["bindings"]["issued_at"] = quantity("8", "tick")
        four = self.amend(three, fourth)
        fifth = deepcopy(third)
        fifth["revision_intent"] = {"kind": "correction", "corrects": three}
        fifth["effective"]["terms"].append({"kind": "upper", "tick": 32, "inclusive": False})
        five = self.amend(four, fifth)
        lesson = self.teach(question)
        if teach_initial:
            self.teach(power)
        for revision in (three, four, five, waiver):
            self.teach(revision)
        for identity in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            for tick in (5, 7):
                self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                    "source_id": str(fact.pk), "about_tick": tick, "learned_at": 8})
        return dict(question=question, lesson=lesson, initial=power, two=two, three=three,
            four=four, five=five, definition=fifth, waiver=waiver, family=original["family"],
            power=five, power_definition=fifth)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def mixed_waiver_case(self, *, waiver_value=True):
        from .test_wiki_authority import literal, quantity
        case = self.prior_root_body_case(root_start=6)
        second = deepcopy(WikiRuleRevision.objects.get(pk=case["waiver"]).definition)
        second.update(format_version=4, revision_intent={"kind": "amendment"},
            enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        second["effective"]["terms"][0]["tick"] = 6
        second["expression"]["bindings"]["issued_at"] = quantity("6", "tick")
        second["expression"]["args"] = [literal("boolean", value=waiver_value)]
        case["waiver_two"] = self.amend(case["waiver"], second)
        third = deepcopy(second)
        third["effective"]["terms"][0]["tick"] = 8
        third["expression"]["bindings"]["issued_at"] = quantity("8", "tick")
        third["expression"]["args"] = [literal("boolean", value=True)]
        case["waiver_three"] = self.amend(case["waiver_two"], third)
        self.teach(case["waiver_three"])
        return case

    def test_mixed_opaque_bodies_resolve_true_only_after_both_explicit_lessons(self):
        self.assert_mixed_waiver_disclosure(True)

    def test_mixed_opaque_bodies_resolve_false_only_after_both_explicit_lessons(self):
        self.assert_mixed_waiver_disclosure(False)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def assert_mixed_waiver_disclosure(self, value):
        import json
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
        case = self.mixed_waiver_case(waiver_value=value)
        def actor(learned=8):
            request = {**self.actor_request(case["lesson"], learned), "_actor_profile": "actor-authority-v2.10"}
            captured = evaluate_actor(self.world, self.owner.pk, request)
            packet = captured["capture"]["authority"]
            if packet.get("kind") == "actor_mixed_waiver_snapshot":
                self.assertEqual(len(packet["journal"]["cases"]), 15 if learned == 8 else 5)
                with self.assertNumQueries(0):
                    replayed = replay_mixed_waiver(json.loads(json.dumps(packet)))
                self.assertEqual((replayed["applicability"], replayed["outcome"]),
                    (captured["public"]["applicability"], captured["public"]["outcome"]))
                self.assertNotIn(case["waiver_two"], {row["id"] for row in packet["records"]})
            return captured["public"]
        first = actor()
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        old = evaluate_actor(self.world, self.owner.pk,
            {**self.actor_request(case["lesson"]), "_actor_profile": "actor-authority-v2.9"})["public"]
        self.assertEqual(old["computation"], "unsupported")
        private = deepcopy(case["definition"])
        private["revision_intent"] = {"kind": "amendment"}
        private["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(case["five"], private)
        self.assertEqual(actor(), first)
        self.teach(case["two"], learned=9)
        second = actor(9)
        self.assertEqual((second["computation"], second["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.assertEqual(actor(), first)
        self.teach(case["waiver_two"], learned=10)
        self.assertEqual(actor(10)["outcome"]["value"], {"kind": "boolean", "value": value})
        self.assertEqual(actor(), first)
        self.assertEqual(actor(9), second)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def opaque_initial_waiver_case(self, *, amendment_from=8, grouped=False, when_waived=True):
        from .test_wiki_authority import call, literal, quantity
        unused, question, power, unused, waiver = self.qualification_corpus(retention=False)
        if grouped or not when_waived:
            definition = deepcopy(WikiRuleRevision.objects.get(pk=question).definition)
            if grouped:
                definition["expression"]["args"] = [call("O14.requirement", definition["expression"]["args"][0],
                    when_waived=literal("boolean", value=when_waived))]
            else:
                from .wiki_authority_definitions import nodes
                for node in nodes(definition["expression"]):
                    if node.get("operator") == "O14.requirement":
                        node["bindings"]["when_waived"] = literal("boolean", value=False)
            question = self.amend(question, definition)
        second = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        second.update(format_version=4, revision_intent={"kind": "amendment"},
            enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        second["effective"]["terms"][0]["tick"] = amendment_from
        second["expression"]["bindings"]["issued_at"] = quantity(str(amendment_from), "tick")
        two = self.amend(waiver, second)
        lesson = self.teach(question)
        for identity in (power, two):
            self.teach(identity)
        for identity in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 8})
        return dict(question=question, power=power, waiver=waiver, two=two, lesson=lesson)

    def test_one_opaque_waiver_cannot_repair_two_distinct_failed_requirements_without_amendment_context(self):
        self.assert_opaque_waiver_invariant(expected=False)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_two_taught_waiver_families_share_one_question_without_revealing_either_prior_body(self):
        import json
        from uuid import uuid4
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
        case = self.opaque_initial_waiver_case()
        def read(learned, profile="actor-authority-v2.12"):
            return evaluate_actor(self.world, self.owner.pk, {**self.actor_request(case["lesson"], learned),
                "_actor_profile": profile})
        before = read(8)["public"]
        self.assertEqual(before["outcome"]["value"], {"kind": "boolean", "value": False})
        old = deepcopy(WikiRuleRevision.objects.get(pk=case["waiver"]).definition)
        old.update(family=str(uuid4()), entry=self.entry("Independent second waiver", "source"))
        new = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": old, "policy": "flag"})
        later = deepcopy(WikiRuleRevision.objects.get(pk=case["two"]).definition)
        later.update(family=old["family"], entry=old["entry"])
        head = self.amend(new, later)
        self.assertEqual(read(8)["public"], before)
        lesson = self.teach(head, learned=9)
        self.assertEqual(read(9, "actor-authority-v2.10")["public"]["computation"], "unsupported")
        two = read(9)
        packet = two["capture"]["authority"]
        self.assertEqual(two["public"]["computation"], "complete", two["public"])
        self.assertEqual(two["public"]["outcome"]["value"]["kind"], "unknown")
        self.assertIn({"kind": "artifact_observation", "id": lesson}, two["public"]["visible_dependencies"])
        self.assertEqual(packet["version"], 2)
        self.assertEqual(sorted(len(item["target_clauses"]) for item in packet["proof"]["alternatives"]), [0, 1, 1, 2])
        self.assertFalse({new, case["waiver"]} & {row["id"] for row in packet["records"]})
        self.assertNotIn("source_edit", str(two["public"]))
        with self.assertNumQueries(0):
            self.assertEqual(replay_mixed_waiver(json.loads(json.dumps(packet)))["outcome"], two["public"]["outcome"])
        self.teach(new, learned=10)
        one = read(10)["public"]
        self.assertEqual(one["computation"], "complete", one)
        self.teach(case["waiver"], learned=11)
        self.assertEqual(read(11)["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        for tick, expected in ((8, before), (9, two["public"]), (10, one)):
            self.assertEqual(read(tick)["public"], expected)

    def test_one_grouped_requirement_is_not_two_independent_waiver_targets(self):
        self.assert_opaque_waiver_invariant(grouped=True, expected=None)

    def acquisition_replacement(self, case):
        from .test_wiki_authority import call, literal, quantity, ref, text
        target = dict(target=ref("definition_revision", case["question"]), clause=ref("clause", self.a_clause["clause"]),
            jurisdiction=ref("place", self.site), operation=text("acquisition"))
        roles = {"holder": "character"}
        power, root = self.definition(self.entry("Acquisition replacement power", "source"), "instrument",
            call("O14.root", literal("boolean", value=True), issuer=ref("group", self.government),
                recipient=ref("group", self.bank), permission=text("replace"), issued_at=quantity("0", "tick"),
                **target), roles=roles, result_domain="issuing_authority")
        replacement, unused = self.definition(self.entry("Alternate condition for A", "source"), "instrument",
            call("O14.replacement", literal("boolean", value=True), literal("boolean", value=True),
                issuer=ref("group", self.bank), authority=ref("definition_family", root["family"]),
                issued_at=quantity("5", "tick"), chain_policy=text("continuing"), **target),
            start=5, roles=roles, result_domain="replacement", policy="flag")
        return power, replacement

    def test_taught_replacement_and_untaught_waiver_do_not_cancel_independent_failures(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
        case = self.opaque_initial_waiver_case()
        def read(tick):
            return evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], tick))
        before = read(8)["public"]
        self.assertEqual(before["outcome"]["value"], {"kind": "boolean", "value": False})
        power, replacement = self.acquisition_replacement(case)
        self.assertEqual(read(8)["public"], before)
        for identity in (power, replacement):
            self.teach(identity, learned=9)
        partial = read(9)
        self.assertEqual(partial["public"]["computation"], "complete", partial["public"]["outstanding"])
        self.assertEqual(partial["public"]["outcome"]["value"]["kind"], "unknown")
        packet = partial["capture"]["authority"]
        self.assertEqual(packet["version"], 3)
        self.assertTrue(any(item["effects"] for item in packet["proof"]["alternatives"]))
        self.assertNotIn(case["waiver"], [row["id"] for row in packet["records"]])
        with self.assertNumQueries(0):
            self.assertEqual(replay_mixed_waiver(json.loads(json.dumps(packet)))["outcome"], partial["public"]["outcome"])
        self.teach(case["waiver"], learned=10)
        self.assertEqual(read(10)["public"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(read(9)["public"], partial["public"])

    def test_authorized_priority_displaces_waiver_only_after_the_original_is_taught(self):
        from .test_wiki_authority import call, literal, quantity, ref, text
        from .wiki_actor_preview import evaluate_actor
        case = self.opaque_initial_waiver_case()
        power, replacement = self.acquisition_replacement(case)
        waiver = WikiRuleRevision.objects.get(pk=case["waiver"]).definition["expression"]
        preferred = WikiRuleRevision.objects.get(pk=replacement).definition["expression"]
        target = dict(target=ref("definition_revision", case["waiver"]), clause=ref("clause", waiver["clause"]),
            jurisdiction=ref("place", self.site), operation=text("acquisition"))
        roles = {"holder": "character"}
        law, root = self.definition(self.entry("Acquisition priority power", "source"), "instrument",
            call("O14.root", literal("boolean", value=True), issuer=ref("group", self.government),
                recipient=ref("group", self.government), permission=text("priority"), issued_at=quantity("0", "tick"),
                **target), roles=roles, result_domain="issuing_authority")
        priority, unused = self.definition(self.entry("Prefer the alternate condition", "source"), "instrument",
            call("O14.priority", literal("boolean", value=True), issuer=ref("group", self.government),
                authority=ref("definition_family", root["family"]), preferred=ref("definition_revision", replacement),
                preferred_clause=ref("clause", preferred["clause"]), issued_at=quantity("6", "tick"),
                chain_policy=text("continuing"), **target), start=6, roles=roles, result_domain="priority", policy="flag")
        for identity in (power, replacement, law, priority):
            self.teach(identity, learned=9)
        def read(tick):
            return evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], tick))["public"]
        partial = read(9)
        self.assertEqual(partial["computation"], "complete", partial["outstanding"])
        self.assertEqual(partial["outcome"]["value"]["kind"], "unknown")
        self.teach(case["waiver"], learned=10)
        final = read(10)
        self.assertEqual(final["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertIn("PRIORITY_APPLIES", [row["code"] for row in final["reasons"]])
        self.assertEqual(read(9), partial)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def unnamed_waiver_case(self):
        from .test_wiki_authority import quantity
        ability, question, power, power_definition, first = self.qualification_corpus(retention=False)
        self.correct_a()
        draft = deepcopy(WikiRuleRevision.objects.get(pk=first).definition)
        draft.update(format_version=4, revision_intent={"kind": "amendment"},
            enactment={"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}})
        def revise(previous, tick):
            draft["effective"]["terms"][0]["tick"] = tick
            draft["expression"]["bindings"]["issued_at"] = quantity(str(tick), "tick")
            return self.amend(previous, draft)
        second = revise(first, 8)
        third = revise(second, 9)
        lesson = self.teach(question, learned=10)
        for revision in (power, third):
            self.teach(revision, learned=10)
        for identity in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity, until_tick=None)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 10})
        return dict(ability=ability, question=question, power=power, power_definition=power_definition,
            waiver=first, waiver_two=second, lesson=lesson)

    def test_unnamed_waiver_position_never_becomes_a_disclosed_revision(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
        case = self.unnamed_waiver_case()
        first, second, lesson = case["waiver"], case["waiver_two"], case["lesson"]
        def read(learned, profile="actor-authority-v2.12"):
            return evaluate_actor(self.world, self.owner.pk, {**self.actor_request(lesson, learned), "_actor_profile": profile})
        self.assertEqual(read(10, "actor-authority-v2.10")["public"]["computation"], "unsupported")
        early = read(10)
        self.assertEqual(early["public"]["computation"], "complete", early["public"]["outstanding"])
        self.assertEqual(early["public"]["outcome"]["value"]["kind"], "unknown")
        self.assertNotIn(first, json.dumps(early["public"]))
        packet = early["capture"]["authority"]
        self.assertNotIn(first, json.dumps(packet))
        self.assertEqual(packet["version"], 2)
        with self.assertNumQueries(0):
            self.assertEqual(replay_mixed_waiver(json.loads(json.dumps(packet)))["outcome"], early["public"]["outcome"])
        self.teach(first, learned=11)
        self.assertEqual(read(11)["public"]["outcome"]["value"]["kind"], "unknown")
        self.teach(second, learned=12)
        self.assertEqual(read(12)["public"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(read(10)["public"], early["public"])

    def test_mixed_waiver_bound_preserves_false_when_waived_disposition(self):
        self.assert_opaque_waiver_invariant(when_waived=False, expected=False)

    def test_reachable_amendment_context_prevents_a_predicate_invariant_becoming_authorization(self):
        self.assert_opaque_waiver_invariant(amendment_from=6, expected=None, context=True)

    def assert_opaque_waiver_invariant(self, *, expected, context=False, **kwargs):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
        case = self.opaque_initial_waiver_case(**kwargs)
        captured = evaluate_actor(self.world, self.owner.pk,
            {**self.actor_request(case["lesson"]), "_actor_profile": "actor-authority-v2.10"})
        result, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual(result["computation"], "complete", result)
        self.assertEqual(result["outcome"]["value"] if expected is not None else result["outcome"]["value"]["kind"],
            {"kind": "boolean", "value": expected} if expected is not None else "unknown")
        self.assertEqual(any(flag for region in packet["proof"]["regions"] for flag in region["details"]["contexts"]), context)
        with self.assertNumQueries(0):
            self.assertEqual(replay_mixed_waiver(json.loads(json.dumps(packet)))["outcome"], result["outcome"])

    def test_outside_mixed_waiver_question_never_reads_its_predicate(self):
        self.assert_mixed_waiver_period((7,), "outside")

    def test_conflicting_mixed_waiver_question_times_never_read_a_predicate(self):
        self.assert_mixed_waiver_period((6, 7), "undetermined")

    def test_applicable_mixed_waiver_question_retains_its_invariant_in_the_shared_placement(self):
        self.assert_mixed_waiver_period((6,), "applies")

    def assert_mixed_waiver_period(self, reported_ticks, expected):
        import json
        from unittest.mock import patch
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
        from .wiki_expressions import InvalidExpression
        case = self.opaque_initial_waiver_case()
        opening = self.apply({"op": "record_event", "name": "Mixed question Opening", "date_precision": "exact",
            "tick": 6, "changes": []})
        definition = deepcopy(WikiRuleRevision.objects.get(pk=case["question"]).definition)
        definition["effective"]["terms"].append({"kind": "relative", "event": opening, "order": "after"})
        lesson = self.teach(self.amend(case["question"], definition))
        for tick in reported_ticks:
            self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
                "title": "Mixed Opening report " + str(tick), "learned_at": 8, "reported_tick": tick})
        request = {**self.actor_request(lesson), "_actor_profile": "actor-authority-v2.10"}
        if expected != "applies":
            with patch("cgs.worlds.wiki_actor_preview.ActorReader.read", side_effect=AssertionError("Outside predicate read")):
                captured = evaluate_actor(self.world, self.owner.pk, request)
        else:
            captured = evaluate_actor(self.world, self.owner.pk, request)
        result, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((result["computation"], result["applicability"]), ("complete", expected), result)
        if expected != "applies":
            self.assertEqual(packet["reads"], {})
            self.assertEqual(packet["proof"]["alternatives"], [])
            self.assertEqual(result["outcome"] if expected == "outside" else result["outcome"]["value"]["kind"],
                None if expected == "outside" else "unknown")
        else:
            self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})
        with self.assertNumQueries(0):
            replayed = replay_mixed_waiver(json.loads(json.dumps(packet)))
        self.assertEqual((replayed["applicability"], replayed["outcome"]), (result["applicability"], result["outcome"]))
        changed = deepcopy(packet)
        changed["placement"]["query"]["tick"] = 8
        with self.assertRaises(InvalidExpression), self.assertNumQueries(0):
            replay_mixed_waiver(changed)

    def test_mixed_waiver_fixed_metadata_overflow_is_unfinished(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.mixed_waiver_case()
        with patch("cgs.worlds.wiki_actor_authority_mixed_waiver.MAX_METADATA_CASES", 1):
            result = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((result["computation"], result["coverage"], result["outcome"]), ("exhausted", "partial", None))

    def test_mixed_waiver_replay_rejects_changed_journal_and_incomplete_proof(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
        from .wiki_expressions import InvalidExpression
        case = self.opaque_initial_waiver_case()
        packet = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["capture"]["authority"]
        for change in ("proof", "metadata", "read", "unfinished"):
            value = json.loads(json.dumps(packet))
            if change == "proof":
                value["proof"]["regions"][0]["details"]["contexts"][0] = True
            elif change == "metadata":
                next(row for row in value["records"] if row["id"] == case["two"])["revision"] = 1
            elif change == "read":
                value["reads"].clear()
            else:
                value["proof"] = None
            with self.subTest(change=change), self.assertRaises(InvalidExpression), self.assertNumQueries(0):
                replay_mixed_waiver(value)

    def test_missing_final_root_body_retains_past_issuance_uncertainty_until_true_disclosure(self):
        self.assert_prior_root_body_disclosure(root_start=6)

    def test_unnamed_issuing_position_preserves_independent_authority_choices(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_opaque_capture import replay_opaque_journal
        case = self.prior_root_body_case(teach_initial=False)
        def read(learned):
            return evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], learned))
        early = read(8)
        self.assertEqual(early["public"]["computation"], "complete", early["public"]["outstanding"])
        self.assertEqual(early["public"]["outcome"]["value"]["kind"], "unknown")
        packet = early["capture"]["authority"]
        self.assertNotIn(case["initial"], json.dumps([packet, early["public"]]))
        self.assertEqual(packet["version"], 2)
        with self.assertNumQueries(0):
            result, unused = replay_opaque_journal(json.loads(json.dumps(packet)))
        self.assertEqual(result["outcome"], early["public"]["outcome"])
        self.teach(case["initial"], learned=9)
        self.assertEqual(read(9)["public"]["outcome"]["value"]["kind"], "unknown")
        self.teach(case["two"], learned=10)
        self.assertEqual(read(10)["public"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(read(8)["public"], early["public"])

    def test_missing_final_root_body_retains_past_issuance_uncertainty_until_false_disclosure(self):
        self.assert_prior_root_body_disclosure(root_start=0)

    def assert_prior_root_body_disclosure(self, *, root_start):
        import json
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_opaque_capture import replay_opaque_journal
        case = self.prior_root_body_case(root_start=root_start)
        before = {}
        for tick in (5, 7):
            request = {**self.actor_request(case["lesson"]), "tick": tick}
            captured = evaluate_actor(self.world, self.owner.pk, request)
            before[tick], packet = captured["public"], captured["capture"]["authority"]
            self.assertEqual((before[tick]["computation"], before[tick]["outcome"]["value"]["kind"]), ("complete", "unknown"))
            self.assertEqual(packet["kind"], "actor_opaque_issuing_snapshot")
            self.assertEqual(len(packet["journal"]["cases"]), 3)
            self.assertNotIn(case["two"], {row["id"] for row in packet["authority"]["revisions"]})
            self.assertTrue(all("definition" not in row for ordering in packet["journal"]["cases"]
                for row in ordering["order"]["orders"][case["family"]]["opaque_representatives"]))
            with self.assertNumQueries(0):
                replayed, unused = replay_opaque_journal(json.loads(json.dumps(packet)))
            self.assertEqual((replayed["applicability"], replayed["outcome"]),
                (before[tick]["applicability"], before[tick]["outcome"]))
            old = evaluate_actor(self.world, self.owner.pk, {**request, "_actor_profile": "actor-authority-v2.8"})["public"]
            self.assertEqual(old["computation"], "unsupported")
        private = deepcopy(case["definition"])
        private["revision_intent"] = {"kind": "amendment"}
        private["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(case["five"], private)
        for tick in (5, 7):
            self.assertEqual(evaluate_actor(self.world, self.owner.pk,
                {**self.actor_request(case["lesson"]), "tick": tick})["public"], before[tick])
        self.teach(case["two"], learned=9)
        for tick in (5, 7):
            taught = evaluate_actor(self.world, self.owner.pk, {**self.actor_request(case["lesson"], 9), "tick": tick})["public"]
            self.assertEqual(taught["outcome"]["value"], {"kind": "boolean", "value": root_start == 6})
            self.assertEqual(evaluate_actor(self.world, self.owner.pk,
                {**self.actor_request(case["lesson"]), "tick": tick})["public"], before[tick])

    def test_later_known_root_proves_every_issuance_and_use_call(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.prior_root_body_case(root_start=0, later_start=0)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": True})
        for history in captured["capture"]["authority"]["proof"]:
            for alternative in history["precedence"]["alternatives"]:
                self.assertEqual(alternative["calls"], [])
                self.assertEqual(alternative["choices"], {})

    def test_later_known_denial_proves_every_issuance_and_use_call(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.prior_root_body_case(root_start=0, later_start=0, later_permission=False)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertTrue(all(not alternative["calls"] for history in captured["capture"]["authority"]["proof"]
            for alternative in history["precedence"]["alternatives"]))

    def test_one_untaught_instrument_cannot_authorize_two_incompatible_clauses(self):
        import json
        from .test_wiki_authority import literal, quantity, ref, text
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_opaque_capture import replay_opaque_journal
        unused, question, unused, original, waiver = self.qualification_corpus(retention=False)
        expression = deepcopy(original["expression"])
        expression["args"] = [literal("boolean", value=False)]
        power, first = self.definition(self.entry("One-clause issuing journal", "source"), "instrument", expression,
            roles={"holder": "character"}, result_domain="issuing_authority")
        second = deepcopy(first)
        second.update(format_version=3, revision_intent={"kind": "amendment"})
        second["expression"]["args"] = [literal("boolean", value=True)]
        two = self.amend(power, second)
        third = deepcopy(second)
        third["effective"]["terms"][0]["tick"] = 8
        third["expression"]["bindings"]["issued_at"] = quantity("8", "tick")
        third["expression"]["args"] = [literal("boolean", value=False)]
        three = self.amend(two, third)
        waiver_expression = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition["expression"])
        waiver_expression["args"] = [literal("boolean", value=True)]
        waiver_expression["bindings"]["authority"] = ref("definition_family", first["family"])
        waiver_expression["bindings"]["chain_policy"] = text("issuance")
        lesson = self.teach(question)
        for revision in (power, three):
            self.teach(revision)
        for name, clause in (("A", self.a_clause), ("B", self.b_clause)):
            body = deepcopy(waiver_expression)
            body["bindings"]["clause"] = ref("clause", clause["clause"])
            identity, unused = self.definition(self.entry(name + " explicit waiver", "source"), "instrument", body,
                roles={"holder": "character"}, result_domain="waiver", start=5, end=20)
            self.teach(identity)
        for identity in (self.a, self.b):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 8})
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        packet = captured["capture"]["authority"]
        with self.assertNumQueries(0):
            replayed, unused = replay_opaque_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], captured["public"]["outcome"])
        for history in packet["proof"]:
            for alternative in history["precedence"]["alternatives"]:
                signatures = {json.loads(key)[2] for key, value in alternative["choices"].items()
                    if value and json.loads(key)[:2] == ["grant", two]}
                self.assertLessEqual(len(signatures), 1)
        self.teach(two, learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"]["outcome"],
            captured["public"]["outcome"])

    def test_opaque_adoption_fallback_and_false_rights_have_distinct_effects(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        case = self.prior_root_body_case(later_start=8)
        packet = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["capture"]["authority"]
        fallback, lost_rights = set(), False
        for history in packet["proof"]:
            intent = history["hypothesis"][case["family"]]["records"][case["two"]]["kind"]
            for alternative in history["precedence"]["alternatives"]:
                choices = [(json.loads(key), value) for key, value in alternative["choices"].items()]
                if any(parts[:2] == ["adopted", case["two"]] and not value for parts, value in choices):
                    self.assertEqual(alternative["result"]["outcome"]["value"],
                        {"kind": "boolean", "value": intent != "correction"})
                    fallback.add(intent)
                active = {parts[2][1]: value for parts, value in choices
                    if parts[:2] == ["active", case["two"]] and parts[2][0] == "tick"}
                rights = {parts[2][1]: value for parts, value in choices
                    if parts[:2] == ["rights", case["two"]] and parts[2][0] == "tick"}
                if active.get(5) is True and active.get(7) is True and rights.get(5) is True and rights.get(7) is False:
                    self.assertEqual(alternative["result"]["outcome"]["value"], {"kind": "boolean", "value": False})
                    lost_rights = True
        self.assertEqual(fallback, {"legacy_revision", "amendment", "correction"})
        self.assertTrue(lost_rights)

    def test_repeated_opaque_power_call_shares_one_answer_at_the_same_position(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        case = self.prior_root_body_case(later_start=8)
        packet = evaluate_actor(self.world, self.owner.pk,
            {**self.actor_request(case["lesson"]), "tick": 5})["capture"]["authority"]
        observed = False
        for history in packet["proof"]:
            for alternative in history["precedence"]["alternatives"]:
                if len(alternative["calls"]) >= 2:
                    self.assertTrue(all(call["point"] == ["tick", 5] for call in alternative["calls"]))
                    keys = [json.loads(key) for key in alternative["choices"] if json.loads(key)[0] == "rights"]
                    self.assertLessEqual(len(keys), 1)
                    observed = observed or len(keys) == 1
        self.assertTrue(observed)

    def test_opaque_effective_interval_cannot_skip_an_interior_numeric_position(self):
        from .test_wiki_authority import quantity
        from .wiki_actor_preview import evaluate_actor
        case = self.prior_root_body_case(later_start=8)
        expression = deepcopy(WikiRuleRevision.objects.get(pk=case["waiver"]).definition["expression"])
        expression["bindings"]["issued_at"] = quantity("3", "tick")
        earlier, unused = self.definition(self.entry("Earlier continuing B waiver", "source"), "instrument", expression,
            roles={"holder": "character"}, result_domain="waiver", start=3, end=20)
        self.teach(earlier)
        packet = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["capture"]["authority"]
        self.assertTrue(any("interior numeric point" in rejected["reason"] for history in packet["proof"]
            for rejected in history["precedence"]["rejected"]))

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_opaque_issuing_body_and_reported_issuance_share_one_temporal_placement(self):
        import json
        from .test_wiki_authority import ref
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_opaque_capture import replay_opaque_journal
        case = self.prior_root_body_case(later_start=8)
        ceremony = self.apply({"op": "record_event", "name": "Opaque issuing ceremony",
            "date_precision": "exact", "tick": 5, "changes": []})
        waiver = deepcopy(WikiRuleRevision.objects.get(pk=case["waiver"]).definition)
        waiver.update(format_version=4, revision_intent={"kind": "correction", "corrects": case["waiver"]},
            enactment={"kind": "universal_scope"})
        waiver["expression"]["bindings"]["issued_at"] = ref("occurrence", ceremony)
        self.teach(self.amend(case["waiver"], waiver))
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        report = self.apply({"op": "record_event_report", "event_id": ceremony, "observer_id": self.holder,
            "title": "Ceremony reported at5", "learned_at": 9, "reported_tick": 5})
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))
        middle, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((middle["computation"], middle["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.assertIn({"kind": "event_report", "id": report}, middle["visible_dependencies"])
        self.assertTrue(packet["authority"]["temporal"])
        with self.assertNumQueries(0):
            replayed, unused = replay_opaque_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], middle["outcome"])
        same = evaluate_actor(self.world, self.owner.pk, {**self.actor_request(case["lesson"], 9), "tick": 5})
        observed = False
        for history in same["capture"]["authority"]["proof"]:
            for region in history["precedence"]["regions"]:
                for alternative in region["details"]["precedence"]["alternatives"]:
                    keys = [json.loads(key) for key in alternative["choices"] if json.loads(key)[0] == "rights"]
                    self.assertLessEqual(len(keys), 1)
                    observed = observed or len(alternative["calls"]) >= 2 and len(keys) == 1
        self.assertTrue(observed)
        with self.assertNumQueries(0):
            replayed, unused = replay_opaque_journal(json.loads(json.dumps(same["capture"]["authority"])))
        self.assertEqual(replayed["outcome"], same["public"]["outcome"])
        self.teach(case["two"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": False})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, {**self.actor_request(case["lesson"], 10), "tick": 5})["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"], middle)

    def test_opaque_bound_exhaustion_never_becomes_a_complete_conclusion(self):
        from unittest.mock import patch
        from .wiki_actor_preview import evaluate_actor
        case = self.prior_root_body_case()
        with patch("cgs.worlds.wiki_actor_authority_opaque_capture.MAX_BOUND_ALTERNATIVES", 1):
            result = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((result["computation"], result["coverage"], result["outcome"]), ("exhausted", "partial", None))

    def test_known_corrected_root_preserves_the_existing_missing_waiver_completion(self):
        from .test_wiki_authority import literal, quantity
        from .wiki_actor_preview import evaluate_actor
        unused,question,power,original,waiver=self.qualification_corpus(retention=False)
        self.correct_a()
        corrected=deepcopy(original)
        corrected.update(format_version=3,revision_intent={"kind":"correction","corrects":power})
        root=self.amend(power,corrected)
        second=deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)
        second.update(format_version=3,revision_intent={"kind":"amendment"})
        second["effective"]["terms"][0]["tick"]=6
        second["expression"]["bindings"]["issued_at"]=quantity("6","tick")
        second["expression"]["args"]=[literal("boolean",value=False)]
        two=self.amend(waiver,second)
        third=deepcopy(second)
        third["effective"]["terms"][0]["tick"]=8
        third["expression"]["bindings"]["issued_at"]=quantity("8","tick")
        third["expression"]["args"]=[literal("boolean",value=True)]
        three=self.amend(two,third)
        lesson=self.teach(question)
        for revision in (root,waiver,three): self.teach(revision)
        for identity in (self.a,self.b):
            fact=WikiAssertion.objects.get(entry_id=self.holder,field="actual_rating",qualifier_id=identity)
            self.apply({"op":"record_observation","observer_id":self.holder,"source_kind":"assertion","source_id":str(fact.pk),"about_tick":7,"learned_at":8})
        old=evaluate_actor(self.world,self.owner.pk,{**self.actor_request(lesson),"_actor_profile":"actor-authority-v2.8"})["public"]
        new=evaluate_actor(self.world,self.owner.pk,{**self.actor_request(lesson),"_actor_profile":"actor-authority-v2.9"})["public"]
        self.assertEqual(old["computation"],"complete")
        self.assertEqual(new["computation"],old["computation"])
        self.assertEqual(new["outcome"],old["outcome"])
        current=evaluate_actor(self.world,self.owner.pk,self.actor_request(lesson))["public"]
        self.assertEqual((current["computation"],current["outcome"]["value"]["kind"]),("complete","unknown"))

    def test_opaque_reference_compatibility_does_not_conflate_changed_clause_meanings(self):
        from .test_wiki_authority import quantity
        from .wiki_actor_authority_opaque_power import NeedOpaqueChoice, OpaquePowerBound
        from .wiki_authority_definitions import clause_node
        case = self.prior_root_body_case()
        original = deepcopy(WikiRuleRevision.objects.get(pk=case["question"]).definition)
        changed = deepcopy(original)
        clause_node(changed, self.b_clause["clause"])["args"][0]["args"][1] = quantity("20", "rating_level")
        current = self.amend(case["question"], changed)
        equivalent = deepcopy(original)
        equivalent["effective"]["terms"].append({"kind": "upper", "tick": 40, "inclusive": False})
        self.amend(current, equivalent)

        def possibilities(target):
            pending, results = [{}], set()
            with self.assertNumQueries(0):
                while pending:
                    choices = pending.pop()
                    self.assertLess(len(pending), 64)
                    bound = OpaquePowerBound({}, choices)
                    try:
                        values = tuple(bound.value(case["two"], {"kind": "group", "id": self.bank}, definition,
                            self.b_clause["clause"], 5, permission="waive", need_delegate=False,
                            enactment_bindings=None) for definition in (original, target))
                    except NeedOpaqueChoice as request:
                        pending.extend(({**choices, request.key: False}, {**choices, request.key: True}))
                        continue
                    results.add(values)
            return results

        self.assertIn((True, False), possibilities(changed))
        self.assertIn((False, True), possibilities(changed))
        self.assertTrue(all(left == right for left, right in possibilities(equivalent)))

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def linked_journal_case(self, *, root_only=False, root_correction=False, waiver_correction=False, multiple_waiver=False, root_later_correction=False, ratings=("5", "5")):
        from .test_wiki_authority import literal, quantity
        unused, question, power, power_definition, waiver = self.qualification_corpus(retention=False)
        self.correct_a()
        waiver_definition = deepcopy(WikiRuleRevision.objects.get(pk=waiver).definition)

        def journal(initial, root, correction=False):
            second = deepcopy(WikiRuleRevision.objects.get(pk=initial).definition)
            second.update(format_version=3 if root else 4, revision_intent={"kind": "amendment"})
            if not root:
                second["enactment"] = {"kind": "exact_scope", "bindings": {"holder": {"kind": "character", "id": self.holder}}}
            second["effective"] = {"kind": "constraints", "terms": [{"kind": "lower", "tick": 6, "inclusive": True},
                {"kind": "upper", "tick": 30 if root else 20, "inclusive": False}]}
            second["expression"]["bindings"]["issued_at"] = quantity("6", "tick")
            second["expression"]["args"] = [literal("boolean", value=False)]
            two = self.amend(initial, second)
            third = deepcopy(second)
            third["expression"]["args"] = [literal("boolean", value=True)]
            if correction:
                third["revision_intent"] = {"kind": "correction", "corrects": initial}
            three = self.amend(two, third)
            fourth = deepcopy(second)
            fourth["effective"]["terms"][0]["tick"] = 8
            fourth["expression"]["bindings"]["issued_at"] = quantity("8", "tick")
            if root and root_later_correction:
                fourth["revision_intent"] = {"kind": "correction", "corrects": initial}
            four = self.amend(three, fourth)
            fifth = deepcopy(third)
            fifth["revision_intent"] = {"kind": "correction", "corrects": three}
            fifth["effective"]["terms"][1]["tick"] = 32 if root else 22
            five = self.amend(four, fifth)
            values = dict(initial=initial, two=two, three=three, four=four, five=five, definition=fifth)
            if multiple_waiver and not root:
                sixth = deepcopy(second)
                sixth["revision_intent"] = {"kind": "correction", "corrects": two}
                sixth["effective"]["terms"][1]["tick"] = 24
                values["six"] = self.amend(five, sixth)
            return values

        roots = journal(power, True, root_correction)
        waivers = None if root_only else journal(waiver, False, waiver_correction)
        lesson = self.teach(question)
        for family in (roots, *([waivers] if waivers else [])):
            for key in ("initial", "two", "four", "five", "six"):
                if key in family and not (multiple_waiver and family is waivers and key == "two"):
                    self.teach(family[key])
        if root_only:
            self.teach(waiver)
        for identity, value in zip((self.a, self.b), ratings):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            if fact.value != value:
                self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": value, "citation_id": self.source})
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 8})
        return dict(question=question, lesson=lesson, roots=roots, waivers=waivers, power=roots["five"],
            power_definition=roots["definition"], waiver=waiver, original=waiver_definition,
            root_entry=power_definition["entry"], waiver_entry=waiver_definition["entry"],
            two=waivers["three"] if waivers else None, three=roots["three"])

    def test_root_journal_disclosure_resolves_true(self):
        self.assert_root_journal_disclosure()

    def test_root_journal_disclosure_resolves_false(self):
        self.assert_root_journal_disclosure(correction=True)

    def assert_root_journal_disclosure(self, *, correction=False):
        import json
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_linked_capture import replay_linked_journal
        case = self.linked_journal_case(root_only=True, root_correction=correction)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        first, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.assertEqual(packet["kind"], "actor_linked_journal_snapshot")
        self.assertEqual(len(packet["journal"]["cases"]), 3)
        root_journal = packet["journal"]["journals"][0]
        for ordering in root_journal["cases"]:
            self.assertLessEqual(ordering["hypothesis"]["records"][case["three"]]["format_version"], 3)
        self.assertNotIn(case["three"], {row["id"] for row in packet["authority"]["revisions"]})
        with self.assertNumQueries(0):
            replayed, unused = replay_linked_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], first["outcome"])
        legacy = evaluate_actor(self.world, self.owner.pk,
            {**self.actor_request(case["lesson"]), "_actor_profile": "actor-authority-v2.7"})["public"]
        self.assertEqual(legacy["computation"], "unsupported")
        private = deepcopy(case["power_definition"])
        private["revision_intent"] = {"kind": "amendment"}
        private["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(case["power"], private)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.teach(case["three"], learned=9)
        taught = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]
        self.assertEqual(taught["outcome"]["value"], {"kind": "boolean", "value": not correction})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    def test_linked_root_and_waiver_histories_share_the_same_permitted_evidence(self):
        import json
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_linked_capture import replay_linked_journal
        case = self.linked_journal_case()
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        first, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual(first["outcome"]["value"]["kind"], "unknown")
        self.assertEqual(len(packet["journal"]["journals"]), 2)
        self.assertEqual(len(packet["journal"]["cases"]), 9)
        absent = {case["roots"]["three"], case["waivers"]["three"]}
        self.assertTrue(absent.isdisjoint({row["id"] for row in packet["authority"]["revisions"]}))
        with self.assertNumQueries(0):
            replayed, unused = replay_linked_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], first["outcome"])
        private = deepcopy(case["power_definition"])
        private["revision_intent"] = {"kind": "amendment"}
        private["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(case["power"], private)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.teach(case["two"], learned=9)
        middle = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]
        self.assertEqual(middle["outcome"]["value"]["kind"], "unknown")
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"], middle)

    def test_linked_root_correction_can_resolve_the_joint_result_false(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.linked_journal_case(root_correction=True)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual(first["outcome"]["value"]["kind"], "unknown")
        self.teach(case["two"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"]["kind"], "unknown")
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": False})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    def test_root_journal_preserves_the_authority_format_contract(self):
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_linked_journal import derive_linked_journals
        from .wiki_expressions import InvalidExpression
        case = self.linked_journal_case(root_only=True, root_later_correction=True)
        packet = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["capture"]["authority"]
        without_initial = [row for row in packet["authority"]["revisions"] if row["id"] != case["roots"]["initial"]]
        with self.assertNumQueries(0):
            derived = derive_linked_journals(without_initial, packet["lineage"]["lesson_evidence"])
        formats = {ordering["hypothesis"]["records"][case["roots"]["initial"]]["format_version"]
            for ordering in derived["journals"][0]["cases"]}
        self.assertEqual(formats, {1, 3})
        for invalid in (2, 4):
            records = deepcopy(packet["authority"]["revisions"])
            next(row for row in records if row["id"] == case["roots"]["four"])["definition"]["format_version"] = invalid
            with self.subTest(format_version=invalid), self.assertNumQueries(0), self.assertRaisesMessage(InvalidExpression, "no valid correction history"):
                derive_linked_journals(records, packet["lineage"]["lesson_evidence"])

    def test_linked_joint_case_bound_stays_unfinished_before_false_invariant(self):
        from unittest.mock import patch
        from .wiki_actor_preview import evaluate_actor
        case = self.linked_journal_case(ratings=("0", "5"))
        with patch("cgs.worlds.wiki_actor_authority_linked_journal.MAX_LINKED_CASES", 8):
            result = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((result["computation"], result["coverage"], result["outcome"]), ("exhausted", "partial", None))

    def test_linked_forty_two_cases_replay_without_missing_bodies(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_linked_capture import replay_linked_journal
        case = self.linked_journal_case(multiple_waiver=True)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        first, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.assertEqual(len(packet["journal"]["cases"]), 42)
        with self.assertNumQueries(0):
            replayed, unused = replay_linked_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], first["outcome"])
        self.teach(case["two"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"]["kind"], "unknown")
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_linked_stale_root_is_rejected_before_a_false_invariant(self):
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_linked_journal import derive_linked_journals
        from .wiki_expressions import InvalidExpression
        case = self.linked_journal_case(root_later_correction=True, ratings=("0", "5"))
        successor = deepcopy(case["power_definition"])
        successor["revision_intent"] = {"kind": "correction", "corrects": case["power"]}
        six = self.amend(case["power"], successor)
        self.teach(six)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        packet = captured["capture"]["authority"]
        records = deepcopy(packet["authority"]["revisions"])
        next(row for row in records if row["id"] == six)["definition"]["revision_intent"]["corrects"] = case["roots"]["initial"]
        with self.assertNumQueries(0), self.assertRaisesMessage(InvalidExpression, "no valid correction history"):
            derive_linked_journals(records, packet["lineage"]["lesson_evidence"])

    def test_linked_question_period_uses_the_same_reported_time_in_every_order(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_linked_capture import replay_linked_journal
        case = self.linked_journal_case()
        opening = self.apply({"op": "record_event", "name": "Linked question Opening", "date_precision": "exact", "tick": 2, "changes": []})
        definition = deepcopy(WikiRuleRevision.objects.get(pk=case["question"]).definition)
        definition["effective"]["terms"].append({"kind": "relative", "event": opening, "order": "after"})
        lesson = self.teach(self.amend(case["question"], definition))
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(first["applicability"], "undetermined")
        report = self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Opening reported at6", "learned_at": 9, "reported_tick": 6})
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))
        middle = captured["public"]
        self.assertEqual((middle["applicability"], middle["outcome"]["value"]["kind"]), ("applies", "unknown"))
        self.assertIn({"kind": "event_report", "id": report}, middle["visible_dependencies"])
        with self.assertNumQueries(0):
            replayed, unused = replay_linked_journal(json.loads(json.dumps(captured["capture"]["authority"])))
        self.assertEqual((replayed["applicability"], replayed["outcome"]), (middle["applicability"], middle["outcome"]))
        self.teach(case["two"], learned=10)
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], first)

    def test_joint_missing_records_resolve_only_after_both_exact_disclosures(self):
        import json
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_multiple_capture import replay_multiple_journal
        case = self.multiple_journal_case()
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        first, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.assertEqual(packet["kind"], "actor_multiple_journal_snapshot")
        self.assertEqual(len(packet["journal"]["holes"]), 2)
        self.assertTrue({case["two"], case["three"]}.isdisjoint({row["id"] for row in packet["authority"]["revisions"]}))
        with self.assertNumQueries(0):
            replayed, unused = replay_multiple_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], first["outcome"])
        old = {**self.actor_request(case["lesson"]), "_actor_profile": "actor-authority-v2.6"}
        legacy = evaluate_actor(self.world, self.owner.pk, old)["public"]
        self.assertEqual(legacy["computation"], "unsupported")
        private = deepcopy(case["power_definition"])
        private["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(case["power"], private)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.teach(case["two"], learned=9)
        middle = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]
        self.assertEqual(middle["outcome"]["value"]["kind"], "unknown")
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"], middle)
        old["_authority_source_edit"] = self.edit
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, old)["public"], legacy)

    def test_joint_explicit_earlier_correction_prunes_the_remaining_false_order(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.multiple_journal_case(second_correction=True)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual(first["outcome"]["value"]["kind"], "unknown")
        self.teach(case["two"], learned=9)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertNotIn(case["three"], {row["id"] for row in captured["capture"]["authority"]["authority"]["revisions"]})
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    def test_joint_explicit_later_correction_resolves_false(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.multiple_journal_case(hole_correction=True)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual(first["outcome"]["value"]["kind"], "unknown")
        self.teach(case["two"], learned=9)
        middle = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]
        self.assertEqual(middle["outcome"]["value"]["kind"], "unknown")
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": False})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"], middle)

    def test_joint_identified_initial_record_and_ambiguous_positions_use_actual_final_bodies(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_multiple_capture import replay_multiple_journal
        case = self.multiple_journal_case(missing_initial=True)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        first, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((first["computation"], first["outcome"]["value"]), ("complete", {"kind": "boolean", "value": True}))
        self.assertEqual({item["id"] for item in packet["journal"]["holes"]}, {case["waiver"], case["two"], case["three"]})
        self.assertTrue(any(item["ordinal"] is None for item in packet["journal"]["holes"]))
        self.assertTrue({case["waiver"], case["two"], case["three"]}.isdisjoint({row["id"] for row in packet["authority"]["revisions"]}))
        with self.assertNumQueries(0):
            replayed, unused = replay_multiple_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], first["outcome"])
        self.teach(case["two"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_joint_stale_correction_is_rejected_before_a_false_invariant(self):
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_multiple_journal import derive_multiple_journal
        from .wiki_expressions import InvalidExpression
        case = self.multiple_journal_case(later_correction=True, ratings=("0", "5"))
        seventh = deepcopy(WikiRuleRevision.objects.get(pk=case["six"]).definition)
        seventh["revision_intent"] = {"kind": "correction", "corrects": case["six"]}
        seven = self.amend(case["six"], seventh)
        self.teach(seven)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        packet = captured["capture"]["authority"]
        records = deepcopy(packet["authority"]["revisions"])
        next(row for row in records if row["id"] == seven)["definition"]["revision_intent"]["corrects"] = case["waiver"]
        with self.assertNumQueries(0), self.assertRaisesMessage(InvalidExpression, "no valid correction history"):
            derive_multiple_journal(records, packet["lineage"]["lesson_evidence"])

    def test_joint_order_does_not_supply_an_original_clause_body(self):
        from uuid import uuid4
        from .test_wiki_authority import ref, quantity
        from .wiki_actor_preview import evaluate_actor
        case = self.multiple_journal_case(later_correction=True)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        metadata = {"target": ref("definition_revision", case["three"]),
            "clause": ref("clause", case["hole_definition"]["expression"]["clause"])}
        root = deepcopy(case["power_definition"]["expression"])
        root["clause"] = str(uuid4())
        root["bindings"].update(metadata)
        power, power_definition = self.definition(self.entry("Original-clause waiver power", "source"), "instrument", root,
            roles={"holder": "character"}, result_domain="issuing_authority")
        modifier = deepcopy(case["hole_definition"]["expression"])
        modifier["clause"] = str(uuid4())
        modifier["bindings"].update(metadata, authority=ref("definition_family", power_definition["family"]),
            issued_at=quantity("6", "tick"))
        revision, unused = self.definition(self.entry("Waiver of the original instrument", "source"), "instrument", modifier,
            start=6, end=20, roles={"holder": "character"}, result_domain="waiver", policy="flag")
        self.teach(power)
        self.teach(revision)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.teach(case["three"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": False})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_joint_correction_chain_keeps_the_same_unknown_order(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.multiple_journal_case()
        successor = deepcopy(WikiRuleRevision.objects.get(pk=case["six"]).definition)
        successor["revision_intent"] = {"kind": "correction", "corrects": case["six"]}
        successor["effective"]["terms"][1]["tick"] = 26
        seven = self.amend(case["six"], successor)
        self.teach(seven)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        self.assertEqual(captured["public"]["outcome"]["value"]["kind"], "unknown")
        for case_order in captured["capture"]["authority"]["journal"]["cases"]:
            representative = next(row for row in case_order["order"]["representatives"] if row["id"] == seven)
            self.assertEqual(representative["correction_path"][:2], [case["six"], case["two"]])

    def test_joint_known_format_downgrade_is_rejected(self):
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_multiple_journal import derive_multiple_journal
        from .wiki_expressions import InvalidExpression
        case = self.multiple_journal_case()
        packet = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["capture"]["authority"]
        records = deepcopy(packet["authority"]["revisions"])
        next(row for row in records if row["id"] == case["six"])["definition"]["format_version"] = 3
        with self.assertNumQueries(0), self.assertRaisesMessage(InvalidExpression, "no valid correction history"):
            derive_multiple_journal(records, packet["lineage"]["lesson_evidence"])

    def test_joint_case_overflow_stays_unfinished(self):
        from unittest.mock import patch
        from .wiki_actor_preview import evaluate_actor
        case = self.multiple_journal_case(ratings=("0", "5"))
        with patch("cgs.worlds.wiki_actor_authority_multiple_journal.MAX_JOURNAL_CASES", 1):
            result = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((result["computation"], result["coverage"], result["outcome"]), ("exhausted", "partial", None))

    def test_noninitial_journal_unknown_then_explicit_amendment_true(self):
        import json
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_journal_capture import replay_taught_journal
        from .wiki_authority_knowledge import ACTOR_AUTHORITY_RELATIVE_GAP_PROFILE
        case = self.noninitial_correction_case()
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        first, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.assertEqual(len(packet["journal"]["cases"]), 3)
        self.assertNotIn(case["three"], {row["id"] for row in packet["authority"]["revisions"]})
        with self.assertNumQueries(0):
            replayed, unused = replay_taught_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], first["outcome"])
        old_request = {**self.actor_request(case["lesson"]), "_actor_profile": ACTOR_AUTHORITY_RELATIVE_GAP_PROFILE}
        legacy = evaluate_actor(self.world, self.owner.pk, old_request)["public"]
        self.assertEqual(legacy["computation"], "unsupported")
        private = deepcopy(case["power_definition"])
        private["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(case["power"], private)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        old_request["_authority_source_edit"] = self.edit
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, old_request)["public"], legacy)
        self.teach(case["three"], learned=9)
        taught = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]
        self.assertEqual(taught["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    def test_noninitial_journal_explicit_correction_resolves_false(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.noninitial_correction_case(hole_correction=True)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual(first["outcome"]["value"]["kind"], "unknown")
        self.teach(case["three"], learned=9)
        taught = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]
        self.assertEqual(taught["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    def test_later_disclosed_correction_prunes_the_false_order(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_journal_capture import replay_taught_journal
        case = self.noninitial_correction_case(later_correction=True)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        packet = captured["capture"]["authority"]
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(len(packet["journal"]["cases"]), 2)
        self.assertNotIn(case["waiver"], {case["hypothesis"]["corrects"] for case in packet["journal"]["cases"]})
        with self.assertNumQueries(0):
            result, unused = replay_taught_journal(json.loads(json.dumps(packet)))
        self.assertEqual(result["outcome"], captured["public"]["outcome"])

    def test_noninitial_journal_correction_chaining_keeps_conditional_order(self):
        from .wiki_actor_preview import evaluate_actor
        case = self.noninitial_correction_case(chain=True)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        self.assertEqual(captured["public"]["outcome"]["value"]["kind"], "unknown")
        for candidate in captured["capture"]["authority"]["journal"]["cases"]:
            representative = next(row for row in candidate["order"]["representatives"] if row["id"] == case["last"])
            self.assertEqual(representative["correction_path"][:2], [case["five"], case["three"]])
        self.teach(case["three"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], captured["public"])

    def test_noninitial_journal_rejects_stale_correction_before_any_invariant(self):
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_journal import derive_taught_journal
        from .wiki_expressions import InvalidExpression
        case = self.noninitial_correction_case(later_correction=True, chain=True, ratings=("0", "5"))
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        self.assertEqual(captured["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        packet = captured["capture"]["authority"]
        records = deepcopy(packet["authority"]["revisions"])
        next(row for row in records if row["id"] == case["last"])["definition"]["revision_intent"]["corrects"] = case["waiver"]
        with self.assertNumQueries(0), self.assertRaisesMessage(InvalidExpression, "no valid correction history"):
            derive_taught_journal(records, packet["lineage"]["lesson_evidence"])

    def test_noninitial_journal_case_overflow_is_unfinished(self):
        from unittest.mock import patch
        from .wiki_actor_preview import evaluate_actor
        case = self.noninitial_correction_case(ratings=("0", "5"))
        with patch("cgs.worlds.wiki_actor_authority_journal.MAX_JOURNAL_CASES", 1):
            result = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((result["computation"], result["coverage"], result["outcome"]), ("exhausted", "partial", None))

    def test_noninitial_journal_keeps_legacy_own_position_cases(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_journal_capture import replay_taught_journal
        case = self.noninitial_correction_case(legacy_hole=True)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        packet = captured["capture"]["authority"]
        self.assertEqual(captured["public"]["outcome"]["value"]["kind"], "unknown")
        self.assertEqual({case["hypothesis"]["format_version"] for case in packet["journal"]["cases"]}, {1, 2, 3, 4})
        for candidate in packet["journal"]["cases"]:
            if candidate["hypothesis"]["format_version"] < 3:
                representative = next(row for row in candidate["order"]["representatives"] if row["id"] == case["five"])
                self.assertEqual((representative["logical_revision"], representative["logical_intent"]), (3, None))
        with self.assertNumQueries(0):
            result, unused = replay_taught_journal(json.loads(json.dumps(packet)))
        self.assertEqual(result["outcome"], captured["public"]["outcome"])
        self.teach(case["three"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})

    def test_noninitial_journal_rejects_a_format_downgrade(self):
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_journal import derive_taught_journal
        from .wiki_expressions import InvalidExpression
        case = self.noninitial_correction_case()
        packet = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["capture"]["authority"]
        records = deepcopy(packet["authority"]["revisions"])
        next(row for row in records if row["id"] == case["four"])["definition"]["format_version"] = 3
        with self.assertNumQueries(0), self.assertRaisesMessage(InvalidExpression, "no valid correction history"):
            derive_taught_journal(records, packet["lineage"]["lesson_evidence"])

    def test_noninitial_order_does_not_supply_the_original_clause_body(self):
        from uuid import uuid4
        from .test_wiki_authority import ref, quantity
        from .wiki_actor_preview import evaluate_actor
        case = self.noninitial_correction_case(later_correction=True)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        metadata = {"target": ref("definition_revision", case["three"]),
            "clause": ref("clause", case["hole_definition"]["expression"]["clause"])}
        root = deepcopy(case["power_definition"]["expression"])
        root["clause"] = str(uuid4())
        root["bindings"].update(metadata)
        power, power_definition = self.definition(self.entry("Original-clause waiver power", "source"), "instrument", root,
            roles={"holder": "character"}, result_domain="issuing_authority")
        modifier = deepcopy(case["hole_definition"]["expression"])
        modifier["clause"] = str(uuid4())
        modifier["bindings"].update(metadata, authority=ref("definition_family", power_definition["family"]),
            issued_at=quantity("6", "tick"))
        revision, unused = self.definition(self.entry("Waiver of the original instrument", "source"), "instrument", modifier,
            start=6, end=20, roles={"holder": "character"}, result_domain="waiver", policy="flag")
        self.teach(power)
        self.teach(revision)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual((first["computation"], first["outcome"]["value"]["kind"]), ("complete", "unknown"))
        self.teach(case["three"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": False})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_private_later_journal_edit_stays_hidden_until_explicitly_taught(self):
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        case = self.noninitial_correction_case(later_correction=True)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"]
        self.assertEqual(first["outcome"]["value"], {"kind": "boolean", "value": True})
        private = deepcopy(WikiRuleRevision.objects.get(pk=case["last"]).definition)
        private["revision_intent"] = {"kind": "amendment"}
        private["expression"]["args"] = [literal("boolean", value=False)]
        hidden = self.amend(case["last"], private)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)
        self.teach(hidden, learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": False})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    def test_noninitial_journal_retains_cases_needing_authority_context(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_journal_capture import replay_taught_journal
        case = self.noninitial_correction_case(office_prior=True)
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))
        first, packet = captured["public"], captured["capture"]["authority"]
        self.assertEqual((first["computation"], first["applicability"], first["outcome"]["value"]["kind"]), ("complete", "applies", "unknown"))
        self.assertTrue(any("context_required" in proof["precedence"] for proof in packet["proof"]))
        self.assertTrue(any(proof["result"]["outcome"]["value"] == {"kind": "boolean", "value": True} for proof in packet["proof"]))
        with self.assertNumQueries(0):
            replayed, unused = replay_taught_journal(json.loads(json.dumps(packet)))
        self.assertEqual(replayed["outcome"], first["outcome"])
        self.teach(case["three"], learned=9)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"], 9))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(case["lesson"]))["public"], first)

    def test_noninitial_authority_context_keeps_known_relative_applicability(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_journal_capture import replay_taught_journal
        case = self.noninitial_correction_case(office_prior=True)
        opening = self.apply({"op": "record_event", "name": "Order question Opening", "date_precision": "exact", "tick": 2, "changes": []})
        definition = deepcopy(WikiRuleRevision.objects.get(pk=case["question"]).definition)
        definition["effective"]["terms"].append({"kind": "relative", "event": opening, "order": "after"})
        lesson = self.teach(self.amend(case["question"], definition))
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(first["applicability"], "undetermined")
        report = self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Question Opening at6", "learned_at": 9, "reported_tick": 6})
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))
        result = captured["public"]
        self.assertEqual((result["computation"], result["applicability"], result["outcome"]["value"]["kind"]), ("complete", "applies", "unknown"))
        self.assertIn({"kind": "event_report", "id": report}, result["visible_dependencies"])
        with self.assertNumQueries(0):
            replayed, unused = replay_taught_journal(json.loads(json.dumps(captured["capture"]["authority"])))
        self.assertEqual((replayed["applicability"], replayed["outcome"]), (result["applicability"], result["outcome"]))
        self.teach(case["three"], learned=10)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 10))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], first)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"], result)

    def test_real_noninitial_journal_child_reopens_both_knowledge_results(self):
        self.assert_real_journal_child()

    def test_real_joint_journal_child_reopens_all_knowledge_results(self):
        self.assert_real_journal_child(multiple=True)

    def test_real_linked_journal_child_reopens_all_knowledge_results(self):
        self.assert_real_journal_child(linked=True)

    def test_real_opaque_issuing_child_reopens_all_knowledge_results(self):
        self.assert_real_journal_child(opaque=True)

    def test_real_mixed_waiver_child_reopens_all_knowledge_results(self):
        self.assert_real_journal_child(mixed=True)

    def assert_real_journal_child(self, *, multiple=False, linked=False, opaque=False, mixed=False):
        from uuid import uuid4
        from django.db import connection
        from .models import MutationReceipt, WikiRuleWork, WikiWorld
        from .test_wiki_authority import literal
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .test_wiki_preview_work import PreviewWorkTests
        from .wiki_temporal_runtime import retire_runtime_logins
        self.authority_runtime_adapter.stop()
        with AuthorityPreviewTests.runtime(self) as (admin, previous, retired), AuthorityPreviewTests.enabled(self):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            case = self.mixed_waiver_case() if mixed else self.prior_root_body_case() if opaque else (
                self.linked_journal_case() if linked else self.multiple_journal_case() if multiple else self.noninitial_correction_case())
            self.inline_preview_adapter.stop()
            saved = []

            def check(learned):
                key = str(uuid4())
                request = {key: value for key, value in self.actor_request(case["lesson"], learned).items() if not key.startswith("_")}
                before = (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count())
                response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
                    headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
                self.assertIn(response.status_code, (200, 202), response.json())
                work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=key)
                result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
                self.assertTrue(work.process_attempts.filter(return_code=0, receipt__isnull=True).exists())
                self.assertIsNone(work.original_receipt_id)
                self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
                saved.append((work, result))
                return result

            first = check(8)
            self.assertEqual(first["outcome"]["value"]["kind"], "unknown")
            private = deepcopy(case["power_definition"])
            if linked or opaque or mixed:
                private["revision_intent"] = {"kind": "amendment"}
            private["expression"]["args"] = [literal("boolean", value=False)]
            self.amend(case["power"], private)
            self.assertEqual(check(8), first)
            if multiple or linked or mixed:
                self.teach(case["two"], learned=9)
                self.assertEqual(check(9)["outcome"]["value"]["kind"], "unknown")
            self.teach(case["waiver_two"] if mixed else case["two"] if opaque else case["three"],
                learned=10 if multiple or linked or mixed else 9)
            self.assertEqual(check(10 if multiple or linked or mixed else 9)["outcome"]["value"], {"kind": "boolean", "value": True})
            for work, result in saved:
                count = work.process_attempts.count()
                reply = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
                self.assertEqual(reply.status_code, 200, reply.json())
                self.assertEqual(reply.json(), result)
                self.assertEqual(work.process_attempts.count(), count)
                self.assertEqual(work.chunks.get().outputs["capture"]["_audit"]["source_edit"], work.source_edit)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def original_clause_case(self, *, change=None):
        from uuid import uuid4
        from .test_wiki_authority import literal, ref, quantity
        case=self.initial_correction_case(amendment_from=8)
        if change:
            corrected=deepcopy(WikiRuleRevision.objects.get(pk=case['corrected']).definition)
            corrected['revision_intent']={'kind':'correction','corrects':case['corrected']}
            if change=='address':
                corrected['expression']['clause']=str(uuid4())
            elif change=='meaning':
                corrected['expression']['args']=[literal('boolean',value=True)]
            else:
                raise AssertionError('Unknown correction control')
            case['latest_correction']=self.amend(case['corrected'],corrected)
            self.teach(case['latest_correction'])
        self.teach(case['intervening'],learned=9)
        metadata={'target':ref('definition_revision',case['waiver']),
            'clause':ref('clause',case['original']['expression']['clause'])}
        root=deepcopy(case['power_definition']['expression'])
        root['clause']=str(uuid4())
        root['bindings'].update(metadata)
        power,power_definition=self.definition(self.entry('Withdrawal power','source'),'instrument',root,
            roles={'holder':'character'},result_domain='issuing_authority')
        withdrawal=deepcopy(case['original']['expression'])
        withdrawal['clause']=str(uuid4())
        withdrawal['bindings'].update(metadata,authority=ref('definition_family',power_definition['family']),
            issued_at=quantity('6','tick'))
        revision,unused=self.definition(self.entry('Withdrawal of original waiver','source'),'instrument',withdrawal,
            start=6,end=20,roles={'holder':'character'},result_domain='waiver',policy='flag')
        self.teach(power,learned=9)
        self.teach(revision,learned=9)
        case.update(withdrawal=revision,withdrawal_power=power,withdrawal_power_definition=power_definition)
        return case

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_derived_order_does_not_supply_an_untaught_original_clause(self):
        from uuid import uuid4
        from .test_wiki_authority import ref, quantity
        from .wiki_actor_preview import evaluate_actor
        case=self.original_clause_case()
        unknown=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public']
        self.assertEqual(unknown['computation'],'complete',unknown)
        self.assertEqual(unknown['outcome']['value']['kind'],'unknown',unknown)
        self.teach(case['waiver'],learned=10)
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public'],unknown)
        known=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],10))['public']
        self.assertEqual(known['computation'],'complete',known)
        self.assertEqual(known['outcome']['value'],{'kind':'boolean','value':False},known)

    def test_unrelated_original_clause_address_does_not_disable_the_current_waiver(self):
        from .wiki_actor_preview import evaluate_actor
        case=self.original_clause_case(change='address')
        known=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public']
        self.assertEqual(known['computation'],'complete',known)
        self.assertEqual(known['outcome']['value'],{'kind':'boolean','value':True},known)
        self.teach(case['waiver'],learned=10)
        later=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],10))['public']
        self.assertEqual(later['outcome']['value'],{'kind':'boolean','value':True},later)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_same_clause_id_with_changed_meaning_stays_unresolved_after_teaching(self):
        from .test_wiki_authority import ref
        from .wiki_actor_preview import evaluate_actor
        case=self.original_clause_case(change='meaning')
        before=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public']
        self.assertEqual(before['outcome']['value']['kind'],'unknown',before)
        self.teach(case['waiver'],learned=10)
        after=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],10))['public']
        self.assertEqual(after['computation'],'complete',after)
        self.assertEqual(after['outcome']['value']['kind'],'unknown',after)
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public'],before)
        # Explicitly correcting both references resolves compatibility. Neither
        # the shared clause ID nor new private canon may retarget old lessons.
        power=deepcopy(case['withdrawal_power_definition'])
        power.update(format_version=3,revision_intent={'kind':'correction','corrects':case['withdrawal_power']})
        power['expression']['bindings']['target']=ref('definition_revision',case['latest_correction'])
        corrected_power=self.amend(case['withdrawal_power'],power)
        withdrawal=deepcopy(WikiRuleRevision.objects.get(pk=case['withdrawal']).definition)
        withdrawal.update(format_version=4,revision_intent={'kind':'correction','corrects':case['withdrawal']},
            enactment={'kind':'universal_scope'})
        withdrawal['expression']['bindings']['target']=ref('definition_revision',case['latest_correction'])
        corrected_withdrawal=self.amend(case['withdrawal'],withdrawal)
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],10))['public'],after)
        self.teach(corrected_power,learned=11)
        self.teach(corrected_withdrawal,learned=11)
        resolved=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],11))['public']
        self.assertEqual(resolved['computation'],'complete',resolved)
        self.assertEqual(resolved['outcome']['value'],{'kind':'boolean','value':False},resolved)
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],10))['public'],after)

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_derived_initial_anchor_joins_reported_issuance_time(self):
        from .test_wiki_authority import literal
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_lineage import replay_derived_authority
        case=self.initial_correction_case()
        opening=self.apply({'op':'record_event','name':'Opening','date_precision':'exact','tick':9,'changes':[]})
        power=deepcopy(case['power_definition'])
        power.update(format_version=3,revision_intent={'kind':'correction','corrects':case['power']})
        power['effective']['terms'].append({'kind':'relative','event':opening,'order':'after'})
        relative_power=self.amend(case['power'],power)
        self.teach(relative_power)
        prior=deepcopy(WikiRuleRevision.objects.get(pk=case['corrected']).definition)
        prior['revision_intent']={'kind':'correction','corrects':case['corrected']}
        prior['expression']['args']=[literal('boolean',value=False)]
        corrected_prior=self.amend(case['corrected'],prior)
        self.teach(corrected_prior)
        amendment=deepcopy(WikiRuleRevision.objects.get(pk=case['intervening']).definition)
        amendment['revision_intent']={'kind':'correction','corrects':case['intervening']}
        amendment['expression']['args']=[literal('boolean',value=True)]
        corrected_amendment=self.amend(corrected_prior,amendment)
        self.teach(case['intervening'],learned=9)
        self.teach(corrected_amendment,learned=9)
        before=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public']
        self.assertEqual(before['computation'],'complete',before)
        self.assertEqual(before['outcome']['value']['kind'],'unknown',before)
        self.apply({'op':'edit_event','event_id':opening,'name':'Opening','date_precision':'exact','tick':12})
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public'],before)
        report=self.apply({'op':'record_event_report','event_id':opening,'observer_id':self.holder,
            'title':'Opening reported at4','learned_at':10,'reported_tick':4})
        self.assertEqual(evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],9))['public'],before)
        captured=evaluate_actor(self.world,self.owner.pk,self.actor_request(case['lesson'],10))
        known=captured['public']
        self.assertEqual(known['outcome']['value'],{'kind':'boolean','value':True},known)
        self.assertIn({'kind':'event_report','id':report},known['visible_dependencies'])
        with self.assertNumQueries(0):
            replayed,unused=replay_derived_authority(captured['capture']['authority'])
        self.assertEqual(replayed['outcome']['value'],{'kind':'boolean','value':True})

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def test_real_derived_anchor_child_keeps_prior_unknown_and_explicit_false(self):
        from uuid import uuid4
        from django.db import connection
        from .models import MutationReceipt, WikiRuleWork, WikiWorld
        from .test_wiki_authority import literal
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .test_wiki_preview_work import PreviewWorkTests
        from .wiki_temporal_runtime import retire_runtime_logins
        self.authority_runtime_adapter.stop()
        with AuthorityPreviewTests.runtime(self) as (admin,previous,retired),AuthorityPreviewTests.enabled(self):
            retire_runtime_logins(admin,retired_roles=[retired],database=connection.settings_dict['NAME'])
            case=self.initial_correction_case()
            self.inline_preview_adapter.stop()
            works=[]
            def check(learned):
                request={key:value for key,value in self.actor_request(case['lesson'],learned).items() if not key.startswith('_')}
                before=(WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.count())
                key=str(uuid4())
                response=self.browser.post(self.path+'/actor-previews',request,content_type='application/json',
                    headers={'X-CSRFToken':self.token,'Idempotency-Key':key})
                self.assertIn(response.status_code,(200,202),response.json())
                work=WikiRuleWork.objects.get(wiki_id=self.world,payload__preview_key=key)
                result=response.json() if response.status_code==200 else PreviewWorkTests.finish(self,work)
                self.assertTrue(work.process_attempts.filter(return_code=0,receipt__isnull=True).exists())
                self.assertIsNone(work.original_receipt_id)
                self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.count()),before)
                works.append(work)
                return result
            first=check(8)
            self.assertEqual(first['outcome']['value']['kind'],'unknown',first)
            private=deepcopy(case['power_definition'])
            private['expression']['args']=[literal('boolean',value=False)]
            self.amend(case['power'],private)
            self.assertEqual(check(8),first)
            self.teach(case['intervening'],learned=9)
            known=check(9)
            self.assertEqual(known['outcome']['value'],{'kind':'boolean','value':False},known)
            for work,result in ((works[0],first),(works[-1],known)):
                attempts=work.process_attempts.count()
                response=self.browser.get(self.path+'/rule-work/'+str(work.pk)+'/preview')
                self.assertEqual(response.status_code,200,response.json())
                self.assertEqual(response.json(),result)
                self.assertEqual(work.process_attempts.count(),attempts)
                self.assertEqual(work.chunks.get().outputs['capture']['_audit']['source_edit'],work.source_edit)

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
            authority=stored["capture"]["authority"]
            if authority.get("kind")=="actor_derived_authority_snapshot":
                authority=authority["authority"]
            self.assertEqual(authority["frame"]["source_edit"], work.source_edit)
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
        resolved = evaluate_actor(self.world, self.owner.pk, {**self.actor_request(lesson), "_actor_profile": "actor-authority-v2.9"})
        self.assertEqual(resolved["public"]["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(len(resolved["capture"]["authority"]["alternatives"]), 3)
        current = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))
        self.assertEqual(current["public"]["outcome"]["value"]["kind"], "unknown")
        self.assertTrue(any(flag for region in current["capture"]["authority"]["proof"]["regions"]
            for flag in region["details"]["contexts"]))

    def test_successors_target_does_not_constrain_its_untaught_predecessor(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused, unused = self.missing_predecessor_case(ratings=("0", "10"))
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(result["computation"], "complete", result)
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")

    def test_independently_decisive_failure_survives_one_unknown_waiver(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused, unused = self.missing_predecessor_case(ratings=("0", "10"), unwaivable=True)
        result = evaluate_actor(self.world, self.owner.pk, {**self.actor_request(lesson), "_actor_profile": "actor-authority-v2.9"})["public"]
        self.assertEqual(result["computation"], "complete", result)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})
        current = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual((current["computation"], current["outcome"]["value"]["kind"]), ("complete", "unknown"))

    def test_selected_question_outside_its_period_does_not_need_modifier_lineage(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused, unused = self.missing_predecessor_case(outside=True)
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual((result["computation"], result["applicability"], result["outcome"]), ("complete", "outside", None))

    @override_settings(WIKI_AUTHORITY_ENACTMENT_WRITES=True)
    def relative_authority_case(self, *, missing_intermediate=False, ratings=("5", "5")):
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
        self.relative_prior = prior
        lesson = self.teach(question)
        for revision in (original_power, relative_power, waiver, prior, current):
            if not missing_intermediate or revision != prior:
                self.teach(revision)
        for identity, value in zip((self.a, self.b), ratings):
            fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=identity)
            if fact.value != value:
                self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": value, "citation_id": self.source})
            self.apply({"op": "record_observation", "observer_id": self.holder, "source_kind": "assertion",
                "source_id": str(fact.pk), "about_tick": 7, "learned_at": 8})
        return lesson, opening

    @patch("cgs.worlds.wiki_authority_knowledge.ACTOR_AUTHORITY_PROFILE", "actor-authority-v2.5")
    def test_missing_relative_predecessor_keeps_issuer_unknown_until_taught(self):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_relative_gap import replay_relative_gap
        from .wiki_authority_knowledge import ACTOR_AUTHORITY_DERIVED_PROFILE
        lesson, opening = self.relative_authority_case(missing_intermediate=True)
        first = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))
        unknown = first["public"]
        self.assertEqual((unknown["computation"], unknown["outcome"]["value"]["kind"]), ("complete", "unknown"))
        legacy = {**self.actor_request(lesson), "_actor_profile": ACTOR_AUTHORITY_DERIVED_PROFILE}
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, legacy)["public"]["computation"], "unsupported")
        with self.assertNumQueries(0):
            replay = replay_relative_gap(json.loads(json.dumps(first["capture"]["authority"])))
        self.assertEqual(replay["outcome"], unknown["outcome"])
        self.apply({"op": "edit_event", "event_id": opening, "name": "Opening", "date_precision": "exact", "tick": 9})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Reported Opening", "learned_at": 9, "reported_tick": 4})
        reported = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"]
        self.assertEqual(reported["outcome"]["value"]["kind"], "unknown")
        self.teach(self.relative_prior, learned=10)
        taught = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 10))["public"]
        self.assertEqual(taught["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], unknown)
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"], reported)

    def relative_gap_question(self):
        lesson, opening = self.relative_authority_case(missing_intermediate=True)
        selected = WikiArtifactObservation.objects.get(pk=lesson)
        definition = deepcopy(selected.snapshot["definition"])
        definition["effective"]["terms"].append({"kind": "relative", "event": opening, "order": "after"})
        revision = self.amend(str(selected.definition_revision_id), definition)
        return self.teach(revision), opening

    @patch("cgs.worlds.wiki_authority_knowledge.ACTOR_AUTHORITY_PROFILE", "actor-authority-v2.5")
    def assert_relative_gap_period(self, report, applicability):
        import json
        from .wiki_actor_preview import evaluate_actor
        from .wiki_actor_authority_relative_gap import replay_relative_gap
        lesson, opening = self.relative_gap_question()
        before = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual((before["applicability"], before["outcome"]["value"]["kind"]), ("undetermined", "unknown"))
        self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
            "title": "Reported question boundary", "learned_at": 9, **report})
        captured = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))
        result = captured["public"]
        self.assertEqual((result["computation"], result["applicability"]), ("complete", applicability), result)
        self.assertEqual(result["outcome"], None if applicability == "outside" else {
            "type": "eligibility", "value": {"kind": "unknown", "reason": "Missing taught lineage or relative applicability is unresolved."}})
        with self.assertNumQueries(0):
            replay = replay_relative_gap(json.loads(json.dumps(captured["capture"]["authority"])))
        self.assertEqual((replay["applicability"], replay["outcome"]), (result["applicability"], result["outcome"]))
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"], before)

    def test_missing_relative_question_after6_applies_at7(self):
        self.assert_relative_gap_period({"reported_tick": 6}, "applies")

    def test_missing_relative_question_after7_is_outside_at7(self):
        self.assert_relative_gap_period({"reported_tick": 7}, "outside")

    def test_missing_relative_question_range6to7_keeps_joint_applicability(self):
        self.assert_relative_gap_period({"earliest_tick": 6, "latest_tick": 7}, "undetermined")

    @patch("cgs.worlds.wiki_authority_knowledge.ACTOR_AUTHORITY_PROFILE", "actor-authority-v2.5")
    def test_conflicting_missing_relative_reports_cannot_prove_a_boolean(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, opening = self.relative_authority_case(missing_intermediate=True, ratings=("0", "5"))
        self.assertEqual(evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]["outcome"]["value"],
            {"kind": "boolean", "value": False})
        for tick in (6, 7):
            self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
                "title": "Conflicting report " + str(tick), "learned_at": 9, "reported_tick": tick})
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson, 9))["public"]
        self.assertEqual((result["computation"], result["applicability"], result["outcome"]["value"]["kind"]),
            ("complete", "undetermined", "unknown"))
        self.assertIn("AUTHORITY_RELATIVE_GAP_CONFLICT", {reason["code"] for reason in result["reasons"]})

    def test_missing_relative_region_overflow_is_unfinished_not_a_boolean(self):
        from unittest.mock import patch
        from .wiki_actor_preview import evaluate_actor
        lesson, unused = self.relative_gap_question()
        with patch("cgs.worlds.wiki_temporal_regions.MAX_REGIONS", 1):
            result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual((result["computation"], result["coverage"], result["outcome"]), ("exhausted", "partial", None))

    def test_relative_gap_one_family_cannot_fix_two_failed_conjuncts(self):
        from .wiki_actor_preview import evaluate_actor
        lesson, unused = self.relative_authority_case(missing_intermediate=True, ratings=("0", "5"))
        result = evaluate_actor(self.world, self.owner.pk, {**self.actor_request(lesson), "_actor_profile": "actor-authority-v2.5"})["public"]
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})
        current = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual((current["computation"], current["outcome"]["value"]["kind"]), ("complete", "unknown"))

    def relative_gap_false_dispositions(self, *, disjunction=False):
        from .test_wiki_authority import literal
        lesson, unused = self.relative_authority_case(missing_intermediate=True, ratings=("5", "10"))
        selected = WikiArtifactObservation.objects.get(pk=lesson)
        definition = deepcopy(selected.snapshot["definition"])
        predicate = definition["expression"]["args"][0]
        if disjunction:
            predicate["operator"] = "O05"
        for requirement in predicate["args"]:
            requirement["bindings"]["when_waived"] = literal("boolean", value=False)
        return self.teach(self.amend(str(selected.definition_revision_id), definition))

    @patch("cgs.worlds.wiki_authority_knowledge.ACTOR_AUTHORITY_PROFILE", "actor-authority-v2.5")
    def test_relative_gap_false_disposition_can_defeat_a_raw_true_predicate(self):
        from .wiki_actor_preview import evaluate_actor
        lesson = self.relative_gap_false_dispositions()
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")

    @patch("cgs.worlds.wiki_authority_knowledge.ACTOR_AUTHORITY_PROFILE", "actor-authority-v2.5")
    def test_relative_gap_true_disjunction_is_invariant_under_one_false_disposition(self):
        from .wiki_actor_preview import evaluate_actor
        lesson = self.relative_gap_false_dispositions(disjunction=True)
        result = evaluate_actor(self.world, self.owner.pk, self.actor_request(lesson))["public"]
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_real_relative_gap_child_reopens_unknown_and_explicitly_taught_true(self):
        from uuid import uuid4
        from .models import MutationReceipt, WikiRuleWork, WikiWorld
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .test_wiki_preview_work import PreviewWorkTests
        from .wiki_temporal_runtime import retire_runtime_logins
        self.authority_runtime_adapter.stop()
        with AuthorityPreviewTests.runtime(self) as (admin, previous, retired), AuthorityPreviewTests.enabled(self):
            retire_runtime_logins(admin, retired_roles=[retired], database=admin.info.dbname)
            lesson, opening = self.relative_authority_case(missing_intermediate=True)
            self.inline_preview_adapter.stop()
            saved = []

            def check(learned):
                request = {key: value for key, value in self.actor_request(lesson, learned).items() if not key.startswith("_")}
                before = (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count())
                key = str(uuid4())
                response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
                    headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
                self.assertIn(response.status_code, (200, 202), response.json())
                work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=key)
                result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
                self.assertTrue(work.process_attempts.filter(return_code=0, receipt__isnull=True).exists())
                self.assertIsNone(work.original_receipt_id)
                self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
                saved.append((work, result))
                return result

            unknown = check(8)
            self.assertEqual(unknown["outcome"]["value"]["kind"], "unknown")
            self.apply({"op": "edit_event", "event_id": opening, "name": "Opening", "date_precision": "exact", "tick": 9})
            self.assertEqual(check(8), unknown)
            self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
                "title": "Explicit timing", "learned_at": 9, "reported_tick": 4})
            self.assertEqual(check(9)["outcome"]["value"]["kind"], "unknown")
            self.teach(self.relative_prior, learned=10)
            self.assertEqual(check(10)["outcome"]["value"], {"kind": "boolean", "value": True})
            for work, result in saved:
                count = work.process_attempts.count()
                reply = self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview")
                self.assertEqual(reply.status_code, 200, reply.json())
                self.assertEqual(reply.json(), result)
                self.assertEqual(work.process_attempts.count(), count)
                self.assertEqual(work.chunks.get().outputs["capture"]["_audit"]["source_edit"], work.source_edit)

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
        self.assert_mixed_actor_archive()

    @patch("cgs.worlds.wiki_authority_knowledge.ACTOR_AUTHORITY_PROFILE", "actor-authority-v2.5")
    def test_runtime_relative_gap_and_mixed_lessons_survive_older_artifact_rollback(self):
        self.assert_mixed_actor_archive(relative_gap=True)

    def test_runtime_taught_journal_and_mixed_lessons_survive_older_artifact_rollback(self):
        self.assert_mixed_actor_archive(journal=True)

    def test_runtime_multiple_journal_and_mixed_lessons_survive_older_artifact_rollback(self):
        self.assert_mixed_actor_archive(multiple=True)

    def test_runtime_linked_journal_and_mixed_lessons_survive_older_artifact_rollback(self):
        self.assert_mixed_actor_archive(linked=True)

    def test_runtime_opaque_issuing_and_mixed_lessons_survive_older_artifact_rollback(self):
        self.assert_mixed_actor_archive(opaque=True)

    def test_runtime_mixed_waiver_bound_survives_older_artifact_rollback(self):
        self.assert_mixed_actor_archive(mixed=True)

    def assert_mixed_actor_archive(self, *, relative_gap=False, journal=False, multiple=False, linked=False, opaque=False, mixed=False):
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
            if mixed:
                case = self.mixed_waiver_case()
                question, lesson = case['question'], case['lesson']
            elif opaque:
                case = self.prior_root_body_case()
                question, lesson = case['question'], case['lesson']
            elif linked:
                case = self.linked_journal_case()
                question, lesson = case['question'], case['lesson']
            elif multiple:
                case = self.multiple_journal_case()
                question, lesson = case['question'], case['lesson']
            elif journal:
                case = self.noninitial_correction_case()
                question, lesson = case['question'], case['lesson']
            elif relative_gap:
                lesson, opening = self.relative_authority_case(missing_intermediate=True)
                question = str(WikiArtifactObservation.objects.get(pk=lesson).definition_revision_id)
                self.apply({"op": "record_event_report", "event_id": opening, "observer_id": self.holder,
                    "title": "Archived reported date", "learned_at": 9, "reported_tick": 4})
            else:
                case = self.initial_correction_case()
                question, lesson = case['question'], case['lesson']
                self.teach(case['intervening'], learned=9)
            old = self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
                "source_kind": "definition_revision", "source_id": question, "learned_at": 8})
            self.inline_preview_adapter.stop()
            request = {key: value for key, value in self.actor_request(lesson, 9).items() if not key.startswith("_")}
            key = str(uuid4())
            response = self.browser.post(self.path + "/actor-previews", request, content_type="application/json",
                headers={"X-CSRFToken": self.token, "Idempotency-Key": key})
            self.assertIn(response.status_code, (200, 202), response.json())
            work = WikiRuleWork.objects.get(wiki_id=self.world, payload__preview_key=key)
            result = response.json() if response.status_code == 200 else PreviewWorkTests.finish(self, work)
            work.refresh_from_db()
            if relative_gap or journal or multiple or linked or opaque or mixed:
                self.assertEqual(result['outcome']['value']['kind'], 'unknown')
            else:
                self.assertEqual(result['outcome']['value'],{'kind':'boolean','value':False})
            saved_work = deepcopy((work.payload, work.result))
            saved_output = deepcopy(work.chunks.get(position=0).outputs)
            if mixed:
                self.assertEqual(saved_output['capture']['authority']['kind'], 'actor_mixed_waiver_snapshot')
                self.assertTrue(saved_output['capture']['authority']['journal']['cases'])
                self.assertTrue(saved_output['capture']['authority']['proof']['regions'])
            elif opaque:
                self.assertEqual(saved_output['capture']['authority']['kind'], 'actor_opaque_issuing_snapshot')
                self.assertEqual(len(saved_output['capture']['authority']['journal']['cases']), 3)
                self.assertEqual(len(saved_output['capture']['authority']['proof']), 3)
            elif linked:
                self.assertEqual(saved_output['capture']['authority']['kind'], 'actor_linked_journal_snapshot')
                self.assertEqual(len(saved_output['capture']['authority']['journal']['journals']), 2)
                self.assertEqual(len(saved_output['capture']['authority']['journal']['cases']), 9)
                self.assertEqual(len(saved_output['capture']['authority']['proof']), 9)
            elif multiple:
                self.assertEqual(saved_output['capture']['authority']['kind'], 'actor_multiple_journal_snapshot')
                self.assertEqual(len(saved_output['capture']['authority']['journal']['holes']), 2)
                self.assertEqual(len(saved_output['capture']['authority']['journal']['cases']), 21)
                self.assertEqual(len(saved_output['capture']['authority']['proof']), 21)
            elif journal:
                self.assertEqual(saved_output['capture']['authority']['kind'], 'actor_taught_journal_snapshot')
                self.assertEqual(len(saved_output['capture']['authority']['journal']['cases']), 3)
                self.assertEqual(len(saved_output['capture']['authority']['proof']), 3)
            elif relative_gap:
                self.assertEqual(saved_output['capture']['authority']['kind'], 'actor_authority_relative_gap')
                self.assertTrue(saved_output['capture']['authority']['regions'])
            else:
                self.assertEqual(saved_output['capture']['authority']['lineage']['initial_anchors'][case['waiver']]['ordinal'],1)
            saved_lessons = list(WikiArtifactObservation.objects.filter(observer_id=self.holder).order_by("pk").values(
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
            self.assertEqual(list(WikiArtifactObservation.objects.filter(observer_id=self.holder).order_by("pk").values(
                "id", "format_version", "snapshot", "source_edit", "public_refs")), saved_lessons)
            work.refresh_from_db()
            self.assertEqual((work.kind, work.state), ("preview_actor", "complete"))
            self.assertEqual((work.payload, work.result), saved_work)
            self.assertEqual(work.chunks.get(position=0).outputs, saved_output)
            self.assertEqual(self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview").json(), result)
            if mixed:
                from .wiki_actor_authority_mixed_waiver import replay_mixed_waiver
                restored_capture = work.chunks.get(position=0).outputs['capture']['authority']
                with self.assertNumQueries(0):
                    replayed = replay_mixed_waiver(restored_capture)
                self.assertEqual(replayed['outcome'], result['outcome'])
            elif opaque:
                from .wiki_actor_authority_opaque_capture import replay_opaque_journal
                restored_capture = work.chunks.get(position=0).outputs['capture']['authority']
                with self.assertNumQueries(0):
                    replayed, unused = replay_opaque_journal(restored_capture)
                self.assertEqual(replayed['outcome'], result['outcome'])
            elif linked:
                from .wiki_actor_authority_linked_capture import replay_linked_journal
                restored_capture = work.chunks.get(position=0).outputs['capture']['authority']
                with self.assertNumQueries(0):
                    replayed, unused = replay_linked_journal(restored_capture)
                self.assertEqual(replayed['outcome'], result['outcome'])
            elif multiple:
                from .wiki_actor_authority_multiple_capture import replay_multiple_journal
                restored_capture = work.chunks.get(position=0).outputs['capture']['authority']
                with self.assertNumQueries(0):
                    replayed, unused = replay_multiple_journal(restored_capture)
                self.assertEqual(replayed['outcome'], result['outcome'])
            elif journal:
                from .wiki_actor_authority_journal_capture import replay_taught_journal
                restored_capture = work.chunks.get(position=0).outputs['capture']['authority']
                with self.assertNumQueries(0):
                    replayed, unused = replay_taught_journal(restored_capture)
                self.assertEqual(replayed['outcome'], result['outcome'])
            elif relative_gap:
                from .wiki_actor_authority_relative_gap import replay_relative_gap
                restored_capture = work.chunks.get(position=0).outputs['capture']['authority']
                with self.assertNumQueries(0):
                    replayed = replay_relative_gap(restored_capture)
                self.assertEqual(replayed['outcome'], result['outcome'])
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, to_regclass('wiki_authority_target')")
                actual_user, target_index = cursor.fetchone()
                self.assertEqual(actual_user, runtime_settings["USER"])
                self.assertIsNotNone(target_index)
            loader = MigrationExecutor(connection).loader
            leaves = loader.graph.leaf_nodes("worlds")
            self.assertEqual(len(leaves), 1)
            self.assertIn(leaves[0], loader.applied_migrations)
            from .models import WikiGrantTemporalProof, WikiResponseTemporalProof
            with connection.cursor() as cursor:
                for model in (WikiGrantTemporalProof, WikiResponseTemporalProof):
                    cursor.execute("SELECT to_regclass(%s)", [model._meta.db_table])
                    self.assertIsNotNone(cursor.fetchone()[0])
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertEqual(cursor.fetchone()[0], schema_settings["USER"])
