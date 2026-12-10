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

    def reviewed_multi_role_application(self):
        from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1

        actor = self.entry("Navigator", "person")
        site = self.entry("Estuary", "place")
        owner = self.entry("Navigation clearance", "requirement")
        definition = {"family": str(uuid4()), "entry": owner, "purpose": "compliance",
            "result_domain": "compliance", "roles": {"subject": "character", "site": "place"},
            "registry": TEMPORAL_REGISTRY_V1, "source": [], "expression": literal("boolean", value=True),
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": None, "policy": "flag"})
        self.scope((revision, definition), [], roles={"subject": ("character", "performer"), "site": ("place", "place")})
        event = self.apply({"op": "record_event", "name": "Navigate the estuary", "tick": 0,
            "performer_ids": [actor], "place_ids": [site]})
        candidate = self.candidate(event, definition["family"], "add")
        self.apply({"op": "review_rule_candidate", "candidate_id": str(candidate.pk), "decision": "accept"})
        return event, WikiEventRuleAssociation.objects.get(event_id=event), actor, site, revision

    def test_subject_only_client_cannot_erase_reviewed_multi_role_application(self):
        event, row, actor, site, revision = self.reviewed_multi_role_application()
        self.apply({"op": "edit_event", "event_id": event, "name": "Navigation notes", "manual_rules": []})
        row.refresh_from_db()
        self.assertTrue(row.active)
        self.assertEqual(row.bindings, {"subject": {"id": actor, "kind": "character"},
            "site": {"id": site, "kind": "place"}})
        self.assertEqual(str(row.revision_id), revision)
        self.assertEqual(WikiRuleAssociationReview.objects.filter(event_id=event).count(), 1)

    def test_explicit_rule_edits_preserve_identities_and_independent_assignments(self):
        event, original, actor, site, revision = self.reviewed_multi_role_application()
        other = self.entry("Breakwater", "place")
        command = {"op": "edit_event", "event_id": event, "name": "Navigate the estuary",
            "rule_association_edits": [{"mode": "add", "revision_id": revision, "bindings": {"subject": actor, "site": other}}]}
        self.apply(command)
        extra = WikiEventRuleAssociation.objects.exclude(pk=original.pk).get(event_id=event)
        command["rule_association_edits"] = [{"mode": "edit", "association_id": str(original.pk),
            "revision_id": revision, "bindings": {"subject": actor, "site": other}}]
        self.assertEqual(self.post(command).status_code, 422)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

        command["rule_association_edits"].append({"mode": "edit", "association_id": str(extra.pk),
            "revision_id": revision, "bindings": {"subject": actor, "site": site}})
        key, before = uuid4(), self.edit
        accepted = self.post(command, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(self.post(command, key=key, expected=before).json(), accepted.json())
        self.edit = accepted.json()["edit_counter"]
        reopened = self.browser.get(self.path + "/events/" + event + "/rules")
        self.assertEqual(reopened.status_code, 200, reopened.json())
        self.assertEqual({row["id"]: row["bindings"]["site"]["id"] for row in reopened.json()["associations"]},
            {str(original.pk): other, str(extra.pk): site})
        self.assertEqual(WikiRuleAssociationReview.objects.filter(event_id=event, source_edit=self.edit).count(), 2)

        command["rule_association_edits"] = [{"mode": "remove", "association_id": str(extra.pk)}]
        self.apply(command)
        extra.refresh_from_db()
        self.assertFalse(extra.active)
        self.assertEqual(extra.bindings["site"]["id"], site)
        self.assertTrue(WikiEventRuleAssociation.objects.get(pk=original.pk).active)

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

    def direct_limit(self):
        lift = self.entry("Cargo lift", "item")
        rule_article = self.entry("Lift charter", "requirement")
        subject = {"kind": "role", "name": "subject"}
        _, rule = self.declaration(rule_article, "compliance", call("O03.LE",
            call("O02", subject=subject, field=literal("text", value="mass_kg")), quantity("500", "kg")),
            {"subject": "item"})
        predicate = call("O07", subject=subject, field=literal("text", value="item_container"),
            target=literal("ref", ref={"id": lift, "kind": "item"}), coverage=literal("boolean", value=True))
        scope = call("O24", predicate,
            rule_family=literal("ref", ref={"id": rule["family"], "kind": "rule_family"}),
            node_kinds=literal("collection", members=[{"kind": "text", "value": "entry"}]),
            role_subject=literal("text", value="subject"))
        command = {"op": "save_definition_revision", "version": 1, "policy": "flag", "supersedes": None,
            "definition": {**rule, "family": str(uuid4()), "purpose": "discovery", "result_domain": "applicability",
                "expression": scope}}
        return lift, rule, command

    def test_blank_subject_strict_and_flag(self):
        from .models import WikiRuleEvaluation

        first = self.entry("Old compass", "item")
        _, rule = self.declaration(self.entry("Seal", "requirement"), "compliance",
            call("O03.EQ", literal("text", value="open"), literal("text", value="sealed")), {"subject": "item"})
        self.declaration(rule["entry"], "discovery", call("O24", literal("boolean", value=True),
            rule_family=literal("ref", ref={"id": rule["family"], "kind": "rule_family"}),
            node_kinds=literal("collection", members=[{"kind": "text", "value": "entry"}]),
            role_subject=literal("text", value="subject")), rule["roles"])
        rows = WikiRuleEvaluation.objects.filter(revision__family_id=rule["family"])
        self.assertFalse(rows.get(subject_id=first).result["outcome"]["value"]["value"])
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        command = {"op": "create_entry", "kind": "item", "name": "New compass"}
        key = uuid4()
        for _ in range(2):
            rejected = self.post(command, key=key)
            self.assertEqual(rejected.status_code, 422, rejected.json())
            self.assertFalse(WikiEntry.objects.filter(name=command["name"]).exists())
            self.assertEqual(rows.count(), 1)
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        second = self.apply(command)
        self.assertFalse(rows.get(subject_id=second).result["outcome"]["value"]["value"])

    def test_blank_subject_queued_across_effective_dates(self):
        from .models import WikiRuleEvaluation
        from .wiki_operational_rules import check_status

        _, rule, scope = self.direct_limit()
        scope["definition"]["expression"]["args"][0] = literal("boolean", value=True)
        self.apply(scope)
        self.apply({**scope, "definition": {**scope["definition"], "family": str(uuid4()),
            "effective": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 9}]}}})
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        command = {"op": "create_entry", "name": "Empty ballast", "kind": "item"}
        key, head = uuid4(), self.edit
        with override_settings(WIKI_VALIDATION_BATCH=1):
            response = self.post(command, key=key)
            self.assertEqual(response.status_code, 202, response.json())
            for _ in range(32):
                self.assertFalse(WikiEntry.objects.filter(name=command["name"]).exists())
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                response = self.post(command, key=key)
                if response.status_code != 202:
                    break
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(self.post(command, key=key).json(), response.json())
        subject = response.json()["record_id"]
        rows = WikiRuleEvaluation.objects.filter(subject_id=subject, revision__family_id=rule["family"])
        self.assertCountEqual([(r.tick, check_status(r.result)) for r in rows],
            [(0, "unresolved"), (9, "unresolved"), (10, "unresolved")])
        self.edit = head + 1
        self.fact(subject, "mass_kg", "500")
        self.assertEqual([check_status(r.result) for r in rows.filter(source_edit=self.edit)], ["passed"] * 3)

    def test_incomplete_relationship_keeps_missing_membership_unknown(self):
        from .models import WikiRuleEvaluation

        lift, rule, scope = self.direct_limit()
        scope["definition"]["expression"]["args"][0]["bindings"]["coverage"] = literal("boolean", value=False)
        self.apply(scope)
        subject = self.entry("Unassigned beacon", "item")
        rows = WikiRuleEvaluation.objects.filter(subject_id=subject, revision__family_id=rule["family"])
        missing = rows.get()
        self.assertEqual(missing.result["applicability"], "undetermined")
        self.assertEqual(missing.dependencies[0]["evidence"], [])
        self.fact(subject, "item_container", lift)
        self.assertEqual(rows.latest("source_edit").result["applicability"], "applies")

    def test_independent_performer_and_target(self):
        self.setup_crossing()
        self.fact(self.teller, "status", "Denied")
        self.scope(self.b, [self.crossing], roles={"subject": ("character", "target")})
        family = self.b[1]["family"]
        for first, second in ((self.traveler, self.teller), (self.teller, self.traveler)):
            event = self.crossing_event(target_ids=[self.teller], participant_ids=[], manual_rules=[])
            for person in (first, second):
                run = WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit")
                proposal = run.candidates.get(rule_revision__family_id=family, bindings__subject__id=person)
                self.apply({"op": "review_rule_candidate", "candidate_id": str(proposal.pk),
                    "decision": "accept", "independent": person == second, "rationale": "Each role needs registration."})
            rows = WikiEventRuleAssociation.objects.filter(event_id=event, family_id=family, active=True)
            self.assertCountEqual([r.bindings["subject"]["id"] for r in rows], [first, second])


    def test_roster_only_edits_reconcile_the_complete_union_and_preserve_reviews(self):
        from itertools import product
        from .wiki_discovery import describe_event_discovery

        kite, cloud, brook = [self.entry(name, "person") for name in ("Kite", "Cloud", "Brook")]
        rule = self.rule("Tide permits")
        self.scope(rule, [])
        self.scope(rule, [], roles={"subject": ("character", "target")})
        event_id = self.apply({"op": "record_event", "name": "Ferry", "tick": 4,
            "performer_ids": [kite], "target_ids": [cloud]})
        event = WikiEvent.objects.get(pk=event_id)

        def check(saved, performers, targets):
            # Both scopes are unconditional. Expected support is their union,
            # independent of the judgment, query planner and discovery order.
            supported = set(performers) | set(targets)
            expected = {p: "keep" if p in supported else "remove" if performers and targets else "unresolved"
                        for p in saved}
            expected.update({p: "add" for p in supported - saved})
            data = describe_event_discovery(event)
            self.assertTrue(data["run"]["complete"])
            self.assertEqual(data["run"]["source_edit"], self.edit)
            self.assertCountEqual([row["bindings"]["subject"]["id"] for row in data["associations"]], saved)
            rows = [row for row in data["candidates"] if row["bindings"]]
            self.assertCountEqual([(row["bindings"]["subject"]["id"], row["action"]) for row in rows], expected.items())
            return {row["bindings"]["subject"]["id"]: row for row in rows}

        def edit(performers, targets):
            self.apply({"op": "edit_event", "event_id": event_id, "name": "Ferry",
                "performer_ids": performers, "target_ids": targets})
            return check(saved, performers, targets)

        for person in (cloud, kite):
            proposal = next(row for row in describe_event_discovery(event)["candidates"]
                if row["bindings"]["subject"]["id"] == person)
            self.apply({"op": "review_rule_candidate", "candidate_id": proposal["id"], "decision": "accept",
                "independent": person == kite, "rationale": "Both need a permit."})
        saved = {kite, cloud}
        original = list(event.rule_reviews.values().order_by("pk"))
        loss = edit([kite], [kite])[cloud]
        self.assertIsNone(loss["evidence"]["result"])
        self.assertTrue(rule_validator("Result").is_valid(loss["evidence"]["scope"]))
        stale = {"op": "review_rule_candidate", "candidate_id": loss["id"], "decision": "accept"}
        edit([cloud], [kite])
        self.assertEqual(self.post(stale).status_code, 409)
        for performer, target in product((kite, cloud, brook), repeat=2):
            with self.subTest(performer=performer, target=target):
                edit([performer], [target])
        unknown = edit([kite], [])[cloud]
        self.assertEqual(self.post({**stale, "candidate_id": unknown["id"]}).status_code, 422)
        self.assertEqual(list(event.rule_reviews.values().order_by("pk")), original)
        replacement = edit([kite], [brook])[brook]
        self.apply({**stale, "candidate_id": replacement["id"]})
        saved.add(brook)
        loss = check(saved, [kite], [brook])[cloud]
        command = {**stale, "candidate_id": loss["id"], "decision": "reject", "rationale": "Keep the exception."}
        expected, key = self.edit, uuid4()
        response = self.post(command, key=key)
        self.assertEqual(response.status_code, 200, response.json())
        self.edit = response.json()["edit_counter"]
        self.assertEqual(self.post(command, expected=expected, key=key).json(), response.json())
        self.assertEqual(self.post({**command, "decision": "accept"}, expected=expected, key=key).status_code, 409)
        self.assertEqual(check(saved, [kite], [brook])[cloud]["previous_decision"], "reject")
        self.apply({"op": "restart_rule_discovery", "event_id": event_id})
        self.assertEqual(check(saved, [kite], [brook])[cloud]["previous_decision"], "reject")
        edit([brook, cloud], [kite])
        self.assertEqual(event.rule_reviews.count(), 4)

    def test_saved_event_link_tracks_relationship_and_retargeted_scope_without_roster_edits(self):
        from .wiki_discovery import describe_event_discovery

        lift, rule, template = self.direct_limit()
        other = self.entry("Other lift", "item")
        crate = self.entry("Labeled crate", "item")
        mapping = {"subject": ("item", "target")}
        predicate = template["definition"]["expression"]["args"][0]
        old, scope = self.scope((None, rule), [], predicate, roles=mapping)
        event = WikiEvent.objects.get(pk=self.apply({"op": "record_event", "name": "Lift inspection",
            "tick": 3, "target_ids": [crate]}))

        def check(expected):
            data = describe_event_discovery(event)
            self.assertEqual(data["run"]["source_edit"], self.edit)
            rows = data["candidates"]
            self.assertCountEqual([(r["rule"]["definition"]["family"], r["action"]) for r in rows], expected)
            return next(r for r in rows if r["rule"]["definition"]["family"] == rule["family"])

        family = rule["family"]
        check([(family, "outside")])
        link = self.fact(crate, "item_container", lift)
        proposal = check([(family, "add")])
        self.apply({"op": "review_rule_candidate", "candidate_id": proposal["id"], "decision": "accept"})
        check([(family, "keep")])
        self.apply({"op": "correct_fact", "assertion_id": link, "value": other})
        check([(family, "remove")])
        self.apply({"op": "correct_fact", "assertion_id": link, "value": lift})
        check([(family, "keep")])
        # A different event changes the relationship at the inspection date.
        # Moving that boundary past the inspection restores the original link.
        move = self.apply({"op": "record_event", "name": "Transfer", "tick": 2,
            "changes": [{"entry_id": crate, "field": "item_container", "value": other}]})
        loss = check([(family, "remove")])
        command = {"op": "correct_event_date", "event_id": move, "tick": 4}
        key = uuid4()
        with override_settings(WIKI_VALIDATION_BATCH=1):
            response = self.post(command, key=key)
            self.assertEqual(response.status_code, 202, response.json())
            receipt = response.json()["receipt_id"]
            for _ in range(10):
                if response.status_code != 202:
                    break
                self.assertEqual(response.json()["receipt_id"], receipt)
                self.assertEqual(check([(family, "remove")])["id"], loss["id"])
                response = self.post(command, key=key)
        self.assertEqual(response.status_code, 200, response.json())
        self.edit = response.json()["edit_counter"]
        check([(family, "keep")])
        self.assertEqual(self.post({"op": "review_rule_candidate", "candidate_id": loss["id"],
            "decision": "accept"}).status_code, 409)
        replacement = self.declaration(rule["entry"], "compliance", rule["expression"], rule["roles"])
        successor, _ = self.scope(replacement, [], predicate, roles=mapping, previous=old, family=scope["family"])
        loss = check([(family, "remove"), (replacement[1]["family"], "add")])
        self.assertEqual(loss["evidence"]["scope"]["revisions"], [old, successor])
        self.assertEqual(event.rule_reviews.count(), 1)

    def test_first_direct_relationship_match_enforces_rule_without_manual_check(self):
        from .models import WikiRuleEvaluation

        lift, rule, scope = self.direct_limit()
        over = self.entry("Overweight crate", "item")
        exact = self.entry("Boundary crate", "item")
        unrelated = self.entry("Unassigned crate", "item")
        self.apply(scope)
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        self.fact(unrelated, "mass_kg", "501")
        self.fact(over, "mass_kg", "501")
        assignment = {"op": "record_fact", "entry_id": over, "field": "item_container", "value": lift, "from_tick": 0}
        blocked = self.post(assignment)
        self.assertEqual(blocked.status_code, 422, blocked.json())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.fact(exact, "item_container", lift)
        self.fact(exact, "mass_kg", "500")
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        self.apply(assignment)
        evaluations = WikiRuleEvaluation.objects.filter(revision__family_id=rule["family"])
        self.assertFalse(evaluations.filter(subject_id=unrelated).exists())
        for item, passed in ((over, False), (exact, True)):
            saved = evaluations.filter(subject_id=item).latest("source_edit")
            self.assertEqual(saved.result["outcome"]["value"], {"kind": "boolean", "value": passed})
            lookup = self.browser.get(self.path + "/evaluations/" + str(saved.pk))
            self.assertEqual(lookup.status_code, 200, lookup.json())
            self.assertEqual(lookup.json()["evaluation"]["result"], saved.result)
            self.assertEqual(lookup.json()["purpose"], "operational")
            outsider, _ = self.sign_in(fixtures.provision("evaluation-outsider-" + str(passed)))
            unavailable = outsider.get(self.path + "/evaluations/" + str(saved.pk))
            self.assertEqual(unavailable.status_code, 404, unavailable.json())

    @override_settings(WIKI_VALIDATION_BATCH=1)
    def test_blank_and_uploaded_map_creation_share_direct_rule_admission(self):
        from tempfile import TemporaryDirectory
        from .models import WikiMapImage, WikiRuleEvaluation

        rule_owner = self.entry("Cartography admission", "requirement")
        _, rule = self.declaration(rule_owner, "compliance",
            call("O03.EQ", literal("text", value="open"), literal("text", value="sealed")), {"subject": "map"})
        self.declaration(rule_owner, "discovery", call("O24", literal("boolean", value=True),
            rule_family=literal("ref", ref={"id": rule["family"], "kind": "rule_family"}),
            node_kinds=literal("collection", members=[{"kind": "text", "value": "entry"}]),
            role_subject=literal("text", value="subject")), rule["roles"])
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            content = fixtures.WikiTests.map_image_bytes()
            staged_id = fixtures.WikiTests.upload_map(self, content).json()["upload_id"]
            commands = [
                {"op": "create_entry", "kind": "map", "name": "Blank chart"},
                {"op": "create_image_map", "name": "Image chart", "upload_id": staged_id},
            ]
            self.apply({"op": "set_rule_policy", "policy": "strict"})
            for command in commands:
                with self.subTest(path=command["op"]):
                    response = self.post(command)
                    self.assertEqual(response.status_code, 422, response.json())
                    self.assertEqual(response.json()["field_errors"][0]["code"], "RULE_REQUIREMENT_FAILED")
                    self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
                    self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world, name=command["name"]).exists())
                    self.assertIsNone(WikiMapImage.objects.get(pk=staged_id).entry_id)
            for command in commands:
                identity = self.apply({**command, "policy": "flag"})
                check = WikiRuleEvaluation.objects.get(subject_id=identity, revision__family_id=rule["family"])
                self.assertEqual(check.result["outcome"]["value"], {"kind": "boolean", "value": False})
                self.assertEqual(fixtures.WikiTests.article(self, identity)["entry"]["name"], command["name"])
            self.assertEqual(WikiWorld.objects.get(pk=self.world).rule_policy, "strict")
            image = self.browser.get(self.path + "/maps/" + identity + "/image")
            self.assertEqual(image.status_code, 200)
            self.assertEqual(b"".join(image.streaming_content), content)

    @override_settings(WIKI_VALIDATION_BATCH=1)
    def test_direct_scope_work_retains_cursor_and_publishes_only_when_complete(self):
        from .models import WikiRuleEvaluation, WikiRuleRevision, WikiRuleWork

        lift, rule, command = self.direct_limit()
        items = [self.entry(f"Prior cargo {index}", "item") for index in range(2)]
        for item in items:
            self.fact(item, "item_container", lift)
            self.fact(item, "mass_kg", "500")
        key, head = uuid4(), self.edit
        response = self.post(command, key=key)
        self.assertEqual(response.status_code, 202, response.json())
        job = response.json()["record_id"]
        receipt = response.json()["receipt_id"]
        work_url = self.path + "/rule-work/" + job
        status = self.browser.get(work_url)
        self.assertEqual(status.status_code, 200, status.json())
        self.assertEqual(status.json()["receipt"], receipt)
        self.assertEqual(status.json()["source_edit"], head)
        outsider, _ = self.sign_in(fixtures.provision("direct-work-outsider"))
        self.assertEqual(outsider.get(work_url).status_code, 404)
        saw_direct_checkpoint = False
        for _ in range(20):
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
            self.assertFalse(WikiRuleRevision.objects.filter(family_id=command["definition"]["family"]).exists())
            self.assertFalse(WikiRuleEvaluation.objects.exists())
            response = self.post(command, key=key, expected=head)
            self.assertEqual(response.json().get("receipt_id"), receipt, response.json())
            if response.status_code == 200:
                break
            self.assertEqual(response.status_code, 202, response.json())
            work = WikiRuleWork.objects.get(pk=job)
            if work.cursor.get("direct_after"):
                saw_direct_checkpoint = True
                self.assertTrue(work.cursor["direct_pending"])
                self.assertFalse(response.json()["pending"]["validation_complete"])
        self.assertTrue(saw_direct_checkpoint)
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["edit_counter"], head + 1)
        evaluations = WikiRuleEvaluation.objects.filter(revision__family_id=rule["family"])
        self.assertCountEqual([str(value) for value in evaluations.values_list("subject_id", flat=True)], items)
        self.assertEqual(self.post(command, key=key, expected=head).json(), response.json())

    @override_settings(WIKI_VALIDATION_BATCH=1)
    def test_queued_image_map_preserves_uploaded_bytes_and_one_canonical_identity(self):
        from tempfile import TemporaryDirectory
        from .models import WikiMapImage, WikiRuleEvaluation

        for name in ("Image atlas source", "Image atlas geometry"):
            owner = self.entry(name, "requirement")
            _, rule = self.declaration(owner, "compliance", literal("boolean", value=True), {"subject": "map"})
            self.declaration(owner, "discovery", call("O24", literal("boolean", value=True),
                rule_family=literal("ref", ref={"id": rule["family"], "kind": "rule_family"}),
                node_kinds=literal("collection", members=[{"kind": "text", "value": "entry"}]),
                role_subject=literal("text", value="subject")), rule["roles"])
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            image = fixtures.WikiTests.map_image_bytes()
            staged = fixtures.WikiTests.upload_map(self, image).json()["upload_id"]
            command = {"op": "create_image_map", "name": "Queued atlas", "upload_id": staged}
            key, head = uuid4(), self.edit
            first = self.post(command, key=key)
            self.assertEqual(first.status_code, 202, first.json())
            response = first
            for _ in range(12):
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
                self.assertIsNone(WikiMapImage.objects.get(pk=staged).entry_id)
                self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world, name=command["name"]).exists())
                response = self.post(command, key=key)
                self.assertEqual(response.json()["receipt_id"], first.json()["receipt_id"])
                if response.status_code == 200:
                    break
                self.assertEqual(response.status_code, 202, response.json())
            self.assertEqual(response.status_code, 200, response.json())
            identity = response.json()["record_id"]
            self.assertEqual(str(WikiMapImage.objects.get(pk=staged).entry_id), identity)
            self.assertEqual(WikiRuleEvaluation.objects.filter(subject_id=identity).count(), 2)
            self.assertEqual(self.post(command, key=key).json(), response.json())
            self.assertEqual(b"".join(self.browser.get(self.path + "/maps/" + identity + "/image").streaming_content), image)

    def test_direct_scope_revisions_follow_dated_membership_and_keep_earlier_findings(self):
        from .models import WikiRuleEvaluation
        from .wiki_operational_rules import check_status

        lift, rule, scope = self.direct_limit()
        other = self.entry("Other lift", "item")
        subject = self.entry("Dated cargo", "item")
        old_mass = self.fact(subject, "mass_kg", "501", until_tick=10)
        self.fact(subject, "mass_kg", "500", start=10)
        self.fact(subject, "item_container", lift, until_tick=10)
        self.fact(subject, "item_container", other, start=10, until_tick=20)
        scope_revision = self.apply(scope)
        history = WikiRuleEvaluation.objects.filter(revision__family_id=rule["family"], subject_id=subject)

        def latest(tick):
            return history.filter(tick=tick).latest("source_edit")

        initial = latest(0)
        self.assertEqual(check_status(initial.result), "failed")
        self.assertEqual(check_status(latest(10).result), "outside")
        revised = deepcopy(rule)
        revised["expression"]["args"][1] = quantity("600", "kg")
        revised["effective"]["terms"][0]["tick"] = 6
        new_rule = self.apply({"op": "save_definition_revision", "version": 1, "policy": "flag",
            "supersedes": str(initial.revision_id), "definition": revised})
        self.assertEqual(latest(0).pk, initial.pk)
        self.assertEqual(str(latest(6).revision_id), new_rule)
        self.assertEqual(check_status(latest(6).result), "passed")
        scope["definition"]["expression"]["args"][0]["bindings"]["target"]["value"]["ref"]["id"] = other
        scope["definition"]["effective"]["terms"][0]["tick"] = 10
        scope["supersedes"] = scope_revision
        self.apply(scope)
        self.assertEqual(check_status(latest(10).result), "passed")
        self.assertEqual(check_status(latest(20).result), "outside")
        self.apply({"op": "correct_fact", "assertion_id": old_mass, "value": "499"})
        self.assertEqual(check_status(latest(0).result), "passed")
        initial.refresh_from_db()
        self.assertEqual(check_status(initial.result), "failed")

    def test_typed_rank_classification_returns_named_rank_without_assigning_it(self):
        from .models import WikiAssertion

        charter = self.entry("Survey certification", "requirement")
        surveyor = self.entry("Surveyor", "person")
        trait = self.entry("Survey proficiency", "trait")
        ranks = [self.entry(name, "role") for name in ("Apprentice surveyor", "Qualified surveyor")]
        for rank in ranks:
            self.fact(rank, "role_category", "Rank")
        self.fact(surveyor, "actual_rating", "5", qualifier_id=trait)
        subject = {"id": surveyor, "kind": "character"}
        condition = call("O03.GE", call("O02", subject={"kind": "role", "name": "subject"},
            field=literal("text", value="actual_rating"), qualifier=literal("ref", ref={"id": trait, "kind": "trait"})),
            quantity("5", "rating_level"))
        expression = call("O15", condition, *(literal("ref", ref={"id": rank, "kind": "role"}) for rank in reversed(ranks)))
        revision, _ = self.declaration(charter, "classification", expression, {"subject": "character"})
        article = self.browser.get(self.path + "/entries/" + charter, {"overview": 1})
        self.assertEqual(article.status_code, 200, article.json())
        self.assertIn(revision, [row["id"] for row in article.json()["article"]["operational_rules"]])
        source = self.edit
        request = {"kind": "preview", "version": 1, "purpose": "classification", "subject": subject,
            "bindings": {"subject": subject}, "definition": {"kind": "saved", "revision": revision},
            "frame": {"world": self.world, "branch": self.world, "source_edit": source,
                "perspective": {"kind": "canon"}, "time": {"kind": "constraints",
                    "terms": [{"kind": "exact", "tick": 0}]}}, "overlay": []}
        result = self.browser.post(self.path + "/evaluations/preview", request, content_type="application/json",
            headers={"X-CSRFToken": self.token})
        self.assertEqual(result.status_code, 200, result.json())
        self.assertEqual(result.json()["outcome"], {"type": "classification",
            "value": {"kind": "ref", "ref": {"id": ranks[1], "kind": "role"}}})
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, source)
        recorded = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": surveyor,
            "tick": 0, "policy": "strict"})
        reopened = self.browser.get(self.path + "/evaluations/" + recorded)
        self.assertEqual(reopened.status_code, 200, reopened.json())
        self.assertEqual(reopened.json()["evaluation"]["status"], "classified")
        self.assertEqual(reopened.json()["evaluation"]["result"]["outcome"], result.json()["outcome"])
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=surveyor).values_list("field", flat=True)), ["actual_rating"])

    def test_progression_pins_qualification_and_quantity_to_the_recorded_occurrence(self):
        from .models import WikiRuleEvaluation
        from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1

        ability = self.entry("Instrument survey", "ability")
        actor = self.entry("Survey apprentice", "person")
        trait = self.entry("Survey accuracy", "trait")
        early = self.fact(actor, "actual_rating", "5", start=4, until_tick=20, qualifier_id=trait)
        self.fact(actor, "actual_rating", "4", start=20, qualifier_id=trait)
        completed = self.apply({"op": "record_event", "name": "Qualified survey", "tick": 10, "performer_ids": [actor]})
        practice = self.apply({"op": "record_event", "name": "Nonqualifying practice", "tick": 20, "performer_ids": [actor]})
        unknown = self.apply({"op": "record_event", "name": "Undated survey", "tick": None, "date_precision": "unknown",
            "performer_ids": [actor]})
        subject = {"id": actor, "kind": "character"}
        input_value = call("O02", subject={"kind": "role", "name": "subject"},
            field=literal("text", value="actual_rating"), qualifier=literal("ref", ref={"id": trait, "kind": "trait"}))
        qualification = call("O03.GE", deepcopy(input_value), quantity("5", "rating_level"))
        qualification["args"][0]["clause"] = str(uuid4())
        definition = {"family": str(uuid4()), "entry": ability, "purpose": "progression", "result_domain": "progression",
            "roles": {"subject": "character", "occurrence": "occurrence"}, "registry": TEMPORAL_REGISTRY_V1, "source": [],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 4, "inclusive": True}]},
            "expression": call("O13", call("O09", input_value, quantity("1", "rating_level")),
                occurrence={"kind": "role", "name": "occurrence"}, qualification=qualification)}
        save_rule = {"op": "save_definition_revision", "version": 1, "definition": definition, "supersedes": None, "policy": "flag"}
        revision = self.apply(save_rule)

        def bind(event):
            return {"subject": subject, "occurrence": {"id": event, "kind": "occurrence"}}

        def command(event):
            return {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": actor, "occurrence_id": event,
                "bindings": bind(event), "policy": "flag"}

        for tick, expected in ((9, "outside"), (10, "applies"), (11, "applies")):
            request = {"kind": "preview", "version": 1, "purpose": "progression", "subject": subject,
                "bindings": bind(completed), "definition": {"kind": "saved", "revision": revision}, "overlay": [],
                "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                    "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}}}
            response = self.browser.post(self.path + "/evaluations/preview", request,
                content_type="application/json", headers={"X-CSRFToken": self.token})
            self.assertEqual(response.status_code, 200, response.json())
            self.assertEqual(response.json()["applicability"], expected, response.json())
        saved = WikiRuleEvaluation.objects.get(pk=self.apply(command(completed)))
        self.assertEqual(saved.result["outcome"], {"type": "progression",
            "value": {"kind": "quantity", "decimal": "6", "unit": "rating_level"}})
        from .wiki_temporal_expressions import EXPRESSION_PROFILE, PROGRESSION_PROFILE, replay_temporal_expression
        capture = saved.snapshots[0]
        self.assertEqual((capture["version"], capture["profile"]), (3, PROGRESSION_PROFILE))
        self.assertEqual(replay_temporal_expression(deepcopy(capture))[1], "applies")
        with self.assertRaisesMessage(ValueError, "Retain the compatible temporal expression provider."):
            replay_temporal_expression({**capture, "version": 1, "profile": EXPRESSION_PROFILE})
        self.assertEqual(self.apply(command(completed)), str(saved.pk))
        self.assertEqual(WikiRuleEvaluation.objects.filter(check_id=saved.check_id).count(), 1)
        nonqualifying = WikiRuleEvaluation.objects.get(pk=self.apply(command(practice)))
        self.assertEqual(nonqualifying.result["applicability"], "outside")
        missing = WikiRuleEvaluation.objects.get(pk=self.apply(command(unknown)))
        self.assertNotEqual(missing.result["applicability"], "applies")
        new_rule = deepcopy(definition)
        new_rule["effective"]["terms"][0]["tick"] = 14
        new_rule["expression"]["args"][0]["args"][1] = quantity("2", "rating_level")
        self.apply({**save_rule, "definition": new_rule, "supersedes": revision})
        self.assertEqual(WikiRuleEvaluation.objects.filter(check_id=saved.check_id).latest("source_edit").result["outcome"], saved.result["outcome"])
        self.apply({"op": "correct_fact", "assertion_id": early, "value": "6"})
        updated = WikiRuleEvaluation.objects.filter(check_id=saved.check_id).latest("source_edit")
        self.assertEqual(updated.result["outcome"]["value"], {"kind": "quantity", "decimal": "7", "unit": "rating_level"})
        saved.refresh_from_db()
        self.assertEqual(saved.result["outcome"]["value"]["decimal"], "6")
        self.assertEqual(str(saved.occurrence_id), completed)

    def test_item_classification_keeps_missing_and_conflicting_measurements_unresolved(self):
        from .models import WikiRuleEvaluation

        owner = self.entry("Parcel handling classes", "requirement")
        parcel = self.entry("Unlisted parcel", "item")
        light, heavy = [self.entry(label, "status_def") for label in ("Hand carry", "Machine carry")]
        mass = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg"))
        branch = call("O03.LE", mass, quantity("25", "kg"))
        expression = call("O15", branch,
            literal("ref", ref={"id": light, "kind": "status_def"}),
            literal("ref", ref={"id": heavy, "kind": "status_def"}))
        revision, _ = self.declaration(owner, "classification", expression, {"subject": "item"})
        reference = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": parcel,
            "tick": 0, "policy": "flag"})
        initial = WikiRuleEvaluation.objects.get(pk=reference)
        self.assertEqual(initial.result["outcome"]["value"]["kind"], "unknown")
        self.fact(parcel, "mass_kg", "25")
        history = WikiRuleEvaluation.objects.filter(check_id=initial.check_id)
        known = history.latest("source_edit")
        self.assertEqual(known.result["outcome"]["value"], {"kind": "ref", "ref": {"id": light, "kind": "status_def"}})
        self.fact(parcel, "mass_kg", "26")
        conflict = history.latest("source_edit")
        self.assertEqual(conflict.result["outcome"]["value"]["kind"], "unknown")
        self.assertGreaterEqual(len({ref["id"] for ref in conflict.result["visible_dependencies"]}), 2)
        known.refresh_from_db()
        self.assertEqual(known.result["outcome"]["value"]["ref"]["id"], light)

    def test_quantity_formula_retains_a_new_input_citation_without_rewriting_its_history(self):
        from .models import WikiRuleEvaluation

        owner = self.entry("Cargo measurement", "requirement")
        parcel = self.entry("Reported parcel", "item")
        first, second = [self.entry(name, "source") for name in ("Scale ledger", "Audit ledger")]
        mass = self.fact(parcel, "mass_kg", "25", citation_id=first)
        node = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg"))
        definition = {"family": str(uuid4()), "entry": owner, "purpose": "formula", "result_domain": "quantity",
            "roles": {"subject": "item"}, "registry": RATING_REGISTRY_V1, "source": [{"kind": "source", "id": first}],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}, "expression": node}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": None, "policy": "flag"})
        saved = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": parcel,
            "tick": 0, "policy": "strict"})
        original = WikiRuleEvaluation.objects.get(pk=saved)
        self.assertEqual(original.snapshots[0]["citation_id"], first)
        self.apply({"op": "correct_fact", "assertion_id": mass, "value": "25", "citation_id": second})
        newer = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(newer.result["outcome"], original.result["outcome"])
        self.assertEqual(newer.snapshots[0]["citation_id"], second)
        original.refresh_from_db()
        self.assertEqual(original.snapshots[0]["citation_id"], first)

    def test_equipment_calibration_progression_does_not_write_a_measurement(self):
        from .models import WikiAssertion, WikiRuleEvaluation
        from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1

        charter = self.entry("Calibration procedure", "requirement")
        gauge = self.entry("Workshop gauge", "item")
        existing = self.fact(gauge, "mass_kg", "10")
        event = self.apply({"op": "record_event", "name": "Calibration complete", "tick": 5, "target_ids": [gauge]})
        read = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg"))
        definition = {"family": str(uuid4()), "entry": charter, "purpose": "progression", "result_domain": "progression",
            "roles": {"subject": "item", "occurrence": "occurrence"}, "registry": TEMPORAL_REGISTRY_V1, "source": [],
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": call("O13", call("O09", read, quantity("2", "kg")),
                occurrence={"kind": "role", "name": "occurrence"}, qualification=literal("boolean", value=True))}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": None, "policy": "flag"})
        record = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": gauge,
            "occurrence_id": event, "policy": "strict", "bindings": {
                "subject": {"kind": "item", "id": gauge}, "occurrence": {"kind": "occurrence", "id": event}}})
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=record).result["outcome"],
            {"type": "progression", "value": {"kind": "quantity", "decimal": "12", "unit": "kg"}})
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=gauge).values_list("id", "value")),
            [(WikiAssertion.objects.get(pk=existing).pk, "10")])

    def test_direct_scope_crosses_256_checks_without_publishing_partial_strict_save(self):
        from .models import WikiAssertion, WikiRuleEvaluation, WikiRuleRevision, WikiRuleWork
        from .wiki import typed_value

        lift, rule, command = self.direct_limit()
        items = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=self.world, kind="item", name=f"Load {index}")
            for index in range(257)])
        WikiAssertion.objects.bulk_create([WikiAssertion(entry=item, field=field, value=typed_value(item, field, value), from_tick=0)
            for item in items for field, value in (("item_container", lift), ("mass_kg", "500"))])
        command["policy"] = "strict"
        key, head = uuid4(), self.edit
        response = self.post(command, key=key, expected=head)
        self.assertEqual(response.status_code, 202, response.json())
        job = response.json()["record_id"]
        receipt = response.json()["receipt_id"]
        checkpoints = []
        for _ in range(32):
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, head)
            self.assertFalse(WikiRuleRevision.objects.filter(family_id=command["definition"]["family"]).exists())
            self.assertFalse(WikiRuleEvaluation.objects.exists())
            response = self.post(command, key=key, expected=head)
            self.assertEqual(response.json().get("receipt_id"), receipt, response.json())
            if response.status_code == 200:
                break
            self.assertEqual(response.status_code, 202, response.json())
            work = WikiRuleWork.objects.get(pk=job)
            if work.cursor.get("direct_pending"):
                checkpoints.append(work.processed)
                self.assertFalse(response.json()["pending"]["validation_complete"])
        self.assertEqual(response.status_code, 200, response.json())
        self.assertTrue(any(0 < completed < 257 for completed in checkpoints))
        self.assertEqual(response.json()["edit_counter"], head + 1)
        self.assertCountEqual(list(WikiRuleEvaluation.objects.filter(revision__family_id=rule["family"])
            .values_list("subject_id", flat=True)), [item.pk for item in items])

    @override_settings(WIKI_VALIDATION_BATCH=1)
    def test_stale_direct_scope_worker_cannot_publish_its_discovered_candidates(self):
        from .models import WikiRuleEvaluation, WikiRuleRevision, WikiRuleWork

        lift, rule, command = self.direct_limit()
        for index in range(2):
            subject = self.entry(f"Prior load {index}", "item")
            self.fact(subject, "item_container", lift)
            self.fact(subject, "mass_kg", "500")
        key, head = uuid4(), self.edit
        queued = self.post(command, key=key, expected=head)
        self.assertEqual(queued.status_code, 202, queued.json())
        work = WikiRuleWork.objects.get(pk=queued.json()["record_id"])
        partial = self.post(command, key=key, expected=head)
        self.assertEqual(partial.status_code, 202, partial.json())
        work.refresh_from_db()
        self.assertTrue(work.cursor.get("direct_pending"))
        self.entry("Independent author change", "source")
        stale = self.post(command, key=key, expected=head)
        self.assertEqual(stale.status_code, 409, stale.json())
        self.assertEqual(stale.json()["code"], "STALE_VALIDATION_WORK")
        self.assertFalse(WikiRuleRevision.objects.filter(family_id=command["definition"]["family"]).exists())
        self.assertFalse(WikiRuleEvaluation.objects.filter(revision__family_id=rule["family"]).exists())

    def test_selective_direct_checks_match_full_fact_inventory_in_either_edit_order(self):
        from .models import WikiAssertion, WikiRuleEvaluation
        from .wiki_operational_rules import check_status

        lift, rule, scope = self.direct_limit()
        other_lift = self.entry("Bench", "item")
        forward = self.entry("Mass first", "item")
        reverse = self.entry("Link first", "item")
        unrelated = self.entry("Unrelated", "item")
        self.apply(scope)
        manual = self.declaration(rule["entry"], "compliance", deepcopy(rule["expression"]), {"subject": "item"})[1]
        items = [forward, reverse, unrelated]
        previously_in_scope = set()
        evaluations = WikiRuleEvaluation.objects.filter(revision__family_id=rule["family"])

        def compare_full_inventory():
            # Independent exhaustive calculation over the fixture's stored
            # relationship and mass observations at tick 0.
            slots = {item: {} for item in items}
            for row in WikiAssertion.objects.filter(entry_id__in=items, from_tick=0):
                slots[str(row.entry_id)][row.field] = row
            expected_families = set()
            expected_instances = set()
            for item, facts in slots.items():
                assignment = facts.get("item_container")
                mass = facts.get("mass_kg")
                found = evaluations.filter(subject_id=item, tick=0).order_by("-source_edit").first()
                if assignment is not None and assignment.value == lift:
                    expected_families.add(rule["family"])
                    expected_instances.add((rule["family"], item))
                    previously_in_scope.add(item)
                    self.assertIsNotNone(found)
                    status = "unresolved" if mass is None else "passed" if int(mass.value) <= 500 else "failed"
                    self.assertEqual(check_status(found.result), status)
                    self.assertEqual(found.result["computation"], "complete")
                    reads = {row["field"]: row for row in found.dependencies}
                    self.assertEqual(set(reads), {"item_container", "mass_kg"})
                    self.assertIn(str(assignment.pk), reads["item_container"]["evidence"])
                    self.assertEqual(reads["mass_kg"]["evidence"], [str(mass.pk)] if mass else [])
                elif item in previously_in_scope:
                    self.assertIsNotNone(found)
                    self.assertEqual(check_status(found.result), "outside")
                else:
                    self.assertIsNone(found)
            current = evaluations.filter(tick=0).order_by("subject_id", "-source_edit").distinct("subject_id")
            actual = {(str(row.revision.family_id), str(row.subject_id)) for row in current
                if row.result["applicability"] == "applies"}
            self.assertSetEqual(actual, expected_instances)
            self.assertSetEqual({family for family, _ in actual}, expected_families)
            self.assertFalse(WikiRuleEvaluation.objects.filter(revision__family_id=manual["family"]).exists())

        self.fact(forward, "mass_kg", "500")
        compare_full_inventory()
        assignment = self.fact(forward, "item_container", lift)
        compare_full_inventory()
        self.fact(reverse, "item_container", lift)
        compare_full_inventory()
        self.fact(reverse, "mass_kg", "500")
        compare_full_inventory()
        self.fact(unrelated, "mass_kg", "501")
        compare_full_inventory()
        self.apply({"op": "correct_fact", "assertion_id": assignment, "value": other_lift})
        compare_full_inventory()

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
        run = WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit")
        # Three current scopes plus the manually assigned non-performer.
        self.assertEqual(run.checked, 4)
        self.assertEqual(run.candidates.get(action="remove").bindings["subject"]["id"], self.teller)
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
        run = WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit")
        negatives = run.candidates.filter(rule_revision__family_id=family, action="remove")
        self.assertEqual(negatives.count(), 2)
        payload = self.browser.get(self.path + "/timeline").json()
        candidates = next(row for row in payload["timeline"] if row["id"] == event)["rule_discovery"]["candidates"]
        decisions = [row for row in candidates if row["rule"]["definition"]["family"] == family and row["bindings"]]
        self.assertEqual(len(decisions), 1)
        decision = decisions[0]
        self.assertEqual(decision["action"], "unresolved")
        self.assertIn(scope[0], decision["evidence"]["scope_revisions"])
        rejected = self.post({"op": "review_rule_candidate", "candidate_id": decision["id"], "decision": "accept"})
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
        current = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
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
                    application_schema = [("worlds", "0073_rule_applications")]
                    MigrationExecutor(connection).migrate(application_schema)
                    with self.assertRaisesMessage(RuntimeError, "Multiple rule applications"):
                        MigrationExecutor(connection).migrate(old)
                    self.assertFalse(MigrationExecutor(connection).migration_plan(application_schema))
                    MigrationExecutor(connection).migrate(current)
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

    def test_v1_association_amendment_preserves_original_proposal_and_replays_receipt(self):
        from .wiki_schema import WikiWriteInput

        original = {"expected_edit": 18, "command": {"op": "review_association", "version": 1,
            "proposal": "00000000-0000-4000-8000-000000000023", "decision": "amend",
            "bindings": {"traveler": {"id": "00000000-0000-4000-8000-000000000003", "kind": "character"}},
            "reason": "Event identifies the traveler."}}
        self.assertTrue(rule_validator("Save").is_valid(original))
        writer = WikiWriteInput(data=original)
        self.assertTrue(writer.is_valid(), writer.errors)

        self.setup_crossing()
        event = self.crossing_event(performer_ids=[self.traveler, self.teller], manual_rules=[])
        while self.edit < 18:
            self.entry(f"Evidence ledger {self.edit}", "source")
        self.assertEqual(self.edit, 18)
        missing = self.post(original["command"], expected=18)
        self.assertEqual(missing.status_code, 404, missing.json())
        run = WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit")
        proposals = run.candidates.filter(rule_revision__family_id=self.b[1]["family"])
        proposed = proposals.get(bindings__subject__id=self.teller)
        chosen = proposals.get(bindings__subject__id=self.traveler)
        invalid = {**original["command"], "proposal": str(proposed.pk),
            "bindings": {"subject": {"id": self.border, "kind": "character"}}}
        self.assertEqual(self.post(invalid, expected=18).status_code, 422)
        self.assertFalse(WikiEventRuleAssociation.objects.filter(event_id=event).exists())
        command = {**original["command"], "proposal": str(proposed.pk), "bindings": chosen.bindings,
            "reason": (original["command"]["reason"] + " ") * 50, "branch": self.world}
        self.assertGreater(len(command["reason"]), 1000)
        self.assertEqual(self.post({**command, "branch": str(uuid4())}, expected=18).status_code, 404)
        key = uuid4()
        accepted = self.post(command, expected=18, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.assertEqual(self.post(command, expected=18, key=key).json(), accepted.json())
        self.assertEqual(self.post(command, expected=18).status_code, 409)
        self.assertEqual(self.post({**command, "version": 2}, expected=19).status_code, 400)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, 19)
        review = WikiRuleAssociationReview.objects.get(pk=accepted.json()["record_id"])
        self.assertEqual(review.decision, "amend")
        self.assertEqual(review.candidate_id, proposed.pk)
        self.assertEqual(review.after["amended_proposal_id"], str(chosen.pk))
        self.assertEqual(review.after["bindings"], chosen.bindings)
        self.assertEqual(review.after["revision_id"], str(chosen.rule_revision_id))
        self.assertEqual(review.rationale, command["reason"])
        self.assertEqual(str(review.receipt_id), accepted.json()["receipt_id"])
        self.assertEqual(WikiRuleAssociationReview.objects.filter(event_id=event).count(), 1)
        url = self.path + "/association-reviews/" + str(review.pk)
        read = self.browser.get(url)
        self.assertEqual(read.status_code, 200, read.json())
        self.assertEqual(read.json()["proposal"]["bindings"], proposed.bindings)
        self.assertEqual(read.json()["after"]["bindings"], chosen.bindings)
        self.assertEqual(read.json()["author_id"], str(self.owner.pk))
        self.assertEqual(read.json()["receipt_id"], accepted.json()["receipt_id"])
        revision = self.browser.get(self.path + f"/definitions/revisions/{chosen.rule_revision_id}")
        pinned_url = self.path + f"/definitions/{self.b[1]['family']}/revisions/{chosen.rule_revision_id}"
        self.assertEqual(revision.status_code, 200, revision.json())
        self.assertEqual(self.browser.get(pinned_url).json(), revision.json())
        other_family = pinned_url.replace(self.b[1]["family"], self.n[1]["family"])
        self.assertEqual(self.browser.get(other_family).status_code, 404)
        outsider, _ = self.sign_in(fixtures.provision("review-outsider"))
        denied = outsider.get(url)
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(denied.json(), outsider.get(self.path + "/association-reviews/" + str(uuid4())).json())
        application_schema = [("worlds", "0073_rule_applications")]
        current = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
        try:
            with self.assertRaisesMessage(RuntimeError, "Saved review reasons exceed the older length limit"):
                MigrationExecutor(connection).migrate(application_schema)
        finally:
            # Each reverse migration commits separately. The 0074 guard can fire
            # after 0075 has already removed the empty repair table.
            MigrationExecutor(connection).migrate(current)
        self.assertFalse(MigrationExecutor(connection).migration_plan(current))
        from .models import WikiOperationalRepairApplication
        self.assertIn(WikiOperationalRepairApplication._meta.db_table, connection.introspection.table_names())
        self.assertEqual(WikiRuleAssociationReview.objects.get(pk=review.pk).rationale, command["reason"])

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
        from .wiki_temporal_expressions import TEMPORAL_REGISTRY_V1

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

        entry = self.entry("Broad author check", "requirement")
        definition = {"family": str(uuid4()), "entry": entry, "purpose": "compliance",
            "result_domain": "compliance", "roles": {"subject": "character", "site": "place"},
            "registry": TEMPORAL_REGISTRY_V1, "source": [], "expression": literal("boolean", value=True),
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": None, "policy": "flag"})
        rule = revision, definition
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
        self.assertEqual({(row["bindings"]["subject"]["id"], row["bindings"]["site"]["id"])
            for page in (page1, page2, page3) for row in page["candidates"]},
            {(str(person.pk), str(place.pk)) for person in people for place in places})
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
