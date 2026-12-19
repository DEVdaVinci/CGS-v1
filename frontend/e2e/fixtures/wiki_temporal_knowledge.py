"""Explicit disposable corpus for reviewed temporal lessons and actor previews."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_temporal_knowledge import TemporalKnowledgeSaveTests

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
owner = get_user_model().objects.get(username="e2e-owner")
title = "Temporal lesson " + uuid4().hex[:8]
_, created = create_world(owner.pk, uuid4(), title)
fixture = TemporalKnowledgeSaveTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
fixture.native(constant_occurrence=os.environ.get("CGS_E2E_TEMPORAL_ROLE") != "1")
lesson = fixture.apply({"op": "record_artifact_observation", "observer_id": fixture.actor,
    "source_kind": "definition_revision", "source_id": fixture.revision, "learned_at": 5})
print("CGS_TEMPORAL_LESSON=" + json.dumps({"world": str(fixture.world), "title": title, "actor": fixture.actor,
    "door": fixture.door, "source": fixture.source, "closed": fixture.closed, "opening": fixture.opening,
    "departure": fixture.departure, "coverage": str(fixture.coverage.pk), "evaluation": fixture.evaluation,
    "snapshot": fixture.snapshot["id"], "question": fixture.question["id"], "revision": fixture.revision,
    "definition_lesson": lesson, "head": fixture.edit}, default=str))
