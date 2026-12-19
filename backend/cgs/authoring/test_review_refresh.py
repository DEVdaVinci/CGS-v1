"""The conditional review resource uses committed PostgreSQL row versions."""
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from cgs.worlds.models import WorldAccess
from cgs.worlds.services import create_world
from .access import authority, wiki_revision
from .models import AuthoringBudget, AuthoringConnection, AuthoringProposal, AuthoringRun, AuthoringSession, AuthoringWorkspace
from .test_contracts import content


class ReviewRefreshTests(TransactionTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="refresh-owner", password="test")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        _, world = create_world(self.owner.pk, uuid4(), "Review refresh fixture")
        self.world = world["world"]["id"]
        workspace = AuthoringWorkspace.objects.create(owner=self.owner, world_id=self.world)
        session = AuthoringSession.objects.create(workspace=workspace, title="Review refresh")
        connection = AuthoringConnection.objects.create(owner=self.owner, client_id="test", subject="refresh", label="Test")
        self.run = AuthoringRun.objects.create(session=session, connection=connection, connection_generation=connection.generation,
            model="test", state="complete", source_revision=session.revision, workspace_revision=workspace.revision,
            authority=authority(self.owner.pk, self.world), wiki_revision=wiki_revision(self.world))
        payload = content("An invented bell", kind="event")
        payload.pop("kind")
        self.proposal = AuthoringProposal.objects.create(run=self.run, kind="event", payload=payload, original=payload)
        self.path = f"/api/v1/authoring/sessions/{session.pk}/runs/{self.run.pk}"

    def get(self, token=None):
        return self.client.get(self.path, **({"HTTP_X_CGS_RUN_REFRESH": token} if token is not None else {}))

    def full(self, token=None):
        result = self.get(token)
        self.assertEqual(result.status_code, 200)
        self.assertIn("proposals", result.data)
        self.assertIn("refresh_token", result.data)
        self.assertIn("private", result["Cache-Control"])
        self.assertIn("no-store", result["Cache-Control"])
        return result.data

    def test_unchanged_avoids_serialization_and_committed_writes_invalidate(self):
        first = self.full()
        token = first["refresh_token"]
        with patch("cgs.authoring.views.run_public", side_effect=AssertionError("serialized unchanged run")):
            unchanged = self.get(token)
        self.assertEqual(unchanged.data, {"unchanged": True, "refresh_token": token})
        self.assertLess(len(unchanged.content), len(self.get().content))
        # Use the ordinary review API, including its optimistic revision and history.
        result = self.client.post(self.path + f"/proposals/{self.proposal.pk}",
            {"decision": "defer", "expected_revision": 0}, format="json")
        self.assertEqual(result.status_code, 200, result.data)
        second = self.full(token)
        self.assertNotEqual(second["refresh_token"], token)
        self.assertEqual(second["proposals"][0]["decision"], "defer")
        self.assertEqual(second["proposals"][0]["review_revision"], 1)
        self.assertEqual(second["proposals"][0]["decision_history"][-1]["decision"], "defer")
        # A newly created proposal or a report-only write is also visible.
        AuthoringRun.objects.filter(pk=self.run.pk).update(report={"test": "changed"})
        third = self.full(second["refresh_token"])
        self.assertEqual(third["report"]["test"], "changed")
        self.assertNotEqual(third["refresh_token"], second["refresh_token"])
        payload = {**self.proposal.payload, "title": "Second bell"}
        AuthoringProposal.objects.create(run=self.run, kind="event", payload=payload, original=payload)
        fourth = self.full(third["refresh_token"])
        self.assertEqual(len(fourth["proposals"]), 2)
        self.assertNotEqual(fourth["refresh_token"], third["refresh_token"])
        AuthoringRun.objects.filter(pk=self.run.pk).update(state="superseded")
        result = self.get(fourth["refresh_token"])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data["state"], "superseded")
        self.assertNotIn("refresh_token", result.data)

    def test_token_does_not_bypass_current_source_authority(self):
        token = self.full()["refresh_token"]
        stranger = get_user_model().objects.create_user(username="refresh-stranger", password="test")
        self.client.force_authenticate(stranger)
        self.assertEqual(self.get(token).status_code, 404)
        self.client.force_authenticate(self.owner)
        WorldAccess.objects.filter(world_id=self.world, account=self.owner).update(enabled=False)
        denied = self.get(token)
        self.assertIn(denied.status_code, (403, 404))
        self.assertNotIn("unchanged", denied.data)


    def test_shared_budget_change_invalidates_even_without_run_write(self):
        budget = AuthoringBudget.objects.create(limit_tokens=10000)
        AuthoringRun.objects.filter(pk=self.run.pk).update(budget=budget)
        first = self.full()
        self.assertEqual(first["budget"]["limit_tokens"], 10000)
        AuthoringBudget.objects.filter(pk=budget.pk).update(limit_tokens=12000)
        changed = self.full(first["refresh_token"])
        self.assertEqual(changed["budget"]["limit_tokens"], 12000)
        self.assertNotEqual(changed["refresh_token"], first["refresh_token"])
        self.assertEqual(self.get(changed["refresh_token"]).data["unchanged"], True)
