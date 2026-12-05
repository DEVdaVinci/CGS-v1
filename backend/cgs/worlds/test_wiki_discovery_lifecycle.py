from uuid import uuid4
from django.test import TransactionTestCase, override_settings
from . import test_wiki as fixtures
from .models import WikiAssertion, WikiDiscoveryRun, WikiEventRuleAssociation, WikiLearnedAbility
from .test_wiki_expressions import call, literal, quantity
from .test_wiki_action_composition import ref, role
from .wiki_rule_eligibility import RATING_REGISTRY_V1


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class LifecycleDiscoveryTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    def declaration(self, entry, purpose, expression, roles, *, previous=None, family=None, typed=False):
        definition = {"family": family or str(uuid4()), "entry": entry, "purpose": purpose,
            "result_domain": "eligibility" if purpose in ("acquisition", "retention") else "proposed_effects" if purpose == "use" else "applicability" if purpose == "discovery" else purpose,
            "expression": expression, "roles": roles, "source": [], "registry": RATING_REGISTRY_V1,
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
        if typed:
            definition["format_version"] = 2
        return self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": previous, "policy": "flag"}), definition

    def lifecycle_scope(self, rule, mapping, facets, *, predicate=None, inputs=None, context=None, prior=None):
        _, definition = rule
        return self.declaration(definition["entry"], "discovery", call("O24", predicate or literal("boolean", value=True),
            rule_family=ref("rule_family", definition["family"]),
            node_kinds=literal("collection", members=[{"kind": "text", "value": "occurrence"}, {"kind": "text", "value": "action"}]),
            **{"role_" + name: literal("text", value=source) for name, source in mapping.items()},
            **{"input_" + name: value for name, value in (inputs or {}).items()},
            **{"match_" + source: literal("collection", members=[{"kind": "ref", "ref": {"id": identity, "kind": kind}}
                for identity, kind in (values if isinstance(values, list) else [values])]) for source, values in facets.items()}),
            {name: (context or {}).get(name, definition["roles"].get(name)) for name in mapping},
            previous=prior[0] if prior else None, family=prior[1]["family"] if prior else None)

    def candidate(self, event, rule):
        return WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit").candidates.get(rule_revision__family_id=rule[1]["family"])

    def test_unconditional_scope_reaches_untagged_old_and_new_events_without_choosing_an_ambiguous_actor(self):
        from .models import WikiEventRulePlan
        first, second = [self.entry(name, "person") for name in ("First", "Second")]
        for person in (first, second):
            self.fact(person, "status", "Cleared")
        old = self.apply({"op": "record_event", "name": "Before scope", "tick": 1, "performer_ids": [first]})
        rule = self.declaration(self.entry("Every occurrence", "requirement"), "compliance", call("O03.EQ",
            call("O02", subject=role("subject"), field=literal("text", value="status")), literal("text", value="Cleared")),
            {"subject": "character"})
        self.lifecycle_scope(rule, {"subject": "performer"}, {})
        self.assertFalse(WikiEventRulePlan.objects.get(rule_family_id=rule[1]["family"]).selectors.exists())
        previous = self.candidate(old, rule)
        self.assertEqual((previous.action, previous.bindings["subject"]["id"]), ("add", first))
        new = self.apply({"op": "record_event", "name": "After scope", "tick": 2, "performer_ids": [second]})
        current = self.candidate(new, rule)
        self.assertEqual((current.action, current.bindings["subject"]["id"]), ("add", second))
        self.apply({"op": "edit_event", "event_id": old, "name": "Both performers", "performer_ids": [first, second]})
        run = WikiDiscoveryRun.objects.filter(event_id=old).latest("source_edit")
        alternatives = list(run.candidates.filter(rule_revision__family_id=rule[1]["family"]))
        self.assertEqual({row.bindings["subject"]["id"] for row in alternatives}, {first, second})
        self.assertTrue(all(row.evidence["ambiguous"] for row in alternatives))
        self.assertFalse(WikiEventRuleAssociation.objects.filter(event_id__in=[old, new]).exists())
        self.apply({"op": "restart_rule_discovery", "event_id": new})
        repeated = self.candidate(new, rule)
        self.assertNotEqual(current.pk, repeated.pk)
        self.assertEqual(repeated.bindings, current.bindings)
        self.assertTrue(type(previous).objects.filter(pk=previous.pk).exists())

    def test_native_gold_corpus_counts_retrieval_scope_and_complete_bindings_separately(self):
        people = {letter: self.entry(letter, "person") for letter in "ABCDEFGH"}
        teller = self.entry("Teller", "person")
        resource = self.entry("Deposit credits", "resource")
        bank, office = self.entry("Regulated bank", "group"), self.entry("Finance office", "place")
        visit = self.entry("Office visit", "behavior")
        trait = self.entry("Ward control", "trait")
        behavior = {name: self.entry(name, "behavior") for name in ("Regulated deposit", "Controlled crossing", "Near restricted site", "Ward Step grant")}
        ability = self.entry("Ward Step", "ability")
        for letter in "ABCDEFGH":
            self.fact(people[letter], "status", "Cleared")
        for letter in "GH":
            self.fact(people[letter], "actual_rating", "5", qualifier_id=trait)
            self.fact(people[letter], "resource_amount", "12", qualifier_id=resource)
            self.apply({"op": "record_learned_ability", "character_id": people[letter], "ability_id": ability, "learned_at": 0, "policy": "flag"})
        rules = {}
        for name in "PBN":
            rules[name] = self.declaration(self.entry(name, "requirement"), "compliance", call("O03.EQ",
                call("O02", subject=role("subject"), field=literal("text", value="status")), literal("text", value="Cleared")), {"subject": "character"})
        amount = call("O02", subject=role("movement"), field=literal("text", value="movement_amount"), qualifier=ref("resource", resource))
        self.lifecycle_scope(rules["P"], {"subject": "performer", "movement": "target"},
            {"behavior": (behavior["Regulated deposit"], "behavior")}, predicate=call("O03.GE", amount, quantity("100", resource)), context={"movement": "resource_mv"})
        self.lifecycle_scope(rules["B"], {"subject": "performer"}, {"behavior": (behavior["Controlled crossing"], "behavior")})
        # Native selectors retrieve by any indexed facet, then check all facets.
        self.lifecycle_scope(rules["N"], {"subject": "performer"}, {"behavior": [
            (behavior["Controlled crossing"], "behavior"), (behavior["Near restricted site"], "behavior")]})
        rules["G"] = self.declaration(ability, "acquisition", call("O03.GE", call("O02", subject=role(),
            field=literal("text", value="actual_rating"), qualifier=ref("trait", trait)), quantity("5", "rating_level")), {"holder": "character"})
        rules["U"] = self.declaration(ability, "use", call("O16", resource=ref("resource", resource), amount=quantity("4", resource)), {"holder": "character"})
        self.lifecycle_scope(rules["G"], {"holder": "performer"}, {"behavior": (behavior["Ward Step grant"], "behavior")})
        self.lifecycle_scope(rules["U"], {"holder": "ability_actor"}, {"used_ability": (ability, "ability")})
        gold = {1: [("P", "A")], 2: [("P", "B")], 3: [], 4: [("B", "D"), ("N", "D")], 5: [("B", "E")], 6: [], 7: [("G", "G")], 8: [("U", "H")]}
        tags = {1: ["finance"], 2: [], 3: ["finance"], 4: ["border"], 5: [], 6: ["finance"], 7: [], 8: ["power"]}
        baseline = {"finance": "P", "border": "B", "power": "U"}
        baseline_proposed, baseline_retrieved, baseline_bound = [], [], []
        retrieved, applicable, bound, proposed, events = [], [], [], [], {}
        actions, complete_bindings, fanout = {}, set(), {}
        lost = []
        before = list(WikiAssertion.objects.order_by("pk").values_list("pk", "value"))
        grants_before = list(WikiLearnedAbility.objects.order_by("pk").values_list("pk", "character_id", "ability_id"))
        for number, letter in enumerate("ABCDEFGH", 1):
            command = {"op": "record_event", "name": f"D{number}", "tick": 0, "performer_ids": [people[letter]],
                "participant_ids": [teller, people[letter]] if number <= 3 else [people[letter]]}
            if number <= 3:
                movement = self.entry(f"D{number} deposited amount", "resource_mv")
                self.fact(movement, "movement_amount", "50" if number == 3 else "150", qualifier_id=resource)
                self.fact(movement, "movement_sender", people[letter])
                self.fact(movement, "movement_recipient", bank)
                command.update(behavior_ids=[behavior["Regulated deposit"]], target_ids=[movement])
            elif number in (4, 5):
                command.update(behavior_ids=[behavior["Controlled crossing"]])
                if number == 4:
                    command.update(behavior_ids=[behavior["Controlled crossing"], behavior["Near restricted site"]],
                        manual_rules=[{"family_id": rules["B"][1]["family"], "subject_id": teller}])
            elif number == 6:
                command.update(behavior_ids=[visit], place_ids=[office])
            elif number == 7:
                command.update(behavior_ids=[behavior["Ward Step grant"]])
            elif number == 8:
                command.update(node_kind="action", ability_use={"ability_id": ability, "actor_id": people[letter]})
            events[number] = self.apply(command)
            run = WikiDiscoveryRun.objects.filter(event_id=events[number]).latest("source_edit")
            self.assertTrue(run.complete)
            fanout[number] = run.checked
            for candidate in run.candidates.select_related("rule_revision"):
                name = next(name for name, rule in rules.items() if rule[1]["family"] == str(candidate.rule_revision.family_id))
                if candidate.action == "remove":
                    # A saved exception is checked separately from retrieval
                    # of the nine current assignments in the labeled corpus.
                    lost.append((number, name, candidate.bindings))
                    self.assertEqual(candidate.bindings, candidate.before["bindings"])
                    self.assertIsNone(candidate.evidence["result"])
                    continue
                retrieved.append((number, name))
                self.assertNotIn((number, name), actions, "Each gold pair has exactly one expected binding.")
                actions[number, name] = candidate.action
                self.assertFalse(candidate.evidence["ambiguous"])
                scope = candidate.evidence["scope"]
                if (scope.get("outcome") or {}).get("value") == {"kind": "boolean", "value": True}:
                    applicable.append((number, name))
                expected_actor = dict(gold[number]).get(name)
                if expected_actor:
                    primary = "holder" if name in "GU" else "subject"
                    actor = {"kind": "character", "id": people[expected_actor]}
                    expected_scope = {primary: actor}
                    if name == "P":
                        expected_scope["movement"] = {"kind": "resource_mv", "id": command["target_ids"][0]}
                    self.assertEqual(candidate.evidence["scope_bindings"], expected_scope)
                    self.assertEqual(candidate.bindings, {primary: actor})
                    self.assertEqual(candidate.inputs, {})
                    complete_bindings.add((number, name))
                if candidate.action in ("add", "correct", "keep"):
                    proposed.append((number, name))
                    primary = "holder" if name in "GU" else "subject"
                    bound.append((number, name, candidate.bindings[primary]["id"]))
            for tag in tags[number]:
                name = baseline[tag]
                baseline_proposed.append((number, name))
                if any(expected == name for expected, _ in gold[number]):
                    baseline_retrieved.append((number, name))
                    participant = teller if number <= 3 else people[letter]
                    if participant == people[dict(gold[number])[name]]:
                        baseline_bound.append((number, name))
        expected = {(number, name) for number, labels in gold.items() for name, _ in labels}
        self.assertEqual((len(baseline_proposed), len(baseline_retrieved), len(baseline_bound)), (5, 3, 2))
        self.assertEqual((len(retrieved), len(expected & set(retrieved))), (9, 7))
        self.assertEqual(set(applicable), expected)
        self.assertEqual(set(bound), {(number, name, people[letter]) for number, labels in gold.items() for name, letter in labels})
        self.assertEqual(set(proposed), expected)
        self.assertEqual(complete_bindings, expected)
        additions = expected - {(4, "B")}
        self.assertEqual({key for key in actions if actions[key] == "add"}, additions)
        self.assertEqual({key for key in actions if actions[key] == "correct"}, {(4, "B")})
        self.assertEqual({key for key in actions if actions[key] == "outside"}, {(3, "P"), (5, "N")})
        self.assertEqual(lost, [(4, "B", {"subject": {"kind": "character", "id": teller}})])
        self.assertEqual(sum(fanout.values()), len(retrieved) + len(lost))
        scoring = {"fanout": fanout, "applicable": len(applicable), "complete_bindings": len(complete_bindings),
            "proposals": len(proposed), "missed_additions": len(additions - set(proposed)),
            "saved_loss_reviews": len(lost), "erroneous_removals": sum(action == "remove" for action in actions.values()),
            "corrected_bindings_proposed": sum(action == "correct" for action in actions.values()),
            "retrieval_only": sorted(set(retrieved) - set(applicable))}
        # New movement facts are fixture writes; discovery adds no changes to
        # any of the pre-existing actor values, grants or historical IDs.
        self.assertEqual(list(WikiAssertion.objects.filter(pk__in=[identity for identity, _ in before]).order_by("pk").values_list("pk", "value")), before)
        self.assertEqual(list(WikiLearnedAbility.objects.order_by("pk").values_list("pk", "character_id", "ability_id")), grants_before)
        correction = WikiDiscoveryRun.objects.filter(event_id=events[4]).latest("source_edit").candidates.get(action="correct")
        self.assertEqual(correction.before["bindings"]["subject"]["id"], teller)
        self.assertEqual(self.candidate(events[3], rules["P"]).action, "outside")
        self.gold_fixture = {"world": self.world, "people": people, "teller": teller, "events": events, "scoring": scoring,
            "annotations": {str(number): {"tags": tags[number], "participant_order": [teller, people[letter]] if number <= 3 else [people[letter]]}
                for number, letter in enumerate("ABCDEFGH", 1)},
            "rules": {name: {"revision": rule[0], "family": rule[1]["family"], "entry": rule[1]["entry"]} for name, rule in rules.items()},
            "baseline": {"candidates": 5, "retrieved": 3, "correct_bindings": 2},
            "native": {"candidates": len(retrieved), "retrieved": len(expected & set(retrieved)), "correct_bindings": len(bound), "gold": len(expected)}}
        if not getattr(self, "audit_unlinked", True):
            return
        # Independently audit the unlinked negative: retrieving no rule is not
        # taken as proof of objective applicability without checking all plans.
        from .wiki_discovery import _event_roles, _inspect
        from .models import WikiEvent, WikiEventRulePlan, WikiWorld
        event = WikiEvent.objects.get(pk=events[6]); run = event.discovery_runs.latest("source_edit")
        for plan in WikiEventRulePlan.objects.select_related("revision", "rule_family"):
            mapping = plan.revision.definition["roles"]
            bindings = {name: {"id": people["F"], "kind": kind} for name, kind in mapping.items()}
            checked = _inspect(WikiWorld.objects.get(pk=self.world), run, plan, plan.rule_family.revisions.latest("revision"),
                bindings, {}, _event_roles(event), self.owner.pk)
            self.assertEqual(checked.action, "outside")

    def test_saved_pair_loses_only_its_exact_support_and_recovers_on_fact_correction(self):
        self.check_pair("character")

    def test_explicit_reference_domain_has_the_same_departure_and_recovery_as_shorthand(self):
        self.check_pair("ref:character")

    def check_pair(self, recipient):
        from .wiki_discovery import describe_event_discovery

        a, b, c = [self.entry(name, "person") for name in ("Sender", "Recipient", "Alternate")]
        from .models import WikiEvent
        resource = self.entry("Handoff energy", "resource")
        roles = {"holder": "character", "recipient": recipient}
        rule = self.declaration(self.entry("Register handoff", "ability"), "use",
            call("O16", resource=ref("resource", resource), amount=quantity("1", resource)), roles,
            typed=recipient.startswith("ref:"))
        predicate = call("O03.EQ", call("O02", subject={"kind": "role", "name": "recipient"},
            field=literal("text", value="status")), literal("text", value="Open"))
        self.lifecycle_scope(rule, {"holder": "performer", "recipient": "target"}, {}, predicate=predicate,
            context={"recipient": "character"})
        event_id = self.apply({"op": "record_event", "name": "Handoff", "tick": 2, "performer_ids": [a], "target_ids": [b]})
        event = WikiEvent.objects.get(pk=event_id)

        def check(expected):
            data = describe_event_discovery(event)
            self.assertEqual(data["run"]["source_edit"], self.edit)
            self.assertCountEqual([(r["bindings"]["holder"]["id"], r["bindings"]["recipient"]["id"], r["action"])
                for r in data["candidates"]], expected)
            return data["candidates"][0]["id"]

        check([(a, b, "unresolved")])
        fact = self.fact(b, "status", "Open")
        candidate = check([(a, b, "add")])
        self.apply({"op": "review_rule_candidate", "candidate_id": candidate, "decision": "accept"})
        check([(a, b, "keep")])
        changed = self.apply({"op": "correct_fact", "assertion_id": fact, "value": "Closed"})
        check([(a, b, "remove")])
        self.apply({"op": "correct_fact", "assertion_id": changed, "value": "Open"})
        check([(a, b, "keep")])
        self.apply({"op": "edit_event", "event_id": event_id, "name": "Handoff", "target_ids": [c]})
        check([(a, b, "remove"), (a, c, "unresolved")])
        self.assertEqual(event.rule_reviews.count(), 1)

    def test_saved_roles_follow_narrower_and_wider_use_signatures_without_rewriting_history(self):
        from .models import WikiEvent
        from .wiki_discovery import describe_event_discovery

        a, b, c = [self.entry(name, "person") for name in ("Pilot", "First", "Second")]
        resource = self.entry("Flight energy", "resource")
        ability = self.entry("Carry", "ability")
        cost = call("O16", resource=ref("resource", resource), amount=quantity("1", resource))
        pair = {"holder": "character", "recipient": "character"}
        mapping = {"holder": "performer", "recipient": "target"}
        rule = self.declaration(ability, "use", cost, pair)
        scope = self.lifecycle_scope(rule, mapping, {})
        event = WikiEvent.objects.get(pk=self.apply({"op": "record_event", "name": "Flight", "tick": 2,
            "performer_ids": [a], "target_ids": [b, c]}))

        def current():
            data = describe_event_discovery(event)
            self.assertEqual(data["run"]["source_edit"], self.edit)
            return {row["bindings"].get("recipient", {}).get("id"): row for row in data["candidates"]}

        def accept(person, independent=False):
            self.apply({"op": "review_rule_candidate", "candidate_id": current()[person]["id"], "decision": "accept",
                "independent": independent, "rationale": "Review this assignment."})

        accept(b)
        accept(c, True)
        single = self.declaration(ability, "use", cost, {"holder": "character"}, previous=rule[0], family=rule[1]["family"])
        self.assertEqual({p: r["action"] for p, r in current().items()}, {b: "remove", c: "remove", None: "add"})
        revised = self.lifecycle_scope(single, {"holder": "performer"}, {}, prior=scope)
        self.assertEqual({p: r["action"] for p, r in current().items()}, {b: "remove", c: "remove", None: "add"})
        accept(None)
        accept(b)
        accept(c)
        wider = self.declaration(ability, "use", cost, pair, previous=single[0], family=single[1]["family"])
        self.assertEqual(current()[None]["action"], "unresolved")
        self.lifecycle_scope(wider, mapping, {}, prior=revised)
        self.assertEqual({p: r["action"] for p, r in current().items()}, {b: "correct", c: "correct", None: "remove"})
        self.assertEqual(event.rule_associations.filter(active=True).count(), 1)
        self.assertEqual(event.rule_reviews.count(), 5)

    def typed_use(self):
        holder = self.entry("Recipient", "person")
        ability, resource = self.entry("Typed use", "ability"), self.entry("Focus", "resource")
        movement = self.entry("Authored fee movement", "resource_mv")
        self.fact(holder, "resource_amount", "12", qualifier_id=resource)
        fee = self.fact(movement, "movement_amount", "4", qualifier_id=resource)
        rule = self.declaration(ability, "use", call("O16", resource=ref("resource", resource), amount=role("fee")),
            {"holder": "character", "fee": "quantity:" + resource, "witnesses": "many:character"}, typed=True)
        inputs = {"fee": call("O02", subject=role("movement"), field=literal("text", value="movement_amount"), qualifier=ref("resource", resource)),
            "witnesses": literal("collection", members=[{"kind": "ref", "ref": {"id": holder, "kind": "character"}}])}
        scope = self.lifecycle_scope(rule, {"holder": "ability_actor", "movement": "target"}, {"used_ability": (ability, "ability")},
            inputs=inputs, context={"movement": "resource_mv"})
        event = self.apply({"op": "record_event", "node_kind": "action", "name": "Typed use event", "tick": 0,
            "target_ids": [movement], "ability_use": {"ability_id": ability, "actor_id": holder}})
        return holder, ability, resource, movement, fee, rule, scope, event

    def test_typed_value_bindings_reopen_recheck_negative_grant_and_match_full_recompute(self):
        from .models import WikiEvent, WikiRuleCandidate, WikiWorld
        from .wiki_discovery import advance_discovery
        holder, ability, resource, movement, fee, rule, scope, event = self.typed_use()
        first = self.candidate(event, rule)
        self.assertEqual(first.action, "add")
        self.assertEqual(first.inputs["fee"], {"kind": "quantity", "decimal": "4", "unit": resource})
        self.assertEqual(first.evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": False})
        self.apply({"op": "review_rule_candidate", "candidate_id": str(first.pk), "decision": "accept", "rationale": "Explicit fee and witness."})
        association = WikiEventRuleAssociation.objects.get(event_id=event)
        self.assertEqual(association.inputs, first.inputs)
        self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0, "policy": "flag"})
        granted = self.candidate(event, rule)
        self.assertEqual(granted.evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(granted.evidence["result"]["effects"][0]["arguments"]["after"]["decimal"], "8")
        self.apply({"op": "correct_fact", "assertion_id": fee, "value": "6"})
        changed = self.candidate(event, rule)
        self.assertEqual((changed.action, changed.inputs["fee"]["decimal"], changed.before["inputs"]["fee"]["decimal"]), ("correct", "6", "4"))
        self.assertEqual(changed.evidence["result"]["effects"][0]["arguments"]["after"]["decimal"], "6")
        self.assertEqual(WikiRuleCandidate.objects.get(pk=first.pk).inputs["fee"]["decimal"], "4")
        # Full recomputation independently of the indexed selector yields the
        # same applicability, call, target finding and reads.
        full = WikiDiscoveryRun.objects.create(event_id=event, source_edit=self.edit, last_edit=self.edit)
        advance_discovery(WikiWorld.objects.get(pk=self.world), full, self.owner.pk)
        recomputed = full.candidates.get()
        self.assertEqual((recomputed.action, recomputed.bindings, recomputed.inputs), (changed.action, changed.bindings, changed.inputs))
        self.assertEqual(recomputed.evidence["result"]["outcome"], changed.evidence["result"]["outcome"])
        self.assertEqual(recomputed.evidence["dependencies"], changed.evidence["dependencies"])
        # A missing value is still a required input, never a zero fee.
        empty = self.entry("Unreported movement", "resource_mv")
        self.apply({"op": "edit_event", "event_id": event, "name": "Typed use event",
            "target_ids": [empty], "ability_use": {"ability_id": ability, "actor_id": holder}})
        unknown = self.candidate(event, rule)
        self.assertEqual((unknown.action, unknown.inputs["fee"]["kind"]), ("unresolved", "unknown"))
        self.assertEqual(self.post({"op": "review_rule_candidate", "candidate_id": str(unknown.pk), "decision": "accept", "rationale": ""}).status_code, 422)
        self.fact(empty, "movement_amount", "7", qualifier_id=resource)
        self.assertEqual(self.candidate(event, rule).inputs["fee"]["decimal"], "7")
        self.assertEqual(WikiAssertion.objects.get(entry_id=holder, field="resource_amount").value, "12")
        saved = next(row for row in self.browser.get(self.path + "/timeline").json()["timeline"] if row["id"] == event)["rule_discovery"]
        self.assertEqual(saved["associations"][0]["inputs_version"], 1)
        self.assertEqual(saved["associations"][0]["inputs"], first.inputs)

    def test_incompatible_inputs_from_two_applicable_scopes_require_review(self):
        holder, ability, resource, movement, _, rule, initial_scope, event = self.typed_use()
        original = self.candidate(event, rule)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(original.pk),
            "decision": "accept", "rationale": "The recorded movement is the fee."})
        self.lifecycle_scope(rule, {"holder": "ability_actor"}, {"used_ability": (ability, "ability")},
            inputs={"fee": quantity("6", resource), "witnesses": literal("collection", members=[
                {"kind": "ref", "ref": {"id": holder, "kind": "character"}}])})
        self.apply({"op": "edit_event", "event_id": event, "name": "Conflicting fees",
            "target_ids": [movement], "ability_use": {"ability_id": ability, "actor_id": holder}})
        response = self.browser.get(self.path + "/timeline")
        self.assertEqual(response.status_code, 200, response.json())
        discovery = next(row for row in response.json()["timeline"] if row["id"] == event)["rule_discovery"]
        self.assertEqual([row["action"] for row in discovery["candidates"]], ["unresolved"])
        candidate = discovery["candidates"][0]
        self.assertIn("conflicting typed inputs", candidate["evidence"]["explanation"])
        self.assertIn(initial_scope[0], candidate["evidence"]["scope_revisions"])
        response = self.post({"op": "review_rule_candidate", "candidate_id": candidate["id"], "decision": "accept"})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(WikiEventRuleAssociation.objects.get(event_id=event).inputs, original.inputs)

    def test_typed_input_rollback_preserves_values_and_requires_compatible_review(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        _, _, _, _, _, rule, _, event = self.typed_use()
        candidate = self.candidate(event, rule)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(candidate.pk), "decision": "accept", "rationale": "Preserve complete call."})
        association = WikiEventRuleAssociation.objects.get(event_id=event)
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("worlds", "0054_isolated_actor_use_queue")])
            old = executor.loader.project_state([("worlds", "0054_isolated_actor_use_queue")]).apps
            self.assertFalse(old.get_model("worlds", "WikiEventRuleAssociation").objects.get(pk=association.pk).active)
            archived = old.get_model("worlds", "WikiRuleCandidate").objects.get(pk=candidate.pk)
            self.assertEqual(archived.action, "unresolved")
            self.assertIn("compatible reader", archived.evidence["explanation"])
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        association.refresh_from_db(); candidate.refresh_from_db()
        self.assertTrue(association.active)
        self.assertEqual(association.inputs, candidate.inputs)
        self.assertEqual(candidate.action, "add")

    def test_missing_quest_and_separate_retention_evidence_wake_the_correct_lifecycle_checks(self):
        holder, issuer = self.entry("Learner", "person"), self.entry("Guild", "group")
        ability, trait = self.entry("Ward Step", "ability"), self.entry("Control", "trait")
        source, behavior = self.entry("Award ledger", "source"), self.entry("Qualification review", "behavior")
        rating = self.fact(holder, "actual_rating", "5", qualifier_id=trait)
        read = call("O02", subject=role(), field=literal("text", value="actual_rating"), qualifier=ref("trait", trait))
        acquisition = self.declaration(ability, "acquisition", call("O14", call("O03.GE", read, quantity("5", "rating_level")),
            issuer=ref("group", issuer)), {"holder": "character"})
        retention = self.declaration(ability, "retention", call("O03.GE", read, quantity("7", "rating_level")), {"holder": "character"})
        for rule in (acquisition, retention):
            self.lifecycle_scope(rule, {"holder": "performer"}, {"behavior": (behavior, "behavior")})
        event = self.apply({"op": "record_event", "name": "Qualification review", "tick": 0,
            "performer_ids": [holder], "behavior_ids": [behavior]})
        original = self.candidate(event, acquisition)
        self.assertTrue(any(reason["code"] == "QUEST_AWARD_ABSENT" for reason in original.evidence["result"]["reasons"]))
        self.assertEqual(self.candidate(event, retention).evidence["result"]["outcome"]["value"]["value"], False)
        self.apply({"op": "record_quest_award", "ability_id": ability, "holder_id": holder, "issuer_id": issuer,
            "source_id": source, "from_tick": 0})
        passed = self.candidate(event, acquisition)
        self.assertNotEqual(passed.run_id, original.run_id)
        self.assertEqual(passed.evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertTrue(any(reason["code"] == "QUEST_AWARD_ABSENT" for reason in type(original).objects.get(pk=original.pk).evidence["result"]["reasons"]))
        self.apply({"op": "correct_fact", "assertion_id": rating, "value": "7"})
        self.assertEqual(self.candidate(event, retention).evidence["result"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertFalse(WikiLearnedAbility.objects.exists())

    def test_typed_scope_rejects_wrong_unit_missing_input_and_audience_override(self):
        from copy import deepcopy
        holder, _, _, _, _, rule, scope, event = self.typed_use()
        for change in ("wrong_unit", "missing_input"):
            definition = deepcopy(scope[1])
            values = definition["expression"]["bindings"]
            if change == "wrong_unit":
                values["input_fee"] = quantity("4", "kg")
            else:
                values.pop("input_witnesses")
            response = self.post({"op": "save_definition_revision", "version": 1, "definition": definition,
                "supersedes": scope[0], "policy": "flag"})
            self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(self.browser.get(self.path + f"/events/{event}/rules", {"view_as": holder}).status_code, 400)

    def test_repeated_acquisition_audit_retains_review_fingerprint_without_changing_the_finding(self):
        holder, ability, trait = self.entry("Recipient", "person"), self.entry("Ward", "ability"), self.entry("Control", "trait")
        self.fact(holder, "actual_rating", "3", qualifier_id=trait)
        rule = self.declaration(ability, "acquisition", call("O03.GE", call("O02", subject=role(),
            field=literal("text", value="actual_rating"), qualifier=ref("trait", trait)), quantity("5", "rating_level")), {"holder": "character"})
        self.lifecycle_scope(rule, {"holder": "performer"}, {})
        event = self.apply({"op": "record_event", "name": "Acquisition review", "tick": 0, "performer_ids": [holder]})
        original = self.candidate(event, rule)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(original.pk), "decision": "reject", "rationale": "Reviewed, not excluded from objective discovery."})
        self.apply({"op": "restart_rule_discovery", "event_id": event})
        repeated = self.candidate(event, rule)
        self.assertEqual(repeated.fingerprint, original.fingerprint)
        payload = self.browser.get(self.path + f"/events/{event}/rules").json()
        self.assertEqual(payload["candidates"][0]["previous_decision"], "reject")
        self.assertEqual(payload["candidates"][0]["action"], "add")

    def test_changed_rule_inputs_require_scope_update_before_acceptance(self):
        from copy import deepcopy
        _, _, _, _, _, rule, scope, event = self.typed_use()
        original = self.candidate(event, rule)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(original.pk), "decision": "accept"})
        before = WikiEventRuleAssociation.objects.get(event_id=event)
        definition = deepcopy(rule[1])
        definition["roles"]["reading"] = "quantity:mark"
        revision = self.apply({"op": "save_definition_revision", "version": 1, "definition": definition,
            "supersedes": rule[0], "policy": "flag"})
        stale = self.candidate(event, rule)
        self.assertEqual(stale.action, "unresolved")
        self.assertIsNone(stale.evidence["result"])
        self.assertIn("current rule", stale.evidence["explanation"])
        self.assertEqual(self.post({"op": "review_rule_candidate", "candidate_id": str(stale.pk), "decision": "accept"}).status_code, 422)
        before.refresh_from_db()
        self.assertEqual((str(before.revision_id), before.inputs), (rule[0], original.inputs))
        updated = deepcopy(scope[1])
        updated["expression"]["bindings"]["input_reading"] = quantity("3", "mark")
        self.apply({"op": "save_definition_revision", "version": 1, "definition": updated, "supersedes": scope[0], "policy": "flag"})
        fixed = self.candidate(event, rule)
        self.assertEqual((fixed.action, str(fixed.rule_revision_id), fixed.inputs["reading"]), ("correct", revision, quantity("3", "mark")["value"]))

    def test_early_acquisition_and_use_keep_their_phase_and_do_not_grant_or_spend(self):
        holder, teller = self.entry("Recipient", "person"), self.entry("Attendant", "person")
        ability, trait = self.entry("Ward Step", "ability"), self.entry("Control", "trait")
        behavior, resource = self.entry("Ward Step acquisition", "behavior"), self.entry("Focus", "resource")
        rating = self.fact(holder, "actual_rating", "3", qualifier_id=trait)
        self.fact(holder, "resource_amount", "12", qualifier_id=resource)
        acquisition = self.declaration(ability, "acquisition", call("O03.GE", call("O02", subject=role(),
            field=literal("text", value="actual_rating"), qualifier=ref("trait", trait)), quantity("5", "rating_level")), {"holder": "character"})
        self.lifecycle_scope(acquisition, {"holder": "performer"}, {"behavior": (behavior, "behavior")})
        before = list(WikiAssertion.objects.order_by("pk").values_list("pk", "value"))
        event = self.apply({"op": "record_event", "name": "Acquisition attempt", "tick": 0,
            "performer_ids": [holder], "participant_ids": [teller], "behavior_ids": [behavior]})
        run = WikiDiscoveryRun.objects.filter(event_id=event).latest("source_edit")
        candidate = run.candidates.get(rule_revision__family_id=acquisition[1]["family"])
        self.assertEqual(candidate.action, "add")
        self.assertEqual(candidate.bindings, {"holder": {"id": holder, "kind": "character"}})
        self.assertEqual(candidate.evidence["scope"]["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(candidate.evidence["result"]["outcome"], {"type": "eligibility", "value": {"kind": "boolean", "value": False}})
        self.assertFalse(WikiLearnedAbility.objects.exists())
        self.assertEqual(list(WikiAssertion.objects.order_by("pk").values_list("pk", "value")), before)
        self.apply({"op": "review_rule_candidate", "candidate_id": str(candidate.pk), "decision": "accept", "rationale": "Recipient is the recorded acquisition performer."})
        self.assertEqual(WikiEventRuleAssociation.objects.get(event_id=event).bindings, candidate.bindings)
        self.apply({"op": "correct_fact", "assertion_id": rating, "value": "5"})
        self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0, "policy": "flag"})
        use = self.declaration(ability, "use", call("O16", resource=ref("resource", resource), amount=quantity("4", resource)), {"holder": "character"})
        self.lifecycle_scope(use, {"holder": "ability_actor"}, {"used_ability": (ability, "ability")})
        before = list(WikiAssertion.objects.order_by("pk").values_list("pk", "value"))
        count = WikiLearnedAbility.objects.count()
        used = self.apply({"op": "record_event", "node_kind": "action", "name": "Ward Step use", "tick": 0,
            "performer_ids": [teller], "participant_ids": [holder], "ability_use": {"ability_id": ability, "actor_id": holder}})
        checked = WikiDiscoveryRun.objects.filter(event_id=used).latest("source_edit").candidates.get(rule_revision__family_id=use[1]["family"])
        self.assertEqual(checked.bindings["holder"]["id"], holder)
        self.assertEqual(checked.evidence["result"]["outcome"]["type"], "activation_eligibility")
        self.assertEqual(checked.evidence["result"]["effects"][0]["arguments"]["after"]["decimal"], "8")
        self.assertEqual(list(WikiAssertion.objects.order_by("pk").values_list("pk", "value")), before)
        self.assertEqual(WikiLearnedAbility.objects.count(), count)
