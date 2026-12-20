"""Author clarification provenance through normal review, save and reopen APIs."""
from copy import deepcopy
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from . import test_saved_update_provenance as fixtures
from .models import AuthoringRecord


class AuthorClarificationTests(TestCase):
    setUp = fixtures.SavedUpdateProvenanceTests.setUp
    post = fixtures.SavedUpdateProvenanceTests.post
    source = fixtures.SavedUpdateProvenanceTests.source
    new_run = fixtures.SavedUpdateProvenanceTests.new_run
    ground = fixtures.SavedUpdateProvenanceTests.ground
    finish_candidate = fixtures.SavedUpdateProvenanceTests.finish_candidate
    approve = fixtures.SavedUpdateProvenanceTests.approve
    save = fixtures.SavedUpdateProvenanceTests.save
    reopened = fixtures.SavedUpdateProvenanceTests.reopened

    def candidate(self):
        source = self.source("Example transcript", "The observer thinks the gate might be open.")
        run = self.new_run(source)
        anchors = self.ground(run, source, (source.text, "supports"))
        proposal = self.finish_candidate(run, "Tentative gate")
        return run, proposal, anchors

    def review_path(self, run, proposal):
        return f"/sessions/{self.session_id}/runs/{run.pk}/proposals/{proposal.pk}"

    def review(self, run, proposal, **fields):
        return self.post(self.review_path(run, proposal), {"decision": "pending",
                         "expected_revision": proposal.review_revision, **fields})

    def assert_marker(self, marker, content, revision, relation="author_revision"):
        self.assertEqual(marker["relation"], relation)
        self.assertEqual(marker["purpose"], "author_clarification")
        self.assertEqual(marker["quote"], content)
        self.assertEqual(marker["author_id"], str(self.owner.pk))
        self.assertEqual(marker["review_revision"], revision)
        for key in ("source_id", "start", "end", "support_id", "quote_digest"):
            self.assertNotIn(key, marker)

    def test_corrected_payload_exact_author_evidence_is_retained_and_reopened(self):
        run, proposal, anchors = self.candidate()
        before = deepcopy(proposal.payload)
        original = deepcopy(proposal.original)
        correction = {**before, "description": "The gate is closed; the observer only suspects it is open."}
        clarification = "  I meant the observer's belief, not an established world fact.\nKeep the uncertainty — explicitly.  "
        result = self.review(run, proposal, payload=correction, clarification=clarification)
        proposal.refresh_from_db()
        self.assertEqual(result["decision"], "pending")
        self.assertEqual(result["payload"], correction)
        self.assertEqual(result["original"], original)
        self.assertEqual(proposal.original, original)
        self.assertEqual(proposal.evidence[:-1], anchors)
        marker = proposal.evidence[-1]
        self.assert_marker(marker, clarification, proposal.review_revision)
        self.assertEqual(result["evidence"], [*anchors, marker])

        initial, edited = list(proposal.decisions.order_by("revision"))
        self.assertEqual(initial.payload, before)
        self.assertEqual(initial.evidence, anchors)
        self.assertEqual(edited.payload, correction)
        self.assertEqual(edited.evidence, [*anchors, marker])
        self.assertEqual(edited.decision, "pending")

        key = uuid4()
        selection = self.approve(run, proposal)
        self.assertEqual(proposal.evidence, [*anchors, marker])
        receipt = self.save(run, selection, key=key)
        record = AuthoringRecord.objects.get(pk=proposal.record_id)
        reopened = self.reopened(record)
        self.assertEqual(reopened["record"]["payload"], correction)
        self.assertEqual(reopened["record"]["evidence"], [*anchors, marker])
        self.assertEqual(reopened["history"][0]["evidence"], [*anchors, marker])
        self.assertEqual(self.save(run, selection, key=key), receipt)
        self.assertEqual(self.reopened(record), reopened)
        proposal.refresh_from_db()
        self.assertEqual(proposal.original, original)
        self.assertEqual(proposal.evidence, [*anchors, marker])
        self.assertEqual(proposal.decisions.get(revision=initial.revision).evidence, anchors)

    def test_structure_only_correction_retains_author_marker_at_maximum_length(self):
        run, proposal, anchors = self.candidate()
        clarification = "x" * 2000
        result = self.review(run, proposal, group="separate reviewed group", clarification=clarification)
        proposal.refresh_from_db()
        self.assertEqual(result["group"], "separate reviewed group")
        self.assertEqual(proposal.evidence[:-1], anchors)
        marker = proposal.evidence[-1]
        self.assert_marker(marker, clarification, proposal.review_revision, relation="author_review_structure")
        self.assertEqual(proposal.decisions.get(revision=proposal.review_revision).evidence, [*anchors, marker])

    def test_invalid_or_unchanged_clarification_cannot_create_history(self):
        run, proposal, anchors = self.candidate()
        original = deepcopy(proposal.payload)
        correction = {**original, "title": "Corrected gate"}
        revision = proposal.review_revision
        decisions = list(proposal.decisions.values())
        path = self.review_path(run, proposal)
        variants = [
            {"clarification": "Unattached clarification"},
            {"payload": original, "clarification": "Unchanged payload"},
            {"group": proposal.group, "clarification": "Unchanged group"},
            {"payload": correction, "clarification": ""},
            {"payload": correction, "clarification": "   \n\t"},
            {"payload": correction, "clarification": "x" * 2001},
            {"payload": correction, "clarification": None},
            {"payload": correction, "clarification": 10},
            {"payload": correction, "clarification": ["invalid"]},
            {"decision": "accept", "payload": correction, "clarification": "Must review first"},
            {"decision": "open", "clarification": "Automatic commitment change"},
        ]
        for variant in variants:
            self.post(path, {"decision": "pending", "expected_revision": revision, **variant}, expected=400)
            proposal.refresh_from_db()
            self.assertEqual(proposal.review_revision, revision)
            self.assertEqual(proposal.payload, original)
            self.assertEqual(proposal.evidence, anchors)
            self.assertEqual(list(proposal.decisions.values()), decisions)

    def test_other_owner_and_stale_review_cannot_write_clarification(self):
        run, proposal, anchors = self.candidate()
        path = self.review_path(run, proposal)
        original = deepcopy(proposal.payload)
        body = {"decision": "pending", "expected_revision": proposal.review_revision,
                "payload": {**original, "title": "First correction"}, "clarification": "Author supplied reason"}
        other = get_user_model().objects.create_user(username="other-clarification-author", password="test-password")
        outsider = APIClient()
        outsider.force_authenticate(other)
        result = outsider.post("/api/v1/authoring" + path, body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(result.status_code, 404, result.data)
        proposal.refresh_from_db()
        self.assertEqual(proposal.evidence, anchors)
        self.assertEqual(proposal.payload, original)
        self.post(path, body)
        proposal.refresh_from_db()
        snapshot = deepcopy(proposal.evidence)
        revision = proposal.review_revision
        history = list(proposal.decisions.values())
        self.post(path, {**body, "payload": {**original, "title": "Stale conflicting correction"},
                         "clarification": "Stale note cannot overwrite evidence"}, expected=409)
        proposal.refresh_from_db()
        self.assertEqual(proposal.review_revision, revision)
        self.assertEqual(proposal.evidence, snapshot)
        self.assertEqual(list(proposal.decisions.values()), history)
