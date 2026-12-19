"""Exercise saved-identity consolidation through the normal authoring run and save APIs."""
from copy import deepcopy
import json
import os
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from cgs.worlds.services import create_world
from .analysis import claim_run, process_run
from .compact_output import compact_reading, compact_record
from .models import AuthoringConnection, AuthoringRecord, AuthoringRun
from .test_contracts import content
from .test_update_consolidation import attribute


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
class SavedUpdateConsolidationWorkflowTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="update-workflow-owner", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        _, created = create_world(self.owner.pk, uuid4(), "Saved update test world")
        self.world_id = created["world"]["id"]
        self.connection = AuthoringConnection.objects.create(
            owner=self.owner, client_id="update-workflow", subject="test-subject", label="Synthetic connection",
            plan_enabled=True, enabled=True, spending_confirmed=True,
            catalog=[{"id": "test-model", "label": "Synthetic model"}],
        )
        response = self.post("/sessions", {"title": "Update consolidation fixture", "world_id": self.world_id})
        self.assertEqual(response.status_code, 201, response.data)
        self.session = response.data["id"]

    def post(self, path, data):
        return self.client.post("/api/v1/authoring" + path, data, format="json",
                                HTTP_IDEMPOTENCY_KEY=str(uuid4()))

    def add_source(self, label, text):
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
            for _ in range(100):
                run = AuthoringRun.objects.get(pk=run_id)
                if run.state not in ("queued", "running"):
                    break
                claim = claim_run()
                self.assertIsNotNone(claim)
                process_run(*claim)
            else:
                self.fail("Authoring workflow exceeded the fixture operation bound.")
        self.assertEqual(run.state, "complete", run.error_code)
        return run

    def approve(self, run, proposal, payload=None):
        path = f"/sessions/{self.session}/runs/{run.pk}/proposals/{proposal.pk}"
        if payload is not None:
            response = self.post(path, {"decision": "pending", "expected_revision": proposal.review_revision,
                                        "payload": payload})
            self.assertEqual(response.status_code, 200, response.data)
            proposal.refresh_from_db()
        response = self.post(path, {"decision": "accept", "expected_revision": proposal.review_revision})
        self.assertEqual(response.status_code, 200, response.data)
        proposal.refresh_from_db()
        return {"id": str(proposal.pk), "revision": proposal.review_revision}

    def save(self, run, selection):
        response = self.post(f"/sessions/{self.session}/runs/{run.pk}/save", {"selection": selection})
        self.assertEqual(response.status_code, 200, response.data)

    @staticmethod
    def reading(key, title, kind, sentence):
        return compact_reading({"key": key, **content(title, kind=kind), "description": sentence,
                                "evidence": [{"quote": sentence, "relation": "supports"}]})

    def support(self, readings, request):
        handles = list(dict.fromkeys(handle for row in readings for handle in row["evidence"]))
        self.assertTrue(handles)
        self.assertTrue(all(handle in request["evidence_table"] for handle in handles))
        return {"reading_ids": [row["key"] for row in readings], "evidence_ids": handles}

    @staticmethod
    def grouped(readings):
        groups = {}
        for row in readings:
            groups.setdefault(row["title"], []).append(row)
        return groups

    def initial_model(self, token, model, instructions, data, *, heartbeat=None):
        request = json.loads(data)
        if "original" in request:
            result = {"readings": [
                self.reading("keeper", "Keeper", "person", "The keeper tends a lantern."),
                self.reading("scribe", "Scribe", "person", "The scribe records entries."),
            ], "coverage": "checked", "unresolved": [], "limits": []}
        else:
            result = {"records": [], "feedback": [], "unresolved": [], "limitations": []}
            for title, readings in self.grouped(request["readings"]).items():
                attrs = [attribute("role", title.lower())]
                if title == "Keeper":
                    # An erroneous draft field intentionally removed by the author
                    # to establish real correction provenance before the second run.
                    attrs.append(attribute("birth order", "first"))
                result["records"].append(compact_record({"key": title.lower(), **content(title),
                    "description": readings[0]["description"], "attributes": attrs,
                    "operation": "create", **self.support(readings, request)}))
        return json.dumps(result), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

    def test_consolidated_update_preserves_saved_revision_evidence_and_conflict_hold(self):
        old_source = self.add_source("Original notes", "The keeper tends a lantern. The scribe records entries.")
        first = self.run_source(old_source, self.initial_model)
        first_keeper = first.proposals.get(payload__title="Keeper")
        corrected = deepcopy(first_keeper.payload)
        corrected["attributes"] = [item for item in corrected["attributes"] if item["field"] != "birth order"]
        self.save(first, [self.approve(first, first_keeper, corrected),
                          self.approve(first, first.proposals.get(payload__title="Scribe"))])
        keeper = AuthoringRecord.objects.get(pk=first_keeper.record_id)
        scribe = AuthoringRecord.objects.get(payload__title="Scribe")
        original_keeper = deepcopy(keeper.payload)
        original_scribe = deepcopy(scribe.payload)
        old_keeper_evidence = deepcopy(keeper.evidence)
        old_scribe_evidence = deepcopy(scribe.evidence)

        facts = [
            ("keeper-ownership", "Keeper ownership", "person", "The keeper owns a brass key."),
            ("scribe-tower", "Scribe at tower", "person", "The scribe works at the tower."),
        ]
        facts.extend((f"signal-{i}", f"Signal {i}", "note", f"Signal {i} was recorded.") for i in range(2, 34))
        facts.extend([
            ("keeper-responsibility", "Keeper responsibility", "person", "The keeper inspects the beacon."),
            ("scribe-harbor", "Scribe at harbor", "person", "The scribe works at the harbor."),
            ("inspection-event", "Beacon inspection", "event", "The beacon inspection occurs."),
        ])
        facts.extend((f"signal-{i}", f"Signal {i}", "note", f"Signal {i} was recorded.") for i in range(37, 40))
        fact_by_title = {title: (key, kind, sentence) for key, title, kind, sentence in facts}
        new_source = self.add_source("Later independent notes", " ".join(sentence for _, _, _, sentence in facts))
        partition_calls = []

        def followup(token, model, instructions, data, *, heartbeat=None):
            request = json.loads(data)
            if "original" in request:
                result = {"readings": [self.reading(key, title, kind, sentence) for key, title, kind, sentence in facts
                                       if sentence in request["original"]],
                          "coverage": "checked", "unresolved": [], "limits": []}
            elif "proposals" in request:
                proposed = request["proposals"]
                keys = {suffix: next(row["key"] for row in proposed if row["key"].endswith(":" + suffix))
                        for suffix in ("keeper-ownership", "keeper-responsibility", "scribe-tower",
                                       "scribe-harbor", "inspection-event")}
                result = {"identity_merges": [
                    {"from": keys["keeper-responsibility"], "to": keys["keeper-ownership"],
                     "reason": "Both are compatible additions to the same saved keeper."},
                    {"from": keys["scribe-harbor"], "to": keys["scribe-tower"],
                     "reason": "Test the conflicting location proposals."}],
                    "additional_links": [{"from": keys["inspection-event"], "link": {
                        "relation": "subject", "target": keys["keeper-responsibility"], "role": "", "qualifier": ""}}],
                    "joint_groups": [], "feedback": [], "unresolved": [], "limitations": [],
                    "resynthesis_required": False, "resynthesis_reason": ""}
            else:
                self.assertIn("earlier_proposals", request, "Fixture should use partitioned synthesis.")
                context = {row["id"]: row for row in request["permitted_context"]["records"]}
                self.assertIn("birth order", context[str(keeper.pk)]["reviewed_changes"]["removed_attributes"])
                self.assertEqual(context[str(keeper.pk)]["payload"], original_keeper)
                self.assertEqual(context[str(scribe.pk)]["payload"], original_scribe)
                index = request["earlier_proposals"]["index"]
                previous = {row[0].rsplit(":", 1)[-1]: row[0] for row in index["rows"]}
                result = {"records": [], "augmentations": [], "revisions": [], "feedback": [],
                          "unresolved": [], "limitations": []}
                for title, readings in self.grouped(request["readings"]).items():
                    key, kind, sentence = fact_by_title[title]
                    support = self.support(readings, request)
                    if key in previous:
                        result["augmentations"].append({"target": previous[key], "kind": kind,
                                                        "reason": "Additional reading of the same fact.", **support})
                        continue
                    if key.startswith(("keeper-", "scribe-")):
                        record = keeper if key.startswith("keeper-") else scribe
                        payload = deepcopy(record.payload)
                        payload["description"] += "\n" + sentence
                        if key == "keeper-ownership":
                            payload["attributes"].append(attribute("ownership", "brass key"))
                        elif key == "keeper-responsibility":
                            payload["attributes"].append(attribute("responsibility", "beacon inspection"))
                        else:
                            payload["attributes"].append(attribute("location", key.split("-")[1]))
                        result["records"].append(compact_record({"key": key, "kind": kind, **payload,
                            "operation": "update", "target": str(record.pk), **support}))
                    else:
                        record = {"key": key, **content(title, kind=kind), "description": sentence,
                                  "operation": "create", **support}
                        if key == "inspection-event":
                            target = previous.get("keeper-responsibility", "keeper-responsibility")
                            record["links"] = [{"relation": "participant", "target": target, "role": "keeper", "qualifier": ""}]
                            record["requires"] = [target]
                        result["records"].append(compact_record(record))
                partition_calls.append([row["key"] for row in result["records"]])
            return json.dumps(result), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        second = self.run_source(new_source, followup)
        self.assertGreaterEqual(len(partition_calls), 2)
        ownership = next(index for index, keys in enumerate(partition_calls) if "keeper-ownership" in keys)
        responsibility = next(index for index, keys in enumerate(partition_calls) if "keeper-responsibility" in keys)
        self.assertNotEqual(ownership, responsibility)
        self.assertEqual(second.report["unmapped_readings"], [])
        logs = second.report["saved_identity_consolidations"]
        self.assertEqual({(item["target"], item["consolidated"]) for item in logs},
                         {(str(keeper.pk), True), (str(scribe.pk), False)})
        updated = second.proposals.get(operation="update")
        self.assertEqual(updated.record_id, keeper.pk)
        self.assertEqual(updated.expected_revision, keeper.revision)
        self.assertEqual(updated.before, original_keeper)
        self.assertTrue(updated.payload["description"].startswith(original_keeper["description"]))
        self.assertIn("The keeper owns a brass key.", updated.payload["description"])
        self.assertIn("The keeper inspects the beacon.", updated.payload["description"])
        self.assertEqual({item["field"] for item in updated.payload["attributes"]},
                         {"role", "ownership", "responsibility"})
        self.assertIn(original_keeper["attributes"][0], updated.payload["attributes"])
        self.assertEqual({a["quote"] for a in updated.evidence}, {"The keeper owns a brass key.", "The keeper inspects the beacon."})
        self.assertEqual({a["source_id"] for a in updated.evidence}, {new_source})
        event = second.proposals.get(payload__title="Beacon inspection")
        self.assertEqual({link["target"] for link in event.payload["links"]}, {str(keeper.pk)})
        self.assertEqual(event.dependencies, [str(keeper.pk)])
        self.assertEqual(event.explicit_dependencies, [str(keeper.pk)])
        conflicts = list(second.proposals.filter(kind="person", operation="create"))
        self.assertEqual(len(conflicts), 2)
        for proposal in conflicts:
            self.assertEqual(proposal.payload["commitment"], "open")
            self.assertTrue(any(link["relation"] == "alternative_to" and link["target"] == str(scribe.pk)
                                for link in proposal.payload["links"]))
            self.assertEqual(proposal.decision, "pending")

        self.save(second, [self.approve(second, updated), self.approve(second, event)])
        keeper.refresh_from_db()
        scribe.refresh_from_db()
        self.assertEqual(keeper.revision, 2)
        self.assertEqual(keeper.payload, updated.payload)
        self.assertEqual(keeper.evidence[:len(old_keeper_evidence)], old_keeper_evidence)
        self.assertEqual({a["source_id"] for a in keeper.evidence if a.get("source_id")}, {old_source, new_source})
        self.assertEqual(scribe.revision, 1)
        self.assertEqual(scribe.payload, original_scribe)
        self.assertEqual(scribe.evidence, old_scribe_evidence)
        self.assertEqual(AuthoringRecord.objects.filter(kind="person").count(), 2)
        self.assertEqual(AuthoringRecord.objects.get(pk=event.record_id).payload["links"], event.payload["links"])
        detail = self.client.get(f"/api/v1/authoring/sessions/{self.session}")
        self.assertEqual(detail.status_code, 200, detail.data)
        reopened = next(row for row in detail.data["records"] if row["id"] == str(keeper.pk))
        self.assertEqual(reopened["payload"], keeper.payload)
        self.assertEqual(reopened["evidence"], keeper.evidence)
