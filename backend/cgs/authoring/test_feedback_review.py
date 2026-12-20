"""Synthetic authorization and grounding tests for feedback questions."""

from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from cgs.api import CgsError
from cgs.worlds.models import WikiEntry, WikiEvent, WorldAccess
from cgs.worlds.services import create_world
from .access import authority, wiki_revision
from .contracts import canonical, grounded_region, validate_content
from .feedback_review import feedback_question_preview
from .models import AuthoringConnection, AuthoringProposal, AuthoringRegion, AuthoringRun, AuthoringSession, AuthoringSource, AuthoringWorkspace
from .repair_proposal import create_repair_proposal
from .repair_review import graph_review_token
from .test_contracts import content, feedback_action


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
class FeedbackQuestionPreviewTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="feedback-owner")
        self.other = get_user_model().objects.create_user(username="feedback-other")
        self.workspace = AuthoringWorkspace.objects.create(owner=self.owner)
        self.session = AuthoringSession.objects.create(workspace=self.workspace, title="Synthetic feedback")
        text = "Ada considers a visit. The time is unknown."
        self.source = AuthoringSource.objects.create(session=self.session, kind="writing", label="Fixture", text=text,
            digest=sha256(text.encode()).hexdigest(), ordinal=0)
        connection = AuthoringConnection.objects.create(owner=self.owner, client_id="feedback-test", subject="synthetic",
                                                        label="Unused connection")
        self.run = AuthoringRun.objects.create(session=self.session, connection=connection,
            connection_generation=connection.generation, model="synthetic", state="complete",
            source_revision=self.session.revision, workspace_revision=self.workspace.revision,
            authority=authority(self.owner.pk, None), source_ids=[str(self.source.pk)])
        self.region = AuthoringRegion.objects.create(run=self.run, ordinal=0, stage="extract", source=self.source,
            start=0, end=len(text), completed_at=timezone.now())
        raw = {"readings": [
            {"key": "visit", **content("Potential visit", kind="event"), "description": "Ada considers a visit.",
             "commitment": "hypothetical", "evidence": [{"quote": "Ada considers a visit.", "relation": "supports"}]},
            {"key": "time", **content("Unsettled time", kind="question"), "description": "The time is unknown.",
             "commitment": "open", "evidence": [{"quote": "The time is unknown.", "relation": "qualifies"}]},
        ], "coverage": "checked", "limits": [], "unresolved": []}
        self.region.result = grounded_region(self.region, canonical(raw))
        self.region.save(update_fields=["result"])
        self.readings = self.region.result["readings"]
        self.anchors = [row["evidence"][0] for row in self.readings]
        self.feedback = feedback_action("author_clarification", reading_ids=[row["key"] for row in self.readings],
            trigger="The contemplated visit has an unsettled date.", resolution="Ask the author to clarify the time.")
        self.set_feedback(self.feedback)
        self.first = self.proposal("Potential visit", [self.anchors[0]], review_revision=2)
        self.second = self.proposal("Unknown time", self.anchors, review_revision=5)

    def set_feedback(self, item):
        self.run.report = {"synthesis_contract": 5, "feedback": [deepcopy(item)]}
        self.run.save(update_fields=["report"])

    def proposal(self, title, evidence, **extra):
        payload = content(title)
        payload.pop("kind")
        return AuthoringProposal.objects.create(run=self.run, kind="claim", original=payload, payload=payload,
                                                evidence=deepcopy(evidence), **extra)

    def preview(self, index=0, owner=None):
        return feedback_question_preview(owner or self.owner, self.session.pk, self.run.pk, index)

    def snapshot(self):
        return (list(AuthoringRun.objects.filter(pk=self.run.pk).values()),
                list(self.run.regions.order_by("pk").values()), list(self.run.proposals.order_by("pk").values()),
                list(self.workspace.records.order_by("pk").values()), list(self.workspace.receipts.order_by("pk").values()))

    def test_verified_donor_anchors_cover_every_reading_once_and_preview_is_read_only(self):
        before = self.snapshot()
        result = self.preview()
        self.assertTrue(result["available"])
        self.assertEqual(result["support"], [
            {"proposal_id": str(self.first.pk), "review_revision": 2, "evidence_ids": [self.anchors[0]["id"]]},
            {"proposal_id": str(self.second.pk), "review_revision": 5, "evidence_ids": [self.anchors[1]["id"]]},
        ])
        self.assertEqual(result["evidence"], self.anchors)
        self.assertEqual(result["feedback_origin"], {"index": 0, "digest": sha256(canonical(self.feedback).encode()).hexdigest()})
        self.assertEqual(result["snapshot_token"], graph_review_token(self.run, self.workspace,
                         list(self.run.proposals.all()), []))
        self.assertEqual(result["kind"], "question")
        payload = result["payload"]
        validate_content(payload)
        self.assertEqual(payload["commitment"], "open")
        self.assertEqual(payload["links"], [])
        self.assertIn(self.feedback["trigger"], payload["description"])
        self.assertIn(self.feedback["resolution"], payload["description"])
        self.assertEqual(self.preview(), result)
        self.assertEqual(self.snapshot(), before)

    def test_preview_can_only_create_pending_question_using_existing_repair_contract(self):
        candidate = self.preview()
        body = {key: candidate[key] for key in ("snapshot_token", "support", "kind", "payload", "feedback_origin")}
        body["payload"] = {**body["payload"], "title": "When could this visit occur?"}
        for changed in ({**body, "feedback_origin": {**body["feedback_origin"], "digest": "0" * 64}},
                        {**body, "support": body["support"][:1]},
                        {**body, "payload": {**body["payload"], "commitment": "asserted"}}):
            before = self.snapshot()
            with self.assertRaises(CgsError):
                create_repair_proposal(self.owner, self.session.pk, self.run.pk, uuid4(), changed)
            self.assertEqual(self.snapshot(), before)
        key = uuid4()
        created = create_repair_proposal(self.owner, self.session.pk, self.run.pk, key, body)
        question = self.run.proposals.get(pk=created["proposal_id"])
        self.assertEqual((question.kind, question.decision, question.review_revision), ("question", "pending", 0))
        self.assertEqual(question.payload, body["payload"])
        self.assertEqual(question.evidence[:-1], self.anchors)
        self.assertEqual(question.evidence[-1]["source_proposals"], candidate["support"])
        self.assertEqual(question.evidence[-1]["feedback_origin"], candidate["feedback_origin"])
        self.assertFalse(self.preview()["available"])
        self.assertEqual(create_repair_proposal(self.owner, self.session.pk, self.run.pk, key, body), created)
        self.assertEqual(self.run.proposals.count(), 3)
        with self.assertRaises(CgsError) as stale:
            create_repair_proposal(self.owner, self.session.pk, self.run.pk, uuid4(), body)
        self.assertEqual(stale.exception.status_code, 409)
        current_token = graph_review_token(self.run, self.workspace, list(self.run.proposals.all()), [])
        with self.assertRaises(CgsError) as duplicate:
            create_repair_proposal(self.owner, self.session.pk, self.run.pk, uuid4(),
                                   {**body, "snapshot_token": current_token})
        self.assertEqual(duplicate.exception.status_code, 409)
        self.assertEqual(self.run.proposals.count(), 3)
        self.run.refresh_from_db()
        self.assertEqual(self.run.report["feedback"], [self.feedback])
        self.assertFalse(self.workspace.records.exists())
        self.assertFalse(WikiEntry.objects.exists())
        self.assertFalse(WikiEvent.objects.exists())

    def test_existing_feedback_origin_stays_unavailable_even_after_rejection_or_save(self):
        origin = self.preview()["feedback_origin"]
        marker = {"relation": "author_revision", "purpose": "repair_supporting_proposal", "feedback_origin": origin}
        existing = self.proposal("Prior question", [*self.anchors, marker], decision="pending")
        for decision in ("pending", "reject", "saved"):
            existing.decision = decision
            existing.save(update_fields=["decision"])
            result = self.preview()
            self.assertFalse(result["available"])
            self.assertIn("already been created", result["reason"])
        self.set_feedback({**self.feedback, "resolution": "A different current feedback item."})
        self.assertTrue(self.preview()["available"])

    def test_missing_or_unverified_readings_and_saved_or_rejected_donors_fail_closed(self):
        stale = {**self.feedback, "reading_ids": [*self.feedback["reading_ids"], str(uuid4())]}
        self.set_feedback(stale)
        self.assertFalse(self.preview()["available"])
        self.set_feedback(self.feedback)
        self.region.completed_at = None
        self.region.save(update_fields=["completed_at"])
        self.assertFalse(self.preview()["available"])
        self.region.completed_at = timezone.now()
        self.region.save(update_fields=["completed_at"])
        self.second.decision = "saved"
        self.second.save(update_fields=["decision"])
        self.assertFalse(self.preview()["available"])
        self.second.decision = "reject"
        self.second.save(update_fields=["decision"])
        self.assertFalse(self.preview()["available"])
        self.second.decision = "pending"
        self.second.evidence = [self.anchors[0], {**self.anchors[1], "quote": "Invented"}]
        self.second.save(update_fields=["decision", "evidence"])
        self.assertFalse(self.preview()["available"])
        self.second.evidence = self.anchors
        self.second.save(update_fields=["evidence"])
        corrupted = deepcopy(self.region.result)
        corrupted["readings"][1]["evidence"][0]["start"] += 1
        self.region.result = corrupted
        self.region.save(update_fields=["result"])
        self.assertFalse(self.preview()["available"])

    def test_unsupported_feedback_actions_and_indices_do_not_expose_material(self):
        for item in (feedback_action("resolved", reading_ids=self.feedback["reading_ids"]),
                     feedback_action("source_reread", reading_ids=self.feedback["reading_ids"],
                                     reread_reading_ids=self.feedback["reading_ids"]),
                     {**self.feedback, "requires_recheck": True}, {**self.feedback, "reading_ids": []}):
            self.set_feedback(item)
            self.assertEqual(set(self.preview()), {"available", "reason"})
            self.assertFalse(self.preview()["available"])
        for action in ("context_review", "outside_source"):
            self.set_feedback({**self.feedback, "action": action})
            self.assertTrue(self.preview()["available"])
        for index in (-1, 1, True, "0"):
            self.assertFalse(self.preview(index)["available"])

    def test_current_revision_foreign_and_revoked_authority(self):
        original = self.preview()
        path = f"/api/v1/authoring/sessions/{self.session.pk}/runs/{self.run.pk}/feedback/0/question-preview"
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, original)
        self.assertTrue({"private", "no-store"} <= {directive.strip() for directive in response["Cache-Control"].split(",")})
        self.assertEqual(client.get(path, {"ignored": "1"}).status_code, 400)
        client.force_authenticate(self.other)
        self.assertEqual(client.get(path).status_code, 404)
        client.force_authenticate(self.owner)
        self.first.review_revision += 1
        self.first.save(update_fields=["review_revision"])
        fresh = self.preview()
        self.assertNotEqual(fresh["snapshot_token"], original["snapshot_token"])
        self.assertEqual(fresh["support"][0]["review_revision"], 3)
        with self.assertRaises(CgsError) as foreign:
            self.preview(owner=self.other)
        self.assertEqual(foreign.exception.status_code, 404)
        self.session.revision += 1
        self.session.save(update_fields=["revision"])
        with self.assertRaises(CgsError) as stale:
            self.preview()
        self.assertEqual(stale.exception.status_code, 409)
        self.run.source_revision = self.session.revision
        _, world = create_world(self.other.pk, uuid4(), "Synthetic delegated feedback")
        world_id = world["world"]["id"]
        grant = WorldAccess.objects.create(world_id=world_id, account=self.owner, role="editor", enabled=True,
            capabilities=["edit_world", "delegate_draft", "read_source"])
        self.workspace.world_id = world_id
        self.workspace.save(update_fields=["world"])
        self.run.authority = authority(self.owner.pk, world_id)
        self.run.wiki_revision = wiki_revision(world_id)
        self.run.save(update_fields=["source_revision", "authority", "wiki_revision"])
        self.assertTrue(self.preview()["available"])
        WorldAccess.objects.filter(pk=grant.pk).update(capabilities=["edit_world", "delegate_draft"])
        with self.assertRaises(CgsError) as revoked:
            self.preview()
        self.assertEqual(revoked.exception.status_code, 404)
        self.assertEqual(client.get(path).status_code, 404)
