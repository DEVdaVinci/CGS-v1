import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .analysis import region_request, run_readings
from .contracts import canonical, grounded_region, grounded_synthesis
from .models import AuthoringConnection, AuthoringProposal, AuthoringRecord, AuthoringRegion, AuthoringRun, AuthoringSource


def payload(title):
    return {"title": title, "description": "Current saved content", "commitment": "asserted", "holder": "",
            "basis": "expressed", "confidence": "strong", "qualifiers": [], "classifications": [], "attributes": [],
            "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None},
            "links": [], "alternatives": [], "reason": ""}


class SavedUpdateProvenanceTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="saved-update-author", password="test-password")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.connection = AuthoringConnection.objects.create(owner=self.owner, client_id="fixture", subject="fixture",
            label="Fixture", enabled=True, plan_enabled=True, spending_confirmed=True,
            catalog=[{"id": "fixture-model", "label": "Fixture model"}])
        session = self.post("/sessions", {"title": "Provenance fixture"}, expected=201)
        self.session_id = session["id"]
        self.workspace_id = session["workspace_id"]

    def post(self, path, value, *, key=None, expected=200):
        response = self.client.post("/api/v1/authoring" + path, value, format="json", HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))
        self.assertEqual(response.status_code, expected, response.data)
        return response.data

    def source(self, label, text):
        result = self.post(f"/sessions/{self.session_id}/sources", {"label": label, "kind": "transcript", "text": text}, expected=201)
        return AuthoringSource.objects.get(pk=result["id"])

    def new_run(self, *sources):
        result = self.post(f"/sessions/{self.session_id}/runs", {"connection_id": str(self.connection.pk),
            "model": "fixture-model", "method": "direct", "source_ids": [str(source.pk) for source in sources],
            "allow_provider": True, "include_workspace": True, "include_wiki": False}, expected=202)
        return AuthoringRun.objects.get(pk=result["run_id"])

    def ground(self, run, source, *quotes):
        region = run.regions.get(stage="extract", source=source)
        value = {"readings": [{"key": "reading", "kind": "person", **payload("Reading"),
                                "evidence": [{"quote": quote, "relation": relation} for quote, relation in quotes]}],
                 "coverage": "checked", "unresolved": [], "limits": []}
        region.result = {**grounded_region(region, canonical(value)), "read_basis": run.report["read_basis"]}
        region.completed_at = timezone.now()
        region.save(update_fields=["result", "completed_at"])
        return region.result["readings"][0]["evidence"]

    def finish_candidate(self, run, title, *, target=None, evidence_ids=None):
        readings = run_readings(run)
        value = {"records": [{"key": "candidate", "kind": "person", **payload(title),
                 "operation": "update" if target else "create", "target": str(target.pk) if target else "",
                 "group": "", "requires": [], "reading_ids": [row["key"] for row in readings],
                 "evidence_ids": evidence_ids or []}], "feedback": [], "unresolved": [], "limitations": []}
        proposals, report = grounded_synthesis(run, canonical(value), readings, run.context["records"], run.context["wiki_catalog"])
        self.assertEqual(len(proposals), 1)
        proposal = AuthoringProposal.objects.create(run=run, **proposals[0])
        run.state = "complete"
        run.report.update(report)
        run.save(update_fields=["state", "report"])
        return proposal

    def approve(self, run, proposal, *, edit_title=None):
        path = f"/sessions/{self.session_id}/runs/{run.pk}/proposals/{proposal.pk}"
        if edit_title:
            self.post(path, {"decision": "pending", "expected_revision": proposal.review_revision,
                             "payload": {**proposal.payload, "title": edit_title}})
            proposal.refresh_from_db()
        self.post(path, {"decision": "accept", "expected_revision": proposal.review_revision})
        proposal.refresh_from_db()
        return {"selection": [{"id": str(proposal.pk), "revision": proposal.review_revision}]}

    def save(self, run, selection, *, key=None, expected=200):
        return self.post(f"/sessions/{self.session_id}/runs/{run.pk}/save", selection, key=key, expected=expected)

    def reopened(self, record):
        response = self.client.get(f"/api/v1/authoring/workspaces/{self.workspace_id}/records/{record.pk}")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def correct(self, record, title):
        self.post(f"/workspaces/{self.workspace_id}/records/{record.pk}", {"operation": "edit",
                  "expected_revision": record.revision, "payload": {**record.payload, "title": title}})
        record.refresh_from_db()

    def test_update_retains_old_exact_locators_and_distinct_author_review_origins_without_sending_old_source(self):
        old = self.source("Earlier local source", "Prior unique quotation with exact punctuation.")
        first = self.new_run(old)
        old_anchors = self.ground(first, old, (old.text, "supports"))
        original = self.finish_candidate(first, "Initial proposal")
        self.save(first, self.approve(first, original, edit_title="Reviewed original"))
        record = AuthoringRecord.objects.get(pk=original.record_id)
        original_evidence = record.evidence
        self.assertEqual(original_evidence[0], old_anchors[0])
        self.assertEqual(original_evidence[1]["relation"], "author_revision")
        self.correct(record, "Manual correction before follow-up")
        previous_evidence = record.evidence
        self.assertEqual(previous_evidence[-1]["relation"], "author_correction")

        new = self.source("New selected source", "New exact quotation supports the revised meaning.")
        followup = self.new_run(new)
        new_anchors = self.ground(followup, new, (new.text, "qualifies"))
        self.assertEqual(followup.source_ids, [str(new.pk)])
        self.assertNotIn("evidence", followup.context["records"][0])
        self.assertEqual(followup.context["records"][0]["revision"], 2)
        # Check the real provider request builder without invoking a provider.
        _, request = region_request(AuthoringRegion(run=followup, ordinal=999, stage="synthesize"), followup)
        self.assertNotIn(str(old.pk), request)
        self.assertNotIn(old.text, request)
        self.assertNotIn(old_anchors[0]["id"], request)
        self.assertEqual([source["id"] for source in json.loads(request)["source_manifest"]], [str(new.pk)])

        proposal = self.finish_candidate(followup, "Suggested clarification", target=record)
        self.assertEqual(proposal.expected_revision, 2)
        self.assertEqual(proposal.evidence, new_anchors)
        selection = self.approve(followup, proposal, edit_title="Approved clarification")
        self.assertEqual(proposal.evidence[-1], original_evidence[1])
        key = uuid4()
        receipt = self.save(followup, selection, key=key)
        reopened = self.reopened(record)
        self.assertEqual(reopened["record"]["revision"], 3)
        self.assertEqual(reopened["record"]["payload"]["title"], "Approved clarification")
        self.assertEqual(reopened["record"]["evidence"], [*previous_evidence, *proposal.evidence])
        self.assertEqual([row["evidence"] for row in reopened["history"]],
                         [original_evidence, previous_evidence, [*previous_evidence, *proposal.evidence]])
        self.assertEqual(self.save(followup, selection, key=key), receipt)
        self.assertEqual(self.reopened(record), reopened)
        self.save(followup, selection, expected=409)

    def test_update_deduplicates_exact_source_locators_but_keeps_distinct_offsets_and_relations(self):
        source = self.source("Repeated wording", "Repeat. Then Repeat.")
        first = self.new_run(source)
        originals = self.ground(first, source, ("Repeat.", "supports"))
        self.assertEqual(len(originals), 2)
        initial = self.finish_candidate(first, "Initial reading", evidence_ids=[originals[0]["id"]])
        self.save(first, self.approve(first, initial))
        record = AuthoringRecord.objects.get(pk=initial.record_id)
        self.assertEqual(record.evidence, originals[:1])

        followup = self.new_run(source)
        all_anchors = self.ground(followup, source, ("Repeat.", "supports"), ("Repeat.", "qualifies"))
        proposal = self.finish_candidate(followup, "Reviewed follow-up", target=record)
        self.assertEqual(proposal.evidence, all_anchors)
        selection = self.approve(followup, proposal)
        key = uuid4()
        receipt = self.save(followup, selection, key=key)
        reopened = self.reopened(record)
        self.assertEqual(reopened["record"]["evidence"], all_anchors)
        self.assertEqual(len({item["id"] for item in reopened["record"]["evidence"]}), 4)
        self.assertEqual([row["evidence"] for row in reopened["history"]], [originals[:1], all_anchors])
        self.assertEqual(self.save(followup, selection, key=key), receipt)
        self.assertEqual(self.reopened(record), reopened)

    def test_model_backed_update_preserves_manual_creation_and_correction_origins(self):
        result = self.post(f"/workspaces/{self.workspace_id}/records", {"kind": "person", "payload": payload("Manual record"),
                           "expected_revision": 0}, expected=201)
        record = AuthoringRecord.objects.get(pk=result["record"]["id"])
        self.correct(record, "Manually corrected")
        previous = record.evidence
        self.assertEqual([item["relation"] for item in previous], ["author_creation", "author_correction"])
        source = self.source("Selected evidence", "Exact new support for the manual record.")
        run = self.new_run(source)
        new = self.ground(run, source, (source.text, "supports"))
        proposal = self.finish_candidate(run, "Source-backed update", target=record)
        self.save(run, self.approve(run, proposal))
        reopened = self.reopened(record)
        self.assertEqual(reopened["record"]["evidence"], [*previous, *new])
        self.assertEqual([row["evidence"] for row in reopened["history"]], [previous[:1], previous, [*previous, *new]])
