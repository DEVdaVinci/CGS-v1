"""An attempted in-world amendment cannot revoke valid prior force itself."""
from copy import deepcopy
from uuid import uuid4

from django.test import TransactionTestCase, override_settings

from .models import WikiRuleEvaluation
from .test_wiki_authority import AuthorityTests, call, literal, quantity, ref, text


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AuthorityAdoptionTests(TransactionTestCase):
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
    check = AuthorityTests.check
    amend = AuthorityTests.amend

    def test_self_authorized_attempted_amendment_does_not_remove_the_prior_valid_waiver(self):
        self.corpus()
        self.correct_a()
        original = self.check()
        saved = deepcopy((original.result, original.snapshots))
        office = self.entry("Unempowered office", "group")
        family = str(uuid4())
        target = {"target": ref("definition_revision", self.rule), "clause": ref("clause", self.b_clause["clause"]),
            "jurisdiction": ref("place", self.site), "operation": text("entry")}
        self.definition(self.entry("Office's circular issuing claim", "source"), "instrument",
            call("O14.delegation", literal("boolean", value=True), issuer=ref("group", office), recipient=ref("group", office),
                authority=ref("definition_family", family), permission=text("waive"), can_delegate=literal("boolean", value=True),
                issued_at=quantity("6", "tick"), chain_policy=text("continuing"), **target),
            family=family, start=6, result_domain="issuing_authority")
        attempted = deepcopy(self.waiver_definition)
        attempted.update(format_version=3, revision_intent={"kind": "amendment"})
        attempted["effective"]["terms"][0]["tick"] = 6
        attempted["expression"]["bindings"].update(issuer=ref("group", office),
            authority=ref("definition_family", family), issued_at=quantity("6", "tick"))
        self.amend(self.waiver, attempted)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": True})
        self.assertEqual(current.snapshots[0]["version"], 6)
        from .wiki_authority import replay_authority_question
        from .wiki_authority_definitions import AUTHORITY_INTENT_PROFILE
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        # Freeze the previously observed v3 resolver answer on the same inputs;
        # only the new capture contract may change adoption resolution.
        legacy = deepcopy(current.snapshots[0])
        legacy.update(version=3, profile=AUTHORITY_INTENT_PROFILE)
        legacy.pop("temporal")
        with CaptureQueriesContext(connection) as queries:
            old_result, unused = replay_authority_question(legacy)
            new_result, unused = replay_authority_question(deepcopy(current.snapshots[0]))
        self.assertEqual(len(queries), 0)
        self.assertEqual(old_result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(new_result, current.result)
        original.refresh_from_db()
        self.assertEqual((original.result, original.snapshots), saved)

    def test_grounded_narrowing_does_not_revive_the_prior_beneficiary_waiver(self):
        self.corpus()
        self.correct_a()
        original = self.check()
        amendment = deepcopy(self.waiver_definition)
        amendment.update(format_version=3, revision_intent={"kind": "amendment"})
        amendment["effective"]["terms"][0]["tick"] = 6
        amendment["expression"]["bindings"]["issued_at"] = quantity("6", "tick")
        amendment["expression"]["args"] = [literal("boolean", value=False)]
        self.amend(self.waiver, amendment)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(self.check(tick=5).result["outcome"]["value"], {"kind": "boolean", "value": True})

    def test_missing_adoption_evidence_preserves_prior_and_narrowed_alternatives(self):
        self.corpus()
        self.correct_a()
        original = self.check()
        office = self.entry("Potential issuing office", "group")
        scope = call("O03.EQ", call("O02", subject=ref("group", office), field=text("status")), text("Authorized"))
        power_expression = deepcopy(self.power_definition["expression"])
        power_expression["args"] = [scope]
        power_expression["bindings"]["recipient"] = ref("group", self.bank)
        unused, power_definition = self.definition(self.entry("Office power account", "source"), "instrument",
            power_expression, result_domain="issuing_authority")
        amendment = deepcopy(self.waiver_definition)
        amendment.update(format_version=3, revision_intent={"kind": "amendment"})
        amendment["effective"]["terms"][0]["tick"] = 6
        amendment["expression"]["args"] = [literal("boolean", value=False)]
        amendment["expression"]["bindings"].update(issuer=ref("group", self.bank),
            authority=ref("definition_family", power_definition["family"]), issued_at=quantity("6", "tick"))
        self.amend(self.waiver, amendment)
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"]["kind"], "unknown")
        old_capture = deepcopy(current.snapshots[0])
        self.fact(office, "status", "Authorized")
        current = WikiRuleEvaluation.objects.filter(check_id=original.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        from .wiki_authority import replay_authority_question
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as queries:
            result, unused = replay_authority_question(old_capture)
        self.assertEqual(len(queries), 0)
        self.assertEqual(result["outcome"]["value"]["kind"], "unknown")

    def test_subject_specific_issuing_right_cannot_prove_unbound_amendment_adoption(self):
        self.corpus()
        self.correct_a()
        power = deepcopy(self.power_definition)
        power["expression"]["args"] = [call("O03.EQ", {"kind": "role", "name": "subject"}, ref("person", self.holder))]
        self.amend(self.power, power)
        amendment = deepcopy(self.waiver_definition)
        amendment.update(format_version=3, revision_intent={"kind": "amendment"})
        amendment["effective"]["terms"][0]["tick"] = 6
        amendment["expression"]["bindings"]["issued_at"] = quantity("6", "tick")
        self.amend(self.waiver, amendment)
        record = self.check()
        self.assertEqual(record.result["computation"], "unsupported")
        self.assertIsNone(record.result["outcome"])
        self.assertIn("enactment", str(record.result["outstanding"]))
