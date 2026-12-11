import json
from datetime import timedelta
from io import BytesIO
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch

from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone
from PIL import Image
from cgs.api import CgsError

from .drafts import apply_draft_edits
from .models import (
    MutationReceipt, WikiEntry, WikiEvent, WikiEventReport, WikiFinding, WikiMapImage, WikiMapImageDisposal,
    WikiMapPin, WikiProposition,
    WikiWorld, WorldAccess,
)
from .services import create_world, digest_json
from .tests import SESSION, provision
from .test_wiki_rule_eligibility import ward_step_expression
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_reads import evaluate_author_rating_requirements


def repair_preview_post(browser, path, options, *, headers=None):
    payload = dict(options)
    for key in ("proposed_ratings", "operational_goals"):
        if isinstance(payload.get(key), str):
            payload[key] = json.loads(payload[key])
    token = browser.get(SESSION).json()["csrf_token"]
    return browser.post(path, payload, content_type="application/json",
        headers={"X-CSRFToken": token, **(headers or {})})


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WikiTests(TransactionTestCase):
    def setUp(self):
        # Semantic/query unit fixtures inject the shared runner. Dedicated
        # process tests and real browser requests use the production adapter.
        from .wiki_pending_saves import resume_pending_save
        self.inline_work_adapter = patch("cgs.worlds.wiki_work_process.resume_isolated_save", side_effect=resume_pending_save)
        self.inline_work_adapter.start()
        self.addCleanup(self.inline_work_adapter.stop)
        from .wiki_rule_work import run_claimed_rebuild
        self.inline_index_adapter = patch("cgs.worlds.wiki_work_process.resume_isolated_index", side_effect=run_claimed_rebuild)
        self.inline_index_adapter.start()
        self.addCleanup(self.inline_index_adapter.stop)
        from .wiki_preview_work import run_claimed_preview
        self.inline_preview_adapter = patch("cgs.worlds.wiki_work_process.resume_isolated_preview", side_effect=run_claimed_preview)
        self.inline_preview_adapter.start()
        self.addCleanup(self.inline_preview_adapter.stop)
        self.owner = provision("wiki-owner")
        _, created = create_world(self.owner.pk, uuid4(), "Cedar World")
        self.world = created["world"]["id"]
        self.path = f"/api/v1/worlds/{self.world}/wiki"
        self.browser, self.token = self.sign_in(self.owner)
        self.edit = 0

    def sign_in(self, account):
        browser = Client(enforce_csrf_checks=True, headers={"X-CGS-Wiki-Read-Version": "10"})
        browser.force_login(account)
        return browser, browser.get(SESSION).json()["csrf_token"]

    def post(self, command, *, expected=None, key=None, browser=None, token=None):
        return (browser or self.browser).post(
            self.path + "/changes",
            {"expected_edit": self.edit if expected is None else expected, "command": command},
            content_type="application/json",
            headers={"X-CSRFToken": token or self.token, "Idempotency-Key": str(key or uuid4())},
        )

    def apply(self, command):
        response = self.post(command)
        self.assertEqual(response.status_code, 200, response.json())
        self.edit = response.json()["edit_counter"]
        return response.json()["record_id"]

    def entry(self, name, kind="place", **fields):
        return self.apply({"op": "create_entry", "name": name, "kind": kind, **fields})

    def discover(self, subject, observer, at=0):
        return self.apply({"op": "set_discovery", "entry_id": subject, "observer_id": observer, "learned_at": at})

    def fact(self, entry, field, value, start=0, **fields):
        return self.apply({
            "op": "record_fact", "entry_id": entry, "field": field, "value": value,
            "from_tick": start, **fields,
        })

    def event(self, name, time, *changes):
        return self.apply({"op": "record_event", "name": name, "tick": time, "changes": [
            {"entry_id": entry, "field": field, "value": value}
            for entry, field, value in changes
        ]})

    def article(self, entry, at=0, observer=None):
        params = {"at": at}
        if observer is not None:
            params["view_as"] = observer
        response = self.browser.get(self.path + "/entries/" + entry, params)
        self.assertEqual(response.status_code, 200, response.json())
        return response.json()["article"]

    def values(self, entry, at):
        return {item["field"]: item.get("value", item["state"]) for item in self.article(entry, at)["values"]}

    def test_ward_step_rating_preview_uses_dated_author_evidence(self):
        holder = self.entry("Mira", "person")
        a = self.entry("Focus control", "trait")
        b = self.entry("Ward control", "trait")
        self.fact(holder, "actual_rating", "10", qualifier_id=a)
        self.fact(holder, "actual_rating", "5", qualifier_id=b, until_tick=10)
        self.fact(holder, "actual_rating", "10", start=10, qualifier_id=b)
        expression = ward_step_expression(a, b)

        def preview(at, account=None, rule=None):
            return evaluate_author_rating_requirements(
                self.world, (account or self.owner).pk, holder, at, rule or expression,
            )

        before = preview(9)
        self.assertEqual(before.status, "failed")
        self.assertEqual([str(check.actual) for check in before.checks], ["10", "5"])
        self.assertEqual([fact.value for fact in before.checks[1].evidence], ["5"])
        self.assertEqual(preview(10).status, "passed")

        inherited = self.entry("Trainee", "class")
        legacy = self.fact(inherited, "actual_rating", "6", qualifier_id=b)
        self.fact(holder, "character_class", inherited)
        self.assertNotIn(legacy, [fact.id for fact in preview(9).checks[1].evidence])
        conflict = self.fact(holder, "actual_rating", "8", start=8, until_tick=10, qualifier_id=b)
        unsettled = preview(9).checks[1]
        self.assertEqual(unsettled.status, "unresolved")
        self.assertIn(conflict, [fact.id for fact in unsettled.evidence])
        self.assertEqual({fact.value for fact in unsettled.evidence}, {"5", "8"})

        with self.assertRaises(CgsError):
            preview(10, account=provision("other-rating-reader"))
        with self.assertRaises(CgsError):
            preview(10, rule=ward_step_expression(a, str(uuid4())))
        self.assertEqual(WikiWorld.objects.get(world_id=self.world).edit_counter, self.edit)

    def test_ward_step_candidate_preview_http(self):
        holder = self.entry("Mira", "person")
        ability = self.entry("Ward Step", "ability")
        a = self.entry("Focus control", "trait")
        b = self.entry("Ward control", "trait")
        self.fact(holder, "actual_rating", "10", qualifier_id=a)
        self.fact(holder, "actual_rating", "5", qualifier_id=b)
        subject = {"id": holder, "kind": "character"}
        time = {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}
        preview = {
            "kind": "preview", "version": 1, "purpose": "acquisition",
            "subject": subject, "bindings": {"holder": subject}, "overlay": [],
            "frame": {
                "world": self.world, "branch": self.world, "source_edit": self.edit,
                "time": time, "perspective": {"kind": "canon"},
            },
            "definition": {"kind": "candidate", "definition": {
                "family": str(uuid4()), "entry": ability, "purpose": "acquisition",
                "roles": {"holder": "character"}, "effective": time,
                "expression": ward_step_expression(a, b),
                "registry": RATING_REGISTRY_V1, "source": [],
            }},
        }

        def post_preview():
            return self.browser.post(
                self.path + "/evaluations/preview", preview,
                content_type="application/json", headers={"X-CSRFToken": self.token},
            )

        response = post_preview()
        self.assertEqual(response.status_code, 200, response.json())
        result = response.json()
        self.assertEqual(result["outcome"]["value"], {"kind": "boolean", "value": False})
        self.assertEqual([reason["code"] for reason in result["reasons"]], ["MINIMUM_MET", "BELOW_MINIMUM"])
        self.assertEqual(result["reasons"][1]["actual"]["decimal"], "5")
        self.assertEqual(result["reasons"][1]["expected"]["decimal"], "10")
        self.assertEqual(WikiWorld.objects.get(world_id=self.world).edit_counter, self.edit)

        preview["frame"]["perspective"] = {"kind": "actor", "actor": holder, "learned_by": 0}
        unsupported = post_preview()
        self.assertEqual(unsupported.status_code, 200, unsupported.json())
        self.assertEqual(unsupported.json()["computation"], "unsupported")
        self.assertIsNone(unsupported.json()["outcome"])
        preview["frame"]["perspective"] = {"kind": "canon"}

        preview["frame"]["source_edit"] -= 1
        stale = post_preview()
        self.assertEqual(stale.status_code, 409, stale.json())
        self.assertEqual(stale.json()["code"], "STALE_WIKI")

        preview["version"] = 2
        self.assertEqual(post_preview().status_code, 422)
        oversized = self.browser.post(
            self.path + "/evaluations/preview", " " * (256 * 1024 + 1),
            content_type="application/json", headers={"X-CSRFToken": self.token},
        )
        self.assertEqual(oversized.status_code, 413, oversized.json())

    def test_ward_step_definition_saves_and_reopens_immutable_revisions(self):
        ability = self.entry("Ward Step", "ability")
        a = self.entry("Focus control", "trait")
        b = self.entry("Ward control", "trait")
        holder = self.entry("Mira", "person")
        self.fact(holder, "actual_rating", "5", qualifier_id=a)
        self.fact(holder, "actual_rating", "10", qualifier_id=b)
        time = {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]}
        definition = {
            "family": str(uuid4()), "entry": ability, "purpose": "acquisition",
            "roles": {"holder": "character"}, "effective": time,
            "expression": ward_step_expression(a, b), "registry": RATING_REGISTRY_V1, "source": [],
        }
        command = {
            "op": "save_definition_revision", "version": 1, "supersedes": None,
            "definition": definition, "policy": "strict",
        }
        key, before = uuid4(), self.edit
        first = self.post(command, key=key)
        self.assertEqual(first.status_code, 200, first.json())
        root = first.json()["record_id"]
        self.edit = first.json()["edit_counter"]
        self.assertEqual(self.post(command, key=key, expected=before).json(), first.json())

        def reopen(revision, browser=None):
            return (browser or self.browser).get(self.path + "/definitions/revisions/" + revision)

        self.assertEqual(reopen(root).json()["definition"], definition)
        command["supersedes"] = root
        command["definition"] = {**definition, "expression": ward_step_expression(b, a)}
        next_revision = self.apply(command)
        reopened = reopen(next_revision).json()
        self.assertEqual((reopened["revision"], reopened["supersedes"]), (2, root))
        self.assertEqual(reopen(root).json()["definition"], definition)
        stale = self.post(command)
        self.assertEqual(stale.status_code, 409, stale.json())
        outside, _ = self.sign_in(provision("unrelated-rule-reader"))
        self.assertEqual(reopen(root, outside).status_code, 404)

        subject = {"kind": "character", "id": holder}
        preview = self.browser.post(
            self.path + "/evaluations/preview", {
                "kind": "preview", "version": 1, "purpose": "acquisition",
                "subject": subject, "bindings": {"holder": subject}, "overlay": [],
                "frame": {
                    "world": self.world, "branch": self.world, "source_edit": self.edit,
                    "time": time, "perspective": {"kind": "canon"},
                },
                "definition": {"kind": "saved", "revision": root},
            }, content_type="application/json", headers={"X-CSRFToken": self.token},
        )
        self.assertEqual(preview.status_code, 200, preview.json())
        self.assertEqual(preview.json()["revisions"], [root])
        self.assertEqual(preview.json()["outcome"]["value"], {"kind": "boolean", "value": True})
        ruled_grant = self.post({
            "op": "record_learned_ability", "character_id": holder, "ability_id": ability,
            "learned_at": 0, "source": "",
        })
        self.assertEqual(ruled_grant.status_code, 422, ruled_grant.json())
        self.assertEqual(ruled_grant.json()["field_errors"][0]["code"], "GRANT_REQUIREMENT_FAILED")
        self.assertEqual(WikiWorld.objects.get(world_id=self.world).edit_counter, self.edit)

        grant_id = self.apply({
            "op": "record_learned_ability", "character_id": holder, "ability_id": ability,
            "learned_at": 0, "source": "Original record", "policy": "flag",
        })
        grant = self.article(holder)["learned_abilities"][0]
        self.assertEqual(grant["id"], grant_id)
        original, = grant["evaluations"]
        self.assertEqual(original["status"], "failed")
        self.assertEqual(original["rules"][0]["revision_id"], next_revision)
        self.assertEqual(
            (original["rules"][0]["checks"][1]["actual"], original["rules"][0]["checks"][1]["minimum"]),
            ("5", "10"),
        )
        self.fact(holder, "actual_rating", "10", start=1, qualifier_id=a)
        self.apply({
            "op": "correct_learned_ability", "learned_ability_id": grant_id,
            "learned_at": 1, "source": "Corrected date",
        })
        current, archived = self.article(holder, 1)["learned_abilities"][0]["evaluations"]
        self.assertEqual(current["status"], "outside")
        self.assertEqual(archived, original)

    def test_new_rule_revisions_require_exact_operands_and_distinct_clauses(self):
        from copy import deepcopy
        from .models import WikiRuleRevision

        ability = self.entry("Measured lift", "ability")
        trait = self.entry("Load training", "trait")
        definition = {"family": str(uuid4()), "entry": ability, "purpose": "acquisition",
            "roles": {"holder": "character"}, "effective": {"kind": "constraints", "terms": [
                {"kind": "exact", "tick": 0}]}, "expression": ward_step_expression(trait, trait),
            "registry": RATING_REGISTRY_V1, "source": []}
        command = {"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict"}
        saved = self.apply({**command, "definition": definition})
        self.assertEqual(WikiRuleRevision.objects.get(pk=saved).definition, definition)
        for error, change in (
            ("UNSUPPORTED_RATING_EXPRESSION", "comparison"),
            ("UNSUPPORTED_RATING_EXPRESSION", "read"),
            ("DUPLICATE_EXPRESSION_CLAUSE", "duplicate"),
        ):
            with self.subTest(change=change):
                revision = deepcopy(definition)
                first, second = revision["expression"]["args"]
                literal_trait = first["args"][0]["bindings"]["qualifier"]
                if change == "duplicate":
                    second["clause"] = first["clause"]
                else:
                    bindings = first["bindings"] if change == "comparison" else first["args"][0]["bindings"]
                    bindings["extra"] = literal_trait
                refused = self.post({**command, "supersedes": saved, "definition": revision})
                self.assertEqual(refused.status_code, 422, refused.json())
                self.assertEqual(refused.json()["field_errors"][0]["code"], error)
                self.assertEqual(WikiRuleRevision.objects.filter(family_id=definition["family"]).count(), 1)
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)

    def test_cited_rating_rules_keep_provenance_separate_from_missing_ratings(self):
        from .models import WikiRuleRevision

        holder = self.entry("Reader", "person")
        ability = self.entry("Translate", "ability")
        trait = self.entry("Fluency", "trait")
        sources = [{"kind": "source", "id": self.entry(name, "source")} for name in ("Handbook", "Appendix")]
        expression = ward_step_expression(trait, self.entry("Memory", "trait"))["args"][0]
        for purpose in ("acquisition", "retention"):
            definition = {
                "family": str(uuid4()), "entry": ability, "purpose": purpose, "roles": {"holder": "character"},
                "effective": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]},
                "expression": expression, "registry": RATING_REGISTRY_V1, "source": sources,
            }
            command = {"op": "save_definition_revision", "version": 1, "supersedes": None,
                       "definition": definition, "policy": "flag"}
            invalid = {**definition, "source": [{"kind": "source", "id": trait}]}
            self.assertFalse(self.post({**command, "definition": invalid}).status_code == 200)
            original = self.apply(command)
            successor = self.apply({**command, "supersedes": original})
            for pk in (original, successor):
                self.assertEqual(WikiRuleRevision.objects.get(pk=pk).definition, definition)
        self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability,
                    "learned_at": 0, "policy": "flag"})
        checks = self.article(holder, 0)["learned_abilities"][0]["evaluations"]
        self.assertTrue(checks)
        self.assertEqual({check["status"] for check in checks}, {"unresolved"})

    def test_rule_amendment_correction_and_missing_rating_recheck(self):
        from copy import deepcopy
        from .models import WikiRuleRevision

        holder = self.entry("Mira", "person")
        ability = self.entry("Ward Step", "ability")
        a = self.entry("Focus", "trait")
        b = self.entry("Ward", "trait")
        self.fact(holder, "actual_rating", "5", qualifier_id=a)
        expression = ward_step_expression(a, b)
        expression["args"][1]["args"][1]["value"]["decimal"] = "5"
        definition = {
            "family": str(uuid4()), "entry": ability, "purpose": "acquisition",
            "roles": {"holder": "character"}, "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
            "expression": expression, "registry": RATING_REGISTRY_V1, "source": [],
        }
        command = {"op": "save_definition_revision", "version": 1, "supersedes": None,
                   "definition": definition, "policy": "strict"}
        original = self.apply(command)
        self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability,
                    "learned_at": 2, "policy": "flag"})

        def evaluations():
            return self.article(holder, 2)["learned_abilities"][0]["evaluations"]

        unresolved = evaluations()[0]
        self.assertEqual(unresolved["status"], "unresolved")
        # Previously absent evidence is a dependency, without a manual grant edit.
        fact = self.fact(holder, "actual_rating", "5", qualifier_id=b)
        passed = evaluations()[0]
        self.assertEqual(passed["status"], "passed")
        self.assertEqual(evaluations()[1], unresolved)
        amended = deepcopy(definition)
        amended["effective"]["terms"] = [{"kind": "lower", "tick": 10, "inclusive": True}]
        amended["expression"]["args"][1]["args"][1]["value"]["decimal"] = "10"
        amendment = self.apply({**command, "supersedes": original, "definition": amended})
        self.assertEqual(evaluations()[0], passed)
        self.assertEqual(evaluations()[0]["rules"][0]["revision_id"], original)
        correction = deepcopy(amended)
        correction["effective"]["terms"] = [{"kind": "lower", "tick": 0, "inclusive": True}]
        changed = {**command, "supersedes": amendment, "definition": correction}
        before = self.edit
        response = self.post(changed)
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        self.assertEqual(WikiRuleRevision.objects.filter(family_id=definition["family"]).count(), 2)
        self.assertEqual(evaluations()[0], passed)
        corrected = self.apply({**changed, "policy": "flag"})
        failed = evaluations()[0]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["rules"][0]["revision_id"], corrected)
        self.assertEqual(evaluations()[1], passed)
        grant_id = self.article(holder, 2)["learned_abilities"][0]["id"]
        self.assertEqual(self.post({"op": "correct_learned_ability", "learned_ability_id": grant_id,
                                    "learned_at": 2, "source": ""}).status_code, 422)
        self.apply({"op": "correct_fact", "assertion_id": fact, "value": "10"})
        self.assertEqual(evaluations()[0]["status"], "passed")
        self.assertEqual(evaluations()[1], failed)
        self.assertEqual(failed["rules"][0]["checks"][1]["evidence"][0]["value"], "5")

    def test_strict_grant_keeps_missing_ratings_while_rechecking_both_dates(self):
        holder = self.entry("Mira", "person")
        ability = self.entry("Ward Step", "ability")
        focus, ward = self.entry("Focus", "trait"), self.entry("Ward", "trait")
        self.fact(holder, "actual_rating", "5", qualifier_id=focus)
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        for purpose, tick in (("acquisition", 0), ("retention", 20)):
            definition = {"family": str(uuid4()), "entry": ability, "purpose": purpose,
                          "roles": {"holder": "character"}, "effective": {"kind": "constraints", "terms": [
                              {"kind": "lower", "tick": tick, "inclusive": True}]},
                          "expression": ward_step_expression(focus, ward), "registry": RATING_REGISTRY_V1, "source": []}
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                        "policy": "strict", "definition": definition})
        self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability,
                    "learned_at": 10, "policy": "strict"})

        def history(at):
            return self.article(holder, at)["learned_abilities"][0]

        original = history(20)
        acquisition = original["evaluations"][0]
        self.assertEqual(acquisition["status"], "unresolved")
        self.assertEqual(original["retention_evaluations"][0]["status"], "unresolved")
        self.assertEqual(history(19)["retention_evaluations"][0]["status"], "outside")
        self.fact(holder, "actual_rating", "10", start=20, qualifier_id=ward)
        later = history(20)
        self.assertEqual(later["evaluations"], [acquisition])
        self.assertEqual(later["retention_evaluations"][0]["status"], "passed")
        self.fact(holder, "actual_rating", "10", start=10, until_tick=20, qualifier_id=ward)
        current = history(20)
        self.assertEqual(current["evaluations"][0]["status"], "passed")
        self.assertEqual(current["evaluations"][1], acquisition)
        self.assertEqual(current["retention_evaluations"], later["retention_evaluations"])

    def test_retention_intervals_are_separate_from_acquisition_and_recheck_missing_inputs(self):
        from copy import deepcopy
        from .models import WikiLearnedAbility, WikiRetentionEvaluation, WikiRuleRevision
        from .wiki_grant_evaluations import evaluate_grant_rules

        holder = self.entry("Mira", "person")
        ability = self.entry("Ward Step", "ability")
        a = self.entry("Focus", "trait")
        b = self.entry("Ward", "trait")
        self.fact(holder, "actual_rating", "5", qualifier_id=a)
        self.fact(holder, "actual_rating", "5", qualifier_id=b, until_tick=30)
        expression = ward_step_expression(a, b)
        expression["args"][1]["args"][1]["value"]["decimal"] = "5"
        definition = {"family": str(uuid4()), "entry": ability, "purpose": "acquisition",
                      "roles": {"holder": "character"}, "effective": {"kind": "constraints", "terms": [
                          {"kind": "lower", "tick": 0, "inclusive": True}]},
                      "expression": expression, "registry": RATING_REGISTRY_V1, "source": []}
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                    "policy": "strict", "definition": definition})
        grant_id = self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability,
                               "learned_at": 10})
        acquisition = self.article(holder, 10)["learned_abilities"][0]["evaluations"]
        retention = deepcopy(definition)
        retention.update(family=str(uuid4()), purpose="retention")
        retention["effective"]["terms"][0]["tick"] = 20
        retention["expression"]["args"][1]["args"][1]["value"]["decimal"] = "10"
        command = {"op": "save_definition_revision", "version": 1, "supersedes": None,
                   "policy": "strict", "definition": retention}
        rejected = self.post(command)
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertFalse(WikiRuleRevision.objects.filter(family_id=retention["family"]).exists())
        self.assertFalse(WikiRetentionEvaluation.objects.filter(grant_id=grant_id).exists())
        revision = self.apply({**command, "policy": "flag"})

        def continuing(at):
            article = self.article(holder, at)["learned_abilities"][0]
            self.assertEqual(article["evaluations"], acquisition)
            return article["retention_evaluations"]

        self.assertEqual(continuing(19)[0]["status"], "outside")
        failed = continuing(20)[0]
        self.assertEqual((failed["from_tick"], failed["until_tick"], failed["status"]), (20, 30, "failed"))
        self.assertEqual(failed["rules"][0]["revision_id"], revision)
        self.assertEqual(continuing(29)[0], failed)
        missing = continuing(30)[0]
        self.assertEqual(missing["status"], "unresolved")
        from .wiki_activation import evaluate_activation

        resource = self.entry("Focus reserve", "resource")
        status = self.entry("Ward status", "status_def")
        origin = self.entry("Court")
        destination = self.entry("Hall")
        self.fact(holder, "resource_amount", "12", qualifier_id=resource)
        self.fact(holder, "located_in", origin)

        def constant(kind, **value):
            return {"kind": "const", "value": {"kind": kind, **value}}

        use = {"entry": ability, "roles": {"holder": "character", "destination": "place"},
               "result_domain": "proposed_effects", "expression": {
                   "kind": "call", "operator": "O23", "clause": str(uuid4()), "bindings": {}, "args": [
                       {"kind": "call", "operator": "O16", "clause": str(uuid4()), "args": [], "bindings": {
                           "resource": constant("ref", ref={"id": resource, "kind": "resource"}),
                           "amount": constant("quantity", decimal="4", unit=resource)}},
                       {"kind": "call", "operator": "O21", "clause": str(uuid4()), "args": [], "bindings": {
                           "destination": {"kind": "role", "name": "destination"}}},
                       {"kind": "call", "operator": "O22", "clause": str(uuid4()), "args": [], "bindings": {
                           "status": constant("ref", ref={"id": status, "kind": "status_def"}),
                           "duration": constant("quantity", decimal="3", unit="tick")}},
                   ]}}

        def activation(at):
            return evaluate_activation(self.world, self.owner.pk, use, holder, destination, at, self.edit)

        self.assertEqual(activation(19)[0], True)
        self.assertEqual(activation(20)[:2], (False, "RETENTION_REQUIREMENT_FAILED"))
        self.assertEqual(activation(30)[:2], (None, "RETENTION_UNRESOLVED"))
        self.fact(holder, "actual_rating", "10", start=30, qualifier_id=b)
        passed, archived = continuing(30)
        self.assertEqual(passed["status"], "passed")
        self.assertEqual(archived, missing)
        self.assertEqual(passed["rules"][0]["checks"][1]["actual"], "10")
        self.assertEqual(continuing(29)[0]["status"], "failed")
        grant = WikiLearnedAbility.objects.get(pk=grant_id)
        self.assertEqual(evaluate_grant_rules(grant, "retention", 29)[0], "failed")
        self.assertEqual(evaluate_grant_rules(grant, "retention", 30)[0], "passed")
        self.assertEqual(self.article(ability)["retention_rules"][0]["id"], revision)
        before = self.edit
        self.assertEqual(activation(30)[0], True)
        self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
        self.assertEqual(self.values(holder, 30)["resource_amount"], "12")

    def test_completed_missing_mass_is_not_a_confirmed_contradiction(self):
        from .test_wiki_expressions import call, literal, quantity

        owner = self.entry("Lift charter", "place")
        subject = self.entry("Unweighed lantern", "item")
        expression = call("O03.LE", call("O02", subject={"kind": "role", "name": "subject"},
                                        field=literal("text", value="mass_kg")), quantity("500", "kg"))
        revision = self._save_lantern_limit(owner, expression)
        check = {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0,
                 "policy": "strict"}
        self.apply(check)
        missing = self.article(subject)["rule_evaluations"][0]
        self.assertEqual(missing["status"], "unresolved")
        self.assertEqual(missing["result"]["computation"], "complete")
        self.fact(subject, "mass_kg", "500")
        current, earlier = self.article(subject)["rule_evaluations"]
        self.assertEqual(earlier, missing)
        self.assertEqual(current["status"], "passed")
        heavy = self.entry("Heavy lantern", "item")
        self.fact(heavy, "mass_kg", "501")
        refused = self.post({**check, "subject_id": heavy})
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(refused.json()["field_errors"][0]["code"], "RULE_REQUIREMENT_FAILED")
        self.apply({**check, "subject_id": heavy, "policy": "flag"})
        self.assertEqual(self.article(heavy)["rule_evaluations"][0]["status"], "failed")

    def test_unsupported_context_and_calculation_error_are_not_missing_facts(self):
        from .test_wiki_expressions import call, literal, quantity
        from .models import WikiAssertion

        owner = self.entry("Load calculation", "place")
        subject = self.entry("Unmeasured freight", "item")
        measured = self.entry("Measured freight", "item")
        self.fact(measured, "mass_kg", "10")
        mass = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg"))
        revision = self._save_lantern_limit(owner, call("O03.LE",
            call("O12", mass, quantity("0", "scalar")), quantity("500", "kg")))
        check = {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0}
        for policy in ("strict", "flag"):
            self.apply({"op": "set_rule_policy", "policy": policy})
            self.apply({**check, "policy": policy})
            history = self.article(subject)["rule_evaluations"]
            self.assertEqual(history[0]["status"], "unresolved")
            self.assertEqual(history[0]["result"]["computation"], "complete")
            for command, code in (
                ({**check, "policy": policy, "bindings": {"subject": {"id": subject, "kind": "item"}}},
                 "UNSUPPORTED_CHECK_CONTEXT"),
                ({**check, "policy": policy, "subject_id": measured}, "RULE_CALCULATION_FAILED"),
                ({"op": "record_fact", "entry_id": subject, "field": "mass_kg", "value": "10", "from_tick": 0},
                 "RULE_CALCULATION_FAILED"),
            ):
                rejected = self.post(command)
                self.assertEqual(rejected.status_code, 422, rejected.json())
                error = rejected.json()
                if code == "UNSUPPORTED_CHECK_CONTEXT":
                    self.assertEqual(error["field_errors"][0]["code"], code)
                else:
                    self.assertEqual(error["code"], code, error)
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
                self.assertFalse(WikiAssertion.objects.filter(entry_id=subject, field="mass_kg").exists())
                self.assertEqual(self.article(subject)["rule_evaluations"], history)
                self.assertEqual(self.article(measured)["rule_evaluations"], [])

    def test_missing_mass_does_not_hide_an_independent_failed_condition(self):
        from .test_wiki_expressions import call, literal, quantity

        owner = self.entry("Freight charter", "place")
        subject = self.entry("Unweighed parcel", "item")
        mass = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg"))
        revision = self._save_lantern_limit(owner, call("O04",
            call("O03.LE", mass, quantity("500", "kg")),
            call("O03.LE", quantity("4", "kg"), quantity("3", "kg"))))
        command = {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0}
        refused = self.post({**command, "policy": "strict"})
        self.assertEqual(refused.status_code, 422, refused.json())
        self.assertEqual(self.article(subject)["rule_evaluations"], [])
        self.apply({**command, "policy": "flag"})
        original, = self.article(subject)["rule_evaluations"]
        self.assertEqual(original["status"], "failed")
        self.assertEqual([r["code"] for r in original["result"]["reasons"]],
                         ["INPUT_UNRESOLVED", "CONDITION_UNMET", "CONDITION_UNMET"])
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        edit = {"op": "record_fact", "entry_id": subject, "field": "mass_kg", "value": "500", "from_tick": 0}
        refused = self.post(edit)
        self.assertEqual(refused.status_code, 422, refused.json())
        self.assertEqual(refused.json()["field_errors"][0]["code"], "RULE_REQUIREMENT_FAILED")
        self.assertEqual(self.article(subject)["rule_evaluations"], [original])
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        self.apply(edit)
        current, previous = self.article(subject)["rule_evaluations"]
        self.assertEqual(previous, original)
        self.assertEqual(current["status"], "failed")
        self.assertEqual([r["code"] for r in current["result"]["reasons"]],
                         ["CONDITION_MET", "CONDITION_UNMET", "CONDITION_UNMET"])

    def test_policy_cannot_bypass_write_authority_or_publish_unfinished_direct_checks(self):
        from .test_wiki_expressions import call, quantity
        from .models import WikiRuleEvaluation
        account = provision("read-only-checks")
        WorldAccess.objects.create(world_id=self.world, account=account, role="editor", capabilities=[], enabled=True)
        reader, token = self.sign_in(account)
        owner = self.entry("Handling rule", "place")
        revision = self._save_lantern_limit(owner, call("O03.LE", quantity("500", "kg"), quantity("500", "kg")))
        for policy in ("strict", "flag"):
            subject = self.entry(f"Cargo {policy}", "item")
            command = {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject,
                       "tick": 0, "policy": policy}
            for candidate in (command, {"op": "set_rule_policy", "policy": policy}):
                self.assertEqual(self.post(candidate, browser=reader, token=token).status_code, 403)
            self.assertEqual(self.post({**command, "tick": -1}).status_code, 400)
            self.assertEqual(self.post({**command, "revision_id": str(uuid4())}).status_code, 404)
            key = uuid4()
            with override_settings(WIKI_INTERACTIVE_NODES=1):
                result = self.post(command, key=key)
            self.assertEqual(result.status_code, 202, result.json())
            for _ in range(10):
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, self.edit)
                self.assertFalse(WikiRuleEvaluation.objects.filter(subject_id=subject).exists())
                result = self.post(command, key=key)
                if result.status_code != 202:
                    break
            self.assertEqual(result.status_code, 200, result.json())
            self.edit = result.json()["edit_counter"]
            finding, = self.article(subject)["rule_evaluations"]
            self.assertEqual(finding["status"], "passed")

    def test_both_policies_preserve_paged_mass_and_outside_history(self):
        from copy import deepcopy
        from .test_wiki_expressions import call, literal, quantity
        from .models import WikiAssertion, WikiRuleRevision

        for policy in ("strict", "flag"):
            with self.subTest(policy=policy):
                self.apply({"op": "set_rule_policy", "policy": policy})
                owner = self.entry(f"Lift charter {policy}", "place")
                subject = self.entry(f"Parcel {policy}", "item")
                mass = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg"))
                groups = [call("O04", *(call("O03.EQ", quantity("1", "kg"), quantity("1", "kg"))
                                        for _ in range(10))) for _ in range(10)]
                groups[-1]["args"][-1] = call("O03.LE", mass, quantity("0.5", "tonne"))
                definition = {"family": str(uuid4()), "entry": owner, "purpose": "feasibility",
                    "result_domain": "feasibility", "roles": {"subject": "item"}, "source": [],
                    "registry": RATING_REGISTRY_V1, "expression": call("O04", *groups),
                    "effective": {"kind": "constraints", "terms": [{"kind": "upper", "tick": 10, "inclusive": False}]}}
                save = {"op": "save_definition_revision", "version": 1, "supersedes": None,
                        "definition": definition, "policy": policy}
                revision = self.apply(save)
                check = {"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject,
                         "tick": 9, "policy": policy}
                self.apply({**check, "tick": 10})
                self.apply(check)
                initial = self.article(subject)["rule_evaluations"]
                self.assertEqual([row["status"] for row in initial], ["unresolved", "outside"])
                fact = self.fact(subject, "mass_kg", "500")
                passed = self.article(subject)["rule_evaluations"][0]
                self.assertEqual(passed["status"], "passed")
                self.assertEqual(len(passed["result"]["reasons"]), 111)
                self.apply(check)
                history = self.article(subject)["rule_evaluations"]
                correction = {"op": "correct_fact", "assertion_id": fact, "value": "501"}
                if policy == "strict":
                    refused = self.post(correction)
                    self.assertEqual(refused.status_code, 422, refused.json())
                    self.assertEqual(WikiAssertion.objects.get(pk=fact).value, "500")
                    self.assertEqual(self.article(subject)["rule_evaluations"], history)
                else:
                    self.apply(correction)
                    failed = self.article(subject)["rule_evaluations"][:2]
                    self.assertEqual([row["status"] for row in failed], ["failed", "failed"])
                    for row in failed:
                        self.assertEqual(row["result"]["reasons"][108]["code"], "CONDITION_UNMET")
                revised = deepcopy(definition)
                revised["effective"]["terms"][0]["tick"] = 9
                change = {**save, "definition": revised, "supersedes": revision}
                invalid = self.post({**change, "definition": {**revised, "source": [{"kind": "source", "id": subject}]}})
                self.assertIn(invalid.status_code, (404, 422), invalid.json())
                self.assertEqual(WikiRuleRevision.objects.filter(family_id=definition["family"]).count(), 1)
                before_revision = self.article(subject)["rule_evaluations"]
                successor = self.apply(change)
                reopened = self.article(subject)["rule_evaluations"]
                # At 9 the earlier v1 rule still governs. At 10 neither applies.
                self.assertEqual((reopened[0]["tick"], reopened[0]["status"]), (10, "outside"))
                self.assertEqual(reopened[0]["result"]["revisions"], [successor])
                self.assertEqual(reopened[1:], before_revision)
                self.assertEqual(reopened[-2:], initial)

    def test_strict_mass_rechecks_resume_without_publishing_partial_answers(self):
        self._verify_mass_continuation("strict")

    def test_flag_mass_rechecks_resume_without_publishing_partial_answers(self):
        self._verify_mass_continuation("flag")

    def _verify_mass_continuation(self, policy):
        from .test_wiki_expressions import call, literal, quantity

        subject = self.entry("Suspended cargo", "item")
        for limit in ("500", "510"):
            owner = self.entry(f"Lift {limit}", "place")
            mass = call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg"))
            revision = self._save_lantern_limit(owner, call("O03.LE", mass, quantity(limit, "kg")))
            self.apply({"op": "record_rule_evaluation", "revision_id": revision,
                        "subject_id": subject, "tick": 0, "policy": policy})
        self.apply({"op": "set_rule_policy", "policy": policy})
        original = self.article(subject)["rule_evaluations"]
        self.assertEqual([r["status"] for r in original], ["unresolved", "unresolved"])
        edit = {"op": "record_fact", "entry_id": subject, "field": "mass_kg", "value": "500", "from_tick": 0}
        before, key = self.edit, uuid4()
        with override_settings(WIKI_INTERACTIVE_CHECKS=1, WIKI_WORK_CHECKS=1):
            response = self.post(edit, key=key)
            self.assertEqual(response.status_code, 202, response.json())
            for _ in range(12):
                pending = response.json()["pending"]
                self.assertTrue(pending["id"])
                self.assertGreaterEqual(pending["processed"], 0)
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter, before)
                self.assertEqual(self.article(subject)["rule_evaluations"], original)
                response = self.post(edit, key=key)
                if response.status_code != 202:
                    break
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["edit_counter"], before + 1)
        self.assertEqual(self.post(edit, key=key, expected=before).json(), response.json())
        rows = self.article(subject)["rule_evaluations"]
        self.assertEqual([r["status"] for r in rows], ["passed", "passed", "unresolved", "unresolved"])
        self.assertEqual(rows[2:], original)

    def _save_lantern_limit(self, owner, expression):
        definition = {"family": str(uuid4()), "entry": owner, "purpose": "feasibility", "result_domain": "feasibility",
                      "roles": {"subject": "item"}, "effective": {"kind": "constraints", "terms": [
                          {"kind": "lower", "tick": 0, "inclusive": True}]},
                      "expression": expression, "registry": RATING_REGISTRY_V1, "source": []}
        return self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                           "definition": definition, "policy": "strict"})

    def test_operational_truth_survives_reason_page_boundary(self):
        from .test_wiki_expressions import call, quantity
        from .wiki_rule_wire import rule_validator

        owner = self.entry("Lantern charter", "place")
        for count in (111, 99, 100, 101):
            for passed in (True, False):
                with self.subTest(count=count, passed=passed):
                    subject = self.entry(f"Jade lantern {count} {passed}", "item")
                    # Ten inner groups plus the root each contribute one reason.
                    leaves = [call("O03.EQ", quantity("1", "kg"), quantity("1", "kg"))
                              for _ in range(count - 11)]
                    if not passed:
                        leaves[-1]["args"][1]["value"]["decimal"] = "2"
                    groups = [call("O04", *leaves[i * 9:(i + 1) * 9]) for i in range(9)]
                    groups.append(call("O04", *leaves[81:]))
                    revision = self._save_lantern_limit(owner, call("O04", *groups))
                    self.apply({"op": "record_rule_evaluation", "revision_id": revision,
                                "subject_id": subject, "tick": 0, "policy": "flag"})
                    check = self.article(subject)["rule_evaluations"][0]
                    result = check["result"]
                    self.assertEqual(check["status"], "passed" if passed else "failed")
                    self.assertEqual(result["computation"], "complete")
                    self.assertEqual(len(result["reasons"]), count)
                    for operand in ("actual", "expected"):
                        self.assertEqual(result["reasons"][-1][operand], {"kind": "boolean", "value": True})
                    if not passed:
                        decisive = next(reason for reason in result["reasons"] if reason["clause"] == leaves[-1]["clause"])
                        self.assertEqual(decisive["actual"], {"kind": "quantity", "decimal": "1", "unit": "kg"})
                        self.assertEqual(decisive["expected"], {"kind": "quantity", "decimal": "2", "unit": "kg"})
                    self.assertEqual(len({reason["id"] for reason in result["reasons"]}), count)
                    self.assertTrue(rule_validator("Result").is_valid(result))

    def test_operational_rules_reuse_units_coverage_and_immutable_findings(self):
        from .test_wiki_expressions import call, literal, quantity
        from .wiki_rule_wire import rule_validator

        owner = self.entry("Crossing authority", "group")
        subject = self.entry("Relief van", "item")
        mass = self.fact(subject, "mass_kg", "500", source="Weighbridge")
        expression = call("O03.LE", call("O02", subject={"kind": "role", "name": "subject"},
                                       field=literal("text", value="mass_kg")), quantity("0.5", "tonne"))
        definition = {"family": str(uuid4()), "entry": owner, "purpose": "feasibility", "result_domain": "feasibility",
                      "roles": {"subject": "item"}, "effective": {"kind": "constraints", "terms": [
                          {"kind": "lower", "tick": 0, "inclusive": True}]},
                      "expression": expression, "registry": RATING_REGISTRY_V1, "source": []}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                               "definition": definition, "policy": "strict"})
        check = self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0})
        original = self.article(subject)["rule_evaluations"][0]
        self.assertEqual(original["id"], check)
        self.assertEqual(original["status"], "passed")
        self.assertTrue(rule_validator("Result").is_valid(original["result"]), original["result"])
        self.assertEqual(original["snapshots"][0]["value"], "500")
        self.apply({"op": "correct_fact", "assertion_id": mass, "value": "600"})
        current, archived = self.article(subject)["rule_evaluations"]
        self.assertEqual(current["status"], "failed")
        self.assertEqual(current["check_id"], archived["check_id"])
        self.assertEqual(archived, original)
        rejected = self.post({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0})
        self.assertEqual(rejected.status_code, 422, rejected.json())
        missing = self.entry("Unweighed van", "item")
        self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": missing, "tick": 0, "policy": "flag"})
        self.assertEqual(self.article(missing)["rule_evaluations"][0]["status"], "unresolved")
        self.fact(missing, "mass_kg", "450")
        self.assertEqual(self.article(missing)["rule_evaluations"][0]["status"], "passed")
        invalid = {**definition, "family": str(uuid4()), "expression": call("O03.LE", quantity("1", "kg"), quantity("1", "cm"))}
        self.assertEqual(self.post({"op": "save_definition_revision", "version": 1, "supersedes": None,
                                   "definition": invalid, "policy": "flag"}).status_code, 422)

        role = self.entry("Bridge operator", "role")
        actor = self.entry("Mira", "person")
        register = self.entry("Credential register", "source")
        coverage = call("O03.EQ", call("O02", subject=literal("ref", ref={"id": register, "kind": "source"}),
                                       field=literal("text", value="status")), literal("text", value="Complete"))
        credential = call("O07", subject={"kind": "role", "name": "subject"}, field=literal("text", value="role"),
                          qualifier=literal("ref", ref={"id": owner, "kind": "group"}),
                          target=literal("ref", ref={"id": role, "kind": "role"}), coverage=coverage)
        authorization = {**definition, "family": str(uuid4()), "purpose": "compliance", "result_domain": "compliance",
                         "roles": {"subject": "character"}, "expression": credential,
                         "source": [{"id": register, "kind": "source"}]}
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                               "definition": authorization, "policy": "strict"})
        self.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": actor, "tick": 0, "policy": "flag"})
        self.assertEqual(self.article(actor)["rule_evaluations"][0]["status"], "unresolved")
        self.fact(register, "status", "Complete")
        self.assertEqual(self.article(actor)["rule_evaluations"][0]["status"], "failed")
        self.fact(actor, "role", role, qualifier_id=owner, citation_id=register)
        current = self.article(actor)["rule_evaluations"][0]
        self.assertEqual(current["status"], "passed")
        self.assertTrue(rule_validator("Result").is_valid(current["result"]), current["result"])
        self.assertNotIn("rule_evaluations", self.article(actor, observer=actor))

    def _repair_fixture(self, *, private=False):
        ability = self.entry("Ward Step", "ability")
        holder = self.entry("Mira", "person")
        a = self.entry("Focus", "trait")
        b = self.entry("Ward", "trait")
        self.fact(holder, "actual_rating", "5", qualifier_id=a, until_tick=10)
        self.fact(holder, "actual_rating", "5", qualifier_id=b, until_tick=10)
        source = self.entry("Training ledger", "source", author_only=private)
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict",
                    "definition": {"family": str(uuid4()), "entry": ability, "purpose": "acquisition",
                        "roles": {"holder": "character"}, "registry": RATING_REGISTRY_V1, "source": [],
                        "expression": ward_step_expression(a, b), "effective": {"kind": "constraints", "terms": [
                            {"kind": "lower", "tick": 0, "inclusive": True}]}}})
        grant = self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability,
                            "learned_at": 2, "policy": "flag"})
        evaluation = self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
        edit = {"subject": {"id": holder, "kind": "character"}, "field": "actual_rating",
                "qualifier": {"id": b, "kind": "trait"}, "action": "set",
                "value": {"kind": "quantity", "decimal": "10", "unit": "rating_level"},
                "effective": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 2}]}}
        command = {"op": "apply_repair", "version": 1, "base_evaluation": evaluation["id"],
                   "edits": [edit], "policy": "strict", "source": {"id": source, "kind": "source"}}
        return ability, holder, a, b, source, grant, evaluation, command

    def test_reviewed_rating_repair_history_retry_stale_and_policy(self):
        from copy import deepcopy
        from .models import WikiAssertion, WikiRepairApplication
        _, holder, _, b, source, _, original, command = self._repair_fixture()
        baseline = list(WikiAssertion.objects.filter(entry_id=holder).values())
        unsourced = {key: value for key, value in command.items() if key != "source"}
        for policy in ("strict", "flag"):
            rejected = self.post({**unsourced, "policy": policy})
            self.assertEqual(rejected.status_code, 422, rejected.json())
            self.assertEqual(rejected.json()["field_errors"][0]["code"], "REPAIR_SOURCE_REQUIRED")
            self.assertIn("source", rejected.json()["field_errors"][0]["message"])
        invalid = deepcopy(command)
        invalid["edits"].append({**invalid["edits"][0], "field": "arbitrary_override"})
        self.assertEqual(self.post(invalid).status_code, 422)
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=holder).values()), baseline)
        self.assertEqual(WikiRepairApplication.objects.count(), 0)
        insufficient = deepcopy(command)
        insufficient["edits"][0]["value"]["decimal"] = "6"
        self.assertEqual(self.post(insufficient).status_code, 422)
        self.assertEqual(list(WikiAssertion.objects.filter(entry_id=holder).values()), baseline)
        key, before = uuid4(), self.edit
        response = self.post(command, key=key)
        self.assertEqual(response.status_code, 200, response.json())
        self.edit = response.json()["edit_counter"]
        self.assertEqual(self.post(command, key=key, expected=before).json(), response.json())
        self.assertEqual(self.post({**command, "policy": "flag"}, key=key, expected=before).status_code, 409)
        self.assertEqual(self.post(command, expected=before).status_code, 409)
        self.assertEqual(self.post(command).status_code, 409)
        application = WikiRepairApplication.objects.get(pk=response.json()["record_id"])
        self.assertEqual(str(application.receipt_id), response.json()["receipt_id"])
        self.assertEqual(str(application.source_id), source)
        self.assertEqual(application.before_state[0]["value"], "5")
        grant = self.article(holder, 2)["learned_abilities"][0]
        self.assertEqual([item["status"] for item in grant["evaluations"]], ["passed", "failed"])
        self.assertEqual(grant["evaluations"][1], original)
        self.assertEqual(grant["repairs"][0]["id"], str(application.pk))
        def rating(at):
            return next(item["value"] for item in self.article(holder, at)["values"]
                        if item["field"] == "actual_rating" and item.get("qualifier_id") == b)
        self.assertEqual([rating(at) for at in (1, 2, 3, 9)], ["5", "10", "5", "5"])
        point = WikiAssertion.objects.get(entry_id=holder, field="actual_rating", qualifier_id=b, from_tick=2)
        self.assertEqual((point.until_tick, str(point.citation_id)), (3, source))
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        denied = self.post({"op": "correct_fact", "assertion_id": str(point.pk), "value": "5"})
        self.assertEqual(denied.status_code, 422, denied.json())
        point.refresh_from_db()
        self.assertEqual(point.value, "10")
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        self.apply({"op": "correct_fact", "assertion_id": str(point.pk), "value": "5"})
        self.assertEqual(self.article(holder, 2)["learned_abilities"][0]["evaluations"][0]["status"], "failed")
        outside, token = self.sign_in(provision("unauthorized-repair-writer"))
        self.assertEqual(self.post(command, browser=outside, token=token).status_code, 404)

    def test_access_repair_requires_assignment_followups_and_preserves_occurrences(self):
        from .models import WikiAbilityAssignment, WikiLearnedAbility, WikiRepairApplication
        ability, holder, a, b, _, grant_id, original, command = self._repair_fixture()
        replacement = self.entry("Tarin", "person")
        for trait in (a, b):
            self.fact(replacement, "actual_rating", "10", qualifier_id=trait)
        replacement_grant = self.apply({"op": "record_learned_ability", "character_id": replacement,
                                       "ability_id": ability, "learned_at": 0})
        assignment = self.apply({"op": "record_ability_assignment", "grant_id": grant_id,
                                 "name": "Required practice", "tick": 4, "required": True})
        event = self.apply({"op": "record_event", "name": "Witnessed Ward Step", "tick": 2,
                            "ability_use": {"ability_id": ability, "actor_id": holder}})
        occurred = WikiEvent.objects.get(pk=event)
        before_event = (occurred.pk, occurred.tick, occurred.ability_id, occurred.performed_by_id)
        ending = {"subject": {"id": grant_id, "kind": "grant"}, "field": "ability_access", "qualifier": None,
                  "action": "end", "value": None, "effective": {"kind": "constraints", "terms": [
                      {"kind": "lower", "tick": 3, "inclusive": True}]}}
        target = {"subject": {"id": assignment, "kind": "ability_assignment"}, "field": "assigned_grant",
                  "qualifier": None, "action": "set", "value": {"kind": "ref", "ref": {"id": replacement_grant, "kind": "grant"}},
                  "effective": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 4}]}}
        plan = {**command, "edits": [ending]}
        self.assertEqual(self.post(plan).status_code, 422)
        cancelled = {**target, "field": "assignment", "action": "remove", "value": None}
        self.assertEqual(self.post({**plan, "edits": [ending, cancelled]}).status_code, 422)
        self.assertIsNone(WikiLearnedAbility.objects.get(pk=grant_id).ended_at)
        self.assertEqual(str(WikiAbilityAssignment.objects.get(pk=assignment).grant_id), grant_id)
        repair = self.apply({**plan, "edits": [ending, target]})
        self.assertEqual(WikiLearnedAbility.objects.get(pk=grant_id).ended_at, 3)
        self.assertEqual(str(WikiAbilityAssignment.objects.get(pk=assignment).grant_id), replacement_grant)
        self.assertEqual(self.article(holder, 4)["learned_abilities"][0]["evaluations"], [original])
        occurred.refresh_from_db()
        self.assertEqual((occurred.pk, occurred.tick, occurred.ability_id, occurred.performed_by_id), before_event)
        self.assertEqual(len(WikiRepairApplication.objects.get(pk=repair).before_state), 2)

    def test_flagged_commitment_reopens_and_accepts_reassignment_followup(self):
        from .models import WikiAbilityAssignment, WikiRepairApplication
        from .wiki_repairs import explore_grant_repairs
        ability, holder, a, b, _, grant, original, command = self._repair_fixture()
        replacement = self.entry("Tarin", "person")
        for trait in (a, b):
            self.fact(replacement, "actual_rating", "10", qualifier_id=trait)
        self.apply({"op": "record_learned_ability", "character_id": replacement, "ability_id": ability, "learned_at": 0})
        assignment = self.apply({"op": "record_ability_assignment", "grant_id": grant,
                                 "name": "Required practice", "tick": 4, "required": True})
        tree = explore_grant_repairs(self.world, self.owner.pk, original["id"], self.edit, 3, False)
        cancellation = next(option for option in tree["options"] if option["description"] == "Cancel assignment")
        self.apply({**command, "edits": cancellation["edits"], "policy": "flag"})
        self.assertTrue(WikiAbilityAssignment.objects.get(pk=assignment).cancelled)
        reopened = explore_grant_repairs(self.world, self.owner.pk, original["id"], self.edit, 3, False)
        followup = next(option for option in reopened["options"] if option["description"] == "Reassign to Tarin")
        self.assertEqual(len(followup["edits"]), 1)
        self.apply({**command, "edits": followup["edits"]})
        saved = WikiAbilityAssignment.objects.get(pk=assignment)
        self.assertEqual(str(saved.grant.character_id), replacement)
        self.assertFalse(saved.cancelled)
        self.assertEqual(WikiRepairApplication.objects.filter(base_evaluation_id=original["id"]).count(), 2)
        self.assertEqual(self.article(holder, 4)["learned_abilities"][0]["evaluations"], [original])

    def test_point_repair_at_interval_start_preserves_future_and_private_evidence(self):
        from .models import WikiAssertion
        _, holder, _, b, source, grant, _, command = self._repair_fixture(private=True)
        self.apply({"op": "correct_learned_ability", "learned_ability_id": grant, "learned_at": 0, "policy": "flag"})
        command["base_evaluation"] = self.article(holder, 0)["learned_abilities"][0]["evaluations"][0]["id"]
        command["edits"][0]["effective"]["terms"][0]["tick"] = 0
        self.apply(command)
        point = WikiAssertion.objects.get(entry_id=holder, field="actual_rating", qualifier_id=b, from_tick=0)
        tail = WikiAssertion.objects.get(entry_id=holder, field="actual_rating", qualifier_id=b, from_tick=1)
        self.assertEqual((point.value, point.until_tick, point.author_only, str(point.citation_id)), ("10", 1, True, source))
        self.assertEqual((tail.value, tail.until_tick, tail.author_only), ("5", 10, False))

    def test_world_strict_policy_rejects_new_canon_conflicts(self):
        subject = self.entry("Relief bridge")
        self.fact(subject, "status", "Open")
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        response = self.post({"op": "record_fact", "entry_id": subject, "field": "status", "value": "Closed", "from_tick": 0})
        self.assertEqual(response.status_code, 422, response.json())
        self.assertEqual(self.values(subject, 0)["status"], "Open")
        self.apply({"op": "set_rule_policy", "policy": "flag"})
        self.fact(subject, "status", "Closed")
        self.assertEqual(self.values(subject, 0)["status"], "conflict")

    def test_absent_quest_award_rechecks_existing_grant(self):
        holder = self.entry("Mira", "person")
        ability = self.entry("Ward Step", "ability")
        issuer = self.entry("Guild", "group")
        source = self.entry("Ledger", "source")
        a = self.entry("Focus", "trait")
        b = self.entry("Ward", "trait")
        for trait in (a, b):
            self.fact(holder, "actual_rating", "5", qualifier_id=trait)
        expression = {"kind": "call", "operator": "O14", "clause": str(uuid4()),
                      "args": [ward_step_expression(a, b)], "bindings": {
                          "issuer": {"kind": "const", "value": {
                              "kind": "ref", "ref": {"id": issuer, "kind": "group"}}}}}
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict",
                    "definition": {"family": str(uuid4()), "entry": ability, "purpose": "acquisition",
                                   "roles": {"holder": "character"}, "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
                                   "expression": expression, "registry": RATING_REGISTRY_V1, "source": []}})
        self.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability,
                    "learned_at": 2, "policy": "flag"})
        self.apply({"op": "record_quest_award", "ability_id": ability, "holder_id": holder,
                    "issuer_id": issuer, "source_id": source, "from_tick": 3})
        self.assertEqual(len(self.article(holder, 2)["learned_abilities"][0]["evaluations"]), 1)
        award = self.apply({"op": "record_quest_award", "ability_id": ability, "holder_id": holder,
                            "issuer_id": issuer, "source_id": source, "from_tick": 2})
        current, earlier = self.article(holder, 2)["learned_abilities"][0]["evaluations"]
        self.assertEqual((current["status"], earlier["status"]), ("passed", "failed"))
        self.assertEqual(current["rules"][0]["quest_award"]["award_id"], award)

    def test_wiki_lookup_normalizes_names_and_aliases_and_accepts_a_visible_id(self):
        title = self.entry("Cafe\u0301\u00a0\u2009Road", "place")
        alias = self.entry("South gate", "person")
        self.fact(alias, "alias", "Cafe\u0301    Road")
        found = self.browser.get(self.path + "/search", {"q": "Café Road"})
        self.assertEqual(found.status_code, 200, found.json())
        self.assertEqual({item["id"] for item in found.json()["entries"]}, {title, alias})
        address = self.browser.get(self.path + "/search", {"q": title[:8]})
        self.assertEqual([row["id"] for row in address.json()["entries"]], [title])
        self.assertEqual(address.json()["entries"][0]["name"], "Caf\u00e9\u00a0\u2009Road")
        self.assertEqual(WikiEntry.objects.get(pk=title).name, address.json()["entries"][0]["name"])

    def test_alias_search_and_relationship_history_with_an_undated_event(self):
        subject = self.entry("Amara Bell", "person")
        parent = self.entry("Rene Bell", "person")
        source = self.entry("Family papers", "source")
        event = self.apply({
            "op": "record_event", "name": "Read family papers", "tick": None, "date_precision": "unknown",
        })
        parent_claim = self.apply({
            "op": "record_claim", "entry_id": subject, "field": "parent", "value": parent,
            "tick": None, "date_precision": "unknown", "citation_id": source, "anchor_event_id": event,
        })
        alias = 'Amara "Blue" Bell'
        self.fact(subject, "alias", alias)
        self.apply({
            "op": "record_claim", "entry_id": subject, "field": "alias", "value": alias,
            "tick": None, "date_precision": "unknown", "citation_id": source,
        })
        results = self.browser.get(self.path + "/search", {"q": '"blue"'}).json()["entries"]
        self.assertEqual([item["id"] for item in results], [subject])

        def overview(entry_id):
            return self.browser.get(self.path + "/entries/" + entry_id, {"overview": "true"}).json()["article"]

        outgoing = overview(subject)
        self.assertEqual(outgoing["relationship_history"], [{
            "id": parent_claim, "field": "parent", "outgoing": True, "other_id": parent,
            "qualifier_id": None, "citation_id": source, "kind": "claim", "start": None, "end": None,
            "tick": None, "anchor_event_id": event,
        }])
        self.assertEqual(next(item for item in outgoing["claims"] if item["id"] == parent_claim)["anchor_event_id"], event)
        self.assertEqual([item["id"] for item in outgoing["events"]], [event])
        incoming = overview(parent)["relationship_history"][0]
        self.assertEqual((incoming["outgoing"], incoming["other_id"]), (False, subject))
        self.assertEqual(self.article(subject)["family"]["parents"], [])
        self.assertNotIn("relationship_history", self.article(subject))

        invalid_group = self.apply({"op": "record_event_group", "name": "Archive"})
        _, foreign = create_world(self.owner.pk, uuid4(), "Unrelated archive")
        other_wiki = WikiWorld.objects.create(world_id=foreign["world"]["id"])
        foreign_event = WikiEvent.objects.create(wiki=other_wiki, name="Open foreign archive", date_precision="unknown")
        correction = {"op": "correct_claim", "claim_id": parent_claim, "value": parent}
        self.assertEqual(self.post({**correction, "anchor_event_id": invalid_group}).status_code, 422)
        self.assertEqual(self.post({**correction, "anchor_event_id": str(foreign_event.pk)}).status_code, 422)
        self.apply(correction)
        self.assertEqual(overview(subject)["relationship_history"][0]["anchor_event_id"], event)
        self.apply({**correction, "anchor_event_id": None})
        self.assertIsNone(overview(subject)["relationship_history"][0]["anchor_event_id"])
        self.assertEqual(overview(subject)["events"], [])

    def upload_map(self, content, *, key=None, browser=None, token=None):
        return (browser or self.browser).post(
            self.path + "/maps/uploads",
            {"image": SimpleUploadedFile("chart.png", content, content_type="image/png")},
            headers={"X-CSRFToken": token or self.token, "Idempotency-Key": str(key or uuid4())},
        )

    @staticmethod
    def map_image_bytes(color="navy", image_format="PNG"):
        with BytesIO() as stream:
            Image.new("RGB", (24, 16), color).save(stream, format=image_format)
            return stream.getvalue()

    def test_image_maps_attach_to_stable_entries_and_protect_media(self):
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            map_id = self.entry("Historic chart", "map")
            self.fact(map_id, "asset_location", "archive/old-chart.png", start=0)
            observer = self.entry("Harbor pilot", "person")
            media_url = self.path + "/maps/" + map_id + "/image"
            content = self.map_image_bytes(image_format="JPEG")
            upload_key = uuid4()
            staged = self.upload_map(content, key=upload_key)
            self.assertEqual(staged.status_code, 200, staged.json())
            upload_id = staged.json()["upload_id"]
            self.assertEqual(self.upload_map(content, key=upload_key).json(), staged.json())
            self.assertEqual(self.upload_map(self.map_image_bytes(), key=upload_key).status_code, 409)
            self.assertEqual(self.browser.get(media_url).status_code, 404)
            self.assertNotIn("image_map", self.article(map_id))

            command = {"op": "attach_map_image", "map_id": map_id, "upload_id": upload_id}
            before = self.edit
            change_key = uuid4()
            saved = self.post(command, key=change_key)
            self.assertEqual(saved.status_code, 200, saved.json())
            self.assertEqual(saved.json()["record_id"], map_id)
            self.edit = saved.json()["edit_counter"]
            self.assertEqual(self.post(command, expected=before, key=change_key).json(), saved.json())
            self.assertEqual(self.values(map_id, 0)["asset_location"], "archive/old-chart.png")
            article = self.browser.get(self.path + "/entries/" + map_id, {"overview": "true"}).json()["article"]
            self.assertEqual(article["image_map"], {"width": 24, "height": 16, "pins": []})

            response = self.browser.get(media_url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "image/jpeg")
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(b"".join(response.streaming_content), content)
            self.assertEqual(Client().get(media_url).status_code, 401)
            stranger, _ = self.sign_in(provision("map-stranger"))
            self.assertEqual(stranger.get(media_url).status_code, 404)
            self.assertEqual(self.browser.get(media_url, {"at": 0, "view_as": observer}).status_code, 404)
            self.discover(map_id, observer)
            self.assertNotIn("image_map", self.article(map_id, observer=observer))

            editor = provision("map-reader")
            WorldAccess.objects.create(world_id=self.world, account=editor, role="editor", capabilities=[], enabled=True)
            read_only, token = self.sign_in(editor)
            response = read_only.get(media_url)
            self.assertEqual(response.status_code, 200)
            response.close()
            self.assertEqual(self.upload_map(content, browser=read_only, token=token).status_code, 403)

    def test_map_pins_keep_coordinates_and_reject_foreign_targets(self):
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            upload = self.upload_map(self.map_image_bytes()).json()["upload_id"]
            map_id = self.apply({"op": "create_image_map", "name": "Coast map", "upload_id": upload})
            place_id = self.entry("Ferry terminal")
            item_id = self.entry("Survey weight", "item")
            _, other = create_world(self.owner.pk, uuid4(), "Other coast")
            foreign = WikiEntry.objects.create(
                wiki=WikiWorld.objects.create(world_id=other["world"]["id"]), name="Foreign site", kind="place",
            )
            pin = {
                "op": "save_map_pin", "map_id": map_id, "label": "Departure", "place_id": place_id,
                "x": 0.125, "y": 1,
            }
            pin_id = self.apply(pin)
            extra_id = self.apply({**pin, "label": "Unlinked point", "place_id": None})
            self.assertEqual(self.post({**pin, "place_id": str(foreign.pk)}).status_code, 422)
            self.assertEqual(self.post({**pin, "place_id": item_id}).status_code, 422)
            for x in (-0.01, 1.01, True, "0.25"):
                self.assertEqual(self.post({**pin, "x": x}).status_code, 400)
            self.assertEqual(self.post({**pin, "map_id": place_id}).status_code, 422)
            self.assertEqual(WikiMapPin.objects.filter(map_entry_id=map_id).count(), 2)
            self.assertEqual(self.apply({**pin, "pin_id": pin_id, "label": "Board here", "x": 0.375}), pin_id)
            self.apply({"op": "remove_map_pin", "map_id": map_id, "pin_id": extra_id})
            self.assertEqual(self.article(map_id)["image_map"]["pins"], [{
                "id": pin_id, "label": "Board here", "place_id": place_id, "x": 0.375, "y": 1,
            }])

    def test_map_staging_validates_images_and_reclaims_expired_uploads(self):
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            self.assertEqual(self.upload_map(b"Not a chart").status_code, 422)
            with BytesIO() as stream:
                Image.new("RGB", (24, 16), "navy").save(
                    stream, format="MPO", save_all=True, append_images=[Image.new("RGB", (24, 16), "green")],
                )
                response = self.upload_map(stream.getvalue())
                self.assertEqual(response.status_code, 422, response.content)
                self.assertIn("still PNG or JPEG", response.json()["field_errors"][0]["message"])
            self.assertFalse(WikiMapImage.objects.exists())
            content = self.map_image_bytes()
            staging = self.upload_map(content)
            self.assertEqual(staging.status_code, 200, staging.json())
            expired = WikiMapImage.objects.get(pk=staging.json()["upload_id"])
            expired.created_at = timezone.now() - timedelta(days=8)
            expired.save(update_fields=["created_at"])
            command = {"op": "create_image_map", "name": "Expired map", "upload_id": str(expired.pk)}
            self.assertEqual(self.post(command).status_code, 422)
            self.assertFalse(WikiEntry.objects.filter(name="Expired map").exists())
            staging = self.upload_map(content)
            self.assertEqual(staging.status_code, 200, staging.json())
            self.assertFalse(WikiMapImage.objects.filter(pk=expired.pk).exists())
            self.assertFalse(default_storage.exists(expired.storage_key))
            command["upload_id"] = staging.json()["upload_id"]
            self.assertEqual(self.post(command, expected=self.edit + 1).status_code, 409)
            self.assertFalse(WikiEntry.objects.filter(name="Expired map").exists())
            self.assertTrue(self.apply({**command, "name": "Recovered chart"}))

    def test_map_disposal_retries_without_affecting_the_new_upload(self):
        from .wiki_map_storage import drain_map_image_disposal

        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            expired = WikiMapImage.objects.get(pk=self.upload_map(self.map_image_bytes()).json()["upload_id"])
            WikiMapImage.objects.filter(pk=expired.pk).update(created_at=timezone.now() - timedelta(days=8))
            image = self.map_image_bytes("olive")
            key = uuid4()
            delete = default_storage.delete

            def fail_old_deletion(path):
                if path == expired.storage_key:
                    raise OSError("Injected file disposal failure")
                return delete(path)

            with patch.object(default_storage, "delete", side_effect=fail_old_deletion):
                saved = self.upload_map(image, key=key)
            self.assertEqual(saved.status_code, 200, saved.content)
            self.assertEqual(self.upload_map(image, key=key).json(), saved.json())
            self.assertTrue(default_storage.exists(expired.storage_key))
            self.assertFalse(WikiMapImage.objects.filter(pk=expired.pk).exists())
            self.assertTrue(WikiMapImageDisposal.objects.filter(pk=expired.storage_key).exists())
            article = self.apply({"op": "create_image_map", "name": "Estuary", "upload_id": saved.json()["upload_id"]})
            WikiMapImageDisposal.objects.filter(pk=expired.storage_key).update(available_at=timezone.now())
            drain_map_image_disposal()
            drain_map_image_disposal()
            self.assertFalse(default_storage.exists(expired.storage_key))
            self.assertFalse(WikiMapImageDisposal.objects.filter(pk=expired.storage_key).exists())
            response = self.browser.get(self.path + "/maps/" + article + "/image")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), image)

    def test_map_image_attachment_and_replay_check_the_stored_bytes(self):
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            image = self.map_image_bytes()
            key = uuid4()
            saved = self.upload_map(image, key=key)
            self.assertEqual(saved.status_code, 200, saved.content)
            staged = WikiMapImage.objects.get(pk=saved.json()["upload_id"])
            command = {"op": "create_image_map", "name": "Estuary", "upload_id": str(staged.pk)}
            default_storage.delete(staged.storage_key)
            self.assertEqual(self.upload_map(image, key=key).status_code, 422)
            self.assertEqual(self.post(command).status_code, 422)
            with default_storage.open(staged.storage_key, "wb") as stored:
                stored.write(self.map_image_bytes("olive"))
            self.assertEqual(self.upload_map(image, key=key).status_code, 422)
            self.assertEqual(self.post(command).status_code, 422)
            staged.refresh_from_db()
            self.assertIsNone(staged.entry_id)
            self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world, name="Estuary").exists())

    def test_workspace_overviews_and_dates_preserve_legacy_facts(self):
        person = self.entry("Surveyor", "person", overview="A surveyor working on the coast.")
        fact_id = self.fact(person, "description", "Description recorded in the original account.", start=0)
        self.fact(person, "height_cm", 180, start=7)
        self.apply({"op": "update_overview", "entry_id": person, "overview": "Revised biography."})

        url = self.path + "/entries/" + person
        summary = self.browser.get(url, {"overview": "true"}).json()
        self.assertIsNone(summary["at"])
        self.assertEqual(summary["article"]["overview"], "Revised biography.")
        self.assertNotIn("values", summary["article"])
        self.assertNotIn("age_years", summary["article"])
        fact = next(row for row in summary["article"]["assertions"] if row["id"] == fact_id)
        self.assertEqual(fact["value"], "Description recorded in the original account.")
        self.assertEqual(self.values(person, 0)["description"], fact["value"])
        self.assertEqual(self.values(person, 7)["height_cm"], 180)
        self.assertEqual(self.browser.get(url).json()["at"], 0)
        self.assertEqual(self.browser.get(url, {"overview": "true", "at": 0}).status_code, 400)

        incomplete = self.post({
            "op": "create_entry", "name": "Undated facts", "kind": "person", "overview": "",
            "initial_values": [{"field": "height_cm", "value": 180}],
        })
        self.assertEqual(incomplete.status_code, 400, incomplete.json())
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world, name="Undated facts").exists())

    def test_workspace_vehicle_catalog_and_name_search_have_author_scope(self):
        origin = self.entry("Survey depot")
        transport = self.entry("Survey ferry", "item", catalog_type="vehicle", overview="A working survey ferry.")
        legacy = self.entry("Legacy survey cart", "item")
        self.fact(legacy, "item_type", "Vehicle", start=4)
        disputed = self.entry("Disputed survey cart", "item")
        self.fact(disputed, "item_type", "Vehicle", start=2, until_tick=6)
        self.fact(disputed, "item_type", "Tool", start=6)
        actor = self.entry("Surveyor", "person")
        _, elsewhere = create_world(self.owner.pk, uuid4(), "Far outside this workspace")
        foreign, _ = WikiWorld.objects.get_or_create(world_id=elsewhere["world"]["id"])
        WikiEntry.objects.create(wiki=foreign, kind="place", name="Foreign survey station")

        path = self.path + "/search"
        matches = self.browser.get(path, {"q": "sURvEy"})
        self.assertEqual(matches.status_code, 200, matches.json())
        index = {entry["id"]: entry for entry in matches.json()["entries"]}
        self.assertEqual(set(index), {origin, transport, legacy, disputed, actor})
        self.assertEqual(index[transport]["catalog_type"], "vehicle")
        self.assertEqual(index[legacy]["catalog_type"], "vehicle")
        self.assertNotIn("catalog_type", index[disputed])
        self.assertTrue(index[disputed]["classification_needs_review"])
        self.assertEqual(self.article(legacy, 4)["entry"]["id"], legacy)
        self.assertEqual(self.values(legacy, 4)["item_type"], "Vehicle")
        self.assertEqual(self.values(disputed, 6)["item_type"], "Tool")
        self.discover(transport, actor)
        self.assertNotIn("catalog_type", self.article(transport, 0, observer=actor)["entry"])

        unauthorized, _ = self.sign_in(provision("workspace-outsider"))
        self.assertEqual(unauthorized.get(path, {"q": "survey"}).status_code, 404)
        outsider = provision("workspace-reader")
        reader, _ = self.sign_in(outsider)
        WorldAccess.objects.create(world_id=self.world, account=outsider, role="editor", capabilities=[], enabled=True)
        self.assertEqual(reader.get(path, {"q": "survey"}).status_code, 403)
        wrong_kind = self.post({"op": "create_entry", "kind": "place", "name": "Invalid vehicle", "catalog_type": "vehicle"})
        self.assertEqual(wrong_kind.status_code, 400, wrong_kind.json())

    def test_editorial_content_persists_in_order_and_stays_out_of_character_views(self):
        subject = self.entry("Dock ledger", "item", overview="The ledger’s summary.")
        observer = self.entry("Dock clerk", "person")
        date_fact = self.fact(subject, "description", "Stored in the archive.", start=7)
        sections = [
            {"id": str(uuid4()), "heading": "Provenance", "body": "Entered by the morning clerk."},
            {"id": str(uuid4()), "heading": "Cargo records", "body": "Three crates of cider."},
        ]
        self.assertEqual(
            self.apply({"op": "update_world_introduction", "introduction": "A world built around river trade."}),
            str(self.world),
        )
        command = {"op": "update_article_sections", "entry_id": subject, "sections": sections}
        self.assertEqual(self.apply(command), subject)
        self.assertEqual(WikiEntry.objects.get(pk=subject).article_sections, sections)
        self.assertEqual(WikiWorld.objects.get(world_id=self.world).introduction, "A world built around river trade.")

        path = self.path + "/entries/" + subject
        response = self.browser.get(path, {"overview": "true"}).json()
        self.assertEqual(response["article"]["sections"], sections)
        self.assertEqual(response["article"]["overview"], "The ledger’s summary.")
        self.assertEqual(response["article"]["assertions"][0]["id"], date_fact)
        self.assertEqual(response["world_introduction"], "A world built around river trade.")
        self.assertEqual(self.post({**command, "sections": [sections[0], sections[0]]}).status_code, 400)
        self.assertEqual(self.post({**command, "sections": [{**sections[0], "heading": "  "}]}).status_code, 400)
        self.assertEqual(self.post(command, expected=self.edit - 1).status_code, 409)
        self.assertEqual(WikiEntry.objects.get(pk=subject).article_sections, sections)
        self.assertEqual(WikiWorld.objects.get(world_id=self.world).edit_counter, self.edit)

        account = provision("wiki-editorial-reader")
        WorldAccess.objects.create(world_id=self.world, account=account, role="editor", capabilities=[], enabled=True)
        reader, token = self.sign_in(account)
        self.assertEqual(self.post(command, browser=reader, token=token).status_code, 403)
        self.assertEqual(reader.get(path, {"overview": "true"}).json()["article"]["sections"], sections)
        self.discover(subject, observer)
        projection = self.browser.get(path, {"at": 7, "view_as": observer}).json()
        self.assertNotIn("sections", projection["article"])
        self.assertNotIn("world_introduction", projection)

    def test_world_home_curation_validates_scope_and_keeps_order(self):
        first = self.entry("Archive")
        second = self.entry("Clerk", "person")
        hidden = self.entry("Reserved", author_only=True)
        command = {
            "op": "update_world_home", "introduction": "Floodplain archive", "cover_map_id": None,
            "featured_entry_ids": [second, first],
        }
        self.apply(command)
        home = self.browser.get(self.path + "/home").json()
        self.assertEqual(home["introduction"], "Floodplain archive")
        self.assertEqual([entry["id"] for entry in home["featured"]], [second, first])
        self.assertEqual(self.post({**command, "featured_entry_ids": [hidden]}).status_code, 422)
        self.assertEqual(self.post({**command, "cover_map_id": first}).status_code, 422)
        self.assertEqual(self.browser.get(self.path + "/home").json(), home)
        self.assertNotIn("world_home", self.browser.get(self.path, {"at": 0, "view_as": second}).json())

    def test_discovery_scopes_names_and_direct_reads_by_observer_and_date(self):
        observer = self.entry("Clerk", "person")
        other = self.entry("Engineer", "person")
        subject = self.entry("Flood archive")
        hidden = self.entry("Reserved", author_only=True)
        link = self.discover(subject, observer, 5)
        path = self.path + "/entries/" + subject
        self.assertEqual(self.browser.get(path, {"at": 4, "view_as": observer}).status_code, 404)
        self.assertEqual(self.browser.get(path, {"at": 5, "view_as": other}).status_code, 404)
        known = self.browser.get(path, {"at": 5, "view_as": observer}).json()
        self.assertEqual({entry["id"] for entry in known["entries"]}, {subject, observer})
        self.assertNotIn("discoveries", known["article"])
        self.assertEqual(self.discover(subject, observer, 6), link)
        self.assertEqual(self.browser.get(path, {"at": 5, "view_as": observer}).status_code, 404)
        self.assertEqual(self.post({
            "op": "set_discovery", "entry_id": hidden, "observer_id": observer, "learned_at": 1,
        }).status_code, 422)

    def test_event_target_can_be_linked_without_changing_state(self):
        performer = self.entry("Inspector", "person")
        target = self.entry("Floodgate", "item")
        event_id = self.apply({
            "op": "record_event", "node_kind": "action", "name": "Inspect gate", "tick": 4,
            "performer_ids": [performer], "target_ids": [target],
        })
        event = self.article(target, 4)["events"][0]
        self.assertEqual(event["id"], event_id)
        self.assertEqual({(link["role"], link["entry_id"]) for link in event["links"]},
                         {("performer", performer), ("target", target)})
        self.assertEqual(event["changes"], [])

    def test_biography_and_family_keep_their_own_meaning_as_of_time(self):
        clinic = self.entry("Clinic")
        home = self.entry("Coast")
        nation = self.entry("Coastal federation", "group")
        parent = self.entry("Eleni", "person")
        shared = self.entry("Ivo", "person")
        declared = self.entry("Kite", "person")
        self.fact(shared, "parent", parent)
        mira = self.entry("Mira", "person", initial_at=2, initial_values=[
            {"field": "birthplace", "value": clinic},
            {"field": "origin", "value": home},
            {"field": "nationality", "value": nation},
            {"field": "parent", "value": parent},
            {"field": "sibling", "value": declared},
        ])
        self.assertEqual(self.article(mira, 1)["family"], {"parents": [], "children": [], "siblings": []})
        values = self.values(mira, 2)
        self.assertEqual((values["birthplace"], values["origin"], values["nationality"]), (clinic, home, nation))
        self.assertEqual(values["located_in"], "unknown")
        family = self.article(mira, 2)["family"]
        self.assertEqual(family["parents"], [parent])
        siblings = {link["entry_id"]: link for link in family["siblings"]}
        self.assertEqual(siblings[shared]["shared_parent_ids"], [parent])
        self.assertFalse(siblings[shared]["declared"])
        self.assertTrue(siblings[declared]["declared"])
        self.assertEqual(set(self.article(parent, 2)["family"]["children"]), {mira, shared})
        self.assertEqual(self.article(declared, 2)["family"]["siblings"][0]["entry_id"], mira)

        self.fact(mira, "located_in", home, 4)
        self.assertEqual(self.values(mira, 4)["birthplace"], clinic)
        self.assertEqual(self.values(mira, 4)["located_in"], home)
        invalid = self.post({"op": "create_entry", "kind": "person", "name": "Invalid identity", "initial_values": [
            {"field": "birthplace", "value": parent},
        ]})
        self.assertEqual(invalid.status_code, 422)
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world, name="Invalid identity").exists())

    def test_subject_history_keeps_world_group_dates_and_distinguishes_involvement(self):
        mira = self.entry("Mira", "person")
        machine = self.entry("Level sensor", "item")
        location = self.entry("Reservoir")
        project = self.apply({"op": "record_event_group", "name": "Reservoir inspection"})
        segment = self.apply({"op": "record_event_group", "name": "Readings", "parent_id": project})
        reading = self.apply({
            "op": "record_event", "name": "Log reading", "tick": 2, "node_kind": "action",
            "parent_id": segment, "performer_ids": [machine], "participant_ids": [mira], "place_ids": [location],
        })
        self.apply({"op": "record_event", "name": "Independent log", "tick": 20, "parent_id": segment})
        # Omitted role fields preserve existing links on correction.
        self.apply({"op": "edit_event", "event_id": reading, "name": "Log reading"})
        article = self.article(machine, 2)
        self.assertEqual([item["id"] for item in article["events"]], [reading])
        self.assertIn({"entry_id": machine, "role": "performer"}, article["events"][0]["links"])
        self.assertIn({"entry_id": mira, "role": "participant"}, article["events"][0]["links"])
        self.assertEqual(self.values(mira, 2)["located_in"], "unknown")
        timeline = {item["id"]: item for item in self.browser.get(self.path + "/timeline").json()["timeline"]}
        self.assertEqual({item["id"] for item in article["event_ancestors"]}, {project, segment})
        for ancestor in article["event_ancestors"]:
            self.assertEqual((ancestor["display_start"], ancestor["display_end"]), (2, 20))
            self.assertEqual(ancestor, timeline[ancestor["id"]])
        invalid = self.post({"op": "edit_event", "event_id": segment, "name": "Rejected", "performer_ids": [machine]})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["field_errors"][0]["code"], "GROUP_EFFECT")
        self.assertEqual(WikiEvent.objects.get(pk=segment).name, "Readings")

    def test_an_ended_slot_cannot_be_set_again_by_another_event_at_the_same_time(self):
        place = self.entry("Station")
        mira = self.entry("Mira", "person")
        self.fact(mira, "located_in", place)
        self.apply({
            "op": "record_event", "name": "Leave", "tick": 2, "changes": [
                {"entry_id": mira, "field": "located_in", "value": place, "mode": "end"},
            ],
        })
        rejected = self.post({
            "op": "record_event", "name": "Unordered arrival", "tick": 2, "changes": [
                {"entry_id": mira, "field": "located_in", "value": place, "mode": "set"},
            ],
        })
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(rejected.json()["field_errors"][0]["code"], "AMBIGUOUS_TRANSITION")
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world, name="Unordered arrival").exists())
        self.assertEqual(self.values(mira, 1)["located_in"], place)
        self.assertEqual(self.values(mira, 2)["located_in"], "unknown")
        self.event("Later arrival", 3, (mira, "located_in", place))
        self.assertEqual(self.values(mira, 3)["located_in"], place)

    def test_ambiguous_primary_class_cannot_supply_a_certain_default(self):
        first = self.entry("Definition one", "class")
        second = self.entry("Definition two", "class")
        mira = self.entry("Mira", "person")
        self.fact(first, "height_cm", 170)
        self.fact(mira, "character_class", first)
        self.fact(mira, "character_class", second, 2)
        self.assertEqual(self.values(mira, 1)["height_cm"], 170)
        self.assertEqual(self.values(mira, 2)["character_class"], "conflict")
        self.assertEqual(self.values(mira, 2)["height_cm"], "unknown")
        self.fact(mira, "height_cm", 160, 2)
        self.assertEqual(self.values(mira, 2)["height_cm"], 160)

    def test_lucidchart_dimensions_visual_references_lifetimes_and_population_profiles(self):
        mira = self.entry("Mira", "person")
        lantern = self.entry("Lantern", "item")
        species = self.entry("Cliff fox", "species")
        trait = self.entry("Running speed", "trait")
        ability = self.entry("Glide", "ability")
        self.fact(trait, "unit", "m/s")
        self.fact(ability, "ability_type", "Technique")
        self.fact(ability, "ability_domain", "Physical")
        self.fact(ability, "ability_domain", "Mental")
        for field, name in (
            ("image", "Lantern photo"), ("model_3d", "Lantern mesh"),
            ("texture", "Lantern finish"), ("animation", "Lantern swing"),
        ):
            asset = self.entry(name, field)
            self.fact(asset, "asset_location", "assets/lantern/" + field)
            self.fact(lantern, field, asset)
            self.assertEqual(self.values(lantern, 0)[field], asset)
        self.fact(mira, "width_cm", "37.50")
        self.fact(lantern, "length_cm", "3.125")
        self.fact(lantern, "mass_kg", "0.03")
        self.fact(lantern, "creation_tick", 2)
        self.fact(lantern, "destruction_tick", 370)
        self.fact(species, "creation_tick", 0)
        self.fact(species, "extinction_tick", 3600)
        self.apply({"op": "set_calendar", "days_per_year": 360})
        self.assertEqual(self.values(mira, 0)["width_cm"], "37.5")
        self.assertEqual(self.values(lantern, 0)["length_cm"], "3.125")
        self.assertEqual(self.values(lantern, 0)["mass_kg"], "0.03")
        self.assertIsNone(self.article(lantern, 1)["age_years"])
        self.assertEqual(self.article(lantern, 1080)["age_years"], 1)
        self.assertEqual(self.article(species, 7200)["age_years"], 10)
        self.fact(species, "typical_ability", ability)
        self.fact(species, "typical_item", lantern)
        self.fact(species, "physical_average", "1.75", qualifier_id=trait)
        self.fact(species, "personality_average", "Observant", qualifier_id=trait)
        self.fact(species, "power_average", "2", qualifier_id=trait)
        profile = '[{"value":"2.00","weight":"3"},{"value":"1","weight":"1.0"}]'
        self.fact(species, "power_distribution", profile, qualifier_id=trait)
        self.fact(species, "physical_distribution", profile, qualifier_id=trait)
        expected = '[{"value":"1","weight":"1"},{"value":"2","weight":"3"}]'
        values = {value["field"]: value for value in self.article(species)["values"]}
        self.assertEqual((values["physical_distribution"]["value"], values["physical_distribution"]["unit"]), (expected, "m/s"))
        self.assertEqual(values["power_distribution"]["value"], expected)
        self.assertEqual(values["typical_ability"]["value"], ability)
        self.assertEqual(values["typical_item"]["value"], lantern)
        self.fact(mira, "species", species)
        self.assertNotIn("power_distribution", self.values(mira, 0))
        self.assertNotIn("inventory", self.values(mira, 0))
        for field, value, expected_code, extra in (
            ("image", lantern, "INVALID_REFERENCE", {}),
            ("width_cm", "-1", "INVALID_VALUE", {}),
            ("power_distribution", '[{"value":"2","weight":"0"}]', "INVALID_DISTRIBUTION", {"qualifier_id": trait}),
            ("power_distribution", '[{"value":"2","weight":"1"},{"value":"2.0","weight":"1"}]',
             "INVALID_DISTRIBUTION", {"qualifier_id": trait}),
        ):
            response = self.post({
                "op": "record_fact", "entry_id": species, "field": field, "value": value, "from_tick": 0, **extra,
            })
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["field_errors"][0]["code"], expected_code)

    def test_lucidchart_territory_relationships_and_event_context_are_distinct(self):
        watch = self.entry("Harbor society", "group")
        coast = self.entry("Coastal culture", "culture")
        era = self.entry("Cedar era", "era")
        territory = self.entry("Harbor district", "territory")
        terrain = self.entry("Dunes")
        harbor = self.entry("Harbor gate")
        map_entry = self.entry("Harbor map", "map")
        mira = self.entry("Mira", "person")
        goal = self.entry("Keep the gate open", "goal")
        self.fact(mira, "place_affiliation", harbor)
        for subject, field, value in (
            (watch, "group_type", "Society"), (watch, "culture", coast), (coast, "era", era),
            (era, "era_start", 0), (era, "era_end", 100),
            (watch, "group_place", harbor), (watch, "territory", territory), (watch, "map", map_entry),
            (harbor, "territory", territory), (harbor, "map", map_entry),
            (territory, "landscape", "Dunes and a protected inlet"), (territory, "terrain", terrain),
            (territory, "map", map_entry), (terrain, "place_type", "Terrain"), (goal, "goal_owner", mira),
        ):
            self.fact(subject, field, value)
        self.assertEqual(self.values(watch, 0)["culture"], coast)
        self.assertEqual(self.values(territory, 0)["terrain"], terrain)
        links = self.article(territory)["incoming_links"]
        self.assertEqual({row["entry_id"] for row in links}, {harbor, watch})
        self.assertNotEqual(self.values(mira, 0)["located_in"], harbor)

        blocked = self.fact(harbor, "status", "Blocked", author_only=True)
        report = self.event("Obstruction reported", 1)
        event = self.apply({
            "op": "record_event", "name": "Gate cleared", "tick": 2, "summary": "Passage reopened",
            "description": "The gate opened", "method": "Moved the obstruction with a lever",
            "purpose_ids": [goal], "backstory_ids": [mira, harbor], "era_ids": [era],
            "cause_event_ids": [report], "cause_assertion_ids": [blocked], "participant_ids": [mira],
            "changes": [{"entry_id": harbor, "field": "status", "value": "Open"}],
        })
        self.apply({"op": "edit_event", "event_id": event, "name": "Gate cleared"})
        readback = next(item for item in self.article(mira, 2)["events"] if item["id"] == event)
        self.assertEqual(readback["summary"], "Passage reopened")
        self.assertEqual(readback["method"], "Moved the obstruction with a lever")
        self.assertEqual(readback["cause_event_ids"], [report])
        self.assertEqual(readback["cause_state"][0]["id"], blocked)
        self.assertEqual(readback["cause_state"][0]["value"], "Blocked")
        self.assertEqual(readback["changes"][0]["value"], "Open")
        self.assertIn({"entry_id": goal, "role": "purpose"}, readback["links"])
        self.assertIn({"entry_id": harbor, "role": "backstory"}, readback["links"])
        self.assertIn({"entry_id": era, "role": "era"}, readback["links"])
        for event_id, fields, code in (
            (report, {"cause_event_ids": [event]}, "EVENT_CAUSE_CYCLE"),
            (event, {"cause_event_ids": [str(uuid4())]}, "INVALID_EVENT_CAUSE"),
            (event, {"cause_assertion_ids": [readback["changes"][0]["id"]]}, "INVALID_STATE_CAUSE"),
            (event, {"purpose_ids": [mira]}, "INVALID_EVENT_LINK"),
        ):
            response = self.post({"op": "edit_event", "event_id": event_id, "name": "Rejected edit", **fields})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["field_errors"][0]["code"], code)
        after = next(item for item in self.article(mira, 2)["events"] if item["id"] == event)
        self.assertEqual(after, readback)
        preview = self.browser.get(self.path + "/timeline", {"at": 2, "view_as": mira}).json()
        self.assertEqual(preview["timeline"], [])

    def test_place_context_preserves_overlap_conflicts_and_reparenting(self):
        ridge = self.entry("Survey coast")
        station = self.entry("Survey settlement")
        building = self.entry("Survey station")
        wing = self.entry("Archive wing")
        floor = self.entry("Second floor")
        room = self.entry("Map room")
        new_site = self.entry("Southern settlement")
        administration = self.entry("Coastal board", "group")
        district = self.entry("Survey district", "territory")
        reserve = self.entry("Coastal reserve", "territory")
        service_area = self.entry("Station service area", "territory")
        map_id = self.entry("Regional survey map", "map")
        relation = self.entry("Reserve stewardship", "relation")
        table = self.entry("Map table", "item")
        model = self.entry("Table model", "model_3d")
        for child, parent in ((station, ridge), (building, station), (wing, building), (floor, wing), (room, floor)):
            self.fact(child, "located_in", parent)
        self.fact(ridge, "territory", district)
        self.fact(station, "territory", reserve, 2, until_tick=8)
        self.fact(room, "territory", service_area)
        self.fact(room, "place_purpose", "Store the regional surveys")
        self.fact(room, "appearance", "North-facing glass and oak cabinets")
        self.fact(room, "description", "The public reference room")
        self.fact(table, "appearance", "Pale oak with blue trim")
        self.fact(table, "model_3d", model)
        self.fact(relation, "first_party", administration)
        self.fact(relation, "second_party", reserve)
        self.fact(ridge, "map", map_id)
        self.fact(reserve, "map", map_id, 2)

        scoped = self.article(room, 4)
        self.assertEqual(scoped["place_path"], [ridge, station, building, wing, floor])
        self.assertEqual([(item["place_id"], item["territory_id"]) for item in scoped["enclosing_territories"]],
                         [(ridge, district), (station, reserve)])
        self.assertEqual(self.values(room, 4)["territory"], service_area)
        self.assertEqual(self.values(room, 4)["appearance"], "North-facing glass and oak cabinets")
        self.assertEqual(self.values(room, 4)["description"], "The public reference room")
        self.assertEqual(self.values(table, 4)["model_3d"], model)
        self.assertEqual({item["entry_id"] for item in self.article(map_id, 4)["incoming_links"]}, {ridge, reserve})
        self.assertIn(relation, {item["entry_id"] for item in self.article(reserve, 4)["incoming_links"]})

        self.event("Move the survey station", 9, (building, "located_in", new_site))
        self.assertEqual(self.article(room, 8)["place_path"], [ridge, station, building, wing, floor])
        self.assertEqual(self.article(room, 8)["enclosing_territories"], [{"place_id": ridge, "territory_id": district}])
        self.assertEqual(self.article(room, 9)["place_path"], [new_site, building, wing, floor])
        self.assertEqual(self.article(room, 9)["entry"]["id"], room)
        self.assertEqual([entry["id"] for entry in self.article(new_site, 9)["parts"]], [building])
        self.fact(wing, "located_in", station, 10)
        ambiguous = self.article(room, 10)
        self.assertTrue(ambiguous["place_path_needs_review"])
        self.assertEqual(ambiguous["place_path"], [wing, floor])
        self.assertEqual(ambiguous["enclosing_territories"], [])
        cycle = self.post({"op": "record_fact", "entry_id": ridge, "field": "located_in", "value": room, "from_tick": 1})
        self.assertEqual(cycle.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")
        _, outside = create_world(self.owner.pk, uuid4(), "Unrelated world")
        foreign_world = WikiWorld.objects.create(world_id=outside["world"]["id"])
        foreign = WikiEntry.objects.create(wiki=foreign_world, name="Outside place", kind="place")
        foreign_link = self.post({
            "op": "record_fact", "entry_id": ridge, "field": "located_in", "value": str(foreign.pk), "from_tick": 1,
        })
        self.assertEqual(foreign_link.json()["field_errors"][0]["code"], "INVALID_ENTRY")

    def test_health_records_preserve_individual_conditions_and_atomic_recovery(self):
        from .models import WikiAssertion

        mechanic = self.entry("Dock mechanic", "person")
        tern = self.entry("Mottled tern", "organism")
        ankle = self.entry("Left ankle", "body_part")
        register = self.entry("Inspection register", "source")
        scale = self.entry("Field severity", "trait")
        self.fact(scale, "unit", "marks")
        self.fact(mechanic, "health_pct", "93.5")
        self.fact(mechanic, "condition", "Older strain", qualifier_id=ankle, until_tick=3)

        case = {"op": "create_entry", "kind": "health_case", "name": "Work strain", "initial_at": 3}
        self.assertEqual(self.post(case).status_code, 400)
        initial = [
            {"field": "health_subject", "value": mechanic}, {"field": "health_part", "value": ankle},
            {"field": "health_course", "value": "Ongoing"},
        ]
        self.assertEqual(self.post({**case, "initial_at": None, "initial_values": initial}).status_code, 400)
        wrong_subject = self.post({**case, "initial_values": [{"field": "health_subject", "value": ankle}]})
        self.assertEqual(wrong_subject.json()["field_errors"][0]["code"], "INVALID_REFERENCE")
        _, outside = create_world(self.owner.pk, uuid4(), "Unrelated clinic")
        external = WikiEntry.objects.create(wiki=WikiWorld.objects.create(world_id=outside["world"]["id"]),
                                            name="Outside visitor", kind="person")
        foreign_subject = self.post({**case, "initial_values": [{"field": "health_subject", "value": str(external.pk)}]})
        self.assertEqual(foreign_subject.json()["field_errors"][0]["code"], "INVALID_ENTRY")
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world, kind="health_case").exists())

        strain = self.apply({**case, "initial_values": initial})
        swelling = self.apply({**case, "name": "Tender swelling", "initial_values": initial})
        fatigue = self.entry("Flight fatigue", "health_case", initial_at=4, author_only=True, initial_values=[
            {"field": "health_subject", "value": tern, "author_only": True},
        ])
        self.fact(strain, "health_severity", "4.25", 4, qualifier_id=scale, citation_id=register, source="Log entry 12")
        first_check = self.apply({"op": "record_event", "name": "New dock injury", "tick": 4, "citation_id": register,
                                  "changes": [
            {"entry_id": mechanic, "field": "health_pct", "value": "81.5"},
            {"entry_id": mechanic, "field": "part_damage_pct", "qualifier_id": ankle, "value": "20"},
            {"entry_id": mechanic, "field": "part_function_pct", "qualifier_id": ankle, "value": "70"},
        ]})
        resolve = {"op": "record_event", "name": "Strength restored", "tick": 8, "citation_id": register, "changes": [
            {"entry_id": strain, "field": "health_course", "value": "Resolved"},
            {"entry_id": mechanic, "field": "part_damage_pct", "qualifier_id": ankle, "value": "105"},
            {"entry_id": mechanic, "field": "part_function_pct", "qualifier_id": ankle, "value": "90"},
        ]}
        invalid = self.post(resolve)
        self.assertEqual(invalid.json()["field_errors"][0]["code"], "INVALID_VALUE")
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world, name="Strength restored").exists())
        self.assertEqual(self.values(strain, 8)["health_course"], "Ongoing")
        self.assertEqual(self.values(mechanic, 8)["part_damage_pct"], "20")
        resolve["changes"][1]["value"] = "5"
        recovery = self.apply(resolve)

        self.assertEqual(self.values(mechanic, 2)["condition"], "Older strain")
        self.assertFalse(self.article(mechanic, 2)["incoming_links"])
        self.assertEqual(self.values(mechanic, 2)["health_pct"], "93.5")
        self.assertEqual(self.values(mechanic, 7)["part_function_pct"], "70")
        self.assertEqual(self.values(mechanic, 8)["part_function_pct"], "90")
        self.assertEqual(self.values(mechanic, 8)["part_damage_pct"], "5")
        self.assertEqual(self.values(mechanic, 8)["health_pct"], "81.5")
        self.assertEqual(self.values(swelling, 8)["health_course"], "Ongoing")
        self.assertEqual(self.values(strain, 7)["health_course"], "Ongoing")
        self.assertEqual(self.values(strain, 8)["health_course"], "Resolved")
        links = self.article(mechanic, 8)["incoming_links"]
        self.assertEqual({link["entry_id"] for link in links if link["field"] == "health_subject"}, {strain, swelling})
        self.assertEqual(self.values(fatigue, 5)["health_subject"], tern)
        self.assertEqual(self.values(fatigue, 5)["health_part"], "unknown")
        damage = WikiAssertion.objects.get(entry_id=mechanic, field="part_damage_pct", opened_by_id=first_check)
        self.assertEqual((damage.from_tick, damage.until_tick, str(damage.closed_by_id)), (4, 8, recovery))
        self.assertEqual(WikiEvent.objects.get(pk=recovery).citation_id, WikiEvent.objects.get(pk=first_check).citation_id)
        severity = WikiAssertion.objects.get(entry_id=strain, field="health_severity")
        self.assertEqual((severity.value, severity.recorded_unit, severity.from_tick, str(severity.citation_id), severity.source),
                         ("4.25", "marks", 4, register, "Log entry 12"))
        self.discover(tern, mechanic, at=4)
        self.assertNotIn("incoming_links", self.article(tern, 8, mechanic))
        self.assertEqual(self.browser.get(self.path + "/entries/" + fatigue, {"at": 8, "view_as": mechanic}).status_code, 404)

    def test_health_record_correction_preserves_onset_and_rejects_timeline_reassignment(self):
        from .models import WikiAssertion

        first = self.entry("Quay worker", "person")
        second = self.entry("Relief worker", "person")
        case = self.entry("Wrist stiffness", "health_case", initial_at=5, initial_values=[
            {"field": "health_subject", "value": first},
        ])
        subject = WikiAssertion.objects.get(entry_id=case, field="health_subject")

        def rejects(command, code):
            request = uuid4()
            response = self.post(command, key=request)
            self.assertEqual(response.status_code, 422, response.json())
            self.assertEqual(response.json()["field_errors"][0]["code"], code)
            self.assertEqual(WikiWorld.objects.get(world_id=self.world).edit_counter, self.edit)
            self.assertFalse(MutationReceipt.objects.filter(request_key=request).exists())

        rejects({"op": "record_fact", "entry_id": case, "field": "health_subject", "value": second,
                 "from_tick": 6}, "HEALTH_SUBJECT_FIXED")
        rejects({"op": "record_event", "name": "Attempted reassignment", "tick": 6, "changes": [
            {"entry_id": case, "field": "health_subject", "value": second},
        ]}, "HEALTH_SUBJECT_FIXED")
        rejects({"op": "record_event", "name": "Attempted end", "tick": 6, "changes": [
            {"entry_id": case, "field": "health_subject", "value": first, "mode": "end"},
        ]}, "HEALTH_SUBJECT_FIXED")
        rejects({"op": "record_fact", "entry_id": case, "field": "health_course", "value": "Ongoing",
                 "from_tick": 4}, "HEALTH_RECORD_START")
        rejects({"op": "record_event", "name": "Premature recovery", "tick": 4, "changes": [
            {"entry_id": first, "field": "health_pct", "value": "90"},
            {"entry_id": case, "field": "health_course", "value": "Resolved"},
        ]}, "HEALTH_RECORD_START")
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world).exists())
        self.assertEqual(self.values(first, 4)["health_pct"], "unknown")

        recovery = self.event("Wrist recovery", 8, (case, "health_course", "Resolved"))
        rejects({"op": "correct_event_date", "event_id": recovery, "tick": 4}, "HEALTH_RECORD_START")
        self.assertEqual(WikiEvent.objects.get(pk=recovery).tick, 8)
        self.assertEqual(self.values(case, 4)["health_course"], "unknown")
        self.assertEqual(self.values(case, 8)["health_course"], "Resolved")

        corrected = self.apply({"op": "correct_fact", "assertion_id": str(subject.pk), "value": second})
        self.assertEqual(corrected, str(subject.pk))
        subject.refresh_from_db()
        self.assertEqual((subject.value, subject.from_tick, subject.until_tick), (second, 5, None))
        self.assertEqual(self.values(case, 4)["health_subject"], "unknown")
        self.assertEqual(self.values(case, 5)["health_subject"], second)
        self.assertEqual(self.values(case, 8)["health_course"], "Resolved")
        self.assertFalse(any(link["entry_id"] == case for link in self.article(first, 8)["incoming_links"]))
        self.assertTrue(any(link["entry_id"] == case for link in self.article(second, 8)["incoming_links"]))

        corrected_start = {"op": "correct_fact", "assertion_id": str(subject.pk), "value": second}
        self.assertEqual(self.apply({**corrected_start, "from_tick": 3}), str(subject.pk))
        self.assertEqual(self.values(case, 2)["health_subject"], "unknown")
        self.assertEqual(self.values(case, 3)["health_subject"], second)
        rejects({**corrected_start, "from_tick": 9}, "HEALTH_RECORD_START")
        subject.refresh_from_db()
        self.assertEqual(subject.from_tick, 3)
        transition = WikiAssertion.objects.get(entry_id=case, field="health_course", opened_by_id=recovery)
        rejects({"op": "correct_fact", "assertion_id": str(transition.pk), "value": "Resolved", "from_tick": 7},
                "EVENT_OWNS_FACT_START")
        self.assertEqual(self.values(case, 7)["health_course"], "unknown")
        self.assertEqual(self.values(case, 8)["health_course"], "Resolved")

    def test_world_calendar_and_conflicting_defaults_resolve_without_changing_other_characters(self):
        first = self.entry("Ridge folk", "species")
        second = self.entry("Valley folk", "species")
        child = self.entry("Coastal folk", "species")
        mira = self.entry("Mira", "person")
        partner = self.entry("Ivo", "person")
        self.fact(first, "height_cm", 170)
        self.fact(second, "height_cm", 180)
        self.fact(child, "inherits_from", first)
        self.fact(child, "inherits_from", second, 10)
        self.fact(mira, "species", child)
        self.fact(partner, "species", child)
        self.fact(mira, "birth_tick", 2)
        self.assertEqual(self.values(mira, 9)["height_cm"], 170)
        self.assertEqual(self.values(mira, 10)["height_cm"], "conflict")
        self.fact(mira, "height_cm", 160, 10)
        self.assertEqual(self.values(mira, 10)["height_cm"], 160)
        self.assertEqual(self.values(partner, 10)["height_cm"], "conflict")
        self.assertIsNone(self.article(mira, 7202)["age_years"])
        self.apply({"op": "set_calendar", "days_per_year": 360})
        self.assertEqual(self.article(mira, 7201)["age_years"], 19)
        self.assertEqual(self.article(mira, 7202)["age_years"], 20)
        self.assertEqual(self.values(mira, 7202)["death_tick"], "unknown")
        invalid = self.post({"op": "record_fact", "entry_id": first, "field": "inherits_from", "value": child, "from_tick": 0})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")

    def test_definition_candidates_keep_values_units_and_all_contributing_sources(self):
        from .models import WikiAssertion

        scale = self.entry("Survey rating", "trait")
        self.fact(scale, "unit", "points")
        base = self.entry("Surveyor", "class")
        advanced = self.entry("Night surveyor", "class")
        alternate = self.entry("Ship surveyor", "class")
        combined = self.entry("Field inspector", "class")
        species = self.entry("Harbor folk", "species")
        actor = self.entry("Layla", "person")
        other = self.entry("Mir", "organism")
        badge = self.entry("Registered novice", "role")
        pack = self.entry("Service pack", "item")
        self.fact(base, "actual_rating", "2.75", qualifier_id=scale)
        self.fact(alternate, "actual_rating", "2.75", qualifier_id=scale)
        self.fact(advanced, "actual_rating", "5.25", qualifier_id=scale)
        self.fact(combined, "inherits_from", base)
        self.fact(combined, "inherits_from", alternate)
        self.fact(combined, "inherits_from", advanced, 4)
        for person in (actor, other):
            self.fact(person, "character_class", combined)
            self.fact(person, "species", species)
        self.fact(actor, "registered_rating", badge)
        self.fact(species, "physical_measure", "10.25", qualifier_id=scale)
        self.fact(species, "physical_average", "10.5", qualifier_id=scale)
        self.fact(species, "typical_item", pack)
        self.fact(species, "typical_item_share", "0.75", 1, qualifier_id=pack, source="Equipment census")

        def rating(entry, time):
            return next(value for value in self.article(entry, time)["values"] if value["field"] == "actual_rating")

        agreeing = rating(actor, 3)
        self.assertEqual(agreeing["value"], "2.75")
        self.assertEqual(set(agreeing["default_sources"]), {base, alternate})
        self.assertNotIn("default_candidates", agreeing)
        self.assertEqual(rating(actor, 4)["default_candidates"], [
            {"value": "2.75", "unit": "points", "source_ids": sorted([base, alternate])},
            {"value": "5.25", "unit": "points", "source_ids": [advanced]},
        ])
        self.fact(actor, "actual_rating", "4.25", 4, until_tick=6, qualifier_id=scale)
        self.assertEqual(rating(actor, 5)["value"], "4.25")
        self.assertNotIn("default_sources", rating(actor, 5))
        self.assertEqual(rating(other, 5)["state"], "conflict")
        self.assertEqual(rating(actor, 6)["state"], "conflict")
        self.assertEqual(self.values(actor, 5)["registered_rating"], badge)
        self.assertEqual(self.values(actor, 5)["physical_measure"], "10.25")
        self.assertNotIn("physical_average", self.values(actor, 5))
        self.assertEqual(self.values(species, 5)["physical_average"], "10.5")
        self.assertEqual(self.values(species, 5)["typical_item_share"], "0.75")
        share = WikiAssertion.objects.get(entry_id=species, field="typical_item_share")
        self.assertEqual((str(share.qualifier_id), share.from_tick, share.source), (pack, 1, "Equipment census"))
        self.assertEqual(self.article(pack)["incoming_links"][0]["entry_id"], species)
        invalid = self.post({
            "op": "record_fact", "entry_id": species, "field": "typical_item_share", "value": "1.01",
            "qualifier_id": pack, "from_tick": 2,
        })
        self.assertEqual(invalid.json()["field_errors"][0]["code"], "INVALID_VALUE")

    def test_capability_measures_keep_their_own_sources_and_effective_periods(self):
        actor = self.entry("Edda", "person")
        skill = self.entry("Review survey notes", "skill")
        context = self.entry("Review on ferry", "context")
        unit = self.entry("Survey index", "trait")
        first_source = self.entry("Survey workbook", "source")
        second_source = self.entry("Cross-check report", "source")
        self.fact(unit, "unit", "index units")
        self.fact(context, "context_actor", actor)
        self.fact(context, "context_capability", skill)
        fields = ("processing_speed", "mental_bandwidth", "processing_efficiency",
                  "processing_cost", "processing_overload", "emotional_stress")
        for index, field in enumerate(fields, start=1):
            self.fact(context, field, str(index), 2, qualifier_id=unit, citation_id=first_source,
                      **({"until_tick": 5} if field == "processing_cost" else {}))
        self.fact(context, "processing_cost", "7.25", 5, qualifier_id=unit, citation_id=second_source)
        earlier = self.values(context, 4)
        later = self.values(context, 5)
        self.assertEqual({field: earlier[field] for field in fields}, {field: str(i + 1) for i, field in enumerate(fields)})
        self.assertEqual({field for field in fields if earlier[field] != later[field]}, {"processing_cost"})
        self.assertEqual(later["processing_cost"], "7.25")
        costs = [fact for fact in self.article(context, 5)["assertions"] if fact["field"] == "processing_cost"]
        self.assertEqual([(fact["unit"], fact["citation_id"], fact["declared_interval"]["from_tick"], fact["declared_interval"]["until_tick"]) for fact in costs],
                         [("index units", first_source, 2, 5), ("index units", second_source, 5, None)])
        self.assertEqual(self.article(actor, 5)["incoming_links"][0]["entry_id"], context)

    def test_relationship_terms_can_have_independent_scopes_dates_and_quantities(self):
        from .models import WikiAssertion

        maker = self.entry("Workshop cooperative", "group")
        equipment = self.entry("Community bench", "item")
        relationship_type = self.entry("Maintenance arrangement", "relation_def")
        relationship = self.entry("Shared workbench", "relation")
        first = self.entry("Workshop payments", "rel_term")
        second = self.entry("Equipment upkeep", "rel_term")
        default = self.entry("Standard upkeep policy", "rel_term")
        acquire = self.entry("Signed agreement", "requirement")
        retain = self.entry("Annual condition check", "requirement")
        capability = self.entry("Access tool storage", "behavior")
        article = self.entry("Workshop charter", "source")
        budget = self.entry("Maintenance credit", "resource")
        self.fact(budget, "unit", "credits")
        self.fact(relationship, "relationship_type", relationship_type)
        self.fact(relationship, "first_party", maker)
        self.fact(relationship, "second_party", equipment)
        self.fact(relationship, "declared_cost", "9", qualifier_id=budget)
        self.fact(first, "term_for", relationship, 2, until_tick=8)
        self.fact(first, "term_party", "First party", 2)
        self.fact(first, "acquire_requirement", acquire, 2, citation_id=article)
        self.fact(first, "retain_requirement", retain, 2, citation_id=article)
        self.fact(first, "authority_scope", equipment, 2)
        self.fact(first, "declared_capability", capability, 2)
        self.fact(first, "declared_cost", "2", 2, until_tick=5, qualifier_id=budget)
        self.fact(first, "declared_cost", "3.5", 5, qualifier_id=budget)
        self.fact(second, "term_for", relationship, 4)
        self.fact(second, "term_party", "Second party", 4)
        self.fact(second, "declared_cost", "4", 4, qualifier_id=budget)
        self.fact(second, "declared_reward", "6", 4, qualifier_id=budget)
        self.fact(default, "term_for", relationship_type)
        self.fact(default, "term_party", "Whole relationship")

        def term_scopes(entry, time):
            return {link["entry_id"]: link["party_scope"] for link in self.article(entry, time)["incoming_links"]
                    if link["field"] == "term_for"}

        self.assertEqual(term_scopes(relationship, 1), {})
        self.assertEqual(term_scopes(relationship, 2), {first: "First party"})
        self.assertEqual(term_scopes(relationship, 5), {first: "First party", second: "Second party"})
        self.assertEqual(term_scopes(relationship, 8), {second: "Second party"})
        self.assertEqual(term_scopes(relationship_type, 5), {default: "Whole relationship"})
        self.assertEqual(self.values(relationship, 5)["declared_cost"], "9")
        self.assertEqual(self.values(first, 4)["declared_cost"], "2")
        self.assertEqual(self.values(first, 5)["declared_cost"], "3.5")
        self.assertEqual(self.values(second, 5)["declared_cost"], "4")
        self.assertEqual(self.values(second, 5)["declared_reward"], "6")
        self.assertEqual(self.values(first, 5)["declared_capability"], capability)
        self.assertEqual(self.values(first, 5)["authority_scope"], equipment)
        requirements = WikiAssertion.objects.filter(entry_id=first, field__in=("acquire_requirement", "retain_requirement"))
        self.assertEqual({(fact.field, fact.value, str(fact.citation_id)) for fact in requirements}, {
            ("acquire_requirement", acquire, article), ("retain_requirement", retain, article),
        })
        for entry in (maker, equipment):
            self.assertIn(relationship, {link["entry_id"] for link in self.article(entry, 5)["incoming_links"]})

        _, another = create_world(self.owner.pk, uuid4(), "Foreign workshop")
        foreign_world = WikiWorld.objects.create(world_id=another["world"]["id"])
        foreign_relationship = WikiEntry.objects.create(wiki=foreign_world, name="Other agreement", kind="relation")
        for bad_parent, code in ((equipment, "INVALID_REFERENCE"), (str(foreign_relationship.pk), "INVALID_ENTRY")):
            response = self.post({
                "op": "create_entry", "name": "Invalid set", "kind": "rel_term", "initial_at": 2, "initial_values": [
                    {"field": "term_party", "value": "First party"}, {"field": "term_for", "value": bad_parent},
                ],
            })
            self.assertEqual(response.json()["field_errors"][0]["code"], code)
        self.assertFalse(WikiEntry.objects.filter(name="Invalid set").exists())

    def test_role_status_and_source_profiles_keep_their_dated_relationships(self):
        from .models import WikiAssertion

        authority = self.entry("Survey board", "group")
        archive = self.entry("Survey archive")
        actor = self.entry("Len", "person")
        other = self.entry("Nadya", "person")
        occupation = self.entry("Surveyor", "role", initial_at=0, initial_values=[
            {"field": "role_category", "value": "Profession"},
            {"field": "definition_issuer", "value": authority},
        ])
        office = self.entry("Survey coordinator", "role", initial_at=2, initial_values=[
            {"field": "role_category", "value": "Office"}, {"field": "parent_role", "value": occupation},
        ])
        title = self.entry("Council member", "role")
        self.fact(title, "role_category", "Title")
        self.fact(actor, "membership", authority)
        self.fact(actor, "job", occupation, 1, until_tick=10, qualifier_id=authority)
        self.fact(actor, "role", office, 2, until_tick=14, qualifier_id=authority)
        self.fact(actor, "title", title, 3, until_tick=8, qualifier_id=authority)
        self.fact(actor, "status", "On shift")
        certified = self.entry("Survey qualified", "status_def")
        review = self.entry("Review pending", "status_def")
        requirement = self.entry("Field assessment", "requirement")
        self.fact(certified, "status_duration", 6)
        self.fact(certified, "definition_issuer", authority)
        self.fact(certified, "retain_requirement", requirement)
        self.fact(actor, "assigned_status", certified, 3, until_tick=6)
        self.fact(actor, "assigned_status", review, 6)
        earlier = self.values(actor, 4)
        self.assertEqual((earlier["membership"], earlier["job"], earlier["role"], earlier["title"], earlier["assigned_status"]),
                         (authority, occupation, office, title, certified))
        later = self.values(actor, 9)
        self.assertNotIn("title", later)
        self.assertEqual((later["membership"], later["job"], later["role"], later["assigned_status"], later["status"]),
                         (authority, occupation, office, review, "On shift"))
        self.assertNotIn("job", self.values(actor, 10))
        self.assertEqual(self.values(certified, 6)["status_duration"], 6)
        self.assertEqual(self.values(certified, 6)["retain_requirement"], requirement)
        self.assertFalse(any(item["field"] == "parent_role" for item in self.article(occupation, 1)["incoming_links"]))
        self.assertIn(office, {item["entry_id"] for item in self.article(occupation, 2)["incoming_links"]})
        cycle = self.post({
            "op": "record_fact", "entry_id": occupation, "field": "parent_role", "value": office, "from_tick": 2,
        })
        self.assertEqual(cycle.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")

        source = self.entry("Survey interview", "source")
        self.fact(source, "source_medium", "Recording", 4)
        self.fact(source, "source_tick", 1, 4)
        self.fact(source, "source_creator", other, 4)
        self.fact(source, "source_custodian", archive, 4)
        self.fact(source, "source_person", actor, 4)
        self.fact(source, "source_locator", "Interview notebook no. 2", 4)
        facts = WikiAssertion.objects.filter(entry_id=source).values_list("field", "value", "from_tick")
        self.assertEqual(set(facts), {
            ("source_medium", "Recording", 4), ("source_tick", 1, 4), ("source_creator", other, 4),
            ("source_custodian", archive, 4), ("source_person", actor, 4),
            ("source_locator", "Interview notebook no. 2", 4),
        })
        self.assertEqual(self.article(archive, 4)["incoming_links"][0]["entry_id"], source)
        wrong_creator = self.post({
            "op": "record_fact", "entry_id": source, "field": "source_creator", "value": archive, "from_tick": 5,
        })
        self.assertEqual(wrong_creator.json()["field_errors"][0]["code"], "INVALID_REFERENCE")

    def test_qualified_changes_and_inverse_ownership_are_independent(self):
        mira = self.entry("Mira", "person")
        borrower = self.entry("Ivo", "person")
        item = self.entry("Lantern", "item")
        energy = self.entry("Energy", "resource")
        funds = self.entry("Funds", "resource")
        self.fact(energy, "unit", "points")
        self.fact(funds, "unit", "credits")
        self.fact(item, "owner", mira)
        self.fact(item, "possessor", mira)
        self.apply({"op": "record_event", "name": "Loan", "tick": 5, "changes": [
            {"entry_id": item, "field": "possessor", "value": borrower},
            {"entry_id": mira, "field": "resource_amount", "qualifier_id": funds, "value": "3.250"},
            {"entry_id": mira, "field": "resource_amount", "qualifier_id": energy, "value": "42"},
        ]})
        self.assertEqual(self.values(item, 5)["owner"], mira)
        self.assertEqual(self.values(item, 5)["possessor"], borrower)
        self.assertEqual({link["label"] for link in self.article(mira, 4)["incoming_links"]}, {"Held items", "Owned items"})
        self.assertEqual({link["label"] for link in self.article(mira, 5)["incoming_links"]}, {"Owned items"})
        self.assertEqual([link["entry_id"] for link in self.article(borrower, 5)["incoming_links"]], [item])
        resources = {value["qualifier_id"]: (value["value"], value["unit"])
                     for value in self.article(mira, 5)["values"] if value["field"] == "resource_amount"}
        self.assertEqual(resources, {funds: ("3.25", "credits"), energy: ("42", "points")})
        invalid = self.post({"op": "record_fact", "entry_id": mira, "field": "resource_amount", "qualifier_id": item,
                             "value": "1", "from_tick": 5})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(self.article(mira, 5)["findings"], [])

    def test_beliefs_and_goal_targets_do_not_become_canon_or_leak(self):
        gate = self.entry("Gate")
        mira = self.entry("Mira", "person")
        clerk = self.entry("Clerk", "person")
        goal = self.entry("Get inside", "goal")
        self.discover(gate, mira)
        self.discover(gate, clerk)
        self.fact(gate, "status", "Open")
        self.fact(goal, "goal_owner", mira)
        claim = self.apply({"op": "record_claim", "entry_id": gate, "field": "status", "value": "Locked",
                            "speaker_id": clerk, "tick": 10})
        observed = self.apply({"op": "record_observation", "observer_id": mira, "source_kind": "claim",
                               "source_id": claim, "learned_at": 10})
        self.apply({"op": "record_proposition", "holder_id": mira, "entry_id": gate, "field": "status",
                    "value": "Locked", "from_tick": 10, "about_tick": 10, "evidence_id": observed})
        self.apply({"op": "record_proposition", "holder_id": goal, "entry_id": gate, "field": "status",
                    "value": "Open", "from_tick": 0})
        self.assertEqual(self.article(gate, 9, observer=mira)["propositions"], [])
        known = self.article(gate, 10, observer=mira)
        self.assertNotIn("values", known)
        self.assertEqual([p["value"] for p in known["propositions"]], ["Locked"])
        self.assertEqual(known["observations"][0]["id"], observed)
        self.assertEqual(self.article(gate, 10, observer=clerk)["propositions"], [])
        self.assertEqual(self.values(gate, 10)["status"], "Open")
        self.assertEqual(self.article(gate, 10)["findings"], [])
        self.assertEqual(self.article(mira)["incoming_links"][0]["entry_id"], goal)
        self.assertEqual(self.article(goal)["propositions"][0]["kind"], "desired_state")

    def test_dated_belief_change_preserves_evidence_and_retries_atomically(self):
        gate = self.entry("Gate")
        actor = self.entry("Courier", "person")
        other = self.entry("Witness", "person")
        self.discover(gate, actor)
        self.discover(gate, other)
        canon = self.fact(gate, "status", "Open")
        claim = self.apply({"op": "record_claim", "entry_id": gate, "field": "status", "value": "Closed",
                            "speaker_id": other, "tick": 2})
        observation = {"op": "record_observation", "observer_id": actor}
        old_evidence = self.apply({**observation, "source_kind": "claim", "source_id": claim, "learned_at": 3})
        new_evidence = self.apply({**observation, "source_kind": "assertion", "source_id": canon, "learned_at": 7})
        slot = {"holder_id": actor, "entry_id": gate, "field": "status"}
        previous = self.apply({"op": "record_proposition", **slot, "value": "Closed", "from_tick": 4,
                               "until_tick": 10, "evidence_id": old_evidence, "confidence": "0.65"})
        unrelated = self.apply({"op": "record_proposition", **slot, "holder_id": other, "value": "Locked", "from_tick": 1})
        account = self.apply({"op": "record_causal_account", "holder_id": actor, "title": "Why I waited",
                              "from_tick": 4, "terms": [{"phase": "cause", "belief_id": previous}]})
        change = {"op": "change_belief", "previous_belief_id": previous, **slot, "value": "Open",
                  "from_tick": 7, "evidence_id": new_evidence, "confidence": "0.9"}
        for override, code in (
            ({"from_tick": 4}, "INVALID_BELIEF_CHANGE_TIME"),
            ({"from_tick": 10}, "INVALID_BELIEF_CHANGE_TIME"),
            ({"from_tick": 6}, "INVALID_EVIDENCE_TIME"),
            ({"holder_id": other}, "INVALID_BELIEF_SLOT"),
        ):
            invalid = self.post({**change, **override})
            self.assertEqual(invalid.status_code, 422, invalid.json())
            self.assertEqual(invalid.json()["field_errors"][0]["code"], code)
        self.assertEqual(WikiProposition.objects.get(pk=previous).until_tick, 10)
        self.assertEqual(WikiProposition.objects.count(), 2)

        key = uuid4()
        saved = self.post(change, key=key)
        self.assertEqual(saved.status_code, 200, saved.json())
        self.assertEqual(self.post(change, key=key).json(), saved.json())
        successor = saved.json()["record_id"]
        old, new = (WikiProposition.objects.get(pk=record) for record in (previous, successor))
        self.assertEqual((old.from_tick, old.until_tick, old.value, str(old.evidence_id)), (4, 7, "Closed", old_evidence))
        self.assertEqual((new.from_tick, new.until_tick, new.value, str(new.evidence_id)), (7, 10, "Open", new_evidence))
        self.assertFalse(new.author_only)
        self.assertEqual(WikiProposition.objects.count(), 3)
        self.assertEqual(self.article(gate, 6, observer=actor)["propositions"][0]["id"], previous)
        self.assertEqual(self.article(gate, 7, observer=actor)["propositions"][0]["id"], successor)
        self.assertEqual(self.article(gate, 7, observer=other)["propositions"][0]["id"], unrelated)
        self.assertEqual(self.article(gate, 10, observer=actor)["propositions"], [])
        self.assertEqual(self.values(gate, 7)["status"], "Open")
        saved_account = next(item for item in self.article(actor, 7)["causal_accounts"] if item["id"] == account)
        self.assertEqual(saved_account["terms"][0]["belief"]["id"], previous)

    def test_measured_connections_and_occupants_read_at_the_requested_time(self):
        hall = self.entry("Harbor Hall")
        landing = self.entry("Landing")
        corridor = self.entry("Corridor")
        mira = self.entry("Mira", "person")
        group = self.entry("Watch", "group")
        ankle = self.entry("Ankle", "body_part")
        self.fact(landing, "located_in", hall)
        self.fact(corridor, "located_in", hall)
        self.fact(mira, "located_in", landing)
        self.fact(mira, "residence", hall)
        self.fact(mira, "destination", corridor)
        self.fact(group, "located_in", landing)
        self.assertTrue(self.article(group)["legacy_location_review"])
        self.assertEqual([entry["id"] for entry in self.article(landing)["occupants"]], [mira])
        self.assertEqual({entry["id"] for entry in self.article(hall)["parts"]}, {landing, corridor})
        for place, name in ((landing, "Upper plan"), (corridor, "Corridor plan")):
            self.apply({
                "op": "save_layout", "place_id": place, "name": name, "from_tick": 0,
                "left_cm": -100, "top_cm": 0, "width_cm": 500, "height_cm": 300,
            })
        first = self.apply({"op": "save_waypoint", "place_id": landing, "name": "Landing door",
                            "x_cm": 125, "y_cm": 150, "from_tick": 0})
        last = self.apply({"op": "save_waypoint", "place_id": corridor, "name": "Entry",
                           "x_cm": 0, "y_cm": 150, "from_tick": 3})
        route = {"op": "save_connection", "name": "Linked doors", "from_place": landing, "from_point": first,
                 "to_place": corridor, "to_point": last, "from_tick": 3, "length_cm": 250}
        self.assertEqual(self.post({**route, "from_tick": 2}).status_code, 422)
        connection = self.apply(route)
        self.assertEqual(self.article(landing, 2)["layout"]["connections"], [])
        self.assertEqual(self.article(corridor, 3)["layout"]["connections"][0]["id"], connection)
        misplaced = self.post({"op": "save_waypoint", "place_id": landing, "point_id": first, "name": "Door",
                              "x_cm": 999, "y_cm": 150, "from_tick": 4})
        self.assertEqual(misplaced.json()["field_errors"][0]["code"], "WAYPOINT_BOUNDS")
        moved = self.apply({"op": "save_waypoint", "place_id": landing, "point_id": first, "name": "Door",
                            "x_cm": 250, "y_cm": 150, "from_tick": 4})
        self.assertEqual(moved, first)
        self.assertEqual(self.article(landing, 3)["layout"]["frame"]["points"][0]["x_cm"], 125)
        self.assertEqual(self.article(landing, 4)["layout"]["frame"]["points"][0]["x_cm"], 250)
        event = self.apply({"op": "record_event", "name": "Move and stumble", "tick": 10, "changes": [
            {"entry_id": mira, "field": "located_in", "value": corridor},
            {"entry_id": mira, "field": "condition", "qualifier_id": ankle, "value": "Sprained"},
        ]})
        self.assertEqual(self.values(mira, 9)["located_in"], landing)
        self.assertEqual(self.values(mira, 10)["condition"], "Sprained")
        changes = self.article(mira, 10)["events"][0]["changes"]
        self.assertEqual({c["field"]: c["previous_value"] for c in changes}, {"located_in": landing, "condition": None})
        self.apply({"op": "correct_event_date", "event_id": event, "tick": 11})
        self.assertEqual(self.article(corridor, 10)["occupants"], [])
        self.assertEqual(self.values(mira, 11)["condition"], "Sprained")
        cycle = self.post({"op": "record_fact", "entry_id": hall, "field": "located_in", "value": landing, "from_tick": 4})
        self.assertEqual(cycle.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")
        self.discover(landing, mira)
        self.assertNotIn("layout", self.article(landing, 10, observer=mira))

    def test_nested_events_keep_independent_order_dates_and_effects(self):
        mira = self.entry("Mira", "person")
        milk = self.entry("Milk", "item")
        self.fact(milk, "status", "On shelf")
        trip = self.apply({"op": "record_event_group", "name": "Grocery trip", "start_tick": 0, "end_tick": 30})
        arrival = self.apply({"op": "record_event_group", "parent_id": trip, "name": "Arrival"})
        dairy = self.apply({"op": "record_event_group", "parent_id": trip, "name": "Dairy"})
        help_group = self.apply({"op": "record_event_group", "parent_id": dairy, "name": "Ask for help"})
        before = self.apply({"op": "record_event", "parent_id": help_group, "node_kind": "action",
                             "name": "Clerk points", "tick": 12, "participant_ids": [mira]})
        cart = self.apply({"op": "record_event", "parent_id": dairy, "node_kind": "action", "name": "Milk in cart",
                           "tick": 12, "changes": [{"entry_id": milk, "field": "status", "value": "In cart"}]})
        self.apply({"op": "edit_event", "event_id": arrival, "name": "Arrival", "cross_reference_ids": [cart]})
        self.apply({"op": "organize_event", "event_id": cart, "parent_id": help_group, "position": 0})
        _, other = create_world(self.owner.pk, uuid4(), "Unrelated world")
        foreign_wiki = WikiWorld.objects.create(world_id=other["world"]["id"])
        foreign_group = WikiEvent.objects.create(wiki=foreign_wiki, name="Other outline", node_kind="group")
        timeline = self.browser.get(self.path + "/timeline", {"at": 12}).json()["timeline"]
        for attempt, code in (
            ({"op": "organize_event", "event_id": trip, "parent_id": help_group}, "EVENT_CYCLE"),
            ({"op": "correct_event_date", "event_id": cart, "tick": 32}, "EVENT_OUTSIDE_PARENT"),
            ({"op": "organize_event", "event_id": cart, "parent_id": str(foreign_group.pk)}, "INVALID_EVENT"),
        ):
            with self.subTest(code=code):
                reply = self.post(attempt)
                self.assertEqual((reply.status_code, reply.json()["field_errors"][0]["code"]), (422, code))
                unchanged = self.browser.get(self.path + "/timeline", {"at": 12}).json()
                self.assertEqual(unchanged["timeline"], timeline)
                self.assertEqual(unchanged["edit_counter"], self.edit)
        records = {event["id"]: event for event in timeline}
        self.assertEqual(records[cart]["parent_id"], help_group)
        self.assertEqual(records[cart]["sort_order"], 0)
        self.assertEqual(records[before]["sort_order"], 1)
        self.assertEqual(records[arrival]["cross_reference_ids"], [cart])
        self.assertEqual(records[dairy]["display_start"], 12)
        self.assertEqual(records[cart]["changes"][0]["previous_value"], "On shelf")
        self.assertEqual({event["id"] for event in timeline if event["tick"] == 12}, {cart, before})
        self.assertEqual(self.values(milk, 11)["status"], "On shelf")
        self.assertEqual(self.values(milk, 12)["status"], "In cart")
        restricted = self.browser.get(self.path + "/timeline", {"at": 12, "view_as": mira}).json()
        self.assertEqual(restricted["timeline"], [])

    def test_event_significance_and_retiming_preserve_parallel_branches_and_evidence(self):
        from .models import WikiAssertion, WikiObservation

        worker = self.entry("Station operator", "person")
        observer = self.entry("Visiting engineer", "person")
        east = self.entry("East pump house")
        west = self.entry("West intake")
        pump = self.entry("Circulation pump", "item")
        tray = self.entry("Sample tray", "item")
        register = self.entry("Project register", "source")
        self.fact(worker, "status", "Traveling")
        self.fact(pump, "status", "Idle")
        project = self.apply({
            "op": "record_event_group", "name": "Waterworks renewal", "start_tick": 0, "end_tick": 16,
            "significance": "major", "citation_id": register,
        })
        east_crew = self.apply({"op": "record_event_group", "name": "East crew", "parent_id": project})
        west_crew = self.apply({"op": "record_event_group", "name": "West crew", "parent_id": project})
        activation = self.apply({
            "op": "record_event", "name": "Start circulation", "node_kind": "action", "tick": 7, "parent_id": east_crew,
            "start_tick": 6, "end_tick": 9, "significance": "minor", "place_ids": [east], "citation_id": register,
            "performer_ids": [worker], "participant_ids": [observer], "target_ids": [pump, tray], "changes": [
                {"entry_id": worker, "field": "status", "value": "On station"},
                {"entry_id": pump, "field": "status", "value": "Active"},
                {"entry_id": east, "field": "status", "value": "Operating"},
            ],
        })
        concurrent = self.apply({
            "op": "record_event", "name": "Sample at intake", "tick": 7, "node_kind": "action",
            "parent_id": west_crew, "place_ids": [west], "significance": "major",
        })
        self.apply({"op": "edit_event", "event_id": west_crew, "name": "West crew", "cross_reference_ids": [activation]})
        estimate_a = self.apply({
            "op": "record_event", "name": "Reports arrive", "tick": None, "date_precision": "bounded",
            "start_tick": 8, "end_tick": 12, "parent_id": east_crew,
        })
        estimate_b = self.apply({
            "op": "record_event", "name": "Council discussion", "tick": None, "date_precision": "bounded",
            "start_tick": 10, "end_tick": 14, "parent_id": west_crew,
        })
        undated = self.apply({
            "op": "record_event", "name": "Unrecorded inspection date", "tick": None, "date_precision": "unknown",
            "parent_id": west_crew,
        })

        def events():
            return {event["id"]: event for event in self.browser.get(self.path + "/timeline").json()["timeline"]}

        tree = events()
        self.assertEqual((tree[project]["significance"], tree[activation]["significance"], tree[concurrent]["significance"]),
                         ("major", "minor", "major"))
        self.assertEqual((tree[activation]["parent_id"], tree[concurrent]["parent_id"]), (east_crew, west_crew))
        self.assertEqual(tree[west_crew]["cross_reference_ids"], [activation])
        self.assertEqual({event["id"] for event in tree.values() if event["tick"] == 7}, {activation, concurrent})
        self.assertEqual((tree[estimate_a]["display_start"], tree[estimate_b]["display_end"]), (8, 14))
        self.assertIsNone(tree[undated]["display_start"])
        self.assertEqual({(link["entry_id"], link["role"]) for link in tree[activation]["links"]}, {
            (worker, "performer"), (observer, "participant"), (east, "place"), (pump, "target"), (tray, "target"),
        })
        self.assertEqual(self.values(east, 6)["status"], "unknown")
        self.assertEqual(self.values(east, 7)["status"], "Operating")
        self.assertEqual(self.values(tray, 7)["status"], "unknown")
        reading = WikiAssertion.objects.get(entry_id=pump, opened_by_id=activation)
        observation = self.apply({
            "op": "record_observation", "observer_id": observer, "source_kind": "assertion",
            "source_id": str(reading.pk), "learned_at": 7, "learning_note": "Read the control display.",
        })

        self.assertEqual(self.apply({"op": "correct_event_date", "event_id": activation, "tick": 8}), activation)
        after = events()[activation]
        self.assertEqual((after["tick"], after["start_tick"], after["end_tick"], after["citation_id"], after["significance"]),
                         (8, 7, 10, register, "minor"))
        self.assertEqual({change["id"] for change in after["changes"]}, {change["id"] for change in tree[activation]["changes"]})
        for entry_id, before, changed in ((worker, "Traveling", "On station"), (pump, "Idle", "Active"),
                                          (east, "unknown", "Operating")):
            self.assertEqual(self.values(entry_id, 7)["status"], before)
            self.assertEqual(self.values(entry_id, 8)["status"], changed)
        known = WikiObservation.objects.get(pk=observation)
        self.assertEqual((known.value, known.about_tick, known.learned_at), ("Active", 7, 7))
        self.assertEqual(self.article(pump, 8)["findings"][0]["record_ids"], [str(reading.pk), observation])

        outside = self.post({"op": "correct_event_date", "event_id": activation, "tick": 15})
        self.assertEqual(outside.json()["field_errors"][0]["code"], "EVENT_OUTSIDE_PARENT")
        self.assertEqual(events()[activation], after)
        self.event("Stop circulation", 12, (pump, "status", "Off"))
        intervening = self.post({"op": "correct_event_date", "event_id": activation, "tick": 13})
        self.assertEqual(intervening.json()["field_errors"][0]["code"], "INTERVENING_BOUNDARY")
        self.assertEqual(events()[activation]["tick"], 8)
        self.assertEqual(self.values(pump, 12)["status"], "Off")
        self.assertEqual(self.values(worker, 8)["status"], "On station")

    def test_event_reports_scope_references_and_dates_independently_of_canonical_history(self):
        observer = self.entry("Harbor witness", "person")
        other = self.entry("Second witness", "organism")
        disclosed = self.entry("North quay")
        protected = self.entry("Sealed vault", author_only=True)
        event = self.apply({
            "op": "record_event", "name": "Vault seal opened", "tick": 7, "participant_ids": [other],
            "place_ids": [protected], "changes": [{"entry_id": protected, "field": "status", "value": "Open"}],
        })
        command = {
            "op": "record_event_report", "event_id": event, "observer_id": observer,
            "title": "A lock broke", "account": "A gate jammed on the quay.", "source": "Message from a porter",
            "learned_at": 8, "earliest_tick": 2, "latest_tick": 6, "known_entry_ids": [disclosed],
        }
        report_id = self.apply(command)
        for invalid in [
            {"earliest_tick": 9}, {"reported_tick": 4}, {"latest_tick": None},
        ]:
            response = self.post({**command, **invalid})
            self.assertEqual(response.status_code, 422, response.json())
            self.assertEqual(response.json()["field_errors"][0]["code"], "INVALID_REPORT_DATE")
        private_message = {**command, "title": "Withheld details", "known_entry_ids": [protected]}
        invalid_reference = self.post(private_message)
        self.assertEqual(invalid_reference.json()["field_errors"][0]["code"], "PRIVATE_EVIDENCE")
        withheld_id = self.apply({**private_message, "author_only": True})
        self.assertEqual(WikiEventReport.objects.count(), 2)
        stored = WikiEventReport.objects.get(pk=report_id)
        self.assertEqual((str(stored.event_id), str(stored.observer_id), stored.learned_at), (event, observer, 8))
        self.assertEqual([str(entry.pk) for entry in stored.known_entries.all()], [disclosed])

        def timeline(at, viewer=None):
            params = {"at": at, **({"view_as": viewer} if viewer else {})}
            response = self.browser.get(self.path + "/timeline", params)
            self.assertEqual(response.status_code, 200, response.json())
            return response.json()

        before = timeline(7, observer)
        self.assertEqual(before["event_reports"], [])
        self.assertEqual([entry["id"] for entry in before["entries"]], [observer])
        learned = timeline(8, observer)
        self.assertEqual(learned["timeline"], [])
        self.assertEqual({entry["id"] for entry in learned["entries"]}, {observer, disclosed})
        self.assertEqual(learned["event_reports"], [{
            "id": report_id, "observer_id": observer, "title": "A lock broke", "account": command["account"],
            "source": command["source"], "learned_at": 8, "earliest_tick": 2, "latest_tick": 6,
            "reported_tick": None, "known_entry_ids": [disclosed],
        }])
        self.assertEqual(timeline(8, other)["event_reports"], [])
        self.assertEqual(self.article(disclosed, 8, observer)["observations"], [])
        self.assertEqual(
            self.browser.get(self.path + "/entries/" + protected, {"at": 8, "view_as": observer}).status_code, 404,
        )
        author = timeline(8)
        self.assertEqual(author["timeline"][0]["changes"][0]["value"], "Open")
        self.assertEqual({report["id"]: report["event_id"] for report in author["event_reports"]},
                         {report_id: event, withheld_id: event})

        self.apply({"op": "edit_event", "event_id": event, "name": "Vault opened by the watch"})
        self.assertEqual(timeline(8, observer), learned)
        corrected_id = self.apply({
            **command, "op": "correct_event_report", "report_id": report_id,
            "title": "A gate jammed", "earliest_tick": None, "latest_tick": None, "reported_tick": 5,
        })
        self.assertEqual(corrected_id, report_id)
        self.assertEqual(timeline(8, observer)["event_reports"][0]["reported_tick"], 5)
        stored.refresh_from_db()
        self.assertEqual((stored.title, stored.reported_tick, stored.earliest_tick), ("A gate jammed", 5, None))

    def test_dated_truth_and_scoped_evidence_stay_distinct_through_corrections(self):
        gate = self.entry("Cedar Gate")
        mira = self.entry("Mira", "person")
        speaker = self.entry("Harbor witness", "person")
        secret = self.entry("Sealed letter", author_only=True)
        self.fact(secret, "description", "Confidential account")
        self.fact(gate, "description", "Reserved reason for opening", author_only=True)
        self.fact(gate, "status", "Closed")
        self.event("The gate opens", 10, (gate, "status", "Open"))
        self.event("The gate closes unseen", 20, (gate, "status", "Closed"))
        self.assertEqual(self.values(gate, 9)["status"], "Closed")
        self.assertEqual(self.values(gate, 10)["status"], "Open")
        opened = next(fact for fact in self.article(gate)["assertions"] if fact["declared_interval"]["from_tick"] == 10)
        learned = self.apply({
            "op": "record_observation", "observer_id": mira, "source_kind": "assertion",
            "source_id": opened["id"], "learned_at": 11,
        })
        claim = self.apply({
            "op": "record_claim", "entry_id": gate, "field": "status", "value": "Barricaded",
            "speaker_id": speaker, "tick": 12, "source": "Witness statement",
        })
        self.apply({
            "op": "record_observation", "observer_id": mira, "source_kind": "claim",
            "source_id": claim, "learned_at": 13,
        })
        self.discover(gate, mira)
        self.assertEqual(self.article(gate, 10, mira)["observations"], [])
        known = self.article(gate, 11, mira)
        self.assertEqual([(o["id"], o["value"]) for o in known["observations"]], [(learned, "Open")])
        self.assertNotIn("assertions", known)
        self.assertNotIn("source_id", known["observations"][0])
        self.assertEqual(self.values(gate, 21)["status"], "Closed")
        self.assertEqual([o["value"] for o in self.article(gate, 21, mira)["observations"]], ["Open", "Barricaded"])
        self.assertEqual(self.article(gate)["findings"], [])
        self.assertEqual(self.browser.get(self.path + "/entries/" + secret, {"view_as": mira}).status_code, 404)
        self.assertNotIn("Sealed letter", self.browser.get(self.path, {"view_as": mira}).content.decode())
        private = next(a["id"] for a in self.article(gate)["assertions"] if a["author_only"])
        denied = self.post({"op": "record_observation", "observer_id": mira, "source_kind": "assertion", "source_id": private, "learned_at": 11})
        self.assertEqual(denied.json()["field_errors"][0]["code"], "PRIVATE_EVIDENCE")

        self.apply({"op": "correct_fact", "assertion_id": opened["id"], "value": "Ajar"})
        article = self.article(gate, 10)
        self.assertEqual(self.values(gate, 10)["status"], "Ajar")
        self.assertEqual(len(article["events"]), 2)
        self.assertEqual(article["claims"][0]["source"], "Witness statement")
        self.assertEqual(article["findings"][0]["code"], "OBSERVATION_SOURCE_CHANGED")
        self.assertEqual(self.article(gate, 11, mira)["observations"][0]["value"], "Open")

    def test_retimes_a_linked_transfer_as_one_correction(self):
        mira = self.entry("Mira", "person")
        tower, harbor = self.entry("East Tower"), self.entry("Cedar Harbor")
        watch, guild = self.entry("Watch", "group"), self.entry("Harbor Guild", "group")
        self.fact(mira, "located_in", tower)
        self.fact(mira, "affiliation", watch)
        transfer = self.event("Transfer", 12, (mira, "located_in", harbor), (mira, "affiliation", guild))
        self.assertEqual(self.values(mira, 11)["located_in"], tower)
        self.assertEqual(self.values(mira, 12)["affiliation"], guild)
        self.apply({"op": "correct_event_date", "event_id": transfer, "tick": 11})
        self.assertEqual(self.values(mira, 10)["affiliation"], watch)
        self.assertEqual(self.values(mira, 11)["located_in"], harbor)
        self.assertEqual(self.values(mira, 11)["affiliation"], guild)
        self.assertEqual([event["id"] for event in self.article(mira)["events"]], [transfer])
        self.event("Return", 15, (mira, "located_in", tower))
        rejected = self.post({"op": "correct_event_date", "event_id": transfer, "tick": 15})
        self.assertEqual((rejected.status_code, rejected.json()["field_errors"][0]["code"]), (422, "INTERVENING_BOUNDARY"))
        self.assertEqual(self.values(mira, 11)["located_in"], harbor)

    def test_conflicting_canon_is_flagged_and_resolution_is_recorded(self):
        gate = self.entry("Cedar Gate")
        self.fact(gate, "status", "Closed")
        overlap = self.fact(gate, "status", "Open", 7, until_tick=10)
        self.assertEqual(self.values(gate, 6)["status"], "Closed")
        self.assertEqual(self.values(gate, 7)["status"], "conflict")
        self.assertEqual(self.values(gate, 10)["status"], "Closed")
        issue = self.article(gate)["findings"][0]
        self.assertEqual((issue["code"], issue["from_tick"], issue["until_tick"]), ("CANON_CONFLICT", 7, 10))
        self.apply({"op": "correct_fact", "assertion_id": overlap, "value": "Closed"})
        self.assertEqual(self.values(gate, 7)["status"], "Closed")
        self.assertEqual(self.article(gate)["findings"], [])
        self.assertEqual(WikiFinding.objects.get(pk=issue["id"]).resolved_at_edit, self.edit)

    def test_invalid_link_rolls_back_other_changes_and_the_event(self):
        mira, gate = self.entry("Mira", "person"), self.entry("Cedar Gate")
        self.fact(gate, "status", "Closed")
        self.fact(mira, "located_in", gate)
        rejected = self.post({
            "op": "record_event", "name": "Invalid transfer", "tick": 10, "changes": [
                {"entry_id": gate, "field": "status", "value": "Open"},
                {"entry_id": mira, "field": "located_in", "value": str(uuid4())},
            ],
        })
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world).exists())
        self.assertEqual(self.values(gate, 10)["status"], "Closed")
        self.assertEqual(self.browser.get(self.path).json()["edit_counter"], self.edit)

    def test_receipts_stale_writes_and_grants(self):
        command = {"op": "create_entry", "name": "Cedar Gate", "kind": "place"}
        key = uuid4()
        accepted = self.post(command, expected=0, key=key)
        self.assertEqual(accepted.status_code, 200, accepted.json())
        self.edit = accepted.json()["edit_counter"]
        self.entry("Mira", "person")
        self.assertEqual(self.post(command, expected=0, key=key).json(), accepted.json())
        self.assertEqual(self.post({**command, "name": "Altered"}, expected=0, key=key).json()["code"], "KEY_REUSED")
        self.assertEqual(self.post(command, expected=0).json()["code"], "STALE_WIKI")
        self.assertEqual(self.browser.get(self.path, {"view_as": accepted.json()["record_id"]}).status_code, 404)

        outsider = provision("wiki-outsider")
        other, token = self.sign_in(outsider)
        self.assertEqual(other.get(self.path).status_code, 404)
        self.assertEqual(self.post(command, browser=other, token=token).status_code, 404)
        WorldAccess.objects.create(
            world_id=self.world, account=outsider, role=WorldAccess.Role.EDITOR, capabilities=[], enabled=True,
        )
        self.assertFalse(other.get(self.path).json()["can_edit"])
        self.assertEqual(self.post(command, browser=other, token=token).status_code, 403)

    def test_wiki_authoring_preserves_existing_draft_data_and_identity(self):
        draft_path = self.path.removesuffix("/wiki") + "/draft"
        old_id = str(uuid4())
        apply_draft_edits(self.world, self.owner.pk, uuid4(), {
            "mode": "manual", "expected_revision": 0, "edits": [
                {"op": "add", "pointer": "/entities/" + old_id, "value": {
                    "id": old_id, "kind": "place", "name": "Existing dungeon", "visibility": "author",
                }},
            ],
        })
        baseline = self.browser.get(draft_path).json()
        gate = self.entry("Cedar Gate")
        self.fact(gate, "status", "Closed")
        self.assertEqual(self.browser.get(draft_path).json(), baseline)
        self.assertEqual(list(baseline["source"]["entities"]), [old_id])
        self.assertNotEqual(gate, old_id)

    def test_observation_learning_source_preserves_the_existing_knowledge_boundary(self):
        from .models import WikiObservation

        observer = self.entry("Inspector", "person")
        gate = self.entry("Freight gate", "place")
        source = self.entry("Dispatch log", "source")
        restricted = self.entry("Restricted index", "source", author_only=True)
        fact_id = self.fact(gate, "status", "Open")
        command = {"op": "record_observation", "source_id": fact_id, "source_kind": "assertion",
                   "observer_id": observer, "learned_at": 5}
        invalid = self.post({**command, "learning_source_id": gate})
        self.assertEqual(invalid.status_code, 422, invalid.json())
        self.assertFalse(WikiObservation.objects.filter(assertion_id=fact_id).exists())

        saved = self.apply({**command, "learning_source_id": source})
        private_link = self.apply({**command, "learning_source_id": restricted})
        observation = WikiObservation.objects.get(pk=saved)
        self.assertEqual((str(observation.learning_source_id), str(observation.assertion_id), observation.value),
                         (source, fact_id, "Open"))
        author = {item["id"]: item for item in self.article(gate, 5)["observations"]}
        self.assertEqual(author[private_link]["learning_source_id"], restricted)
        self.assertEqual(author[saved]["source_id"], fact_id)
        self.assertTrue(all("learning_source_id" not in item for item in self.article(gate, 5, observer)["observations"]))
        self.assertEqual(self.browser.get(self.path + "/entries/" + source, {"at": 5, "view_as": observer}).status_code, 404)

        self.discover(source, observer, at=6)
        visible = {item["id"]: item for item in self.article(gate, 6, observer)["observations"]}
        self.assertEqual(visible[saved]["learning_source_id"], source)
        self.assertNotIn("learning_source_id", visible[private_link])

    def test_claims_observations_and_beliefs_keep_separate_evidence_and_scope(self):
        from .models import WikiClaim, WikiObservation, WikiProposition

        reader = self.entry("Courier", "person")
        speaker = self.entry("Station clerk", "person")
        other = self.entry("Dispatch assistant", "person")
        depot = self.entry("Dispatch office")
        signal = self.entry("Track notice")
        restricted = self.entry("Records annex")
        log = self.entry("Timetable log", "source")
        note = self.entry("Desk memorandum", "source")
        receipt = self.entry("Delivery record", "source", author_only=True)
        self.fact(depot, "status", "Open")
        secret_fact = self.fact(restricted, "status", "Confidential visit", author_only=True)
        first_claim = self.apply({
            "op": "record_claim", "entry_id": depot, "field": "status", "value": "Closed", "speaker_id": speaker,
            "citation_id": log, "additional_citation_ids": [log, note, receipt, note], "tick": 2,
        })
        second_claim = self.apply({
            "op": "record_claim", "entry_id": depot, "field": "status", "value": "Awaiting inspection",
            "speaker_id": other, "citation_id": note, "tick": 2,
        })
        corroborating = self.fact(signal, "status", "Service suspended", start=3)
        first = self.apply({
            "op": "record_observation", "observer_id": reader, "source_kind": "claim", "source_id": first_claim,
            "learned_at": 3, "learning_note": "Heard the clerk at the counter.",
        })
        second = self.apply({
            "op": "record_observation", "observer_id": reader, "source_kind": "assertion", "source_id": corroborating,
            "learned_at": 4, "learning_note": "Read the track notice.",
        })
        somebody_else = self.apply({
            "op": "record_observation", "observer_id": other, "source_kind": "claim", "source_id": second_claim,
            "learned_at": 3,
        })
        private_input = {
            "op": "record_observation", "observer_id": reader, "source_kind": "assertion", "source_id": secret_fact,
            "learned_at": 4, "learning_note": "Confidential note",
        }
        self.assertEqual(self.post(private_input).json()["field_errors"][0]["code"], "PRIVATE_EVIDENCE")
        private = self.apply({**private_input, "author_only": True})

        belief = {
            "op": "record_proposition", "holder_id": reader, "entry_id": depot, "field": "status", "value": "Closed",
            "from_tick": 4, "until_tick": 8, "evidence_id": first, "additional_evidence_ids": [first, second, second],
            "confidence": "0.65",
        }
        for invalid, code in (({"from_tick": 3}, "INVALID_EVIDENCE_TIME"),
                              ({"additional_evidence_ids": [somebody_else]}, "INVALID_RECORD")):
            response = self.post({**belief, **invalid})
            self.assertEqual(response.json()["field_errors"][0]["code"], code)
        invalid_confidence = self.post({**belief, "confidence": "1.5"})
        self.assertEqual(invalid_confidence.status_code, 400)
        original_edit = self.edit
        key = uuid4()
        saved = self.post(belief, key=key)
        self.assertEqual(saved.status_code, 200, saved.json())
        belief_id = saved.json()["record_id"]
        self.edit = saved.json()["edit_counter"]
        self.assertEqual(self.post(belief, expected=original_edit, key=key).json(), saved.json())
        self.apply({**belief, "additional_evidence_ids": [private], "value": "Closed for confidential work"})

        claim_row = WikiClaim.objects.get(pk=first_claim)
        self.assertEqual({str(pk) for pk in claim_row.additional_citations.values_list("pk", flat=True)}, {note, receipt})
        belief_row = WikiProposition.objects.get(pk=belief_id)
        self.assertEqual({str(pk) for pk in belief_row.additional_evidence.values_list("pk", flat=True)}, {second})
        self.assertTrue(WikiObservation.objects.get(pk=private).author_only)
        self.assertEqual(self.article(reader, 3, reader)["propositions"], [])
        scoped = self.article(reader, 4, reader)
        self.assertEqual({item["id"] for item in scoped["observations"]}, {first, second})
        self.assertEqual([item["id"] for item in scoped["propositions"]], [belief_id])
        self.assertEqual(scoped["propositions"][0]["confidence"], "0.65")
        self.assertEqual(scoped["propositions"][0]["additional_evidence_ids"], [second])
        self.assertEqual(self.browser.get(self.path + "/entries/" + restricted, {"at": 4, "view_as": reader}).status_code, 404)
        directory = self.browser.get(self.path, {"at": 4, "view_as": reader}).json()["entries"]
        self.assertFalse({receipt, log, note} & {item["id"] for item in directory})

        self.apply({"op": "correct_claim", "claim_id": first_claim, "value": "May close later"})
        saved_claim = next(claim for claim in self.article(depot, 4)["claims"] if claim["id"] == first_claim)
        self.assertEqual(set(saved_claim["additional_citation_ids"]), {note, receipt})
        self.assertEqual(self.article(reader, 4, reader), scoped)
        self.assertEqual(self.values(depot, 4)["status"], "Open")

        later_belief = self.apply({
            **belief, "from_tick": 8, "until_tick": None, "value": "Open", "confidence": "1",
        })
        self.assertEqual([item["id"] for item in self.article(reader, 4, reader)["propositions"]], [belief_id])
        self.assertEqual([item["id"] for item in self.article(reader, 8, reader)["propositions"]], [later_belief])

        legacy_key = uuid4()
        legacy = {
            "op": "record_observation", "observer_id": other, "source_kind": "claim", "source_id": second_claim,
            "learned_at": 3,
        }
        old_receipt = MutationReceipt.objects.create(
            principal=self.owner, operation="wiki_change", scope_key=f"wiki:{self.world}", request_key=legacy_key,
            world_id=self.world, response_status=200, result={"record_id": somebody_else, "edit_counter": 1},
            input_digest=digest_json({"expected_edit": 0, "command": legacy}),
        )
        self.assertEqual(self.post(legacy, expected=0, key=legacy_key).json()["receipt_id"], str(old_receipt.pk))

    def test_worldbuilding_records_keep_identity_across_same_time_events(self):
        hall = self.entry("Harbor Hall", initial_values=[{"field": "place_type", "value": "Building"}])
        landing = self.entry("Upper Landing", initial_values=[
            {"field": "place_type", "value": "Room"}, {"field": "located_in", "value": hall},
        ])
        quay = self.entry("Quay")
        ranger = self.entry("Ranger", "class")
        step = self.entry("Ward Step", "ability")
        bell = self.entry("Tide Bell", "item")
        keeper = self.entry("Keeper", "person")
        mira = self.entry("Mira", "person", initial_values=[
            {"field": "description", "value": "A watch recruit."},
            {"field": "located_in", "value": hall},
            {"field": "character_class", "value": ranger},
        ])
        learned = self.apply({
            "op": "record_learned_ability", "character_id": mira, "ability_id": step,
            "learned_at": 3, "source": "Training notes",
        })
        traversal = self.apply({
            "op": "record_event", "name": "Arrival upstairs", "tick": 10,
            "description": "Mira crosses the last span.", "source": "Watch log",
            "participant_ids": [mira], "place_ids": [landing],
            "ability_use": {"ability_id": step, "actor_id": mira},
            "changes": [{"entry_id": mira, "field": "located_in", "value": landing}],
        })
        ringing = self.apply({
            "op": "record_event", "name": "Evening bell", "tick": 10, "participant_ids": [keeper],
            "place_ids": [quay], "item_ids": [bell],
        })
        data = self.browser.get(self.path + "/timeline").json()["timeline"]
        self.assertEqual({(event["id"], event["tick"]) for event in data}, {(traversal, 10), (ringing, 10)})
        unused_state = next(event for event in data if event["id"] == ringing)
        self.assertEqual(unused_state["changes"], [])
        self.assertEqual({(link["entry_id"], link["role"]) for link in unused_state["links"]},
                         {(keeper, "participant"), (quay, "place"), (bell, "item")})
        self.assertEqual([event["id"] for event in self.article(bell, 10)["events"]], [ringing])
        self.assertEqual([event["id"] for event in self.article(step, 10)["events"]], [traversal])
        self.assertEqual(self.values(mira, 9)["located_in"], hall)
        self.assertEqual(self.values(mira, 10)["located_in"], landing)
        self.assertEqual({entry["id"] for entry in self.article(hall, 9)["contents"]}, {mira, landing})
        self.assertEqual([entry["id"] for entry in self.article(hall, 10)["contents"]], [landing])
        self.assertEqual(self.article(mira, 2)["learned_abilities"], [])
        self.assertEqual(self.article(mira, 3)["learned_abilities"][0]["ability_id"], step)
        self.apply({"op": "correct_learned_ability", "learned_ability_id": learned, "learned_at": 4})
        self.assertEqual(self.article(mira, 3)["learned_abilities"], [])
        self.assertEqual(self.article(mira, 4)["learned_abilities"][0]["source"], "Training notes")
        self.assertNotIn("learned_abilities", self.article(mira, 10, mira))
        self.assertEqual(self.browser.get(self.path + "/timeline", {"view_as": mira}).json()["timeline"], [])
        self.apply({"op": "rename_entry", "entry_id": ranger, "name": "Harbor Ranger"})
        self.assertEqual(self.article(ranger)["entry"]["name"], "Harbor Ranger")
        self.assertEqual(self.values(mira, 10)["character_class"], ranger)
        self.apply({"op": "edit_event", "event_id": traversal, "name": "Arrives upstairs", "participant_ids": [mira, keeper]})
        revised = self.article(mira, 10)["events"][0]
        self.assertEqual((revised["id"], revised["name"], revised["tick"]), (traversal, "Arrives upstairs", 10))
        self.assertEqual(revised["ability_use"], {"ability_id": step, "actor_id": mira})
        self.assertEqual(revised["source"], "Watch log")
        self.assertEqual(self.values(mira, 10)["located_in"], landing)

    def test_event_links_are_scoped_and_conflicting_same_time_changes_roll_back(self):
        mira = self.entry("Mira", "person")
        hall = self.entry("Harbor Hall")
        _, other = create_world(self.owner.pk, uuid4(), "Other world")
        foreign_wiki = WikiWorld.objects.create(world_id=other["world"]["id"])
        foreign = str(WikiEntry.objects.create(wiki=foreign_wiki, name="Distant harbor", kind="place").pk)
        action = {"op": "record_event", "name": "An event", "tick": 10,
                  "changes": [{"entry_id": mira, "field": "located_in", "value": hall}]}
        for links, code in (({"item_ids": [hall]}, "INVALID_EVENT_LINK"), ({"place_ids": [foreign]}, "INVALID_ENTRY")):
            with self.subTest(links=links):
                reply = self.post({**action, **links})
                self.assertEqual((reply.status_code, reply.json()["field_errors"][0]["code"]), (422, code))
                self.assertFalse(WikiEvent.objects.filter(wiki_id=self.world).exists())
        self.apply({**action, "place_ids": [hall]})
        duplicate = self.post({**action, "name": "Conflicting event"})
        self.assertEqual((duplicate.status_code, duplicate.json()["field_errors"][0]["code"]),
                         (422, "AMBIGUOUS_TRANSITION"))
        self.assertEqual(WikiEvent.objects.filter(wiki_id=self.world).count(), 1)

    def test_previous_event_receipt_still_replays(self):
        gate = self.entry("Cedar Gate")
        command = {
            "op": "record_event", "name": "The gate opens", "tick": 10, "source": "",
            "changes": [{"entry_id": gate, "field": "status", "value": "Open", "author_only": False}],
        }
        original_edit = self.edit
        event_id = self.apply(command)
        key = uuid4()
        receipt = MutationReceipt.objects.create(
            principal=self.owner, operation="wiki_change", scope_key=f"wiki:{self.world}", request_key=key,
            world_id=self.world, response_status=200, result={"record_id": event_id, "edit_counter": self.edit},
            input_digest=digest_json({"expected_edit": original_edit, "command": command}),
        )
        replayed = self.post(command, expected=original_edit, key=key)
        self.assertEqual(replayed.json()["receipt_id"], str(receipt.pk))
        self.assertEqual(replayed.json()["record_id"], event_id)
        self.assertEqual(WikiEvent.objects.filter(wiki_id=self.world).count(), 1)

    def test_approximate_and_unknown_events_do_not_create_dated_effects(self):
        actor = self.entry("Records clerk", "person")
        command = {
            "op": "record_event", "name": "Archive transfer", "tick": None, "date_precision": "bounded",
            "start_tick": 8, "end_tick": 14, "participant_ids": [actor],
        }
        forbidden = self.post({**command, "changes": [{"entry_id": actor, "field": "status", "value": "Away"}]})
        self.assertEqual(forbidden.json()["field_errors"][0]["code"], "EFFECT_TIME_REQUIRED")
        approximate = self.apply(command)
        undated = self.apply({
            "op": "record_event", "name": "Uncatalogued delivery", "tick": None, "date_precision": "unknown",
            "participant_ids": [actor],
        })
        exact = self.apply({
            "op": "record_event", "name": "Archive audit", "tick": 20, "start_tick": 18, "end_tick": 22,
            "participant_ids": [actor],
        })
        events = {event["id"]: event for event in self.article(actor)["events"]}
        self.assertEqual((events[approximate]["date_precision"], events[approximate]["tick"]), ("bounded", None))
        self.assertEqual((events[approximate]["display_start"], events[approximate]["display_end"]), (8, 14))
        self.assertEqual((events[undated]["date_precision"], events[undated]["display_start"]), ("unknown", None))
        self.assertEqual((events[exact]["date_precision"], events[exact]["display_end"]), ("exact", 22))
        self.assertEqual(self.post({"op": "correct_event_date", "event_id": approximate, "tick": 10}).status_code, 422)
        self.apply({
            "op": "edit_event", "event_id": approximate, "name": command["name"],
            "date_precision": "exact", "tick": 10, "start_tick": None, "end_tick": None,
        })
        result = WikiEvent.objects.get(pk=approximate)
        self.assertEqual((result.date_precision, result.tick, result.start_tick), ("exact", 10, None))

    def test_structured_sources_preserve_opposing_accounts_and_observation_scope(self):
        place = self.entry("Ferry terminal")
        observer = self.entry("Archivist", "person")
        source = self.entry("Ferry ledger", "source")
        self.fact(source, "source_medium", "Document")
        self.fact(source, "source_locator", "Box 4, folio 11")
        fact_id = self.fact(place, "status", "Open", source="Original margin note", citation_id=source)
        command = {"op": "record_claim", "entry_id": place, "field": "status", "value": "Closed", "tick": 3}
        self.assertEqual(self.post(command).json()["field_errors"][0]["code"], "CLAIM_ATTRIBUTION_REQUIRED")
        self.assertEqual(self.post({**command, "citation_id": place}).status_code, 422)
        claim_id = self.apply({**command, "citation_id": source})
        self.apply({
            "op": "record_observation", "source_kind": "claim", "source_id": claim_id,
            "observer_id": observer, "learned_at": 8,
        })
        event_id = self.apply({
            "op": "record_event", "name": "Ledger read", "tick": 8, "place_ids": [place], "citation_id": source,
        })
        self.apply({"op": "correct_fact", "assertion_id": fact_id, "value": "Open at low water"})
        article = self.article(place, 8)
        self.assertEqual(article["assertions"][0]["citation_id"], source)
        self.assertEqual(article["assertions"][0]["source"], "Original margin note")
        self.assertEqual(article["claims"][0]["citation_id"], source)
        self.assertIsNone(article["claims"][0]["speaker_id"])
        self.assertEqual(article["events"][0]["id"], event_id)
        self.assertEqual(article["events"][0]["citation_id"], source)
        observed = self.article(place, 8, observer)["observations"][0]
        self.assertEqual(observed["value"], "Closed")
        self.assertNotIn("source_id", observed)
        self.assertEqual(self.browser.get(self.path + "/entries/" + source, {"at": 8, "view_as": observer}).status_code, 404)

    def test_physical_and_cognitive_inputs_have_independent_scales_and_dates(self):
        actor = self.entry("Surveyor", "person")
        trait = self.entry("Work rate scale", "trait")
        skill = self.entry("Contour reading", "skill")
        part = self.entry("Left hand", "body_part")
        process = self.entry("Pattern recognition", "process")
        goal = self.entry("Survey the inlet", "goal")
        milestone = self.entry("First contour", "milestone")
        self.fact(trait, "unit", "observations/min", until_tick=10)
        self.fact(trait, "unit", "observations/hour", 10)
        first_speed = self.fact(actor, "processing_speed", "5.25", qualifier_id=trait)
        self.fact(actor, "mental_process", process)
        self.fact(actor, "skill", skill)
        self.fact(actor, "success_probability", "0.6", qualifier_id=skill)
        self.fact(actor, "part_damage_pct", "32.5", qualifier_id=part)
        self.fact(actor, "part_function_pct", "70", qualifier_id=part)
        self.fact(actor, "mood", "Focused")
        self.fact(actor, "reported_mood", "Hopeful")
        self.fact(milestone, "milestone_goal", goal)
        self.fact(milestone, "milestone_order", 1)
        invalid = {
            "op": "record_fact", "entry_id": actor, "field": "success_probability", "value": "1.01",
            "from_tick": 10, "qualifier_id": skill,
        }
        self.assertEqual(self.post(invalid).json()["field_errors"][0]["code"], "INVALID_VALUE")
        self.assertEqual(self.post({**invalid, "qualifier_id": part, "value": "0.2"}).status_code, 422)
        for time in (1, 10):
            values = {item["field"]: item for item in self.article(actor, time)["values"]}
            self.assertEqual((values["processing_speed"]["value"], values["processing_speed"]["unit"]),
                             ("5.25", "observations/min"))
            self.assertEqual(values["success_probability"]["qualifier_id"], skill)
            self.assertEqual(values["part_damage_pct"]["qualifier_id"], part)
            self.assertEqual(values["part_function_pct"]["value"], "70")
            self.assertEqual((values["mood"]["value"], values["reported_mood"]["value"]), ("Focused", "Hopeful"))
        self.assertEqual(self.article(goal)["incoming_links"][0]["entry_id"], milestone)
        learner = self.entry("Field observer", "person")
        observation = self.apply({
            "op": "record_observation", "observer_id": learner, "source_kind": "assertion",
            "source_id": first_speed, "learned_at": 2, "about_tick": 1,
        })
        event = self.apply({
            "op": "record_event", "name": "New reporting standard", "tick": 11,
            "changes": [{"entry_id": actor, "field": "processing_speed", "value": "315", "qualifier_id": trait}],
        })
        article = self.article(actor, 11)
        current = next(item for item in article["values"] if item["field"] == "processing_speed")
        self.assertEqual((current["value"], current["unit"]), ("315", "observations/hour"))
        change = next(item["changes"][0] for item in article["events"] if item["id"] == event)
        self.assertEqual((change["previous_unit"], change["unit"]), ("observations/min", "observations/hour"))
        self.assertEqual(self.article(actor, 11, learner)["observations"][0]["unit"], "observations/min")
        belief = self.apply({
            "op": "record_proposition", "holder_id": learner, "entry_id": actor, "field": "processing_speed",
            "qualifier_id": trait, "value": "5.25", "from_tick": 11, "evidence_id": observation,
        })
        beliefs = self.article(learner, 11, learner)["propositions"]
        self.assertEqual([(item["id"], item["unit"]) for item in beliefs], [(belief, "observations/min")])
        self.apply({"op": "correct_fact", "assertion_id": first_speed, "value": "5"})
        prior = next(item for item in self.article(actor, 9)["assertions"] if item["id"] == first_speed)
        self.assertEqual((prior["value"], prior["unit"]), ("5", "observations/min"))

    def test_declarations_and_goal_order_are_dated_and_independent_of_assignments(self):
        person = self.entry("Survey technician", "person")
        role = self.entry("Survey coordinator", "role")
        status = self.entry("Certified observer", "status_def")
        funds = self.entry("Expense payment", "resource")
        skill = self.entry("Verify a route", "skill")
        harbor = self.entry("Harbor")
        requirement = self.entry("Complete practical training", "requirement")
        goal = self.entry("Finish the survey", "goal")
        alpha = self.entry("Archive the results", "milestone")
        zeta = self.entry("Verify boundary points", "milestone")
        self.fact(person, "job", role)
        self.fact(person, "assigned_status", status, 2)
        self.fact(role, "role_duty", "Review recorded measurements", 2)
        self.fact(role, "declared_authority", "Approve survey routes", 2)
        self.fact(role, "authority_scope", harbor, 2)
        self.fact(role, "declared_capability", skill, 2)
        self.fact(status, "acquire_requirement", requirement, 2)
        self.fact(funds, "unit", "credits")
        self.fact(role, "declared_reward", "12.50", 2, qualifier_id=funds)
        self.assertNotIn("role_duty", self.values(person, 2))
        self.assertNotIn("assigned_status", self.values(person, 1))
        self.assertEqual(self.values(person, 2)["assigned_status"], status)
        self.assertEqual(self.values(role, 2)["authority_scope"], harbor)
        self.assertEqual(self.values(status, 2)["acquire_requirement"], requirement)
        reward = next(value for value in self.article(role, 2)["values"] if value["field"] == "declared_reward")
        self.assertEqual((reward["value"], reward["unit"]), ("12.5", "credits"))
        self.fact(alpha, "milestone_goal", goal)
        self.fact(zeta, "milestone_goal", goal)
        self.fact(alpha, "milestone_order", 2, until_tick=10)
        self.fact(alpha, "milestone_order", 0, 10)
        self.fact(zeta, "milestone_order", 1)
        self.fact(goal, "plan_requirement", requirement)
        before = self.article(goal, 9)["incoming_links"]
        after = self.article(goal, 10)["incoming_links"]
        self.assertEqual([(link["entry_id"], link["order"]) for link in before], [(zeta, 1), (alpha, 2)])
        self.assertEqual([(link["entry_id"], link["order"]) for link in after], [(alpha, 0), (zeta, 1)])

    def test_reported_lifespan_conflict_keeps_both_records_and_resolves_after_correction(self):
        for kind, start_field, end_field in (
            ("person", "birth_tick", "death_tick"),
            ("place", "creation_tick", "destruction_tick"),
            ("species", "creation_tick", "extinction_tick"),
        ):
            with self.subTest(kind=kind):
                subject = self.entry("Subject " + kind, kind)
                old_end = self.fact(subject, end_field, 1, until_tick=5)
                start = self.fact(subject, start_field, 8, 5)
                self.assertFalse(self.article(subject, 5)["findings"])
                ending = self.fact(subject, end_field, 7, 5, until_tick=10)
                findings = self.article(subject, 5)["findings"]
                self.assertEqual(len(findings), 1)
                self.assertEqual(
                    (findings[0]["code"], findings[0]["record_ids"], findings[0]["from_tick"], findings[0]["until_tick"]),
                    ("LIFESPAN_CONFLICT", [start, ending], 5, 10),
                )
                self.assertNotIn(old_end, findings[0]["record_ids"])
                self.apply({"op": "correct_fact", "assertion_id": start, "value": 7})
                self.assertFalse(self.article(subject, 5)["findings"])
                self.assertTrue(WikiFinding.objects.filter(pk=findings[0]["id"], resolved_at_edit=self.edit).exists())

        observer = self.entry("Historical witness", "person")
        character = self.entry("Historical subject", "person")
        self.discover(character, observer, 0)
        self.fact(character, "birth_tick", 9, author_only=True)
        self.fact(character, "death_tick", 4)
        self.assertEqual(self.article(character)["findings"][0]["code"], "LIFESPAN_CONFLICT")
        self.assertNotIn("findings", self.article(character, 0, observer))

    def test_lifecycle_windows_keep_sources_precision_and_effective_dates(self):
        person = self.entry("Surveyor", "person")
        source = self.entry("Birth register", "source")
        self.apply({"op": "set_calendar", "days_per_year": 10})
        window = self.fact(person, "birth_window", "4:8", 2, until_tick=20, citation_id=source)
        unknown = self.fact(person, "death_window", "unknown", 2)
        exact = self.fact(person, "birth_tick", 9, 5)
        before = self.article(person, 1)
        self.assertIsNone(before["age_years"])
        self.assertEqual(next(item["state"] for item in before["values"] if item["field"] == "birth_window"), "unknown")
        read = self.article(person, 15)
        self.assertIsNone(read["age_years"])
        finding = read["findings"][0]
        self.assertEqual((finding["code"], finding["record_ids"], finding["from_tick"], finding["until_tick"]),
                         ("DATE_OUTSIDE_WINDOW", [exact, window], 5, 20))
        self.assertEqual(next(item["citation_id"] for item in read["assertions"] if item["id"] == window), source)
        self.assertEqual(next(item["value"] for item in read["assertions"] if item["id"] == unknown), "unknown")

        self.apply({"op": "correct_fact", "assertion_id": exact, "value": 6})
        self.assertFalse(self.article(person, 16)["findings"])
        self.assertEqual(self.article(person, 16)["age_years"], 1)
        invalid = self.post({"op": "record_fact", "entry_id": person, "field": "death_window", "value": "10:9", "from_tick": 2})
        self.assertEqual(invalid.json()["field_errors"][0]["code"], "INVALID_DATE_WINDOW")

        for kind, ending in (("item", "destruction_window"), ("species", "extinction_window")):
            subject = self.entry(kind + " record", kind)
            start = self.fact(subject, "creation_window", "8:10", 2)
            end = self.fact(subject, ending, "2:4", 2)
            self.assertEqual(self.article(subject, 2)["findings"][0]["record_ids"], [start, end])
            self.assertEqual(self.article(subject, 2)["findings"][0]["code"], "LIFESPAN_CONFLICT")
            self.apply({"op": "correct_fact", "assertion_id": end, "value": "7:8"})
            self.assertFalse(self.article(subject, 2)["findings"])

    def test_profile_names_titles_and_nationality_preserve_date_and_identity(self):
        actor = self.entry("Riley", "person")
        organism = self.entry("Kelp glider", "organism")
        place = self.entry("Reed hatchery")
        origin = self.entry("Salt marsh")
        shelter = self.entry("Dune bed")
        citizenship = self.entry("Harbor federation", "group")
        rank = self.entry("First works", "role")
        self.fact(actor, "alias", "Archivist")
        self.fact(actor, "epithet", "Keeper of the tides", 2)
        self.fact(actor, "epithet", "Night navigator", 3, until_tick=6)
        self.fact(actor, "nationality", citizenship, 2)
        self.fact(actor, "nationality", origin, 3, until_tick=6)
        self.fact(place, "title", rank, 2, qualifier_id=citizenship)
        self.assertEqual(self.values(place, 2)["title"], rank)
        self.assertTrue(any(link["entry_id"] == place for link in self.article(rank, 2)["incoming_links"]))
        self.assertEqual({item["value"] for item in self.article(actor, 4)["values"] if item["field"] == "epithet"},
                         {"Keeper of the tides", "Night navigator"})
        self.assertEqual(self.values(actor, 6)["epithet"], "Keeper of the tides")
        self.assertEqual([link["entry_id"] for link in self.article(origin, 4)["incoming_links"]], [actor])
        self.assertFalse(self.article(origin, 6)["incoming_links"])
        self.assertEqual(self.values(actor, 6)["nationality"], citizenship)

        self.fact(organism, "birthplace", place)
        self.fact(organism, "origin", origin)
        self.fact(organism, "residence", shelter)
        self.fact(organism, "located_in", place)
        self.event("Return to the marsh", 7, (organism, "located_in", origin))
        self.assertEqual(self.values(organism, 7)["birthplace"], place)
        self.assertEqual(self.values(organism, 7)["origin"], origin)
        self.assertEqual(self.values(organism, 7)["residence"], shelter)
        self.assertEqual(self.values(organism, 7)["located_in"], origin)
        event = self.apply({"op": "record_event", "name": "Record check", "tick": 7, "participant_ids": [actor]})
        self.apply({"op": "rename_entry", "entry_id": actor, "name": "Riley Aster"})
        self.assertEqual(self.article(actor, 7)["entry"]["name"], "Riley Aster")
        self.assertEqual(self.article(actor, 7)["events"][0]["id"], event)

    def test_reusable_behavior_links_capabilities_sources_and_authored_occurrences(self):
        actor = self.entry("Surveyor", "person")
        organism = self.entry("Coastal glider", "organism")
        equipment = self.entry("Survey kit", "item")
        site = self.entry("Shore station")
        plan = self.entry("Check the records", "goal")
        physical = self.entry("Handle a sample", "ability")
        financial = self.entry("Reconcile entries", "ability")
        self.fact(physical, "ability_domain", "Physical")
        self.fact(financial, "ability_domain", "Financial")
        behavior = self.entry("Survey a station", "behavior")
        other = self.entry("Review the log", "behavior")
        self.fact(behavior, "behavior_capability", physical)
        self.fact(behavior, "behavior_capability", financial)
        self.fact(behavior, "behavior_grant", equipment)
        self.fact(behavior, "behavior_target", site)
        self.fact(behavior, "behavior_context", site)
        self.fact(behavior, "behavior_goal", plan)
        self.fact(actor, "available_behavior", behavior, 4)
        self.fact(actor, "available_behavior", other, 5)
        self.fact(organism, "available_behavior", behavior, 4)
        self.assertFalse(any(item["field"] == "available_behavior" for item in self.article(actor, 3)["values"]))
        values = self.article(actor, 5)["values"]
        self.assertEqual({item["value"] for item in values if item["field"] == "available_behavior"},
                         {behavior, other})
        self.assertEqual({item["entry_id"] for item in self.article(behavior, 4)["incoming_links"]}, {actor, organism})
        self.assertEqual(self.article(equipment, 4)["incoming_links"][0]["entry_id"], behavior)
        capabilities = {item["value"] for item in self.article(behavior, 4)["values"] if item["field"] == "behavior_capability"}
        self.assertEqual(capabilities, {physical, financial})

        occurrence = self.apply({
            "op": "record_event", "name": "Site survey", "tick": 6, "behavior_ids": [behavior], "performer_ids": [actor],
        })
        recorded = self.article(behavior, 6)["events"][0]
        self.assertEqual(recorded["id"], occurrence)
        self.assertIn({"entry_id": behavior, "role": "behavior"}, recorded["links"])
        self.assertFalse(recorded["changes"])
        self.assertEqual(self.post({
            "op": "record_event", "name": "Invalid behavior", "tick": 6, "behavior_ids": [financial],
        }).status_code, 422)

    def test_latest_sightings_use_known_observations_and_keep_equal_time_reports(self):
        subject = self.entry("Walker", "person")
        witness = self.entry("Witness", "person")
        bystander = self.entry("Bystander", "person")
        pier = self.entry("North pier")
        observatory = self.entry("Observatory")
        other = self.entry("Market")
        first_location = self.fact(subject, "located_in", pier, until_tick=5)
        self.fact(subject, "located_in", observatory, 5)
        self.discover(subject, bystander)
        first = self.apply({
            "op": "record_observation", "observer_id": witness, "source_kind": "assertion",
            "source_id": first_location, "about_tick": 3, "learned_at": 8,
        })
        claim = self.apply({
            "op": "record_claim", "entry_id": subject, "field": "located_in", "value": other,
            "tick": 3, "speaker_id": bystander,
        })
        concurrent = self.apply({
            "op": "record_observation", "observer_id": witness, "source_kind": "claim", "source_id": claim, "learned_at": 8,
        })
        self.apply({
            "op": "record_observation", "observer_id": witness, "source_kind": "assertion",
            "source_id": first_location, "about_tick": 1, "learned_at": 9,
        })
        self.assertFalse(self.article(subject, 7)["last_sightings"])
        self.assertFalse(self.article(subject, 9, bystander)["last_sightings"])
        for observer in (None, witness):
            self.assertEqual({item["id"] for item in self.article(subject, 9, observer)["last_sightings"]},
                             {first, concurrent})
        self.assertEqual(self.values(subject, 9)["located_in"], observatory)

    def test_in_world_variants_have_independent_identity_events_and_scoped_reads(self):
        original = self.entry("Lina", "person", overview="Coastal archivist")
        variant = self.entry("Lina of the northern coast", "person", variant_of_id=original)
        other = self.entry("Uncatalogued creature", "organism", author_only=True)
        self.fact(variant, "birth_tick", 2)
        event = self.apply({
            "op": "record_event", "name": "Catalog review", "tick": 10, "performer_ids": [variant],
        })
        self.assertEqual(str(WikiEntry.objects.get(pk=variant).variant_of_id), original)
        self.assertEqual(self.article(original)["variant_ids"], [variant])
        self.assertEqual(self.article(variant)["variant_of_id"], original)
        self.assertFalse(self.article(original, 10)["events"])
        self.assertEqual([item["id"] for item in self.article(variant, 10)["events"]], [event])
        self.assertEqual(self.values(original, 10)["birth_tick"], "unknown")
        self.assertEqual(self.values(variant, 10)["birth_tick"], 2)

        observer = self.entry("Witness", "person")
        self.discover(variant, observer)
        self.assertNotIn("variant_of_id", self.article(variant, 10, observer))
        self.discover(original, observer)
        self.assertNotIn("variant_ids", self.article(original, 10, observer))

        place = self.entry("Harbor")
        _, foreign = create_world(self.owner.pk, uuid4(), "Separate Wiki")
        foreign_wiki = WikiWorld.objects.create(world_id=foreign["world"]["id"])
        foreign_actor = WikiEntry.objects.create(wiki=foreign_wiki, name="Remote actor", kind="person")
        for target, expected_error in (
            (variant, "RELATIONSHIP_CYCLE"), (place, "INVALID_VARIANT"), (str(foreign_actor.pk), "INVALID_ENTRY"),
        ):
            invalid = self.post({"op": "set_variant_origin", "entry_id": variant, "variant_of_id": target})
            self.assertEqual(invalid.status_code, 422)
            self.assertEqual(invalid.json()["field_errors"][0]["code"], expected_error)
        invalid = self.post({"op": "set_variant_origin", "entry_id": original, "variant_of_id": variant})
        self.assertEqual(invalid.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")
        invalid = self.post({"op": "create_entry", "name": "Invalid variant", "kind": "place", "variant_of_id": original})
        self.assertEqual(invalid.status_code, 422)

        self.apply({"op": "set_variant_origin", "entry_id": variant, "variant_of_id": other})
        self.assertFalse(self.article(original)["variant_ids"])
        self.assertEqual(self.article(other)["variant_ids"], [variant])
        self.apply({"op": "set_variant_origin", "entry_id": variant, "variant_of_id": None})
        self.assertIsNone(self.article(variant, 10)["variant_of_id"])
        self.assertEqual([item["id"] for item in self.article(variant, 10)["events"]], [event])

    def test_shared_plan_positions_preserve_both_values_across_rename(self):
        goal = self.entry("Open archive", "goal")
        milestones = [self.entry(name, "milestone") for name in ("Record contents", "List supplies")]
        for entry in milestones:
            self.fact(entry, "milestone_goal", goal)
            self.fact(entry, "milestone_order", 1)
        before = self.article(goal)["incoming_links"]
        self.assertEqual([(link["order"], link["order_shared"]) for link in before], [(1, True), (1, True)])
        self.apply({"op": "rename_entry", "entry_id": milestones[0], "name": "A record of contents"})
        self.assertEqual(self.article(goal)["incoming_links"], before)
        self.event("Reorder plan", 10, (milestones[0], "milestone_order", 2))
        after = self.article(goal, 10)["incoming_links"]
        self.assertEqual([(link["entry_id"], link["order"]) for link in after], [(milestones[1], 1), (milestones[0], 2)])
        self.assertFalse(any(link.get("order_shared") for link in after))

    def test_terminal_requirements_reuse_methods_and_reopen_explicit_fulfillment(self):
        goal = self.entry("Publish a history", "goal")
        first_requirement = self.entry("Verify the account", "requirement")
        second_requirement = self.entry("Confirm the archive", "requirement")
        method = self.entry("Check the source records", "method")
        source = self.entry("Catalog register", "source")
        self.fact(goal, "plan_requirement", first_requirement)
        self.fact(goal, "plan_requirement", second_requirement)
        self.fact(goal, "requirement_mode", "All listed")
        self.fact(method, "method_requirement", first_requirement)
        self.fact(second_requirement, "alternative_method", method, 2, citation_id=source)
        self.assertEqual(self.values(goal, 0)["requirement_mode"], "All listed")
        self.assertNotIn("alternative_method", self.values(second_requirement, 1))
        self.assertEqual(self.values(second_requirement, 2)["alternative_method"], method)
        self.assertEqual(self.values(method, 2)["method_requirement"], first_requirement)

        final_step = self.entry("Archive the note", "method_step")
        first_step = self.entry("Verify the date", "method_step")
        self.fact(final_step, "step_method", method, 2)
        self.fact(first_step, "step_method", method, 3)
        self.fact(final_step, "step_order", 2, 2)
        position = self.fact(first_step, "step_order", 1, 3, citation_id=source)
        steps = [link for link in self.article(method, 3)["incoming_links"] if link["field"] == "step_method"]
        self.assertEqual([(link["entry_id"], link["order"]) for link in steps], [(first_step, 1), (final_step, 2)])
        self.assertEqual(
            next(item["citation_id"] for item in self.article(first_step, 3)["assertions"] if item["id"] == position),
            source,
        )

        event = self.apply({
            "op": "record_event", "name": "Logbook corroborated", "tick": 8,
            "fulfillment_ids": [first_requirement, first_step], "citation_id": source,
        })
        linked = self.article(first_step, 8)["events"][0]
        self.assertEqual(linked["id"], event)
        self.assertEqual({link["entry_id"] for link in linked["links"] if link["role"] == "fulfillment"},
                         {first_requirement, first_step})
        self.assertFalse(linked["changes"])
        self.assertEqual(self.article(first_requirement, 8)["events"][0]["id"], event)
        self.assertFalse(self.article(second_requirement, 8)["events"])
        self.assertEqual(self.values(goal, 8)["requirement_mode"], "All listed")
        wrong_target = self.post({
            "op": "record_event", "name": "Invalid target", "tick": 8, "fulfillment_ids": [goal],
        })
        self.assertEqual(wrong_target.status_code, 422)

    def test_shared_subgoal_uses_each_parents_order_and_rejects_mixed_cycles(self):
        first_plan = self.entry("Prepare atlas", "goal")
        second_plan = self.entry("Archive survey", "goal")
        shared = self.entry("Verify elevations", "goal")
        other = self.entry("Collect deposits", "goal")
        self.fact(shared, "parent_goal", first_plan)
        self.fact(shared, "goal_order", 7)
        self.fact(shared, "shared_parent_goal", second_plan, 3)
        self.fact(shared, "shared_goal_order", 3, 3, until_tick=6, qualifier_id=second_plan)
        self.fact(shared, "shared_goal_order", 1, 6, qualifier_id=second_plan)
        self.fact(other, "parent_goal", second_plan)
        self.fact(other, "goal_order", 2)
        self.fact(shared, "shared_parent_goal", first_plan)

        def order(goal, at):
            return [(item["entry_id"], item["order"]) for item in self.article(goal, at)["incoming_links"]]

        self.assertEqual(order(first_plan, 6), [(shared, 7)])
        self.assertEqual(order(second_plan, 2), [(other, 2)])
        self.assertEqual(order(second_plan, 3), [(other, 2), (shared, 3)])
        self.assertEqual(order(second_plan, 6), [(shared, 1), (other, 2)])
        cycle = self.post({
            "op": "record_fact", "entry_id": second_plan, "field": "parent_goal", "value": shared, "from_tick": 3,
        })
        self.assertEqual(cycle.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")
        self.assertEqual(order(second_plan, 6), [(shared, 1), (other, 2)])

    def test_motivations_link_authored_values_preferences_and_independent_desires(self):
        actor = self.entry("Harbor custodian", "person")
        bird = self.entry("Nesting seabird", "organism")
        quiet = self.entry("Quiet", "value_def")
        dusk = self.entry("Dusk pier")
        preference = self.entry("Leave the nesting site undisturbed", "preference")
        motive = self.entry("Guard the nesting site", "motivation")
        self.fact(actor, "actor_value", quiet, 2)
        self.fact(bird, "actor_value", quiet, 2)
        self.fact(actor, "mood", "Frustrated", 3, until_tick=4)
        self.fact(preference, "preference_holder", actor, 2)
        self.fact(preference, "avoided_entry", dusk, 2)
        self.fact(motive, "motivation_value", quiet, 2)
        self.fact(motive, "motivation_preference", preference, 2)
        self.assertEqual(self.values(actor, 4)["actor_value"], quiet)
        self.assertNotEqual(self.values(actor, 4).get("mood"), "Frustrated")
        self.assertEqual({value["entry_id"] for value in self.article(quiet, 4)["incoming_links"]
                          if value["field"] == "actor_value"}, {actor, bird})
        self.assertEqual(self.values(preference, 2)["avoided_entry"], dusk)
        self.fact(dusk, "status", "Restricted")
        for mode, desired in (("Achieve", "Open to research"), ("Maintain", "Restricted")):
            goal = self.entry(desired, "goal")
            self.fact(goal, "goal_owner", actor)
            self.fact(goal, "goal_mode", mode)
            self.fact(goal, "goal_motivation", motive, 2)
            self.apply({
                "op": "record_proposition", "holder_id": goal, "entry_id": dusk,
                "field": "status", "value": desired, "from_tick": 2,
            })
        self.assertEqual(sum(item["field"] == "goal_motivation" for item in self.article(motive, 5)["incoming_links"]), 2)
        self.assertEqual(self.values(dusk, 5)["status"], "Restricted")
        self.assertFalse(self.article(dusk, 5)["findings"])

    def test_causal_accounts_keep_ordered_beliefs_independent_of_canon_and_knowledge_scope(self):
        investigator = self.entry("Investigator", "person")
        witness = self.entry("Witness", "person")
        signal = self.entry("Harbor signal", "item")
        log = self.entry("Dispatch register", "source")
        self.fact(signal, "status", "Operational")
        self.discover(investigator, witness)
        self.discover(signal, investigator)
        self.discover(log, investigator, at=5)

        def belief(value, *, holder=investigator, start=2, private=False):
            return self.apply({
                "op": "record_proposition", "holder_id": holder, "entry_id": signal,
                "field": "status", "value": value, "from_tick": start, "author_only": private,
            })

        cause, intermediary, outcome = [belief(value) for value in ("Unpowered", "Signal dimmed", "Signal missed")]
        terms = [{"phase": phase, "belief_id": statement} for phase, statement in (
            ("cause", cause), ("intermediary", intermediary), ("outcome", outcome),
        )]
        command = {
            "op": "record_causal_account", "holder_id": investigator, "title": "Loss of illumination",
            "from_tick": 4, "until_tick": 8, "citation_id": log, "terms": terms,
        }
        account = self.apply(command)
        self.assertFalse(self.article(investigator, 3)["causal_accounts"])
        read = self.article(investigator, 4)["causal_accounts"][0]
        self.assertEqual((read["id"], read["citation_id"]), (account, log))
        self.assertEqual([term["belief"]["id"] for term in read["terms"]], [cause, intermediary, outcome])
        self.assertEqual(self.values(signal, 5)["status"], "Operational")
        self.assertFalse(self.article(investigator, 4, investigator)["causal_accounts"])
        self.assertEqual(self.article(investigator, 5, investigator)["causal_accounts"][0]["id"], account)
        self.assertFalse(self.article(investigator, 5, witness)["causal_accounts"])
        self.assertFalse(self.article(investigator, 8, investigator)["causal_accounts"])

        wrong_holder = belief("No reason given", holder=witness)
        future_belief = belief("Replacement planned", start=9)
        for invalid in (wrong_holder, future_belief, str(uuid4())):
            error = self.post({**command, "terms": [{"phase": "cause", "belief_id": invalid}]})
            self.assertEqual(error.status_code, 422)
            self.assertEqual(error.json()["field_errors"][0]["code"], "INVALID_CAUSAL_TERM")

        restricted = belief("Unlisted mechanism", private=True)
        private_account = self.apply({**command, "title": "Restricted account",
                                     "terms": [{"phase": "cause", "belief_id": restricted}]})
        self.assertEqual({record["id"] for record in self.article(investigator, 5)["causal_accounts"]},
                         {account, private_account})
        self.assertEqual([record["id"] for record in self.article(investigator, 5, investigator)["causal_accounts"]],
                         [account])
        self.assertEqual(self.apply({**command, "op": "correct_causal_account", "account_id": account,
                                     "title": "Corrected illumination account", "terms": terms[:2]}), account)
        corrected = self.article(investigator, 5, investigator)["causal_accounts"][0]
        self.assertEqual(corrected["title"], "Corrected illumination account")
        self.assertEqual([term["belief"]["id"] for term in corrected["terms"]], [cause, intermediary])

    def test_contextual_measurements_and_relationship_declarations_keep_dated_references(self):
        actor = self.entry("Inspector", "person")
        capability = self.entry("Safety inspection", "skill")
        site = self.entry("Ferry terminal")
        source = self.entry("Inspection ledger", "source")
        scale = self.entry("Inspections per hour", "trait")
        self.fact(scale, "unit", "inspections/hour")
        contexts = []
        for name, probability in (("Clear visibility", "0.9"), ("Low visibility", "0.4")):
            context = self.entry(name, "context")
            contexts.append(context)
            self.fact(context, "context_actor", actor, 2)
            self.fact(context, "context_capability", capability, 2)
            self.fact(context, "context_circumstance", site, 2)
            self.fact(context, "context_probability", probability, 2)
            self.fact(context, "processing_speed", "2.5", 2, qualifier_id=scale, citation_id=source)
            self.assertEqual(self.values(context, 2)["context_probability"], probability)
            record = next(fact for fact in self.article(context, 2)["assertions"] if fact["field"] == "processing_speed")
            self.assertEqual((record["unit"], record["citation_id"]), ("inspections/hour", source))
        self.assertFalse(self.article(actor, 1)["incoming_links"])
        self.assertEqual({link["entry_id"] for link in self.article(actor, 2)["incoming_links"]}, set(contexts))
        invalid = self.post({
            "op": "record_fact", "entry_id": contexts[0], "field": "context_capability", "value": site, "from_tick": 2,
        })
        self.assertEqual(invalid.status_code, 422)
        _, foreign = create_world(self.owner.pk, uuid4(), "Separate Wiki")
        foreign_wiki = WikiWorld.objects.create(world_id=foreign["world"]["id"])
        foreign_skill = WikiEntry.objects.create(wiki=foreign_wiki, kind="skill", name="Foreign skill")
        invalid = self.post({
            "op": "record_fact", "entry_id": contexts[0], "field": "context_capability",
            "value": str(foreign_skill.pk), "from_tick": 2,
        })
        self.assertEqual(invalid.status_code, 422)

        organization = self.entry("Ferry operator", "group")
        definition = self.entry("Inspection agreement", "relation_def")
        wanted = self.entry("Provide certification", "requirement")
        credits = self.entry("Credits", "resource")
        self.fact(credits, "unit", "credits")
        relationship = self.entry("Terminal inspection", "relation")
        self.fact(relationship, "relationship_type", definition)
        self.fact(relationship, "first_party", actor)
        self.fact(relationship, "second_party", organization)
        self.fact(relationship, "first_party_role", "Inspector")
        self.fact(relationship, "acquire_requirement", wanted)
        self.fact(relationship, "declared_cost", "15", 4, qualifier_id=credits)
        self.fact(relationship, "declared_capability", capability, 4)
        for subject, field in ((actor, "first_party"), (organization, "second_party"), (definition, "relationship_type")):
            self.assertIn(relationship, {link["entry_id"] for link in self.article(subject, 4)["incoming_links"]
                                         if link["field"] == field})
        self.assertNotIn("declared_cost", self.values(relationship, 3))
        self.assertEqual(self.values(relationship, 4)["acquire_requirement"], wanted)
        cost = next(v for v in self.article(relationship, 4)["values"] if v["field"] == "declared_cost")
        self.assertEqual((cost["value"], cost["unit"]), ("15", "credits"))
        invalid = self.post({
            "op": "record_fact", "entry_id": relationship, "field": "relationship_type", "value": site, "from_tick": 4,
        })
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(self.values(relationship, 4)["relationship_type"], definition)

    def test_context_probability_range_and_difficulty_have_independent_evidence_and_dates(self):
        from .models import WikiAssertion

        context = self.entry("Sorting a disputed record", "context")
        source = self.entry("Reviewer worksheet", "source")
        scale = self.entry("Review complexity", "trait")
        self.fact(scale, "unit", "review points")
        probability = self.fact(context, "context_probability", "0.6", 2)
        command = {"op": "record_fact", "entry_id": context, "field": "context_probability_range",
                   "from_tick": 4, "until_tick": 7, "citation_id": source}
        for invalid in ("0.8:0.2", "0.1:1.1", "0.2:", "-0.1:0.5"):
            self.assertEqual(self.post({**command, "value": invalid}).status_code, 422)
        limits = self.apply({**command, "value": "0.700:0.90"})
        difficult = self.fact(context, "context_difficulty", "2.500", 5, qualifier_id=scale, citation_id=source)
        self.assertEqual(self.values(context, 3)["context_probability_range"], "unknown")
        self.assertEqual(self.values(context, 4).get("context_difficulty", "unknown"), "unknown")
        finding = self.article(context, 5)["findings"][0]
        self.assertEqual((finding["code"], set(finding["record_ids"])),
                         ("PROBABILITY_OUTSIDE_RANGE", {probability, limits}))
        measure = WikiAssertion.objects.get(pk=difficult)
        self.assertEqual((measure.value, str(measure.qualifier_id), measure.recorded_unit, str(measure.citation_id)),
                         ("2.5", scale, "review points", source))
        self.assertEqual(WikiAssertion.objects.get(pk=limits).value, "0.7:0.9")
        self.assertEqual((finding["from_tick"], finding["until_tick"]), (4, 7))
        self.assertEqual(self.values(context, 7)["context_probability_range"], "unknown")
        self.assertEqual(self.post({
            "op": "record_fact", "entry_id": context, "field": "context_difficulty", "value": "4",
            "from_tick": 7, "qualifier_id": source,
        }).status_code, 422)
        self.apply({"op": "correct_fact", "assertion_id": probability, "value": "0.75"})
        self.assertFalse(self.article(context, 5)["findings"])
        self.assertEqual(self.values(context, 5)["context_probability_range"], "0.7:0.9")

    def test_relationship_policies_keep_exact_overlaps_and_recheck_affected_assignments(self):
        office = self.entry("Survey office", "group")
        person = self.entry("Surveyor", "person")
        first_place = self.entry("North station")
        second_place = self.entry("South station")
        definition = self.entry("Station oversight", "relation_def")
        other_type = self.entry("Schedules maintenance", "relation_def")
        self.fact(definition, "relationship_direction", "Directed")
        allowed = self.fact(definition, "allowed_first_party_kind", "group", 2)
        self.fact(definition, "allowed_second_party_kind", "place")
        cap = self.fact(definition, "first_party_limit", 1, 4, until_tick=10)
        self.fact(definition, "first_party_limit", 2, 10)

        def relationship(name, relationship_type, first, second=None):
            record = self.entry(name, "relation")
            link = self.fact(record, "relationship_type", relationship_type)
            party = self.fact(record, "first_party", first)
            if second is not None:
                self.fact(record, "second_party", second)
            return record, link, party

        north, _, _ = relationship("North oversight", definition, office, first_place)
        alternate, _, _ = relationship("Maintenance plan", other_type, office, second_place)
        incomplete, _, _ = relationship("Open oversight draft", definition, office)
        south = self.entry("South oversight", "relation")
        type_assertion = self.fact(south, "relationship_type", definition)
        wrong_party = self.fact(south, "first_party", person, until_tick=6)
        self.fact(south, "second_party", second_place)
        self.fact(south, "first_party", office, 6)

        issues = self.article(south, 12)["findings"]
        self.assertEqual([(row["code"], row["from_tick"], row["until_tick"]) for row in issues], [
            ("RELATIONSHIP_PARTY_KIND", 2, 6), ("RELATIONSHIP_PARTY_LIMIT", 6, 10),
        ])
        kind_issue, limit_issue = issues
        self.assertEqual(kind_issue["details"], {
            "relationship_type_id": definition, "actual_kind": "person", "allowed_kinds": ["group"],
        })
        self.assertEqual(kind_issue["record_entries"], {
            allowed: definition, wrong_party: south, type_assertion: south,
        })
        self.assertEqual(kind_issue["record_fields"], {
            allowed: "allowed_first_party_kind", wrong_party: "first_party", type_assertion: "relationship_type",
        })
        self.assertEqual(limit_issue["details"]["actual_count"], 2)
        self.assertEqual(limit_issue["details"]["maximum_count"], 1)
        self.assertEqual(self.article(north, 12)["findings"][0]["from_tick"], 6)
        self.assertFalse(self.article(alternate, 12)["findings"])
        self.assertFalse(self.article(incomplete, 12)["findings"])

        self.apply({"op": "correct_fact", "assertion_id": wrong_party, "value": office})
        self.assertEqual(
            [(row["code"], row["from_tick"], row["until_tick"]) for row in self.article(south, 12)["findings"]],
            [("RELATIONSHIP_PARTY_LIMIT", 4, 6), ("RELATIONSHIP_PARTY_LIMIT", 6, 10)],
        )
        self.apply({"op": "correct_fact", "assertion_id": cap, "value": 2})
        self.assertFalse(self.article(south, 12)["findings"])
        self.assertFalse(self.article(north, 12)["findings"])
        self.assertTrue(WikiFinding.objects.filter(pk=limit_issue["id"], resolved_at_edit=self.edit).exists())

    def test_anatomy_and_weight_keep_separate_definitions_state_and_units(self):
        actor = self.entry("Surveyor", "person")
        organism = self.entry("Mangrove climber", "organism")
        limb = self.entry("Forelimb", "body_part")
        hand = self.entry("Grasping fingers", "body_part")
        grasping = self.entry("Grasping", "body_fn")
        self.fact(hand, "part_parent", limb, 2)
        self.fact(hand, "body_function", grasping, 2)
        for subject in (actor, organism):
            self.fact(subject, "anatomy", hand, 2)
            self.fact(subject, "body_function", grasping, 2)
        self.fact(organism, "part_function_pct", "72.5", 4, qualifier_id=hand)
        self.assertEqual(self.values(organism, 4)["part_function_pct"], "72.5")
        self.assertNotIn("part_function_pct", self.values(organism, 2))
        self.assertEqual(self.values(hand, 4)["part_parent"], limb)
        self.assertFalse(self.article(limb, 1)["incoming_links"])
        self.assertEqual(self.article(limb, 2)["incoming_links"][0]["entry_id"], hand)
        self.assertEqual({link["entry_id"] for link in self.article(grasping, 2)["incoming_links"]},
                         {actor, hand, organism})
        cycle = self.post({"op": "record_fact", "entry_id": limb, "field": "part_parent", "value": hand, "from_tick": 2})
        self.assertEqual(cycle.json()["field_errors"][0]["code"], "RELATIONSHIP_CYCLE")
        self.assertEqual(self.post({
            "op": "record_fact", "entry_id": hand, "field": "body_function", "value": organism, "from_tick": 2,
        }).status_code, 422)

        scale = self.entry("Force gauge", "trait")
        register = self.entry("Scale readings", "source")
        self.fact(scale, "unit", "newtons")
        self.fact(actor, "mass_kg", "70.5")
        first = self.fact(actor, "weight_measure", "691", 2, until_tick=6, qualifier_id=scale, citation_id=register)
        self.event("Change gauge units", 6, (scale, "unit", "pounds-force"))
        self.fact(actor, "weight_measure", "155", 6, qualifier_id=scale)
        latest = self.article(actor, 6)
        historical = next(item for item in latest["assertions"] if item["id"] == first)
        self.assertEqual((historical["value"], historical["unit"], historical["citation_id"]), ("691", "newtons", register))
        self.assertEqual(self.values(actor, 6)["mass_kg"], "70.5")
        self.assertEqual(next(item for item in latest["values"] if item["field"] == "weight_measure")["unit"], "pounds-force")

    def test_item_use_and_resource_movements_are_dated_and_preserve_balances(self):
        owner = self.entry("Survey company", "group")
        borrower = self.entry("Surveyor", "person")
        harness = self.entry("Survey harness", "item")
        self.fact(harness, "owner", owner)
        self.fact(harness, "possessor", owner)
        self.event("Loan the harness", 5, (harness, "possessor", borrower), (harness, "equipped_by", borrower))
        self.fact(harness, "worn_by", borrower, 5)
        self.fact(harness, "carried_by", borrower, 5)
        self.assertEqual(self.values(harness, 4)["possessor"], owner)
        self.assertEqual(self.values(harness, 5)["owner"], owner)
        self.assertEqual({link["field"] for link in self.article(borrower, 5)["incoming_links"]},
                         {"possessor", "equipped_by", "worn_by", "carried_by"})
        water = self.entry("Potable water", "resource")
        credits = self.entry("Survey credits", "resource")
        source = self.entry("Supply docket", "source")
        self.fact(water, "unit", "liters")
        self.fact(credits, "unit", "credits")
        self.fact(owner, "resource_amount", "18", qualifier_id=water)
        self.fact(borrower, "resource_amount", "40", qualifier_id=credits)
        for resource, unit, start in ((water, "liters", 6), (credits, "credits", 7)):
            movement = self.entry("Delivery at " + str(start), "resource_mv")
            self.fact(movement, "movement_sender", owner, start)
            self.fact(movement, "movement_recipient", borrower, start)
            amount_id = self.fact(movement, "movement_amount", "2.5", start, qualifier_id=resource, citation_id=source)
            self.assertFalse(any(link["entry_id"] == movement for link in self.article(owner, start - 1)["incoming_links"]))
            for holder in (owner, borrower):
                self.assertTrue(any(link["entry_id"] == movement for link in self.article(holder, start)["incoming_links"]))
            amount = next(item for item in self.article(movement, start)["assertions"] if item["id"] == amount_id)
            self.assertEqual((amount["value"], amount["unit"], amount["citation_id"]), ("2.5", unit, source))
        self.assertEqual(self.values(owner, 7)["resource_amount"], "18")
        self.assertEqual(self.values(borrower, 7)["resource_amount"], "40")

    def test_uncertain_claim_and_correction_preserve_learned_evidence(self):
        harbor = self.entry("Harbor")
        observer = self.entry("Records clerk", "person")
        source = self.entry("Found register", "source")
        self.fact(harbor, "status", "Open")
        command = {
            "op": "record_claim", "entry_id": harbor, "field": "status", "value": "Closed for repairs",
            "citation_id": source, "tick": None, "date_precision": "bounded", "start_tick": 3, "end_tick": 6,
        }
        claim = self.apply(command)
        learn = {
            "op": "record_observation", "observer_id": observer, "source_kind": "claim",
            "source_id": claim, "learned_at": 2,
        }
        self.assertEqual(self.post(learn).json()["field_errors"][0]["code"], "INVALID_LEARNING_TIME")
        evidence = self.apply({**learn, "learned_at": 8})
        self.assertIsNone(self.article(harbor, 8, observer)["observations"][0]["about_tick"])
        self.assertEqual(self.article(harbor, 8)["claims"][0]["start_tick"], 3)
        self.apply({
            "op": "correct_claim", "claim_id": claim, "value": "Closed for inspection",
            "date_precision": "unknown", "tick": None, "start_tick": None, "end_tick": None,
        })
        article = self.article(harbor, 8)
        self.assertEqual([(item["id"], item["value"], item["date_precision"]) for item in article["claims"]],
                         [(claim, "Closed for inspection", "unknown")])
        self.assertEqual(article["findings"][0]["record_ids"], [claim, evidence])
        self.assertEqual(self.values(harbor, 8)["status"], "Open")
        self.assertEqual(self.article(harbor, 8, observer)["observations"][0]["value"], "Closed for repairs")

    def test_private_units_do_not_leak_via_shareable_measurements(self):
        speaker = self.entry("Survey technician", "person")
        observer = self.entry("Assistant", "person")
        scale = self.entry("Survey benchmarks", "trait")
        private_unit = self.fact(scale, "unit", "Restricted benchmark", author_only=True)
        measurement = self.fact(speaker, "processing_speed", "12", qualifier_id=scale)
        self.apply({
            "op": "record_observation", "observer_id": observer, "source_kind": "assertion",
            "source_id": measurement, "learned_at": 3,
        })
        self.assertEqual(self.article(speaker, 3)["observations"][0]["unit"], "Restricted benchmark")
        projected = self.article(speaker, 3, observer)["observations"][0]
        self.assertEqual(projected["value"], "12")
        self.assertIsNone(projected["unit"])
        self.apply({
            "op": "correct_fact", "assertion_id": private_unit, "value": "Restricted benchmark", "author_only": False,
        })
        self.assertEqual(self.article(speaker, 3, observer)["observations"][0]["unit"], "Restricted benchmark")
