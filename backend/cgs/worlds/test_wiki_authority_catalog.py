from copy import deepcopy
from uuid import uuid4

from django.test import TransactionTestCase

from .test_wiki_authority import AuthorityTests
from .tests import provision


class AuthorityCatalogTests(TransactionTestCase):
    setUp = AuthorityTests.setUp
    sign_in = AuthorityTests.sign_in
    post = AuthorityTests.post
    apply = AuthorityTests.apply
    entry = AuthorityTests.entry
    fact = AuthorityTests.fact
    definition = AuthorityTests.definition
    corpus = AuthorityTests.corpus
    amend = AuthorityTests.amend

    def test_current_reader_keeps_authority_out_of_the_legacy_operational_editor(self):
        from .models import WikiRuleRevision
        self.corpus()
        ordinary, ordinary_definition = self.definition(self.site, "compliance", deepcopy(self.a_clause["args"][0]),
            registry="00000000-0000-4000-8000-000000000019", result_domain="compliance")
        for suffix in ("", "/entries/" + self.site):
            response = self.browser.get(self.path + suffix)
            self.assertEqual(response.status_code, 200, response.content)
            payload = response.json()["article"] if suffix else response.json()
            self.assertEqual([row["id"] for row in payload["operational_rules"]], [ordinary])
            self.assertEqual(response.json()["read_version"], 10)
        catalog = self.browser.get(self.path + "/authority-definitions", {"source_edit": self.edit})
        self.assertEqual(catalog.status_code, 200, catalog.content)
        self.assertIn(self.rule, {row["id"] for row in catalog.json()["definitions"]})
        self.assertEqual(WikiRuleRevision.objects.get(pk=self.rule).definition, self.rule_definition)
        self.assertEqual(WikiRuleRevision.objects.get(pk=ordinary).definition, ordinary_definition)

    def test_paged_heads_and_named_correction_history_keep_sources_and_reject_audience_overrides(self):
        self.corpus()
        original = self.waiver
        correction = deepcopy(self.waiver_definition)
        correction.update(format_version=3, revision_intent={"kind": "correction", "corrects": original})
        correction["effective"]["terms"][1]["tick"] = 18
        corrected = self.amend(original, correction)
        later = deepcopy(correction)
        later.update(revision_intent={"kind": "amendment"})
        later["effective"]["terms"] = [{"kind": "lower", "tick": 21, "inclusive": True}]
        latest = self.amend(corrected, later)
        endpoint = self.path + "/authority-definitions"
        response = self.browser.get(endpoint, {"source_edit": self.edit, "limit": 2})
        self.assertEqual(response.status_code, 200, response.content)
        first = response.json()
        self.assertEqual(first["source_edit"], self.edit)
        self.assertEqual(len(first["definitions"]), 2)
        self.assertIsNotNone(first["next"])
        second = self.browser.get(endpoint, {"source_edit": self.edit, "limit": 2, "after": first["next"]})
        self.assertEqual(second.status_code, 200, second.content)
        all_rows = first["definitions"] + second.json()["definitions"]
        self.assertEqual(len(all_rows), 3)
        self.assertEqual({row["id"] for row in all_rows}, {self.rule, self.power, latest})
        self.assertIsNone(second.json()["next"])
        family = later["family"]
        history_url = self.path + "/authority-definition-families/" + family + "/revisions"
        history = self.browser.get(history_url, {"source_edit": self.edit, "limit": 2})
        self.assertEqual(history.status_code, 200, history.content)
        self.assertEqual([row["id"] for row in history.json()["revisions"]], [latest, corrected])
        self.assertTrue(all(row["correctable"] for row in history.json()["revisions"]))
        old = self.browser.get(history_url, {"source_edit": self.edit, "limit": 2, "before": history.json()["next"]})
        self.assertEqual(old.status_code, 200, old.content)
        self.assertEqual([(row["id"], row["correctable"]) for row in old.json()["revisions"]], [(original, False)])
        self.assertIsNone(old.json()["next"])
        self.assertEqual(old.json()["revisions"][0]["definition"], self.waiver_definition)
        self.assertEqual(history.json()["revisions"][1]["definition"], correction)
        for uri in (endpoint, history_url):
            refused = self.browser.get(uri, {"source_edit": self.edit, "view_as": self.holder})
            self.assertEqual(refused.status_code, 400, refused.content)
            outdated = self.browser.get(uri, {"source_edit": self.edit}, headers={"X-CGS-Wiki-Read-Version": "6"})
            self.assertEqual(outdated.status_code, 426, outdated.content)
        missing = self.browser.get(self.path + "/authority-definition-families/" + str(uuid4()) + "/revisions", {"source_edit": self.edit})
        self.assertEqual(missing.status_code, 404, missing.content)
        outsider, unused = self.sign_in(provision("authority-catalog-outsider"))
        self.assertEqual(outsider.get(endpoint, {"source_edit": self.edit}).status_code, 404)
        self.entry("Later unrelated source edit")
        stale = self.browser.get(endpoint, {"source_edit": first["source_edit"]})
        self.assertEqual(stale.status_code, 409, stale.content)
