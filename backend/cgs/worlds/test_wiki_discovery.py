from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from threading import Barrier
from uuid import uuid4
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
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
        reversed_event = self.crossing_event(performer_ids=[self.traveler, self.teller], manual_rules=[])
        reversed_run = WikiDiscoveryRun.objects.get(event_id=reversed_event)
        self.assertCountEqual(
            [row.bindings for row in alternatives],
            list(reversed_run.candidates.filter(rule_revision__family_id=self.b[1]["family"]).values_list("bindings", flat=True)),
        )
        first = next(row for row in alternatives if row.bindings["subject"]["id"] == self.teller)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(first.pk),
            "decision": "accept", "rationale": "The attendant was the traveler in this record."})
        correction = self.candidate(event, self.b[1]["family"], "correct")
        decision = self.apply({"op": "review_rule_candidate", "candidate_id": str(correction.pk),
            "decision": "accept", "rationale": "The ledger identifies one traveler and the attendant was a witness."})
        selected = WikiEventRuleAssociation.objects.get(event_id=event, family_id=self.b[1]["family"], active=True)
        review = WikiRuleAssociationReview.objects.get(pk=decision)
        self.assertEqual(review.before["bindings"]["subject"]["id"], self.teller)
        self.assertEqual(review.after["bindings"]["subject"]["id"], self.traveler)
        self.assertEqual(review.after["id"], str(selected.pk))
        self.assertEqual(review.rationale, "The ledger identifies one traveler and the attendant was a witness.")

    def test_supporting_scope_prevents_removal_for_the_same_application(self):
        self.setup_crossing()
        self.scope(self.b, [self.crossing], literal("boolean", value=False))
        event = self.crossing_event(manual_rules=[])
        family = self.b[1]["family"]

        def current():
            response = self.browser.get(self.path + "/timeline")
            self.assertEqual(response.status_code, 200, response.json())
            saved = next(row for row in response.json()["timeline"] if row["id"] == event)["rule_discovery"]
            return [row for row in saved["candidates"] if row["rule"]["definition"]["family"] == family]

        first = current()
        self.assertEqual([row["action"] for row in first], ["add"])
        self.apply({"op": "review_rule_candidate", "candidate_id": first[0]["id"],
            "decision": "accept", "rationale": "The positive permit scope applies."})
        confirmed = current()
        self.assertEqual([row["action"] for row in confirmed], ["keep"])
        self.assertEqual(len(confirmed[0]["evidence"]["scope_revisions"]), 2)
        hidden_removal = self.candidate(event, family, "remove")
        self.assertEqual(self.post({"op": "review_rule_candidate", "candidate_id": str(hidden_removal.pk),
            "decision": "accept"}).status_code, 409)
        reviews = list(WikiRuleAssociationReview.objects.filter(event_id=event).values().order_by("id"))
        self.apply({"op": "restart_rule_discovery", "event_id": event})
        self.assertEqual([row["action"] for row in current()], ["keep"])
        self.assertEqual(list(WikiRuleAssociationReview.objects.filter(event_id=event).values().order_by("id")), reviews)

    def test_only_last_definitively_lost_scope_allows_reviewed_removal(self):
        self.setup_crossing()
        rule = self.b
        family = rule[1]["family"]
        false = literal("boolean", value=False)
        first = self.scope(rule, [self.crossing, self.proximity], false)
        second = self.scope(rule, [self.crossing, self.proximity])
        event = self.crossing_event(manual_rules=[])

        def decision():
            response = self.browser.get(self.path + "/timeline")
            self.assertEqual(response.status_code, 200, response.json())
            data = next(row for row in response.json()["timeline"] if row["id"] == event)["rule_discovery"]
            return next(row for row in data["candidates"] if row["rule"]["definition"]["family"] == family)

        self.assertEqual(decision()["action"], "add")
        review = self.apply({"op": "review_rule_candidate", "candidate_id": decision()["id"],
            "decision": "accept", "rationale": "Record the confirmed application."})
        link = WikiEventRuleAssociation.objects.get(event_id=event, family_id=family)
        first_revision, first_definition = first
        second_revision, second_definition = second
        self.scope(rule, [self.crossing, self.proximity], previous=first_revision, family=first_definition["family"])
        self.assertEqual(decision()["action"], "keep")
        self.scope(rule, [self.crossing, self.proximity], false, previous=second_revision, family=second_definition["family"])
        self.apply({"op": "edit_event", "event_id": event, "name": "One path remains"})
        self.assertEqual(decision()["action"], "keep")
        self.apply({"op": "edit_event", "event_id": event, "name": "Both paths ended", "behavior_ids": []})
        removal = decision()
        self.assertEqual(removal["action"], "remove")
        self.assertEqual(removal["before"]["id"], str(link.pk))
        command = {"op": "review_rule_candidate", "candidate_id": removal["id"],
            "decision": "accept", "rationale": "No authored scope remains applicable."}
        expected, key = self.edit, uuid4()
        result = self.post(command, key=key)
        self.assertEqual(result.status_code, 200, result.json())
        count = WikiRuleAssociationReview.objects.filter(event_id=event).count()
        self.assertEqual(self.post(command, expected=expected, key=key).json(), result.json())
        self.assertEqual(WikiRuleAssociationReview.objects.filter(event_id=event).count(), count)
        link.refresh_from_db()
        self.assertFalse(link.active)
        self.assertTrue(WikiRuleAssociationReview.objects.filter(pk=review, after__id=str(link.pk)).exists())

    def test_partial_assignment_in_another_scope_blocks_removal(self):
        self.setup_crossing()
        family = self.b[1]["family"]
        self.scope(self.b, [self.crossing], roles={"subject": ("character", "participant")})
        event = self.crossing_event(participant_ids=[], manual_rules=[])
        found = self.candidate(event, family, "add")
        self.apply({"op": "review_rule_candidate", "candidate_id": str(found.pk), "decision": "accept"})
        self.apply({"op": "edit_event", "event_id": event, "name": "Missing performer scope", "behavior_ids": []})
        # The second scope has no selection for its subject. Its facet remains
        # present, so it cannot certify either applicability or inapplicability.
        scope = self.scope(self.b, [], roles={"subject": ("character", "participant")})
        self.apply({"op": "edit_event", "event_id": event, "name": "Unknown second scope"})
        negative = self.candidate(event, family, "remove")
        payload = self.browser.get(self.path + "/timeline").json()
        candidates = next(row for row in payload["timeline"] if row["id"] == event)["rule_discovery"]["candidates"]
        decision = next(row for row in candidates if row["id"] == str(negative.pk))
        self.assertEqual(decision["action"], "unresolved")
        self.assertIn(scope[0], decision["evidence"]["scope_revisions"])
        rejected = self.post({"op": "review_rule_candidate", "candidate_id": str(negative.pk), "decision": "accept"})
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertTrue(WikiEventRuleAssociation.objects.filter(event_id=event, family_id=family, active=True).exists())

    def test_negative_first_batch_cannot_remove_application_supported_later(self):
        from .wiki_discovery import advance_discovery, describe_event_discovery
        from .wiki_work_budget import WorkBudget, work_budget

        traveler = self.entry("Traveler", "person")
        witness = self.entry("Witness", "person")
        rule = self.rule("Crossing permit")
        rule_family = rule[1]["family"]
        predicate = call("O03.EQ", call("O02", subject={"kind": "role", "name": "reviewer"},
            field=literal("text", value="status")), literal("text", value="Cleared"))
        first = self.scope(rule, [], predicate, roles={
            "subject": ("character", "performer"), "reviewer": ("character", "performer")})
        second = self.scope(rule, [], predicate, roles={
            "subject": ("character", "performer"), "reviewer": ("character", "participant")})
        negative, positive = (traveler, witness) if first[0] < second[0] else (witness, traveler)
        self.fact(negative, "status", "Denied")
        self.fact(positive, "status", "Cleared")
        event_id = self.apply({"op": "record_event", "name": "Reviewed crossing", "tick": 0,
            "performer_ids": [traveler], "participant_ids": [witness],
            "manual_rules": [{"family_id": rule_family, "subject_id": traveler}]})
        event = WikiEvent.objects.get(pk=event_id)
        wiki = WikiWorld.objects.get(pk=self.world)
        run = WikiDiscoveryRun.objects.create(event=event, source_edit=self.edit + 1, last_edit=self.edit + 1)
        budget = WorkBudget({"checks": 1, "nodes": 65536, "queries": 32768, "bytes": 16 * 1024 * 1024, "seconds": 30})
        with transaction.atomic(), work_budget(budget):
            advance_discovery(wiki, run, self.owner.pk)
            wiki.edit_counter += 1
            wiki.save(update_fields=["edit_counter"])
        self.edit += 1
        self.assertEqual((run.checked, run.complete), (1, False))
        negative_check = run.candidates.get(action="remove")
        incomplete = describe_event_discovery(event)
        self.assertEqual([row["action"] for row in incomplete["candidates"]], ["unresolved"])
        command = {"op": "review_rule_candidate", "candidate_id": str(negative_check.pk), "decision": "accept"}
        self.assertEqual(self.post(command).status_code, 422)
        self.apply({"op": "continue_rule_discovery", "run_id": str(run.pk)})
        resolved = describe_event_discovery(event)
        self.assertTrue(resolved["run"]["complete"])
        self.assertEqual([row["action"] for row in resolved["candidates"]], ["keep"])
        self.assertEqual(resolved["associations"], incomplete["associations"])
        self.assertEqual(resolved["reviews"], incomplete["reviews"])
        self.assertEqual(self.post(command).status_code, 409)

    def test_explicit_independent_performer_keeps_both_judgments(self):
        self.setup_crossing()
        denial = self.fact(self.teller, "status", "Denied")
        event = self.crossing_event(performer_ids=[self.traveler, self.teller], manual_rules=[])
        family = self.b[1]["family"]

        def proposal(person):
            run = WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit")
            return run.candidates.get(rule_revision__family_id=family, bindings__subject__id=person)

        first = proposal(self.traveler)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(first.pk),
            "decision": "accept", "rationale": "The traveler performed the crossing."})
        saved = WikiEventRuleAssociation.objects.get(event_id=event, family_id=family)
        second = proposal(self.teller)
        self.assertEqual(second.action, "correct")
        self.assertEqual(second.before["bindings"]["subject"]["id"], self.traveler)
        command = {"op": "review_rule_candidate", "candidate_id": str(second.pk),
            "decision": "accept", "independent": True, "rationale": "Both crossed separately."}
        expected, start = self.edit, Barrier(2, timeout=15)

        def submit(key):
            try:
                browser, token = self.sign_in(self.owner)
                start.wait()
                response = self.post(command, expected=expected, key=key, browser=browser, token=token)
                return key, response.status_code, response.json()
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (uuid4(), uuid4())))
        self.assertCountEqual([status for _, status, _ in results], [200, 409])
        key, _, accepted = next(result for result in results if result[1] == 200)
        self.assertEqual(self.post(command, expected=expected, key=key).json(), accepted)
        self.edit = accepted["edit_counter"]
        self.assertEqual(self.post(command).status_code, 409)
        self.assertEqual(second.reviews.count(), 1)
        saved.refresh_from_db()
        self.assertEqual(saved.bindings["subject"]["id"], self.traveler)
        active = WikiEventRuleAssociation.objects.filter(event_id=event, family_id=family, active=True)
        self.assertCountEqual([row.bindings["subject"]["id"] for row in active], [self.traveler, self.teller])
        for person, expected in ((self.traveler, True), (self.teller, False)):
            current = proposal(person)
            self.assertEqual(current.action, "keep")
            self.assertEqual(current.evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": expected})
        pinned = {row.bindings["subject"]["id"]: (row.pk, row.revision_id) for row in active}
        prior_reviews = list(WikiRuleAssociationReview.objects.filter(event_id=event).values().order_by("id"))
        retained_result = proposal(self.traveler)
        original_denial = proposal(self.teller)
        self.apply({"op": "correct_fact", "assertion_id": denial, "value": "Cleared"})
        for person in pinned:
            self.assertEqual(proposal(person).evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(proposal(self.traveler).fingerprint, retained_result.fingerprint)
        original_denial.refresh_from_db()
        self.assertEqual(original_denial.evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(
            {row.bindings["subject"]["id"]: (row.pk, row.revision_id) for row in active}, pinned,
        )
        self.apply({"op": "edit_event", "event_id": event, "name": "One crossing retained",
            "performer_ids": [self.traveler], "manual_rules": [{"family_id": family, "subject_id": self.traveler}]})
        self.assertEqual(list(active.values_list("pk", flat=True)), [pinned[self.traveler][0]])
        self.assertTrue(WikiEventRuleAssociation.objects.filter(pk=pinned[self.teller][0], active=False).exists())
        self.assertEqual(list(WikiRuleAssociationReview.objects.filter(
            pk__in=[row["id"] for row in prior_reviews]).values().order_by("id")), prior_reviews)

    def test_legacy_application_and_reviews_survive_role_separated_recovery(self):
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .wiki_temporal_runtime import retire_runtime_logins

        owner_settings = dict(connection.settings_dict)
        old = [("worlds", "0072_signal_delivery")]
        current = [("worlds", "0073_rule_applications")]
        with AuthorityPreviewTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=owner_settings["NAME"])
            runtime_settings = dict(connection.settings_dict)

            @contextmanager
            def schema_owner():
                connection.close()
                connection.settings_dict.update(owner_settings)
                try:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT current_user")
                        self.assertEqual(cursor.fetchone(), (owner_settings["USER"],))
                    yield
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime_settings)

            def stored(event):
                with connection.cursor() as cursor:
                    cursor.execute("SELECT current_user")
                    self.assertEqual(cursor.fetchone(), (runtime_settings["USER"],))
                return (
                    list(WikiEventRuleAssociation.objects.filter(event_id=event).order_by("id").values()),
                    list(WikiRuleAssociationReview.objects.filter(event_id=event).order_by("id").values()),
                )

            try:
                with schema_owner():
                    MigrationExecutor(connection).migrate(old)
                self.setup_crossing()
                event = self.crossing_event(performer_ids=[self.traveler, self.teller])
                candidate = WikiRuleCandidate.objects.get(run__event_id=event, rule_revision__family_id=self.b[1]["family"],
                    bindings__subject__id=self.traveler)
                command = {"op": "review_rule_candidate", "candidate_id": str(candidate.pk),
                    "decision": "accept", "rationale": "Correct the disputed participant."}
                expected, key = self.edit, uuid4()
                response = self.post(command, key=key)
                self.assertEqual(response.status_code, 200, response.json())
                self.edit = response.json()["edit_counter"]
                legacy = stored(event)
                for target in (current, old, current, current):
                    with schema_owner():
                        MigrationExecutor(connection).migrate(target)
                    self.assertEqual(stored(event), legacy)
                    self.assertEqual(self.post(command, expected=expected, key=key).json(), response.json())

                second = self.candidate(event, self.b[1]["family"], "correct")
                self.apply({"op": "review_rule_candidate", "candidate_id": str(second.pk),
                    "decision": "accept", "independent": True, "rationale": "Both performed separately."})
                plural = stored(event)
                self.assertEqual(len(plural[0]), 2)
                with schema_owner():
                    with self.assertRaisesMessage(RuntimeError, "Multiple rule applications"):
                        MigrationExecutor(connection).migrate(old)
                    self.assertFalse(MigrationExecutor(connection).migration_plan(current))
                self.assertEqual(stored(event), plural)
                reopened = self.browser.get(self.path + "/timeline")
                self.assertEqual(reopened.status_code, 200, reopened.json())
                discovery = next(row for row in reopened.json()["timeline"] if row["id"] == event)["rule_discovery"]
                self.assertCountEqual([row["id"] for row in discovery["associations"]], [str(row["id"]) for row in plural[0]])
                self.assertEqual(self.post(command, expected=expected, key=key).json(), response.json())
            finally:
                with schema_owner():
                    MigrationExecutor(connection).migrate(current)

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
