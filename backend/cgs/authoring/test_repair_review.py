"""Read-only current graph review over authorized synthetic authoring rows."""
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from cgs.api import CgsError
from cgs.worlds.models import WorldAccess
from cgs.worlds.services import create_world
from .access import authority, wiki_revision
from .compact_output import expand_reading
from .models import (AuthoringConnection, AuthoringDecision, AuthoringProposal, AuthoringRecord, AuthoringRun,
                     AuthoringSession, AuthoringSource, AuthoringWorkspace)
from .repair_review import graph_review, graph_review_token
from .services import review


def payload(title, *, links=(), time=None):
    result = expand_reading({"title": title, "description": f"Exact synthetic content for {title}.",
                             "commitment": "asserted", "links": list(links)})
    if time is not None:
        result["time"] = {"domain": time, "description": "", "lower": None, "upper": None, "exact": 0}
    return result


def link(target, relation):
    return {"target": str(target), "relation": relation, "role": "", "qualifier": ""}


class RepairReviewTests(TestCase):
    def setUp(self):
        account = get_user_model()
        self.owner = account.objects.create_user(username="repair-review-owner", password="fixture")
        self.other = account.objects.create_user(username="repair-review-other", password="fixture")
        self.workspace = AuthoringWorkspace.objects.create(owner=self.owner, revision=5)
        self.session = AuthoringSession.objects.create(workspace=self.workspace, title="Review fixture", revision=1)
        text = "A local source with exact quoted evidence."
        self.source = AuthoringSource.objects.create(session=self.session, kind="writing", label="Fixture", text=text,
            digest=sha256(text.encode()).hexdigest(), ordinal=0)
        self.anchor = {"id": sha256(b"repair-review-anchor").hexdigest(), "source_id": str(self.source.pk),
            "source_session_id": str(self.session.pk), "relation": "supports", "start": 0, "end": len(text), "quote": text}
        connection = AuthoringConnection.objects.create(owner=self.owner, client_id="repair-review-fixture",
            subject="fixture", label="Synthetic connection")
        self.run = AuthoringRun.objects.create(session=self.session, connection=connection,
            connection_generation=connection.generation, model="synthetic", state="complete",
            source_revision=self.session.revision, workspace_revision=self.workspace.revision,
            authority=authority(self.owner.pk, None), source_ids=[str(self.source.pk)])

    def record(self, kind, title, **extra):
        return AuthoringRecord.objects.create(workspace=self.workspace, kind=kind, revision=3,
                                               payload=payload(title, **extra), evidence=[self.anchor])

    def proposal(self, kind, title, *, decision="pending", group="", dependencies=(), links=(), time=None, update=None):
        content = payload(title, links=links, time=time)
        fields = {}
        if update:
            fields.update(record_id=update.pk, operation="update", before=update.payload, expected_revision=update.revision)
        return AuthoringProposal.objects.create(run=self.run, kind=kind, payload=content, original=deepcopy(content),
            decision=decision, group=group, dependencies=list(dependencies), explicit_dependencies=list(dependencies),
            evidence=[deepcopy(self.anchor)], **fields)

    def read(self):
        return graph_review(self.owner, self.session.pk, self.run.pk)

    def basis(self):
        self.run.refresh_from_db()
        self.workspace.refresh_from_db()
        return graph_review_token(self.run, self.workspace, list(self.run.proposals.all()),
                                  list(self.workspace.records.filter(active=True)))

    def test_four_structural_roots_with_exact_evidence_and_dependent_holds(self):
        person = self.record("person", "Previously saved person")
        arc = self.record("arc", "Previously saved arc", time="world")
        event = self.proposal("event", "Event", links=[link(person.pk, "reveals")])
        theme = self.proposal("theme", "Theme", links=[link(person.pk, "depicts")], decision="defer")
        placement = self.proposal("placement", "Placement", time="presentation",
                                  links=[link(arc.pk, "before"), link(arc.pk, "after")], group="joint-fixture")
        peer = self.proposal("claim", "Joint peer", group="joint-fixture")
        dependent = self.proposal("claim", "Required change", dependencies=[str(peer.record_id)])
        valid = self.proposal("event", "Independent", links=[link(person.pk, "participant")])
        rejected = self.proposal("theme", "Rejected", decision="reject", links=[link(person.pk, "depicts")])
        saved = self.proposal("theme", "Saved", decision="saved", links=[link(person.pk, "depicts")])
        other_workspace = AuthoringWorkspace.objects.create(owner=self.other)
        private = AuthoringRecord.objects.create(workspace=other_workspace, kind="person", payload=payload("Other owner's record"))
        before = (list(self.run.proposals.values()), list(self.workspace.records.values()), self.run.report, AuthoringDecision.objects.count())

        result = self.read()
        self.assertEqual(result["snapshot_token"], self.basis())
        self.assertEqual(result["candidate_count"], 6)
        self.assertEqual(result["existing_count"], 2)
        self.assertEqual(result["root_count"], 4)
        self.assertEqual(result["held_count"], 5)
        self.assertEqual(result["admissible_proposal_ids"], [str(valid.pk)])
        self.assertEqual({root["proposal_id"] for root in result["roots"]}, {str(event.pk), str(theme.pk), str(placement.pk)})
        self.assertEqual([root["link_index"] for root in result["roots"] if root["proposal_id"] == str(placement.pk)], [0, 1])
        self.assertTrue(all(root["evidence"] == [self.anchor] for root in result["roots"]))
        self.assertTrue(all(root["target"]["title"].startswith("Previously saved") for root in result["roots"]))
        self.assertEqual({code for root in result["roots"] for code in root["reason_codes"]},
                         {"invalid_narrative_link", "incompatible_order_domains"})
        self.assertNotIn(str(rejected.pk), str(result))
        self.assertNotIn(str(saved.pk), str(result))
        self.assertNotIn(str(private.pk), str(result))
        self.assertNotIn("basis", result)
        self.assertNotIn("receipt_digest", result)
        self.run.refresh_from_db()
        after = (list(self.run.proposals.values()), list(self.workspace.records.values()), self.run.report, AuthoringDecision.objects.count())
        self.assertEqual(after, before)

    def test_existing_update_overlay_and_saved_dependency_use_current_payloads(self):
        target = self.record("place", "Saved target")
        existing_peer = self.record("person", "Already saved")
        saved_proposal = self.proposal("person", "Already saved", decision="saved", update=existing_peer)
        changed = self.proposal("place", "Current revised payload", update=target, links=[link(existing_peer.pk, "related_to")],
                                dependencies=[str(saved_proposal.record_id)])
        result = self.read()
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["admissible_proposal_ids"], [str(changed.pk)])
        self.assertEqual(result["root_count"], 0)
        target.refresh_from_db()
        self.assertEqual(target.payload["title"], "Saved target")

    def test_current_review_edit_changes_token_and_recomputes_without_stale_roots(self):
        target = self.record("person", "Saved person")
        proposed = self.proposal("theme", "Theme", links=[link(target.pk, "depicts")])
        first = self.read()
        fixed = {**proposed.payload, "links": [link(target.pk, "mentions")]}
        review(self.owner, self.session.pk, self.run.pk, proposed.pk,
               {"expected_revision": 0, "decision": "pending", "payload": fixed})
        second = self.read()
        self.assertNotEqual(first["snapshot_token"], second["snapshot_token"])
        self.assertEqual(second["root_count"], 0)
        self.assertEqual(second["admissible_proposal_ids"], [str(proposed.pk)])
        self.assertEqual(self.read()["snapshot_token"], second["snapshot_token"])

    def test_nonlink_stale_update_is_explicit_root_and_existing_remains_unchanged(self):
        target = self.record("place", "Saved target")
        proposed = self.proposal("place", "Stale update", update=target)
        AuthoringProposal.objects.filter(pk=proposed.pk).update(expected_revision=target.revision - 1)
        result = self.read()
        self.assertEqual(result["held_count"], 1)
        root, = result["roots"]
        self.assertEqual(root["proposal_id"], str(proposed.pk))
        self.assertIsNone(root["link"])
        self.assertIsNone(root["target"])
        self.assertEqual(root["reason_codes"], ["graph_repair_update_stale"])
        self.assertEqual(root["evidence"], [self.anchor])
        self.assertEqual(result["admissible_proposal_ids"], [])

    def test_other_account_noncomplete_and_stale_basis_are_denied(self):
        with self.assertRaises(CgsError) as foreign:
            graph_review(self.other, self.session.pk, self.run.pk)
        self.assertEqual(foreign.exception.status_code, 404)
        AuthoringRun.objects.filter(pk=self.run.pk).update(state="running")
        with self.assertRaises(CgsError) as active:
            self.read()
        self.assertEqual(active.exception.status_code, 404)
        AuthoringRun.objects.filter(pk=self.run.pk).update(state="complete")
        AuthoringWorkspace.objects.filter(pk=self.workspace.pk).update(revision=self.workspace.revision + 1)
        with self.assertRaises(CgsError) as stale:
            self.read()
        self.assertEqual(stale.exception.status_code, 409)

    @override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
    def test_editor_without_current_source_authority_cannot_retrieve_root_evidence(self):
        _, world = create_world(self.other.pk, uuid4(), "Synthetic repair authority fixture")
        world_id = world["world"]["id"]
        grant = WorldAccess.objects.create(world_id=world_id, account=self.owner, role="editor", enabled=True,
            capabilities=["edit_world", "delegate_draft", "read_source"])
        self.workspace.world_id = world_id
        self.workspace.save(update_fields=["world"])
        self.run.authority = authority(self.owner.pk, world_id)
        self.run.wiki_revision = wiki_revision(world_id)
        self.run.save(update_fields=["authority", "wiki_revision"])
        target = self.record("person", "Authorized target")
        self.proposal("theme", "Visible root", links=[link(target.pk, "depicts")])
        self.assertEqual(self.read()["roots"][0]["evidence"], [self.anchor])
        WorldAccess.objects.filter(pk=grant.pk).update(capabilities=["edit_world", "delegate_draft"])
        with self.assertRaises(CgsError) as denied:
            self.read()
        self.assertEqual(denied.exception.status_code, 403)
