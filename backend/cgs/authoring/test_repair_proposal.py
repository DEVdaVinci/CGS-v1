import json
from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings

from cgs.worlds.models import WikiEntry, WikiEvent
from . import test_workflow
from .contracts import quote_anchors
from .models import (AuthoringDecision, AuthoringProposal, AuthoringRecord, AuthoringRevision,
                     AuthoringRun, AuthoringSource, AuthoringWorkspace)
from .test_contracts import content


def payload(title, description):
    fields = content(title)
    fields.pop("kind")
    return {**fields, "description": description}


def link(relation, target):
    return {"relation": relation, "target": str(target), "role": "", "qualifier": ""}


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
@patch.dict("os.environ", {"CGS_AUTHORING_SOURCE_WORKERS": "1", "CGS_AUTHORING_SYNTHESIS_TRANSPORT": "standard"})
class RepairProposalTests(TestCase):
    post = test_workflow.AuthoringWorkflowTests.post
    session = test_workflow.AuthoringWorkflowTests.session
    start = test_workflow.AuthoringWorkflowTests.start
    complete = test_workflow.AuthoringWorkflowTests.complete
    drain = test_workflow.AuthoringWorkflowTests.drain
    approve = test_workflow.AuthoringWorkflowTests.approve

    @staticmethod
    def synthetic_model(token, model, instructions, data, *, heartbeat=None):
        response, usage = test_workflow.AuthoringWorkflowTests.synthetic_model(
            token, model, instructions, data, heartbeat=heartbeat)
        value = json.loads(response)
        if "readings" in value:
            event = next(row for row in value["readings"] if row["kind"] == "event")
            event["evidence"].append({"quote": "Ada", "relation": "supports"})
        return json.dumps(value), usage

    def setUp(self):
        test_workflow.AuthoringWorkflowTests.setUp(self)
        session = self.post("/sessions", {"title": "Repair fixture", "world_id": self.world_id})
        self.assertEqual(session.status_code, 201, session.data)
        self.session_id = session.data["id"]
        self.workspace = AuthoringWorkspace.objects.get(pk=session.data["workspace_id"])
        prior = self.post(f"/workspaces/{self.workspace.pk}/records", {
            "kind": "person", "payload": payload("Jo", "Jo is visited by Ada."), "expected_revision": 0})
        self.assertEqual(prior.status_code, 201, prior.data)
        self.prior = AuthoringRecord.objects.get(pk=prior.data["record"]["id"])
        text = "Ada visits Jo. A scene depicts the visit."
        source = self.post(f"/sessions/{self.session_id}/sources", {
            "label": "Repair transcript", "kind": "transcript", "text": text})
        self.assertEqual(source.status_code, 201, source.data)
        self.source = AuthoringSource.objects.get(pk=source.data["id"])
        self.run = self.complete(self.start(self.session_id, str(self.source.pk)))
        self.event = self.run.proposals.get(kind="event")
        self.scene = self.run.proposals.get(kind="scene")
        self.anchor = quote_anchors(self.source, 0, len(text), "Ada visits Jo.", "supports")[0]
        self.assertIn(self.anchor, self.event.evidence)
        self.assertIn(quote_anchors(self.source, 0, len(text), "Ada", "supports")[0], self.event.evidence)
        self.path = f"/sessions/{self.session_id}/runs/{self.run.pk}"
        # The ordinary review endpoint can preserve a work-in-progress graph
        # containing a wrong relation. The graph reviewer must identify its root.
        self.review(self.event, "pending", payload={**self.event.payload,
                    "links": [link("depicts", self.scene.record_id)]})

    def get(self, path):
        response = self.client.get("/api/v1/authoring" + path)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def review(self, proposal, decision, **fields):
        response = self.post(f"{self.path}/proposals/{proposal.pk}", {
            "decision": decision, "expected_revision": proposal.review_revision, **fields})
        self.assertEqual(response.status_code, 200, response.data)
        proposal.refresh_from_db()

    def graph(self):
        return self.get(self.path + "/graph-repair")

    def selection(self, proposal, anchors):
        return {"proposal_id": str(proposal.pk), "review_revision": proposal.review_revision,
                "evidence_ids": [anchor["id"] for anchor in anchors]}

    def body(self):
        return {"snapshot_token": self.graph()["snapshot_token"], "kind": "person",
                "payload": {**payload("Ada", "Ada visits Jo."), "links": [link("related_to", self.prior.pk)]},
                "support": [self.selection(self.event, [self.anchor])]}

    def repair(self, body, key=None):
        return self.post(self.path + "/repair-proposals", body, key)

    def snapshot(self):
        # Include receipts and decision/revision history, so a failed action
        # cannot create an invisible proposal or consume its review identity.
        workspace = AuthoringWorkspace.objects.filter(pk=self.workspace.pk)
        return {
            "workspace": list(workspace.values()),
            "run": list(AuthoringRun.objects.filter(pk=self.run.pk).values()),
            "proposals": list(self.run.proposals.order_by("pk").values()),
            "decisions": list(AuthoringDecision.objects.filter(proposal__run=self.run).order_by("pk").values()),
            "records": list(self.workspace.records.order_by("pk").values()),
            "revisions": list(AuthoringRevision.objects.filter(record__workspace=self.workspace).order_by("pk").values()),
            "receipts": list(self.workspace.receipts.order_by("pk").values()),
            "wiki_entries": list(WikiEntry.objects.filter(wiki_id=self.world_id).order_by("pk").values()),
            "wiki_events": list(WikiEvent.objects.filter(wiki_id=self.world_id).order_by("pk").values()),
        }

    def denied(self, body, expected, *, key=None):
        before = self.snapshot()
        response = self.repair(body, key)
        self.assertEqual(response.status_code, expected, response.data)
        self.assertEqual(self.snapshot(), before)

    def test_open_order_question_targets_one_link_and_preserves_other_records(self):
        first = quote_anchors(self.source, 0, len(self.source.text), "Ada visits Jo.", "supports")
        second = quote_anchors(self.source, 0, len(self.source.text), "A scene depicts the visit.", "supports")
        timeline = {"domain": "world", "description": "", "lower": None, "upper": None, "exact": None}

        def add(kind, title, evidence, links=(), commitment="asserted", decision="pending", group=""):
            fields = {**payload(title, title), "commitment": commitment, "time": timeline, "links": list(links)}
            return AuthoringProposal.objects.create(run=self.run, kind=kind, payload=fields, original=fields,
                evidence=evidence, dependencies=[row["target"] for row in links], decision=decision, group=group)

        peer = add("event", "Possible earlier event", first)
        owner = add("event", "Possible later event", second, [link("after", peer.record_id)])
        question = add("question", "Which event happens first?", first + second,
                       [link("related_to", peer.record_id)], commitment="open")
        dependent = add("event", "Dependent consequence", second, [link("depends_on", owner.record_id)],
                        decision="accept")
        unrelated = add("event", "Other event", first, decision="accept")
        before = self.snapshot()
        findings = self.graph()["order_questions"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["proposal_id"], str(owner.pk))
        self.assertEqual(findings[0]["question"]["proposal_id"], str(question.pk))
        self.assertEqual(findings[0]["target"]["proposal_id"], str(peer.pk))
        self.assertEqual(findings[0]["question_evidence"], first + second)
        self.assertEqual(findings[0]["review_again"], [{"proposal_id": str(dependent.pk), "title": "Dependent consequence"}])
        published = self.get(self.path)["proposals"]
        self.assertFalse(next(row for row in published if row["id"] == str(owner.pk))["routine_eligible"])
        bulk = self.post(self.path + "/bulk-review", {"selection": [{"id": str(owner.pk), "revision": 0}]})
        self.assertEqual(bulk.status_code, 409)
        self.assertEqual(self.snapshot(), before)
        owner_original = deepcopy(owner.original)
        self.review(owner, "pending", payload={**owner.payload, "links": [],
                    "qualifiers": ["Ordering remains unresolved."]})
        self.assertFalse(self.graph()["order_questions"])
        dependent.refresh_from_db()
        unrelated.refresh_from_db()
        question.refresh_from_db()
        self.assertEqual((dependent.decision, dependent.review_revision), ("pending", 1))
        self.assertEqual((unrelated.decision, unrelated.review_revision), ("accept", 0))
        self.assertEqual((question.decision, question.review_revision, question.evidence), ("pending", 0, first + second))
        self.assertEqual(owner.original, owner_original)
        self.assertEqual(owner.decisions.get(revision=0).payload, owner_original)

    def test_exact_selected_support_idempotent_review_save_reopen(self):
        initial = self.graph()
        root = next(row for row in initial["roots"] if row["proposal_id"] == str(self.event.pk))
        self.assertIn("invalid_narrative_link", root["reason_codes"])
        self.assertEqual(root["link"], self.event.payload["links"][0])
        self.assertEqual(root["target"]["id"], str(self.scene.record_id))
        before = self.snapshot()
        body = self.body()
        key = uuid4()
        response = self.repair(body, key)
        self.assertEqual(response.status_code, 201, response.data)
        added = AuthoringProposal.objects.get(pk=response.data["proposal_id"])
        self.assertEqual(response.data, {"proposal_id": str(added.pk), "record_id": str(added.record_id),
                         "run_id": str(self.run.pk), "session_id": self.session_id, "review_revision": 0})
        self.assertEqual((added.run_id, added.kind, added.operation, added.decision, added.review_revision),
                         (self.run.pk, "person", "create", "pending", 0))
        self.assertEqual(added.original, body["payload"])
        self.assertEqual(added.payload, body["payload"])
        self.assertIsNone(added.before)
        self.assertIsNone(added.canonical_id)
        self.assertIsNone(added.expected_revision)
        self.assertEqual(added.dependencies, [])
        self.assertEqual(added.group, "")
        marker = {"relation": "author_revision", "purpose": "repair_supporting_proposal",
                  "author_id": str(self.owner.pk), "review_revision": 0, "source_proposals": body["support"]}
        self.assertEqual(added.evidence, [self.anchor, marker])
        history = added.decisions.get()
        self.assertEqual((history.revision, history.decision, history.reason), (0, "pending", "author_supporting_proposal"))
        self.assertEqual(history.payload, body["payload"])
        self.assertEqual(history.evidence, added.evidence)
        after = self.snapshot()
        for section in ("workspace", "run", "records", "revisions", "wiki_entries", "wiki_events"):
            self.assertEqual(after[section], before[section], section)
        self.assertEqual([p for p in after["proposals"] if p["id"] != added.pk], before["proposals"])
        self.assertEqual([d for d in after["decisions"] if d["proposal_id"] != added.pk], before["decisions"])
        visible = next(p for p in self.get(self.path)["proposals"] if p["id"] == str(added.pk))
        self.assertFalse(visible["routine_eligible"])
        bulk = self.post(self.path + "/bulk-review", {"selection": [{"id": str(added.pk), "revision": 0}]})
        self.assertEqual(bulk.status_code, 409, bulk.data)
        self.assertEqual(self.snapshot(), after)

        self.assertNotEqual(self.graph()["snapshot_token"], body["snapshot_token"])
        retry = self.repair(body, key)
        self.assertEqual((retry.status_code, retry.data), (201, response.data))
        self.assertEqual(self.snapshot(), after)
        self.denied({**body, "payload": {**body["payload"], "title": "Different request"}}, 409, key=key)
        receipt = self.get(f"/receipts/{key}")
        self.assertEqual(receipt["operation"], "create_repair_proposal")
        self.assertEqual(receipt["references"], {"run_id": str(self.run.pk), "session_id": self.session_id,
                                                   "proposal_id": str(added.pk)})

        corrected = {**self.event.payload, "links": [link("participant", added.record_id), link("participant", self.prior.pk)]}
        self.review(self.event, "pending", payload=corrected, group="", explicit_dependencies=[])
        self.assertEqual(self.event.dependencies, [str(added.record_id)])
        graph = self.graph()
        self.assertEqual((graph["root_count"], graph["held_count"]), (0, 0), graph)
        self.assertIn(str(self.event.pk), graph["admissible_proposal_ids"])
        self.assertIn(str(added.pk), graph["admissible_proposal_ids"])
        event_choice = self.approve(self.session_id, self.run, self.event)
        # Approval alone cannot save the event while its new support is absent.
        denied = self.post(self.path + "/save", {"selection": [event_choice]})
        self.assertEqual(denied.status_code, 409, denied.data)
        support_choice = self.approve(self.session_id, self.run, added)
        saved = self.post(self.path + "/save", {"selection": [event_choice, support_choice]})
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual({effect["id"] for effect in saved.data["effects"]}, {str(added.record_id), str(self.event.record_id)})
        self.assertEqual(saved.data["workspace_revision"], before["workspace"][0]["revision"] + 1)
        self.assertEqual(list(self.workspace.records.filter(pk=self.prior.pk).values()), before["records"])
        self.scene.refresh_from_db()
        self.assertEqual(self.scene.decision, "pending")
        self.assertFalse(self.workspace.records.filter(pk=self.scene.record_id).exists())

        for proposal, expected_payload in ((added, body["payload"]), (self.event, corrected)):
            reopened = self.get(f"/workspaces/{self.workspace.pk}/records/{proposal.record_id}")
            self.assertEqual(reopened["record"]["payload"], expected_payload)
            self.assertEqual(reopened["record"]["revision"], 1)
            self.assertEqual(reopened["history"][0]["proposal_id"], str(proposal.pk))
            self.assertEqual(reopened["history"][0]["proposal_run_id"], str(self.run.pk))
            self.assertIn(self.anchor, reopened["record"]["evidence"])
        self.assertEqual(self.get(f"/workspaces/{self.workspace.pk}/records/{added.record_id}")["record"]["evidence"],
                         [self.anchor, marker])
        self.assertEqual(self.event.original["links"], [])
        self.assertEqual(self.snapshot()["wiki_entries"], before["wiki_entries"])
        self.assertEqual(self.snapshot()["wiki_events"], before["wiki_events"])

    def test_stale_graph_and_stale_donor_revision_are_rejected(self):
        stale = self.body()
        self.review(self.event, "pending")
        current = self.body()
        self.assertNotEqual(stale["snapshot_token"], current["snapshot_token"])
        self.denied({**current, "snapshot_token": stale["snapshot_token"]}, 409)
        self.denied({**current, "support": stale["support"]}, 409)

    def test_unknown_and_other_proposal_evidence_ids_are_rejected(self):
        body = self.body()
        self.denied({**body, "support": [self.selection(self.event, [{"id": "0" * 64}])]}, 400)
        self.denied({**body, "support": [self.selection(self.event, [self.scene.evidence[0]])]}, 400)
        invalid_links = {**body["payload"], "links": [link("related_to", uuid4())]}
        self.denied({**body, "payload": invalid_links}, 400)

    def test_foreign_run_proposal_and_unauthorized_source_locator_are_rejected(self):
        foreign_session, foreign_source = self.session()
        foreign_run = self.complete(self.start(foreign_session, foreign_source))
        donor = foreign_run.proposals.get(kind="event")
        anchor = next(e for e in donor.evidence if e.get("source_id") == foreign_source)
        self.assertNotIn(foreign_source, self.run.source_ids)
        body = self.body()
        self.denied({**body, "support": [self.selection(donor, [anchor])]}, 404)
        # Even a perfectly valid anchor from another authorized session cannot
        # become this run's support through a corrupted proposal inventory.
        self.event.evidence = [*self.event.evidence, anchor]
        self.event.save(update_fields=["evidence"])
        body = self.body()
        self.denied({**body, "support": [self.selection(self.event, [anchor])]}, 400)

    def test_locator_must_reproduce_exact_quote_and_identity(self):
        original = deepcopy(self.event.evidence)
        for corrupt in ({"quote": "not the source"}, {"start": 1}, {"support_id": "a" * 64},
                        {"source_session_id": str(uuid4())}, {"source_label": "Altered label"}, {"unverified_note": "altered"}):
            with self.subTest(corrupt=corrupt):
                self.event.evidence = [{**row, **corrupt} if row.get("id") == self.anchor["id"] else row for row in original]
                self.event.save(update_fields=["evidence"])
                self.denied(self.body(), 400)
        self.event.evidence = [*original, {**self.anchor, "source_label": "Conflicting duplicate"}]
        self.event.save(update_fields=["evidence"])
        self.denied(self.body(), 400)

    def test_rejected_donor_cannot_support_new_proposal(self):
        self.review(self.event, "reject")
        self.denied(self.body(), 409)

    def test_another_account_cannot_review_create_or_recover_support(self):
        body = self.body()
        key = uuid4()
        response = self.repair(body, key)
        self.assertEqual(response.status_code, 201, response.data)
        before = self.snapshot()
        self.client.force_authenticate(self.other)
        for path in (self.path + "/graph-repair", f"/receipts/{key}"):
            self.assertEqual(self.client.get("/api/v1/authoring" + path).status_code, 404)
        # A known request key and original valid token do not bypass account scope.
        self.assertEqual(self.repair(body, key).status_code, 404)
        self.assertEqual(self.repair(body).status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_repair_receipt_cannot_replay_through_a_different_session(self):
        body = self.body()
        key = uuid4()
        created = self.repair(body, key)
        self.assertEqual(created.status_code, 201, created.data)
        another = self.post("/sessions", {"title": "Other session in same world", "world_id": self.world_id})
        self.assertEqual(another.status_code, 201, another.data)
        self.assertEqual(another.data["workspace_id"], str(self.workspace.pk))
        before = self.snapshot()
        wrong = self.post(f"/sessions/{another.data['id']}/runs/{self.run.pk}/repair-proposals", body, key)
        self.assertEqual(wrong.status_code, 404, wrong.data)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.repair(body, key).data, created.data)

    def test_saved_donor_cannot_support_new_proposal(self):
        # Save an independent source-backed record through the ordinary path;
        # the resulting updated workspace basis must still allow graph review.
        self.review(self.scene, "pending", payload={**self.scene.payload, "links": []}, group="")
        choice = self.approve(self.session_id, self.run, self.scene)
        saved = self.post(self.path + "/save", {"selection": [choice]})
        self.assertEqual(saved.status_code, 200, saved.data)
        self.scene.refresh_from_db()
        self.assertEqual(self.scene.decision, "saved")
        body = self.body()
        self.denied({**body, "support": [self.selection(self.scene, [self.scene.evidence[0]])]}, 409)
