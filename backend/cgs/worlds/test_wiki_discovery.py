from copy import deepcopy
from uuid import uuid4
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from .models import (WikiDiscoveryRun, WikiEntry, WikiEvent, WikiEventRuleAssociation,
    WikiRuleAssociationReview, WikiRuleCandidate, WikiWorld)
from .test_wiki_expressions import call, literal, quantity
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_wire import rule_validator


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DiscoveryTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def declaration(self, entry, purpose, expression, roles, *, previous=None, family=None):
        definition = {"family": family or str(uuid4()), "entry": entry, "purpose": purpose,
            "result_domain": "applicability" if purpose == "discovery" else purpose, "expression": expression,
            "roles": roles, "source": [], "registry": RATING_REGISTRY_V1,
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": previous, "policy": "flag"})
        return revision, definition

    def rule(self, name):
        entry = self.entry(name, "requirement")
        return self.declaration(entry, "compliance", call("O03.EQ", call("O02",
            subject={"kind": "role", "name": "subject"}, field=literal("text", value="status")),
            literal("text", value="Cleared")), {"subject": "character"})

    def scope(self, rule, facets, expression=None, *, roles=None, previous=None, family=None):
        revision, definition = rule
        mapping = roles or {"subject": ("character", "performer")}
        bindings = {"rule_family": literal("ref", ref={"id": definition["family"], "kind": "rule_family"}),
            "node_kinds": literal("collection", members=[{"kind": "text", "value": "occurrence"}, {"kind": "text", "value": "action"}]),
            **{"role_" + key: literal("text", value=value[1]) for key, value in mapping.items()},
            "match_behavior": literal("collection", members=[{"kind": "ref", "ref": {"id": entry, "kind": "behavior"}} for entry in facets])}
        return self.declaration(definition["entry"], "discovery", call("O24", expression or literal("boolean", value=True), **bindings),
            {key: value[0] for key, value in mapping.items()}, previous=previous, family=family)

    def setup_crossing(self):
        self.traveler = self.entry("Traveler", "person")
        self.teller = self.entry("Unrelated attendant", "person")
        self.border = self.entry("Border", "place")
        self.crossing = self.entry("Controlled crossing", "behavior")
        self.proximity = self.entry("Recorded restricted-site proximity", "behavior")
        self.fact(self.traveler, "status", "Cleared")
        self.b, self.n, self.h = (self.rule(name) for name in ("Border permit", "Site access", "Harbor rule"))
        self.scope(self.b, [self.crossing])
        self.scope(self.n, [self.crossing, self.proximity])
        self.harbor_scope = self.scope(self.h, [self.crossing], literal("boolean", value=False))

    def crossing_event(self, **overrides):
        return self.apply({"op": "record_event", "name": "Untagged crossing", "tick": 0,
            "performer_ids": [self.traveler], "participant_ids": [self.teller], "place_ids": [self.border],
            "behavior_ids": [self.crossing, self.proximity],
            "manual_rules": [{"family_id": self.b[1]["family"], "subject_id": self.teller}], **overrides})

    def candidate(self, event, family, action):
        run = WikiDiscoveryRun.objects.filter(event_id=event).order_by("-source_edit").first()
        return run.candidates.get(rule_revision__family_id=family, action=action)

    def test_independent_add_and_binding_repair_preserve_review_evidence(self):
        self.setup_crossing()
        event = self.crossing_event()
        correction = self.candidate(event, self.b[1]["family"], "correct")
        self.assertEqual(correction.before["bindings"]["subject"]["id"], self.teller)
        self.assertEqual(correction.bindings["subject"]["id"], self.traveler)
        self.assertEqual(correction.evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertTrue(rule_validator("Result").is_valid(correction.evidence["scope"]))
        self.assertTrue(rule_validator("Result").is_valid(correction.evidence["result"]))
        first = self.apply({"op": "review_rule_candidate", "candidate_id": str(correction.pk), "decision": "accept", "rationale": "Traveler is the performer."})
        missing = self.candidate(event, self.n[1]["family"], "add")
        second = self.apply({"op": "review_rule_candidate", "candidate_id": str(missing.pk), "decision": "accept", "rationale": "Site facet is recorded."})
        rows = WikiEventRuleAssociation.objects.filter(event_id=event, active=True)
        self.assertEqual(rows.count(), 2)
        self.assertTrue(all(row.bindings["subject"]["id"] == self.traveler for row in rows))
        self.assertTrue(all(row.receipt_id for row in WikiRuleAssociationReview.objects.filter(pk__in=(first, second))))
        self.assertEqual(WikiRuleCandidate.objects.get(pk=correction.pk).before["bindings"]["subject"]["id"], self.teller)
        response = self.browser.get(self.path + "/timeline")
        self.assertEqual(response.status_code, 200, response.json())
        saved = next(row for row in response.json()["timeline"] if row["id"] == event)["rule_discovery"]
        self.assertEqual(len(saved["associations"]), 2)
        self.assertEqual({row["id"] for row in saved["reviews"] if row["decision"] == "accept"}, {first, second})

    def test_reject_does_not_remove_objective_scope_and_changes_recheck(self):
        self.setup_crossing()
        event = self.crossing_event()
        outside = self.candidate(event, self.h[1]["family"], "outside")
        self.apply({"op": "review_rule_candidate", "candidate_id": str(outside.pk), "decision": "reject", "rationale": "No harbor scope."})
        self.assertEqual(self.candidate(event, self.h[1]["family"], "outside").evidence["scope"]["outcome"]["value"]["value"], False)
        old, definition = self.harbor_scope
        expression = deepcopy(definition["expression"])
        expression["args"] = [literal("boolean", value=True)]
        self.declaration(definition["entry"], "discovery", expression, definition["roles"], previous=old, family=definition["family"])
        self.assertIsNotNone(self.candidate(event, self.h[1]["family"], "add"))
        self.assertEqual(WikiDiscoveryRun.objects.filter(event_id=event).order_by("-source_edit").first().checked, 3)
        self.assertEqual(WikiRuleAssociationReview.objects.filter(event_id=event, decision="reject").count(), 1)

    def test_unknown_dates_and_ambiguous_roles_do_not_invent_a_binding(self):
        self.setup_crossing()
        undated = self.crossing_event(tick=None, date_precision="unknown", manual_rules=[])
        candidate = self.candidate(undated, self.b[1]["family"], "unresolved")
        self.assertIsNone(candidate.evidence["result"])
        self.assertTrue(rule_validator("Result").is_valid(candidate.evidence["scope"]), candidate.evidence["scope"])
        self.assertEqual(self.post({"op": "review_rule_candidate", "candidate_id": str(candidate.pk), "decision": "accept"}).status_code, 422)
        event = self.crossing_event(performer_ids=[self.teller, self.traveler], manual_rules=[])
        run = WikiDiscoveryRun.objects.filter(event_id=event).order_by("-source_edit").first()
        alternatives = list(run.candidates.filter(rule_revision__family_id=self.b[1]["family"]))
        self.assertEqual(len(alternatives), 2)
        self.assertTrue(all(row.evidence["ambiguous"] for row in alternatives))
        self.assertFalse(WikiEventRuleAssociation.objects.filter(event_id=event).exists())

    def test_review_retry_stale_and_permission_are_atomic(self):
        self.setup_crossing()
        event = self.crossing_event()
        candidate = self.candidate(event, self.b[1]["family"], "correct")
        command = {"op": "review_rule_candidate", "candidate_id": str(candidate.pk), "decision": "accept"}
        expected, key = self.edit, uuid4()
        first = self.post(command, key=key)
        self.assertEqual(first.status_code, 200, first.json())
        self.assertEqual(self.post(command, expected=expected, key=key).json(), first.json())
        self.edit = first.json()["edit_counter"]
        self.assertEqual(self.post(command).status_code, 409)
        self.assertEqual(self.post({**command, "decision": "reject"}, expected=expected, key=key).status_code, 409)
        other = fixtures.provision("discovery-outsider")
        browser, token = self.sign_in(other)
        self.assertEqual(self.post(command, browser=browser, token=token).status_code, 404)
        self.assertEqual(WikiRuleAssociationReview.objects.filter(candidate=candidate).count(), 1)
        self.assertEqual(WikiEvent.objects.get(pk=event).name, "Untagged crossing")

    def test_missing_scope_input_rechecks_and_keeps_original_result(self):
        self.setup_crossing()
        old, definition = self.harbor_scope
        roles = {"subject": ("character", "performer"), "site": ("place", "place")}
        self.scope(self.h, [self.crossing], call("O03.EQ", call("O02", subject={"kind": "role", "name": "site"},
            field=literal("text", value="status")), literal("text", value="Harbor")), roles=roles, previous=old, family=definition["family"])
        event = self.crossing_event()
        previous = self.candidate(event, self.h[1]["family"], "unresolved")
        self.assertTrue(any(read["empty"] for read in previous.evidence["dependencies"]))
        self.fact(self.border, "status", "Harbor")
        self.assertIsNotNone(self.candidate(event, self.h[1]["family"], "add"))
        self.assertEqual(WikiRuleCandidate.objects.get(pk=previous.pk).action, "unresolved")

    def test_bounded_work_continues_once_and_rejects_changed_sources(self):
        def save_with_validation(command):
            key, before = uuid4(), self.edit
            response = self.post(command, key=key)
            receipt = response.json().get("receipt_id")
            for _ in range(6):
                if response.status_code != 202:
                    break
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
                self.assertEqual(response.json()["receipt_id"], receipt)
                response = self.post(command, expected=before, key=key)
            self.assertEqual(response.status_code, 200, response.json())
            self.edit = response.json()["edit_counter"]
            return response.json()["record_id"]

        rule = self.rule("Broad author check")
        self.scope(rule, [], roles={"subject": ("character", "performer"), "site": ("place", "place")})
        people = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=self.world, name=f"Person {i}", kind="person") for i in range(17)])
        places = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=self.world, name=f"Place {i}", kind="place") for i in range(17)])
        event = save_with_validation({"op": "record_event", "name": "Many bindings", "tick": 0,
            "performer_ids": [str(row.pk) for row in people], "place_ids": [str(row.pk) for row in places]})
        run = WikiDiscoveryRun.objects.get(event_id=event)
        self.assertFalse(run.complete)
        self.assertEqual(run.checked, 256)
        self.apply({"op": "continue_rule_discovery", "run_id": str(run.pk)})
        run.refresh_from_db()
        self.assertTrue(run.complete)
        self.assertEqual(run.candidates.count(), 289)
        page1 = self.browser.get(self.path + f"/events/{event}/rules").json()
        page2 = self.browser.get(self.path + f"/events/{event}/rules", {"offset": 100}).json()
        page3 = self.browser.get(self.path + f"/events/{event}/rules", {"offset": 200}).json()
        self.assertEqual([len(page["candidates"]) for page in (page1, page2, page3)], [100, 100, 89])
        self.assertEqual(len({row["id"] for page in (page1, page2, page3) for row in page["candidates"]}), 289)
        self.assertFalse(page3["run"]["more_candidates"])
        self.assertEqual(self.browser.get(self.path + f"/events/{event}/rules", {"view_as": str(people[0].pk)}).status_code, 400)
        self.assertEqual(self.post({"op": "continue_rule_discovery", "run_id": str(run.pk)}).status_code, 422)
        save_with_validation({"op": "record_fact", "entry_id": str(people[0].pk), "field": "status", "value": "Cleared", "from_tick": 0})
        self.assertEqual(self.post({"op": "continue_rule_discovery", "run_id": str(run.pk)}).status_code, 409)

    def test_lost_facet_proposes_removal_without_erasing_the_association(self):
        self.setup_crossing()
        event = self.crossing_event()
        candidate = self.candidate(event, self.n[1]["family"], "add")
        self.apply({"op": "review_rule_candidate", "candidate_id": str(candidate.pk), "decision": "accept"})
        original = WikiEventRuleAssociation.objects.get(event_id=event, family_id=self.n[1]["family"])
        self.apply({"op": "edit_event", "event_id": event, "name": "Untagged crossing", "behavior_ids": [self.crossing]})
        stale = self.candidate(event, self.n[1]["family"], "remove")
        original.refresh_from_db()
        self.assertTrue(original.active)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(stale.pk), "decision": "accept"})
        original.refresh_from_db()
        self.assertFalse(original.active)
        self.assertEqual(WikiEvent.objects.get(pk=event).name, "Untagged crossing")
        self.assertTrue(WikiRuleAssociationReview.objects.filter(candidate=candidate).exists())

    def test_unsupported_scope_calculation_is_explained_and_cannot_be_accepted(self):
        self.setup_crossing()
        previous, definition = self.harbor_scope
        self.scope(self.h, [self.crossing], call("O03.EQ", call("O12", quantity("1", "scalar"), quantity("0", "scalar")),
            quantity("0", "scalar")), previous=previous, family=definition["family"])
        event = self.crossing_event()
        candidate = self.candidate(event, self.h[1]["family"], "unresolved")
        self.assertEqual(candidate.evidence["scope"]["computation"], "unsupported")
        self.assertTrue(rule_validator("Result").is_valid(candidate.evidence["scope"]))
        self.assertEqual(self.post({"op": "review_rule_candidate", "candidate_id": str(candidate.pk), "decision": "accept"}).status_code, 422)
        self.assertTrue(WikiEvent.objects.filter(pk=event).exists())

    def test_group_bindings_cannot_modify_other_events(self):
        self.setup_crossing()
        event = self.crossing_event()
        association = WikiEventRuleAssociation.objects.get(event_id=event)
        before = deepcopy(association.bindings)
        rejected = self.post({"op": "record_event_group", "name": "Group", "manual_rules": []})
        self.assertEqual(rejected.status_code, 400)
        group = self.apply({"op": "record_event_group", "name": "Group"})
        rejected = self.post({"op": "edit_event", "event_id": group, "name": "Group", "manual_rules": []})
        self.assertEqual(rejected.status_code, 422)
        association.refresh_from_db()
        self.assertTrue(association.active)
        self.assertEqual(association.bindings, before)
