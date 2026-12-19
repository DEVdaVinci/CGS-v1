"""Saved-record confirmations cover evidence without creating an edit or duplicate."""
from copy import deepcopy
import json
import os
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from cgs.worlds.services import create_world
from .analysis import claim_run, process_run
from .compact_output import compact_reading, compact_record
from .contracts import (
    CONFIRMATION, ContractError, grounded_region, grounded_synthesis, partition_synthesis, validate,
)
from .models import AuthoringConnection, AuthoringRecord, AuthoringRun
from .test_contracts import content


def synthesis(records=()):
    return {"records": list(records), "feedback": [], "unresolved": [], "limitations": []}


class ExistingConfirmationContractTests(SimpleTestCase):
    def setUp(self):
        self.source = SimpleNamespace(id=uuid4(), text="Ada patrols. Ada patrols. A flag waves.")
        self.run = SimpleNamespace(id=uuid4(), source_ids=[str(self.source.id)])
        region = SimpleNamespace(run_id=self.run.id, ordinal=0, source=self.source, start=0, end=len(self.source.text))
        raw = {"readings": [
            {"key": "ada", **content("Ada"), "description": "Ada patrols.",
             "evidence": [{"quote": "Ada patrols.", "relation": "supports"}]},
            {"key": "flag", **content("Flag", kind="event"), "description": "A flag waves.",
             "evidence": [{"quote": "A flag waves.", "relation": "supports"}]},
        ], "coverage": "checked", "unresolved": [], "limits": []}
        self.ada, self.flag = grounded_region(region, json.dumps(raw))["readings"]
        payload = content("Ada")
        payload.pop("kind")
        payload["description"] = "Ada patrols."
        self.saved = {"id": str(uuid4()), "kind": "person", "payload": payload, "revision": 3,
                      "canonical_id": None}
        self.confirmation = {"target": self.saved["id"], "kind": "person", "reading_ids": [self.ada["key"]],
                             "reason": "This repeats the already saved patrol description."}

    def check(self, confirmations, readings=None, records=(), run=None, existing=None):
        return grounded_synthesis(run or self.run, json.dumps(synthesis(records)),
                                  [self.ada, self.flag] if readings is None else readings,
                                  [self.saved] if existing is None else existing, confirmations=confirmations)

    def test_confirmation_inherits_exact_selected_locators_without_proposal_or_saved_mutation(self):
        original = deepcopy(self.saved)
        proposals, report = self.check([self.confirmation], readings=[self.ada])
        self.assertEqual(proposals, [])
        self.assertEqual(report["unmapped_readings"], [])
        self.assertEqual(self.saved, original)
        self.assertEqual(len(report["existing_confirmations"]), 1)
        confirmed = report["existing_confirmations"][0]
        self.assertEqual(confirmed["target"], self.saved["id"])
        self.assertEqual(confirmed["kind"], "person")
        self.assertEqual(confirmed["reason"], self.confirmation["reason"])
        self.assertEqual(confirmed["reading_ids"], [self.ada["key"]])
        self.assertCountEqual(confirmed["evidence"], self.ada["evidence"])
        self.assertCountEqual(confirmed["evidence_ids"], [a["id"] for a in self.ada["evidence"]])
        # The same phrase occurs twice. Both original positions must be retained.
        self.assertEqual(len(confirmed["evidence"]), 2)
        for anchor in confirmed["evidence"]:
            self.assertEqual(anchor["source_id"], str(self.source.id))
            self.assertEqual(anchor["quote"], self.source.text[anchor["start"]:anchor["end"]])

    def test_unrelated_reads_remain_reviewable_and_explicit_evidence_subset_stays_exact(self):
        keep = self.ada["evidence"][0]
        confirmation = {**self.confirmation, "evidence_ids": [keep["id"]]}
        proposals, report = self.check([confirmation])
        self.assertEqual(report["existing_confirmations"][0]["evidence"], [keep])
        self.assertEqual(report["unmapped_readings"], [self.flag["key"]])
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["kind"], "event")
        self.assertEqual(proposals[0]["payload"]["commitment"], "open")
        self.assertEqual(proposals[0]["evidence"], self.flag["evidence"])
        self.assertNotEqual(proposals[0]["record_id"], self.saved["id"])

    def test_confirmation_and_new_record_can_both_be_fully_grounded(self):
        event = {"key": "flag-event", **content("Flag", kind="event"), "description": "A flag waves.",
                 "reading_ids": [self.flag["key"]], "operation": "create", "target": "", "group": "", "requires": []}
        proposals, report = self.check([self.confirmation], records=[event])
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["kind"], "event")
        self.assertEqual(report["unmapped_readings"], [])
        self.assertEqual(len(report["existing_confirmations"]), 1)

    def test_duplicate_confirmation_dedup_does_not_suppress_a_new_meaning_from_same_reading(self):
        patrol = {"key": "patrol-event", **content("Patrol", kind="event"), "description": "Ada patrols.",
                  "reading_ids": [self.ada["key"]], "operation": "create", "target": "", "group": "", "requires": [],
                  "links": [{"relation": "participant", "target": self.saved["id"], "role": "patrols", "qualifier": ""}]}
        explicit = {**self.confirmation, "evidence_ids": [a["id"] for a in self.ada["evidence"]]}
        proposals, report = self.check([self.confirmation, explicit], readings=[self.ada], records=[patrol])
        self.assertEqual(len(report["existing_confirmations"]), 1)
        self.assertEqual(report["unmapped_readings"], [])
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["payload"]["links"][0]["target"], self.saved["id"])
        self.assertEqual(proposals[0]["dependencies"], [])
        self.assertNotEqual(proposals[0]["record_id"], self.saved["id"])

    def test_legacy_unconfirmed_reading_keeps_residual_behavior(self):
        proposals, report = self.check([], readings=[self.ada])
        self.assertNotIn("existing_confirmations", report)
        self.assertEqual(report["unmapped_readings"], [self.ada["key"]])
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["payload"]["commitment"], "open")

    def test_confirmation_rejects_missing_target_wrong_kind_unknown_reading_and_unrelated_evidence(self):
        unknown = str(uuid4())
        invalid = [
            {"target": unknown},
            {"kind": "event"},
            {"reading_ids": []},
            {"reading_ids": ["not-selected"]},
            {"evidence_ids": ["not-selected"]},
            {"evidence_ids": [self.flag["evidence"][0]["id"]]},
            {"reading_ids": [self.ada["key"], self.flag["key"]],
             "evidence_ids": [self.ada["evidence"][0]["id"]]},
        ]
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ContractError):
                self.check([{**self.confirmation, **changes}])
        with self.assertRaises(ContractError):
            self.check([self.confirmation], existing=[])

    def test_confirmation_rejects_evidence_from_unselected_source_even_if_reading_key_is_known(self):
        unrelated_source = str(uuid4())
        run = SimpleNamespace(id=self.run.id, source_ids=[unrelated_source])
        with self.assertRaises(ContractError):
            self.check([self.confirmation], readings=[self.ada], run=run)
        mixed = deepcopy(self.ada)
        mixed["evidence"][0]["source_id"] = unrelated_source
        confirmation = {**self.confirmation, "evidence_ids": [mixed["evidence"][0]["id"]]}
        with self.assertRaises(ContractError):
            self.check([confirmation], readings=[mixed])

    def test_confirmation_is_closed_and_partition_support_is_limited_to_detailed_readings(self):
        validate(CONFIRMATION, self.confirmation)
        with self.assertRaises(ContractError):
            validate(CONFIRMATION, {**self.confirmation, "payload": content("Changed")})
        partition = {**synthesis(), "augmentations": [], "revisions": [], "confirmations": [self.confirmation]}
        result = partition_synthesis(deepcopy(partition), 3, readings=[self.ada], existing=[self.saved],
                                     all_reading_ids={self.ada["key"], self.flag["key"]},
                                     allow_augmentations=True, allow_revisions=True)
        self.assertEqual(result["confirmations"][0]["target"], self.saved["id"])
        self.assertCountEqual(result["confirmations"][0]["evidence_ids"], [a["id"] for a in self.ada["evidence"]])
        with self.assertRaises(ContractError):
            partition_synthesis(deepcopy(partition), 4, readings=[self.flag], existing=[self.saved],
                                all_reading_ids={self.ada["key"], self.flag["key"]},
                                allow_augmentations=True, allow_revisions=True)


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
class ExistingConfirmationWorkflowTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="confirmation-owner", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        _, world = create_world(self.owner.pk, uuid4(), "Existing confirmation world")
        self.connection = AuthoringConnection.objects.create(
            owner=self.owner, client_id="confirmation-test", subject="test-subject", label="Synthetic connection",
            plan_enabled=True, enabled=True, spending_confirmed=True,
            catalog=[{"id": "test-model", "label": "Synthetic model"}],
        )
        response = self.post("/sessions", {"title": "Saved confirmation fixture", "world_id": world["world"]["id"]})
        self.assertEqual(response.status_code, 201, response.data)
        self.session = response.data["id"]

    def post(self, path, body):
        return self.client.post("/api/v1/authoring" + path, body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))

    def source(self, label, text):
        response = self.post(f"/sessions/{self.session}/sources", {"label": label, "kind": "transcript", "text": text})
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["id"]

    def run_source(self, source, model):
        response = self.post(f"/sessions/{self.session}/runs", {
            "connection_id": str(self.connection.pk), "model": "test-model", "method": "selective",
            "source_ids": [source], "allow_provider": True, "include_workspace": True, "include_wiki": False,
        })
        self.assertEqual(response.status_code, 202, response.data)
        run_id = response.data["run_id"]
        with patch.dict(os.environ, {"CGS_AUTHORING_SOURCE_WORKERS": "1"}), \
                patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=model):
            for _ in range(30):
                run = AuthoringRun.objects.get(pk=run_id)
                if run.state not in ("queued", "running"):
                    break
                claim = claim_run()
                self.assertIsNotNone(claim)
                process_run(*claim)
            else:
                self.fail("Authoring run exceeded the bounded fixture stages.")
        self.assertEqual(run.state, "complete", run.error_code)
        return run

    @staticmethod
    def reading(key, title, kind, sentence):
        return compact_reading({"key": key, **content(title, kind=kind), "description": sentence,
                                "evidence": [{"quote": sentence, "relation": "supports"}]})

    def test_second_worker_run_confirms_saved_identity_and_leaves_old_record_unmodified(self):
        old_source = self.source("Original", "Ada patrols.")

        def model_for(target=None):
            def model(token, model_id, instructions, data, *, heartbeat=None):
                request = json.loads(data)
                if "original" in request:
                    readings = [self.reading("ada", "Ada", "person", "Ada patrols.")]
                    if "A flag waves." in request["original"]:
                        readings.append(self.reading("flag", "Flag", "event", "A flag waves."))
                    result = {"readings": readings, "coverage": "checked", "unresolved": [], "limits": []}
                else:
                    ada = [row for row in request["readings"] if row["title"] == "Ada"]
                    if target:
                        saved = next(row for row in request["permitted_context"]["records"] if row["id"] == target)
                        self.assertEqual(saved["revision"], 1)
                        self.assertEqual(saved["payload"]["description"], "Ada patrols.")
                        flag = [row for row in request["readings"] if row["title"] == "Flag"]
                        result = {**synthesis([compact_record({"key": "flag", **content("Flag", kind="event"),
                            "description": "A flag waves.", "operation": "create", "reading_ids": [row["key"] for row in flag]})]),
                            "confirmations": [{"target": target, "kind": "person", "reading_ids": [row["key"] for row in ada],
                                               "reason": "The selected readings repeat the approved patrol description."}]}
                    else:
                        result = synthesis([compact_record({"key": "ada", **content("Ada"), "description": "Ada patrols.",
                                                           "operation": "create", "reading_ids": [row["key"] for row in ada]})])
                return json.dumps(result), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}
            return model

        first = self.run_source(old_source, model_for())
        proposal = first.proposals.get(kind="person")
        path = f"/sessions/{self.session}/runs/{first.pk}"
        response = self.post(f"{path}/proposals/{proposal.pk}", {"decision": "accept", "expected_revision": 0})
        self.assertEqual(response.status_code, 200, response.data)
        proposal.refresh_from_db()
        response = self.post(f"{path}/save", {"selection": [{"id": str(proposal.pk), "revision": proposal.review_revision}]})
        self.assertEqual(response.status_code, 200, response.data)
        saved = AuthoringRecord.objects.get(pk=proposal.record_id)
        original_payload, original_evidence = deepcopy(saved.payload), deepcopy(saved.evidence)
        new_source = self.source("Independent confirmation", "Ada patrols. A flag waves.")
        second = self.run_source(new_source, model_for(str(saved.pk)))
        self.assertEqual(second.proposals.count(), 1)
        self.assertEqual(second.proposals.get().kind, "event")
        self.assertEqual(second.report["unmapped_readings"], [])
        confirmations = second.report["existing_confirmations"]
        self.assertEqual(len(confirmations), 1)
        confirmation = confirmations[0]
        self.assertEqual(confirmation["target"], str(saved.pk))
        self.assertEqual(confirmation["kind"], "person")
        self.assertTrue(confirmation["evidence"])
        self.assertEqual({row["source_id"] for row in confirmation["evidence"]}, {new_source})
        self.assertEqual({row["quote"] for row in confirmation["evidence"]}, {"Ada patrols."})
        self.assertEqual(len(confirmation["reading_ids"]), 2)
        detail = self.client.get(f"/api/v1/authoring/sessions/{self.session}/runs/{second.pk}")
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(detail.data["report"]["existing_confirmations"], confirmations)
        self.assertEqual(AuthoringRecord.objects.count(), 1)
        saved.refresh_from_db()
        self.assertEqual(saved.revision, 1)
        self.assertEqual(saved.payload, original_payload)
        self.assertEqual(saved.evidence, original_evidence)
