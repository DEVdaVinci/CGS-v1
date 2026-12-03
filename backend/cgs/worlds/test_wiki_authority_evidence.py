from copy import deepcopy
from uuid import uuid4

from django.test import TransactionTestCase

from .models import WikiRuleEvaluation
from .test_wiki_authority import AuthorityTests
from .tests import provision


class AuthorityFindingEvidenceTests(TransactionTestCase):
    setUp = AuthorityTests.setUp
    sign_in = AuthorityTests.sign_in
    post = AuthorityTests.post
    apply = AuthorityTests.apply
    entry = AuthorityTests.entry
    fact = AuthorityTests.fact
    article = AuthorityTests.article
    definition = AuthorityTests.definition
    corpus = AuthorityTests.corpus
    amend = AuthorityTests.amend
    check = AuthorityTests.check
    correct_a = AuthorityTests.correct_a
    revoke_power = AuthorityTests.revoke_power
    arithmetic_question = AuthorityTests.arithmetic_question

    def test_finding_opens_paged_original_authority_evidence_from_both_articles_and_history(self):
        self.corpus()
        amendment = deepcopy(self.waiver_definition)
        amendment.update(format_version=3, revision_intent={"kind": "amendment"})
        self.amend(self.waiver, amendment)
        self.correct_a()
        finding = self.check()
        original = deepcopy((finding.result, finding.snapshots))
        self.assertEqual(finding.snapshots[0]["version"], 4)
        from .wiki_authority_evidence import operational_evidence_query
        from .wiki_operational_rules import describe_check
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        projected = operational_evidence_query(WikiRuleEvaluation.objects.filter(pk=finding.pk).select_related("revision__family")).get()
        self.assertIn("snapshots", projected.get_deferred_fields())
        with CaptureQueriesContext(connection) as queries:
            described = describe_check(projected)
        self.assertEqual(len(queries), 0)
        self.assertEqual(described["snapshots"][0]["kind"], "canonical_authority_evidence_ref")
        reference = {"kind": "canonical_authority_evidence_ref", "version": 1, "evaluation_id": str(finding.pk),
            "profile": finding.snapshots[0]["profile"], "source_edit": finding.source_edit}
        for entry in (self.holder, self.site):
            article = self.article(entry, 7)
            saved = next(row for row in article["rule_evaluations"] if row["id"] == str(finding.pk))
            self.assertEqual(saved["snapshots"], [reference])
            history = self.browser.get(self.path + "/entries/" + entry + "/operational-history", {"base_edit": self.edit})
            self.assertEqual(history.status_code, 200, history.content)
            self.assertEqual(next(row for row in history.json()["history"] if row["id"] == str(finding.pk))["snapshots"], [reference])
        endpoint = self.path + "/operational-findings/" + str(finding.pk) + "/authority-evidence"
        captured = self.browser.get(endpoint, {"section": "revisions", "limit": 1})
        self.assertEqual(captured.status_code, 200, captured.content)
        packet = captured.json()
        self.assertEqual(packet["kind"], "canonical_authority_finding_evidence")
        self.assertEqual(packet["evaluation"], str(finding.pk))
        self.assertEqual(packet["result"], finding.result)
        self.assertEqual(packet["items"], finding.snapshots[0]["revisions"][:1])
        self.revoke_power()
        current = WikiRuleEvaluation.objects.filter(check_id=finding.check_id).latest("source_edit")
        self.assertEqual(current.result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual(self.browser.get(endpoint).status_code, 409)
        reopened = self.browser.get(endpoint, {"section": "revisions", "limit": 1, "historical": "true"})
        self.assertEqual(reopened.status_code, 200, reopened.content)
        self.assertEqual(reopened.json(), packet)
        finding.refresh_from_db()
        self.assertEqual((finding.result, finding.snapshots), original)
        self.assertEqual(self.browser.get(endpoint, {"historical": "true", "view_as": self.holder}).status_code, 400)
        other, unused = self.sign_in(provision("authority-finding-outsider"))
        self.assertEqual(other.get(endpoint, {"historical": "true"}).status_code, 404)
        missing = self.browser.get(self.path + "/operational-findings/" + str(uuid4()) + "/authority-evidence")
        self.assertEqual(missing.status_code, 404)

    def test_partial_finding_never_invents_a_completed_authority_case(self):
        self.arithmetic_question("3")
        finding = self.check()
        self.assertEqual(finding.result["computation"], "unsupported")
        endpoint = self.path + "/operational-findings/" + str(finding.pk) + "/authority-evidence"
        response = self.browser.get(endpoint)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["total"], response.json()["items"]), (0, []))
        self.assertEqual(response.json()["result"], finding.result)
