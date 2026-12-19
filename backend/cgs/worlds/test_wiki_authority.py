"""Scoped instruments preserve raw requirements and independent issuing power."""
from copy import deepcopy
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from . import test_wiki as fixtures
from .models import WikiAssertion, WikiRuleEvaluation
from .test_wiki_expressions import call, literal, quantity


AUTHORITY_REGISTRY = "00000000-0000-4000-8000-000000000021"


def ref(kind, identity):
    return literal("ref", ref={"kind": kind, "id": str(identity)})


def text(value):
    return literal("text", value=value)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AuthorityTests(TransactionTestCase):
    def setUp(self):
        fixtures.WikiTests.setUp(self)
        # Semantic fixtures use an adapter; AuthorityPreviewTests exercises
        # the real deployment flag and role exclusion without this adapter.
        from unittest.mock import patch
        self.authority_runtime_adapter = patch("cgs.worlds.wiki_authority_runtime.require_authority_runtime", return_value=None)
        self.authority_runtime_adapter.start()
        self.addCleanup(self.authority_runtime_adapter.stop)
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article

    def definition(self, entry, purpose, expression, start=0, end=None, policy="strict", **values):
        terms = [{"kind": "lower", "tick": start, "inclusive": True}]
        if end is not None:
            terms.append({"kind": "upper", "tick": end, "inclusive": False})
        definition = {"family": str(uuid4()), "entry": entry, "purpose": purpose,
            "roles": {"subject": "person"}, "registry": AUTHORITY_REGISTRY,
            "source": [{"id": self.source, "kind": "source"}],
            "effective": {"kind": "constraints", "terms": terms}, "expression": expression, **values}
        revision = self.apply({"op": "save_definition_revision", "version": 1,
            "supersedes": None, "definition": definition, "policy": policy})
        return revision, definition

    def corpus(self, *, waiver_effective=None, purpose="compliance"):
        self.source = self.entry("Public charter", "source")
        self.government = self.entry("Regional authority", "group")
        self.bank = self.entry("Local bank", "group")
        self.site = self.entry("North gate")
        self.holder = self.entry("Mira", "person")
        self.a, self.b = self.entry("A", "trait"), self.entry("B", "trait")
        self.fact(self.holder, "actual_rating", "0", qualifier_id=self.a)
        self.fact(self.holder, "actual_rating", "5", qualifier_id=self.b)
        def threshold(trait, minimum):
            return call("O14.requirement", call("O03.GE", call("O02", subject={"kind": "role", "name": "subject"},
                field=text("actual_rating"), qualifier=ref("trait", trait)), quantity(minimum, "rating_level")),
                when_waived=literal("boolean", value=True))
        self.a_clause, self.b_clause = threshold(self.a, "5"), threshold(self.b, "10")
        self.rule, self.rule_definition = self.definition(self.site, purpose, call("O14.governed",
            call("O04", self.a_clause, self.b_clause), issuer=ref("group", self.government),
            jurisdiction=ref("place", self.site), operation=text("entry")), result_domain=purpose)
        target = {"target": ref("definition_revision", self.rule), "clause": ref("clause", self.b_clause["clause"]),
            "jurisdiction": ref("place", self.site), "operation": text("entry")}
        law = self.entry("Bank issuing power", "source")
        self.power, self.power_definition = self.definition(law, "instrument", call("O14.root", literal("boolean", value=True),
            issuer=ref("group", self.government), recipient=ref("group", self.bank), permission=text("waive"),
            issued_at=quantity("0", "tick"), **target), end=30, result_domain="issuing_authority")
        waiver = self.entry("Mira's B waiver", "source")
        self.waiver, self.waiver_definition = self.definition(waiver, "instrument", call("O14.waiver",
            call("O03.EQ", {"kind": "role", "name": "subject"}, ref("person", self.holder)),
            issuer=ref("group", self.bank), authority=ref("definition_family", self.power_definition["family"]),
            issued_at=quantity("5", "tick"), chain_policy=text("continuing"), **target), start=5, end=20,
            result_domain="waiver", **({"effective": waiver_effective} if waiver_effective else {}))

    def test_first_b_only_waiver_preserves_a_failure_and_rechecks_without_rewriting_history(self):
        self.corpus()
        identity = self.apply({"op": "record_rule_evaluation", "revision_id": self.rule,
            "subject_id": self.holder, "tick": 7, "policy": "flag"})
        original = WikiRuleEvaluation.objects.get(pk=identity)
        artifact = deepcopy((original.result, original.snapshots))
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": False})
        waived = [row for row in original.result["reasons"] if row["code"] == "CLAUSE_WAIVED"]
        self.assertEqual([row["clause"] for row in waived], [self.b_clause["clause"]])
        self.assertIn({"id": self.waiver, "kind": "definition_revision"}, waived[0]["evidence"])
        fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=self.a)
        self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "5", "citation_id": self.source})
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertNotEqual(current.pk, original.pk)
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=self.b).value, "5")
        original.refresh_from_db()
        self.assertEqual((original.result, original.snapshots), artifact)
        reopened = self.article(self.holder, at=7)
        self.assertIn(str(current.pk), str(reopened))

    def correct_a(self):
        fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=self.a)
        self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "5", "citation_id": self.source})

    def check(self, tick=7, holder=None):
        from .wiki_rule_wire import rule_validator
        identity = self.apply({"op": "record_rule_evaluation", "revision_id": self.rule,
            "subject_id": holder or self.holder, "tick": tick, "policy": "flag"})
        record = WikiRuleEvaluation.objects.get(pk=identity)
        self.assertTrue(rule_validator("Result").is_valid(record.result),
            [(list(error.absolute_path), error.message) for error in rule_validator("Result").iter_errors(record.result)])
        return record

    def amend(self, revision, definition):
        return self.apply({"op": "save_definition_revision", "version": 1, "supersedes": revision,
            "definition": definition, "policy": "flag"})

    def revoke_power(self, start=6):
        definition = deepcopy(self.power_definition)
        definition["effective"]["terms"][0]["tick"] = start
        definition["expression"]["args"] = [literal("boolean", value=False)]
        return self.amend(self.power, definition)

    def test_continuing_authority_revocation_rechecks_and_preserves_the_original_waiver(self):
        self.corpus()
        self.correct_a()
        original = self.check()
        artifact = deepcopy(original.result)
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.revoke_power()
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertIn("INSTRUMENT_UNAUTHORIZED", [row["code"] for row in current.result["reasons"]])
        original.refresh_from_db()
        self.assertEqual(original.result, artifact)

    def test_permission_decision_rechecks_authority_separately_from_possible_occurrence(self):
        from .models import WikiEvent
        from .wiki_rule_eligibility import RATING_REGISTRY_V1

        self.corpus(purpose="decision")
        self.correct_a()
        permitted = self.check()
        self.assertEqual(permitted.result["outcome"], {"type": "decision", "value": {"kind": "boolean", "value": True}})
        self.assertIn("CLAUSE_WAIVED", [row["code"] for row in permitted.result["reasons"]])
        self.revoke_power()
        forbidden = WikiRuleEvaluation.objects.filter(check_id=permitted.check_id).latest("source_edit")
        self.assertEqual(forbidden.result["outcome"], {"type": "decision", "value": {"kind": "boolean", "value": False}})
        self.assertIn("INSTRUMENT_UNAUTHORIZED", [row["code"] for row in forbidden.result["reasons"]])
        possible, unused = self.definition(self.site, "feasibility",
            call("O03.GE", call("O02", subject={"kind": "role", "name": "subject"}, field=text("actual_rating"),
                qualifier=ref("trait", self.a)), quantity("5", "rating_level")), policy="flag",
            registry=RATING_REGISTRY_V1, result_domain="feasibility")
        observed = self.apply({"op": "record_rule_evaluation", "revision_id": possible,
            "subject_id": self.holder, "tick": 7, "policy": "strict"})
        self.assertEqual(WikiRuleEvaluation.objects.get(pk=observed).result["outcome"],
            {"type": "feasibility", "value": {"kind": "boolean", "value": True}})
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world).exists())
        occurrence = self.apply({"op": "record_event", "name": "Unwitnessed gate crossing", "tick": 7,
            "performer_ids": [self.holder], "place_ids": [self.site]})
        self.assertEqual(list(WikiEvent.objects.filter(wiki_id=self.world).values_list("pk", flat=True)),
            [WikiEvent.objects.get(pk=occurrence).pk])
        self.assertEqual(self.browser.get(self.path + "/evaluations/" + str(permitted.pk)).json()
            ["evaluation"]["result"]["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_explicit_issuance_only_policy_preserves_valid_award_after_power_revocation(self):
        self.corpus()
        definition = deepcopy(self.waiver_definition)
        definition["expression"]["bindings"]["chain_policy"] = text("issuance")
        self.amend(self.waiver, definition)
        self.correct_a()
        original = self.check()
        self.revoke_power()
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertNotIn("INSTRUMENT_UNAUTHORIZED", [row["code"] for row in current.result["reasons"]])

    def test_missing_issuing_scope_evidence_is_unknown_and_new_evidence_wakes_it(self):
        self.corpus()
        definition = deepcopy(self.power_definition)
        definition["expression"]["args"] = [call("O03.EQ", call("O02", subject=ref("group", self.bank),
            field=text("status")), text("Authorized"))]
        self.amend(self.power, definition)
        self.correct_a()
        original = self.check()
        self.assertEqual(original.result["outcome"]["value"]["kind"], "unknown")
        self.fact(self.bank, "status", "Authorized")
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        original.refresh_from_db()
        self.assertEqual(original.result["outcome"]["value"]["kind"], "unknown")

    def test_beneficiary_scope_and_half_open_expiry_do_not_waive_the_other_question(self):
        self.corpus()
        self.correct_a()
        other = self.entry("Tarin", "person")
        self.fact(other, "actual_rating", "5", qualifier_id=self.a)
        self.fact(other, "actual_rating", "5", qualifier_id=self.b)
        for record in (self.check(holder=other), self.check(tick=20)):
            self.assertEqual(record.result["outcome"]["value"], {"kind": "boolean", "value": False})
            self.assertNotIn("CLAUSE_WAIVED", [row["code"] for row in record.result["reasons"]])
            from .wiki_authority import replay_authority_question
            with CaptureQueriesContext(connection) as queries:
                replayed, unused = replay_authority_question(deepcopy(record.snapshots[0]))
            self.assertEqual(len(queries), 0)
            self.assertEqual(replayed, record.result)

    def test_captured_authority_replays_exactly_after_canonical_inputs_change_without_sql(self):
        from .wiki_authority import replay_authority_question
        from .wiki_rule_wire import rule_validator
        self.corpus()
        self.correct_a()
        original = self.check()
        self.assertTrue(rule_validator("Result").is_valid(original.result),
            [(list(error.absolute_path), error.message) for error in rule_validator("Result").iter_errors(original.result)])
        self.revoke_power()
        with CaptureQueriesContext(connection) as queries:
            replayed, dependencies = replay_authority_question(deepcopy(original.snapshots[0]))
        self.assertEqual(len(queries), 0)
        self.assertEqual(replayed, original.result)
        self.assertEqual(dependencies, original.dependencies)
        self.assertEqual(len({row["id"] for row in replayed["reasons"]}), len(replayed["reasons"]))

    def delegation(self, office, authority=None):
        return call("O14.delegation", literal("boolean", value=True),
            issuer=ref("group", self.bank), recipient=ref("group", office), permission=text("waive"),
            can_delegate=literal("boolean", value=False), authority=ref("definition_family", authority or self.power_definition["family"]),
            issued_at=quantity("4", "tick"), chain_policy=text("continuing"),
            target=ref("definition_revision", self.rule), clause=ref("clause", self.b_clause["clause"]),
            jurisdiction=ref("place", self.site), operation=text("entry"))

    def test_delegated_issuer_requires_independent_power_and_continuing_chain(self):
        self.corpus()
        office = self.entry("Permit office", "group")
        definition = deepcopy(self.power_definition)
        definition["expression"]["bindings"]["can_delegate"] = literal("boolean", value=True)
        self.power = self.amend(self.power, definition)
        self.power_definition = definition
        law = self.entry("Permit office delegation", "source")
        delegated, delegate_definition = self.definition(law, "instrument", self.delegation(office),
            start=4, end=20, result_domain="issuing_authority")
        waiver = deepcopy(self.waiver_definition)
        waiver["expression"]["bindings"].update(issuer=ref("group", office),
            authority=ref("definition_family", delegate_definition["family"]))
        self.amend(self.waiver, waiver)
        self.correct_a()
        original = self.check()
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn(delegated, original.result["revisions"])
        self.revoke_power()
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})

    def test_self_ratifying_amendment_cannot_displace_prior_power_or_authorize_the_office(self):
        self.corpus()
        self.correct_a()
        original = self.check()
        office = self.entry("Unauthorized permit office", "group")
        candidate = deepcopy(self.power_definition)
        candidate["effective"]["terms"][0]["tick"] = 4
        candidate["expression"] = self.delegation(office)
        candidate["expression"]["clause"] = self.power_definition["expression"]["clause"]
        proposed = self.amend(self.power, candidate)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn("AUTHORITY_ADOPTION_REJECTED", [row["code"] for row in current.result["reasons"]])
        other = self.entry("Tarin", "person")
        self.fact(other, "actual_rating", "5", qualifier_id=self.a)
        self.fact(other, "actual_rating", "5", qualifier_id=self.b)
        waiver = deepcopy(self.waiver_definition)
        waiver["family"] = str(uuid4())
        waiver["entry"] = self.entry("Tarin office waiver", "source")
        waiver["expression"]["clause"] = str(uuid4())
        waiver["expression"]["args"][0]["args"][1] = ref("person", other)
        waiver["expression"]["bindings"]["issuer"] = ref("group", office)
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": waiver, "policy": "flag"})
        denied = self.check(holder=other)
        self.assertEqual(denied.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertIn(proposed, current.result["revisions"])

    def test_changed_clause_meaning_requires_explicit_instrument_revalidation(self):
        self.corpus()
        self.correct_a()
        original = self.check()
        changed = deepcopy(self.rule_definition)
        changed["expression"]["args"][0]["args"][1]["args"][0]["args"][1] = quantity("20", "rating_level")
        revision = self.amend(self.rule, changed)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"]["kind"], "unknown")
        self.assertIn("INSTRUMENT_TARGET_REVIEW_REQUIRED", [row["code"] for row in current.result["reasons"]])
        for before, definition in ((self.power, self.power_definition), (self.waiver, self.waiver_definition)):
            reviewed = deepcopy(definition)
            reviewed["expression"]["bindings"]["target"] = ref("definition_revision", revision)
            self.amend(before, reviewed)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        original.refresh_from_db()
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_instrument_from_another_jurisdiction_cannot_waive_this_requirement(self):
        self.corpus()
        self.correct_a()
        elsewhere = self.entry("South gate")
        changed = deepcopy(self.waiver_definition)
        changed["expression"]["bindings"]["jurisdiction"] = ref("place", elsewhere)
        self.amend(self.waiver, changed)
        record = self.check()
        self.assertEqual(record.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertIn("INSTRUMENT_SCOPE_MISMATCH", [row["code"] for row in record.result["reasons"]])

    def test_preview_cannot_substitute_another_bound_subject_for_its_named_question(self):
        from .wiki_rule_preview import preview_rating_candidate
        from unittest.mock import patch
        self.corpus()
        other = self.entry("Tarin", "person")
        request = {"kind": "preview", "version": 1, "purpose": "compliance", "overlay": [],
            "subject": {"id": self.holder, "kind": "person"}, "bindings": {"subject": {"id": other, "kind": "person"}},
            "definition": {"kind": "candidate", "definition": self.rule_definition},
            "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 7}]}}}
        with patch("cgs.worlds.wiki_authority.authority_result", side_effect=AssertionError("Do not evaluate another subject")):
            result = preview_rating_candidate(self.world, self.owner.pk, request)
        self.assertEqual(result["computation"], "unsupported")
        self.assertEqual(result["reasons"][0]["code"], "UNSUPPORTED_PREVIEW_BINDING")

    def withdraw_waiver(self, target, definition):
        metadata = {"target": ref("definition_revision", target), "clause": ref("clause", definition["expression"]["clause"]),
            "jurisdiction": ref("place", self.site), "operation": text("entry")}
        law = self.entry("Withdrawal issuing power", "source")
        unused, authority = self.definition(law, "instrument", call("O14.root", literal("boolean", value=True),
            issuer=ref("group", self.government), recipient=ref("group", self.government), permission=text("waive"),
            issued_at=quantity("0", "tick"), **metadata), end=30, result_domain="issuing_authority")
        record = self.entry("Explicit waiver withdrawal", "source")
        return self.definition(record, "instrument", call("O14.waiver", literal("boolean", value=True),
            issuer=ref("group", self.government), authority=ref("definition_family", authority["family"]),
            issued_at=quantity("6", "tick"), chain_policy=text("continuing"), **metadata),
            start=6, end=20, result_domain="waiver", policy="flag")

    def test_withdrawing_a_waiver_restores_requirement_and_a_further_withdrawal_restores_the_waiver(self):
        self.corpus()
        self.correct_a()
        original = self.check()
        withdrawal, definition = self.withdraw_waiver(self.waiver, self.waiver_definition)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.withdraw_waiver(withdrawal, definition)
        final = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(final.result["outcome"]["value"], {"kind": "boolean", "value": True})
        original.refresh_from_db()
        current.refresh_from_db()
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        from .wiki_authority import replay_authority_question
        import json
        for record in (original, current, final):
            audit = {}
            with CaptureQueriesContext(connection) as queries:
                replayed, dependencies = replay_authority_question(deepcopy(record.snapshots[0]), audit=audit)
            self.assertEqual(len(queries), 0)
            self.assertEqual(replayed, record.result)
            self.assertEqual(dependencies, record.dependencies)
            self.assertEqual(json.dumps(audit, sort_keys=True), json.dumps(record.snapshots[0]["precedence"], sort_keys=True))

    def test_changed_citation_appends_captured_evidence_while_an_unrelated_law_does_not(self):
        from .wiki_authority import replay_authority_question
        self.corpus()
        self.correct_a()
        original = self.check()
        elsewhere = self.entry("Separate jurisdiction")
        condition = call("O14.requirement", literal("boolean", value=False), when_waived=literal("boolean", value=True))
        other_rule, unused = self.definition(elsewhere, "compliance", call("O14.governed", condition,
            issuer=ref("group", self.government), jurisdiction=ref("place", elsewhere), operation=text("entry")),
            result_domain="compliance")
        law = self.entry("Unrelated issuing law", "source")
        self.definition(law, "instrument", call("O14.root", literal("boolean", value=True),
            issuer=ref("group", self.government), recipient=ref("group", self.bank), permission=text("waive"),
            issued_at=quantity("0", "tick"), target=ref("definition_revision", other_rule),
            clause=ref("clause", condition["clause"]), jurisdiction=ref("place", elsewhere), operation=text("entry")),
            end=30, result_domain="issuing_authority")
        unchanged = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(unchanged.pk, original.pk)
        source = self.entry("Corrected rating testimony", "source")
        fact = WikiAssertion.objects.get(entry_id=self.holder, field="actual_rating", qualifier_id=self.b)
        self.apply({"op": "correct_fact", "assertion_id": str(fact.pk), "value": "5", "citation_id": source})
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertNotEqual(current.pk, original.pk)
        self.assertEqual(current.result["outcome"], original.result["outcome"])
        evidence = [item for row in current.snapshots[0]["reads"] for item in row["evidence"] if item["id"] == str(fact.pk)]
        self.assertEqual(evidence[0]["citation_id"], source)
        with CaptureQueriesContext(connection) as queries:
            replayed, unused = replay_authority_question(deepcopy(original.snapshots[0]))
        self.assertEqual(len(queries), 0)
        self.assertEqual(replayed, original.result)

    def test_conflicting_replacements_require_authorized_priority_and_withdrawal_restores_conflict(self):
        self.corpus()
        self.correct_a()
        expired = deepcopy(self.waiver_definition)
        expired["effective"]["terms"][0]["tick"] = 6
        expired["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(self.waiver, expired)
        metadata = {"target": ref("definition_revision", self.rule), "clause": ref("clause", self.b_clause["clause"]),
            "jurisdiction": ref("place", self.site), "operation": text("entry")}
        law = self.entry("Replacement issuing power", "source")
        unused, authority = self.definition(law, "instrument", call("O14.root", literal("boolean", value=True),
            issuer=ref("group", self.government), recipient=ref("group", self.bank), permission=text("replace"),
            issued_at=quantity("0", "tick"), **metadata), end=30, result_domain="issuing_authority")
        replacements = []
        for name, value in (("Permissive replacement", True), ("Restrictive replacement", False)):
            entry = self.entry(name, "source")
            replacements.append(self.definition(entry, "instrument", call("O14.replacement",
                literal("boolean", value=True), literal("boolean", value=value), issuer=ref("group", self.bank),
                authority=ref("definition_family", authority["family"]), issued_at=quantity("5", "tick"),
                chain_policy=text("continuing"), **metadata), start=5, end=20, result_domain="replacement", policy="flag"))
        conflict = self.check()
        self.assertEqual(conflict.result["outcome"]["value"]["kind"], "unknown")
        self.assertIn("AUTHORITY_REPLACEMENT_CONFLICT", [row["code"] for row in conflict.result["reasons"]])
        preferred, first = replacements[0]
        displaced, second = replacements[1]
        target = {**metadata, "target": ref("definition_revision", displaced),
            "clause": ref("clause", second["expression"]["clause"])}
        law = self.entry("Replacement priority power", "source")
        unused, power = self.definition(law, "instrument", call("O14.root", literal("boolean", value=True),
            issuer=ref("group", self.government), recipient=ref("group", self.government), permission=text("priority"),
            issued_at=quantity("0", "tick"), **target), end=30, result_domain="issuing_authority")
        entry = self.entry("Prefer permissive replacement", "source")
        priority, definition = self.definition(entry, "instrument", call("O14.priority", literal("boolean", value=True),
            issuer=ref("group", self.government), authority=ref("definition_family", power["family"]),
            preferred=ref("definition_revision", preferred), preferred_clause=ref("clause", first["expression"]["clause"]),
            issued_at=quantity("6", "tick"), chain_policy=text("continuing"), **target),
            start=6, end=20, result_domain="priority")
        accepted = WikiRuleEvaluation.objects.filter(check_id=conflict.check_id).latest("source_edit")
        self.assertEqual(accepted.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.withdraw_waiver(priority, definition)
        current = WikiRuleEvaluation.objects.filter(check_id=conflict.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"]["kind"], "unknown")
        self.assertIn("AUTHORITY_REPLACEMENT_CONFLICT", [row["code"] for row in current.result["reasons"]])
        from .wiki_authority import replay_authority_question
        for record in (conflict, accepted, current):
            with CaptureQueriesContext(connection) as queries:
                replayed, unused = replay_authority_question(deepcopy(record.snapshots[0]))
            self.assertEqual(len(queries), 0)
            self.assertEqual(replayed, record.result)

    def direct_priority_fixture(self):
        self.corpus()
        self.correct_a()
        expired = deepcopy(self.waiver_definition)
        expired["effective"]["terms"][0]["tick"] = 6
        expired["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(self.waiver, expired)
        question = deepcopy(self.rule_definition)
        for node in question["expression"]["args"][0]["args"]:
            node["bindings"]["when_displaced"] = literal("boolean", value=True)
        self.rule = self.amend(self.rule, question)
        self.rule_definition = question

    def prefer_requirement(self, preferred, displaced, scope=None):
        target = {"target": ref("definition_revision", self.rule), "clause": ref("clause", displaced),
            "jurisdiction": ref("place", self.site), "operation": text("entry")}
        law = self.entry("Declared requirement priority power", "source")
        unused, authority = self.definition(law, "instrument", call("O14.root", literal("boolean", value=True),
            issuer=ref("group", self.government), recipient=ref("group", self.government), permission=text("priority"),
            issued_at=quantity("0", "tick"), **target), end=30, result_domain="issuing_authority")
        entry = self.entry("Declared requirement priority", "source")
        return self.definition(entry, "instrument", call("O14.priority", scope or literal("boolean", value=True),
            issuer=ref("group", self.government), authority=ref("definition_family", authority["family"]),
            preferred=ref("definition_revision", self.rule), preferred_clause=ref("clause", preferred),
            issued_at=quantity("6", "tick"), chain_policy=text("continuing"), **target),
            start=6, end=20, result_domain="priority", policy="flag")

    def test_direct_priority_needs_the_preferred_clause_to_remain_effective(self):
        self.direct_priority_fixture()
        original = self.check()
        self.prefer_requirement(self.a_clause["clause"], self.b_clause["clause"])
        passing = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(passing.result["outcome"]["value"], {"kind": "boolean", "value": True})
        metadata = {"target": ref("definition_revision", self.rule), "clause": ref("clause", self.a_clause["clause"]),
            "jurisdiction": ref("place", self.site), "operation": text("entry")}
        entry = self.entry("A waiver power", "source")
        unused, authority = self.definition(entry, "instrument", call("O14.root", literal("boolean", value=True),
            issuer=ref("group", self.government), recipient=ref("group", self.government), permission=text("waive"),
            issued_at=quantity("0", "tick"), **metadata), end=30, result_domain="issuing_authority")
        entry = self.entry("Explicit A waiver", "source")
        self.definition(entry, "instrument", call("O14.waiver", literal("boolean", value=True),
            issuer=ref("group", self.government), authority=ref("definition_family", authority["family"]),
            issued_at=quantity("6", "tick"), chain_policy=text("continuing"), **metadata),
            start=6, end=20, result_domain="waiver", policy="flag")
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertIn("PRIORITY_PREFERRED_INACTIVE", [row["code"] for row in current.result["reasons"]])

    def test_priority_cycle_is_explicit_and_an_independent_failed_clause_stays_failed(self):
        self.direct_priority_fixture()
        self.prefer_requirement(self.a_clause["clause"], self.b_clause["clause"])
        original = self.check()
        first = [row["id"] for row in original.result["reasons"] if row["code"] == "PRIORITY_APPLIES"]
        self.prefer_requirement(self.b_clause["clause"], self.a_clause["clause"])
        conflict = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(conflict.result["outcome"]["value"]["kind"], "unknown")
        cycle = [row for row in conflict.result["reasons"] if row["code"] == "AUTHORITY_PRECEDENCE_CYCLE"]
        self.assertEqual(len(cycle), 1)
        self.assertGreaterEqual(len(cycle[0]["evidence"]), 3)
        question = deepcopy(self.rule_definition)
        question["expression"]["args"][0]["args"].append(call("O14.requirement", literal("boolean", value=False),
            when_waived=literal("boolean", value=True)))
        self.amend(self.rule, question)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertIn("AUTHORITY_PRECEDENCE_CYCLE", [row["code"] for row in current.result["reasons"]])
        self.assertTrue(first)

    def test_missing_priority_scope_is_a_conditional_cycle_until_explicit_evidence_arrives(self):
        self.direct_priority_fixture()
        self.prefer_requirement(self.a_clause["clause"], self.b_clause["clause"])
        original = self.check()
        ledger = self.entry("Priority commencement register", "source")
        scope = call("O03.EQ", call("O02", subject=ref("source", ledger), field=text("status")), text("Active"))
        self.prefer_requirement(self.b_clause["clause"], self.a_clause["clause"], scope)
        conditional = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(conditional.result["outcome"]["value"]["kind"], "unknown")
        self.assertIn("CONDITIONAL_PRECEDENCE_CYCLE", [row["code"] for row in conditional.result["reasons"]])
        self.fact(ledger, "status", "Inactive")
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertNotIn("CONDITIONAL_PRECEDENCE_CYCLE", [row["code"] for row in current.result["reasons"]])

    def arithmetic_question(self, denominator):
        self.corpus()
        expression = call("O03.GE", call("O12", call("O02", subject={"kind": "role", "name": "subject"},
            field=text("actual_rating"), qualifier=ref("trait", self.b)), quantity(denominator, "scalar")), quantity("1", "rating_level"))
        question = deepcopy(self.rule_definition)
        question["family"] = str(uuid4())
        question["expression"]["args"] = [expression]
        self.rule = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": question, "policy": "strict"})

    def test_unsupported_arithmetic_reopens_as_unsupported_without_becoming_a_known_result(self):
        from .wiki_authority import replay_authority_question
        self.arithmetic_question("3")
        record = self.check()
        self.assertEqual(record.result["computation"], "unsupported")
        self.assertIsNone(record.result["outcome"])
        self.assertEqual(record.result["effects"], [])
        with CaptureQueriesContext(connection) as queries:
            replayed, dependencies = replay_authority_question(deepcopy(record.snapshots[0]))
        self.assertEqual(len(queries), 0)
        self.assertEqual(replayed, record.result)
        self.assertEqual(dependencies, record.dependencies)

    def test_invalid_divisor_rejects_the_evaluation_without_partial_canon(self):
        from .models import WikiWorld
        self.arithmetic_question("0")
        before = WikiRuleEvaluation.objects.count()
        response = self.post({"op": "record_rule_evaluation", "revision_id": self.rule,
            "subject_id": self.holder, "tick": 7, "policy": "flag"})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(response.json()["code"], "AUTHORITY_CALCULATION_FAILED")
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
        self.assertEqual(WikiRuleEvaluation.objects.count(), before)

    def test_shared_ceremony_controls_issuance_and_use_and_old_capture_replays(self):
        from .test_wiki_temporal_authoring import TemporalAuthoringTests
        from .wiki_temporal_runtime import retire_runtime_logins
        from .wiki_authority import replay_authority_question
        self.corpus()
        self.correct_a()
        definition = deepcopy(self.power_definition)
        definition["expression"]["args"] = [call("O03.EQ", call("O02", subject=ref("group", self.bank),
            field=text("status")), text("Authorized"))]
        self.amend(self.power, definition)
        closed = self.fact(self.bank, "status", "Unauthorized")
        ceremony = self.apply({"op": "record_event", "name": "Issuing ceremony", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 6})
        with TemporalAuthoringTests.runtime(self) as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            basis = {"basis": "world_authored_canon", "source_id": self.source}
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": ceremony,
                "entry_id": self.bank, "field": "status", "value": "Authorized", "declaration": "value",
                "persistence": "standing", "end_assertion_id": closed, "end_relation": "same_boundary"})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": self.bank, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
                "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 10}})
            original = self.check()
            self.assertEqual(original.result["computation"], "complete")
            self.assertEqual(original.result["outcome"]["value"]["kind"], "unknown")
            self.assertEqual({row["value"]["value"]["value"] for row in original.snapshots[0]["regions"]}, {False, True})
            self.apply({"op": "edit_event", "event_id": ceremony, "name": "Issuing ceremony", "date_precision": "exact", "tick": 4})
            current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
            self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
            self.apply({"op": "edit_event", "event_id": ceremony, "name": "Issuing ceremony", "date_precision": "exact", "tick": 6})
            current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
            self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
            original.refresh_from_db()
            with CaptureQueriesContext(connection) as queries:
                result, dependencies = replay_authority_question(deepcopy(original.snapshots[0]))
            self.assertEqual(len(queries), 0)
            self.assertEqual((result, dependencies), (original.result, original.dependencies))

            from .wiki_temporal_regions import RegionProgress
            from .wiki_work_budget import WorkBudgetExceeded
            from .wiki_authority import _compute_authority_question
            from unittest.mock import patch
            saved = {}
            def checkpoint(state):
                saved.clear()
                saved.update(deepcopy(state))
                if len(state["complete"]) == 1:
                    raise WorkBudgetExceeded("nodes")
            with CaptureQueriesContext(connection) as queries:
                with self.assertRaises(WorkBudgetExceeded):
                    replay_authority_question(deepcopy(original.snapshots[0]), progress=RegionProgress(save=checkpoint))
                self.assertEqual(len(saved["complete"]), 1)
                self.assertTrue(saved["pending"])
                with patch("cgs.worlds.wiki_authority._compute_authority_question", wraps=_compute_authority_question) as compute:
                    resumed = replay_authority_question(deepcopy(original.snapshots[0]), progress=RegionProgress(saved))
                self.assertEqual(compute.call_count, 1)
            self.assertEqual(len(queries), 0)
            self.assertEqual(resumed, (original.result, original.dependencies))

    def test_bounded_deposit_crosses_expiry_without_choosing_a_date(self):
        from .wiki_authority import replay_authority_question
        self.corpus()
        self.correct_a()
        deposit = self.apply({"op": "record_event", "name": "Deposit", "date_precision": "bounded",
            "tick": None, "start_tick": 19, "end_tick": 21})
        definition = deepcopy(self.rule_definition)
        definition["expression"]["bindings"]["occurrence"] = ref("occurrence", deposit)
        self.rule = self.amend(self.rule, definition)
        identity = self.apply({"op": "record_rule_evaluation", "revision_id": self.rule,
            "subject_id": self.holder, "occurrence_id": deposit, "policy": "flag"})
        original = WikiRuleEvaluation.objects.get(pk=identity)
        self.assertEqual(original.result["computation"], "complete")
        self.assertEqual(original.result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual({row["value"]["value"]["value"] for row in original.snapshots[0]["regions"]}, {False, True})
        for tick, expected in ((19, True), (20, False)):
            self.apply({"op": "edit_event", "event_id": deposit, "name": "Deposit", "date_precision": "exact", "tick": tick})
            current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
            self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": expected})
            self.assertEqual(current.occurrence_id, original.occurrence_id)
        original.refresh_from_db()
        with CaptureQueriesContext(connection) as queries:
            result, dependencies = replay_authority_question(deepcopy(original.snapshots[0]))
        self.assertEqual(len(queries), 0)
        self.assertEqual((result, dependencies), (original.result, original.dependencies))

    def test_issuance_at_the_authorizing_ceremony_shares_its_identity(self):
        from .test_wiki_temporal_authoring import TemporalAuthoringTests
        from .wiki_temporal_runtime import retire_runtime_logins
        from .wiki_authority import replay_authority_question
        self.corpus()
        self.correct_a()
        ceremony = self.apply({"op": "record_event", "name": "Issuing ceremony", "date_precision": "bounded",
            "tick": None, "start_tick": 4, "end_tick": 6})
        definition = deepcopy(self.power_definition)
        definition["expression"]["args"] = [call("O03.EQ", call("O02", subject=ref("group", self.bank),
            field=text("status")), text("Authorized"))]
        self.amend(self.power, definition)
        waiver = deepcopy(self.waiver_definition)
        waiver["expression"]["bindings"]["issued_at"] = ref("occurrence", ceremony)
        self.amend(self.waiver, waiver)
        closed = self.fact(self.bank, "status", "Unauthorized")
        with TemporalAuthoringTests.runtime(self) as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            basis = {"basis": "world_authored_canon", "source_id": self.source}
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": ceremony,
                "entry_id": self.bank, "field": "status", "value": "Authorized", "declaration": "value",
                "persistence": "standing", "end_assertion_id": closed, "end_relation": "same_boundary"})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": self.bank, "field": "status",
                "selection": "slot", "scope": "all_producers", "initial_state_complete": True,
                "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 10}})
            record = self.check()
            self.assertEqual(record.result["outcome"]["value"], {"kind": "boolean", "value": True})
            self.assertTrue(all(row["value"]["value"]["value"] for row in record.snapshots[0]["regions"]))
            with CaptureQueriesContext(connection) as queries:
                result, dependencies = replay_authority_question(deepcopy(record.snapshots[0]))
            self.assertEqual(len(queries), 0)
            self.assertEqual((result, dependencies), (record.result, record.dependencies))

    def test_occurrence_backed_expiry_uses_strict_before_and_rechecks_correction(self):
        from .wiki_authority import replay_authority_question
        expiry = self.apply({"op": "record_event", "name": "Waiver expiry", "date_precision": "bounded",
            "tick": None, "start_tick": 18, "end_tick": 20})
        self.corpus(waiver_effective={"kind": "constraints", "terms": [
            {"kind": "lower", "tick": 5, "inclusive": True},
            {"kind": "relative", "event": expiry, "order": "before"}]})
        self.correct_a()
        original = self.check(tick=19)
        self.assertEqual(original.result["outcome"]["value"]["kind"], "unknown")
        self.assertEqual({row["value"]["value"]["value"] for row in original.snapshots[0]["regions"]}, {False, True})
        for tick, expected in ((20, True), (19, False), (18, False)):
            self.apply({"op": "edit_event", "event_id": expiry, "name": "Waiver expiry", "date_precision": "exact", "tick": tick})
            current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
            self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": expected})
        original.refresh_from_db()
        with CaptureQueriesContext(connection) as queries:
            result, dependencies = replay_authority_question(deepcopy(original.snapshots[0]))
        self.assertEqual(len(queries), 0)
        self.assertEqual((result, dependencies), (original.result, original.dependencies))

    def test_recorded_expiry_correction_rechecks_history_without_overriding_a_later_amendment(self):
        from .wiki_authority import replay_authority_question
        self.corpus()
        self.correct_a()
        original = self.check(tick=19)
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": True})
        later = deepcopy(self.waiver_definition)
        later["effective"]["terms"] = [{"kind": "lower", "tick": 21, "inclusive": True},
            {"kind": "upper", "tick": 25, "inclusive": False}]
        later["format_version"] = 3
        later["revision_intent"] = {"kind": "amendment"}
        later_revision = self.amend(self.waiver, later)
        after_amendment = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(after_amendment.result["outcome"]["value"], {"kind": "boolean", "value": True})
        future = self.check(tick=22)
        self.assertEqual(future.result["outcome"]["value"], {"kind": "boolean", "value": True})
        corrected = deepcopy(self.waiver_definition)
        corrected["effective"]["terms"][1]["tick"] = 18
        corrected["format_version"] = 3
        corrected["revision_intent"] = {"kind": "correction", "corrects": self.waiver}
        self.amend(later_revision, corrected)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        current_future = WikiRuleEvaluation.objects.filter(check_id=future.check_id).latest("source_edit")
        self.assertEqual(current_future.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertIn("RECORDED_CORRECTION_APPLIED", [row["code"] for row in current.result["reasons"]])
        original.refresh_from_db()
        for record in (original, current, current_future):
            with CaptureQueriesContext(connection) as queries:
                result, dependencies = replay_authority_question(deepcopy(record.snapshots[0]))
            self.assertEqual(len(queries), 0)
            self.assertEqual((result, dependencies), (record.result, record.dependencies))

    def test_candidate_preview_uses_the_candidate_predicate_and_preserves_the_saved_question(self):
        from .wiki_rule_preview import preview_rating_candidate
        from .models import MutationReceipt, WikiWorld
        self.corpus()
        self.correct_a()
        candidate = deepcopy(self.rule_definition)
        candidate["expression"]["args"] = [literal("boolean", value=False)]
        request = {"kind": "preview", "version": 1, "purpose": "compliance", "overlay": [],
            "subject": {"id": self.holder, "kind": "person"}, "bindings": {"subject": {"id": self.holder, "kind": "person"}},
            "definition": {"kind": "candidate", "definition": candidate},
            "frame": {"world": self.world, "branch": self.world, "source_edit": self.edit,
                "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 7}]}}}
        before = WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()
        result = preview_rating_candidate(self.world, self.owner.pk, request)
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()), before)
        self.assertEqual(self.check().result["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_correction_requires_current_same_family_record_and_retains_explicit_intent(self):
        from .models import WikiWorld
        self.corpus()
        corrected = deepcopy(self.waiver_definition)
        corrected.update(format_version=3, revision_intent={"kind": "correction", "corrects": self.power})
        before = WikiWorld.objects.get(pk=self.world).edit_counter
        response = self.post({"op": "save_definition_revision", "version": 1, "supersedes": self.waiver,
            "definition": corrected, "policy": "flag"})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        corrected["revision_intent"]["corrects"] = self.waiver
        current = self.amend(self.waiver, corrected)
        response = self.post({"op": "save_definition_revision", "version": 1, "supersedes": current,
            "definition": corrected, "policy": "flag"})
        self.assertEqual(response.status_code, 422, response.json())
        response = self.post({"op": "save_definition_revision", "version": 1, "supersedes": current,
            "definition": self.waiver_definition, "policy": "flag"})
        self.assertEqual(response.status_code, 422, response.json())

    def test_unrelated_instrument_inventory_does_not_consume_question_capacity(self):
        from .models import WikiRuleFamily, WikiRuleRevision
        from .wiki_authority import authority_result
        self.corpus()
        self.correct_a()
        def capture():
            frame = {"world": self.world, "branch": self.world, "source_edit": self.edit,
                "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 7}]}}
            with CaptureQueriesContext(connection) as queries:
                result, snapshots, dependencies = authority_result(self.world, self.owner.pk, self.rule_definition,
                    {"subject": {"id": self.holder, "kind": "person"}}, frame, [self.rule])
            return result, snapshots, dependencies, len(queries)
        small = capture()
        self.assertEqual(small[0]["outcome"]["value"], {"kind": "boolean", "value": True})
        other = deepcopy(self.rule_definition)
        other["family"] = str(uuid4())
        other_revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": other, "policy": "flag"})
        families, revisions = [], []
        for index in range(2000):
            family = WikiRuleFamily(id=uuid4(), entry_id=self.source)
            definition = deepcopy(self.power_definition)
            definition.update(family=str(family.pk), entry=self.source)
            definition["expression"]["bindings"]["target"] = ref("definition_revision", other_revision)
            families.append(family)
            revisions.append(WikiRuleRevision(family=family, revision=1, source_edit=self.edit, definition=definition))
        WikiRuleFamily.objects.bulk_create(families)
        WikiRuleRevision.objects.bulk_create(revisions)
        large = capture()
        self.assertEqual(large[0]["computation"], "complete")
        self.assertEqual(large[0]["outcome"], small[0]["outcome"])
        self.assertEqual(large[0]["revisions"], small[0]["revisions"])
        self.assertEqual(large[2], small[2])
        self.assertEqual(len(large[1][0]["revisions"]), len(small[1][0]["revisions"]))
        self.assertEqual(large[3], small[3])
        with connection.cursor() as cursor:
            # The bulk fixture changes the family join cardinality too. Do not
            # let statistics left by an earlier flushed test decide the plan.
            for table in ("worlds_wikientry", "worlds_wikirulefamily", "worlds_wikirulerevision", "worlds_wikirulework"):
                cursor.execute("ANALYZE " + table)
        import json
        query = WikiRuleRevision.objects.filter(family__entry__wiki_id=self.world,
            source_edit__lte=self.edit, definition__registry=AUTHORITY_REGISTRY, definition__purpose="instrument",
            definition__expression__operator__in=("O14.waiver", "O14.replacement", "O14.priority"),
            definition__expression__bindings__target__value__ref__id__in=[self.rule]).order_by("family_id")
        plan = json.loads(query.explain(format="json", analyze=True, buffers=True))
        self.assertIn("wiki_authority_target", json.dumps(plan))
        self.assertEqual(plan[0]["Plan"]["Actual Rows"], 1)

    def test_potential_scope_and_new_waiver_wake_the_question_without_unrelated_rechecks(self):
        from .models import WikiAnalysisContext
        from .wiki_operational_rules import operational_result
        from unittest.mock import patch
        self.corpus()
        self.correct_a()
        original = self.check()
        scope = deepcopy(self.power_definition)
        scope["expression"]["args"] = [call("O03.EQ", call("O02", subject=ref("group", self.bank),
            field=text("status")), text("Authorized"))]
        self.amend(self.power, scope)
        def current():
            return WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current().result["outcome"]["value"]["kind"], "unknown")
        context = WikiAnalysisContext.objects.filter(wiki_id=self.world, consumer="operational", identity=original.check_id).order_by("-source_edit").first()
        self.assertEqual(context.fallback_reason, "")
        keys = set(context.dependencies.values_list("key", flat=True))
        self.assertNotIn("*", keys)
        self.assertIn("authority:potential.v1", keys)
        self.fact(self.bank, "status", "Authorized")
        self.assertEqual(current().result["outcome"]["value"], {"kind": "boolean", "value": True})
        withdrawn = deepcopy(self.waiver_definition)
        withdrawn["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(self.waiver, withdrawn)
        self.assertEqual(current().result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.definition(self.entry("New independently issued B waiver", "source"), "instrument",
            deepcopy(self.waiver_definition["expression"]), start=5, end=20, result_domain="waiver")
        self.assertEqual(current().result["outcome"]["value"], {"kind": "boolean", "value": True})
        unrelated = self.entry("Unrelated office", "group")
        with patch("cgs.worlds.wiki_operational_rules.operational_result", wraps=operational_result) as compute:
            self.fact(unrelated, "status", "Authorized")
        self.assertEqual(compute.call_count, 0)
        original.refresh_from_db()
        self.assertEqual(original.result["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_fixed_authority_recheck_is_independent_of_two_thousand_unrelated_saved_contexts(self):
        from .models import WikiAnalysisContext, WikiAnalysisDependency
        from .wiki_operational_rules import operational_result
        from unittest.mock import patch
        from time import perf_counter
        self.corpus()
        self.correct_a()
        bank_status = self.fact(self.bank, "status", "Authorized")
        scope = deepcopy(self.power_definition)
        scope["expression"]["args"] = [call("O03.EQ", call("O02", subject=ref("group", self.bank),
            field=text("status")), text("Authorized"))]
        self.amend(self.power, scope)
        original = self.check()
        other, unused = self.definition(self.entry("Independent constant review"), "compliance",
            call("O14.governed", literal("boolean", value=False), issuer=ref("group", self.government),
                jurisdiction=ref("place", self.site), operation=text("unrelated-check")), result_domain="compliance")
        sample_id = self.apply({"op": "record_rule_evaluation", "revision_id": other,
            "subject_id": self.holder, "tick": 7, "policy": "flag"})
        sample = WikiRuleEvaluation.objects.get(pk=sample_id)
        sample_context = WikiAnalysisContext.objects.filter(wiki_id=self.world, consumer="operational", identity=sample.check_id).order_by("-source_edit").first()
        self.assertEqual(sample_context.fallback_reason, "")
        selectors = list(sample_context.dependencies.values("key", "subject_id", "from_tick", "until_tick"))
        def change(value):
            self.apply({"op": "correct_fact", "assertion_id": bank_status, "value": value})
        def measured_change():
            start = perf_counter()
            with CaptureQueriesContext(connection) as queries, patch(
                    "cgs.worlds.wiki_operational_rules.operational_result", wraps=operational_result) as compute:
                change("Suspended")
            elapsed = perf_counter() - start
            self.assertEqual({call.args[2]["family"] for call in compute.call_args_list}, {self.rule_definition["family"]})
            current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
            self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
            return len(queries), compute.call_count, elapsed
        small = measured_change()
        change("Authorized")
        rows = [WikiRuleEvaluation(check_id=uuid4(), revision_id=sample.revision_id, subject_id=sample.subject_id,
            tick=sample.tick, source_edit=sample.source_edit, result=deepcopy(sample.result),
            snapshots=deepcopy(sample.snapshots), dependencies=deepcopy(sample.dependencies)) for _ in range(1999)]
        WikiRuleEvaluation.objects.bulk_create(rows)
        contexts = [WikiAnalysisContext(wiki_id=self.world, consumer="operational", identity=row.check_id,
            source_edit=sample_context.source_edit, index_generation=sample_context.index_generation, evaluation_id=row.pk)
            for row in rows]
        WikiAnalysisContext.all_objects.bulk_create(contexts)
        WikiAnalysisDependency.all_objects.bulk_create([WikiAnalysisDependency(wiki_id=self.world, context=context, **selector)
            for context in contexts for selector in selectors])
        with connection.cursor() as cursor:
            for table in ("worlds_wikianalysiscontext", "worlds_wikianalysisdependency", "worlds_wikiruleevaluation"):
                cursor.execute("ANALYZE " + table)
        large = measured_change()
        self.assertEqual(large[:2], small[:2])
        self.assertEqual(large[1], 1)
        self.assertEqual(WikiRuleEvaluation.objects.filter(check_id__in=[row.check_id for row in rows]).count(), 1999)
        print("AUTHORITY_FIXED_CONTEXT_GROWTH", {"unrelated": [1, 2000], "sql": [small[0], large[0]],
            "affected": [small[1], large[1]], "seconds": [small[2], large[2]]}, flush=True)
