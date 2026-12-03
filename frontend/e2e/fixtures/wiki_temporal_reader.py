"""Explicit disposable symbolic-read fixture; not public history-write acceptance."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.models import WikiAssertion, WikiEvent, WikiRuleEvaluation, WikiWorld
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_temporal_expressions import TemporalExpressionTests

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
owner = get_user_model().objects.get(username="e2e-owner")
title = "Symbolic reader " + uuid4().hex[:8]
_, created = create_world(owner.pk, uuid4(), title)
fixture = TemporalExpressionTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
# Ordinary records use the real writer. The existing explicit ORM temporal
# corpus represents the still-unregistered authoring operations for this test.
fixture.corpus()
WikiEvent.objects.get(pk=fixture.opening).cause_assertions.add(fixture.closed)
actor = fixture.entry("Observer", "person")
fixture.apply({"op": "set_discovery", "entry_id": fixture.door, "observer_id": actor, "learned_at": 0, "source": "Saw the door"})
request = fixture.request()
revision = fixture.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
    "definition": request["definition"]["definition"], "policy": "flag"})
check = fixture.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": fixture.door,
    "occurrence_id": fixture.departure, "bindings": request["bindings"], "policy": "flag"})
saved = WikiRuleEvaluation.objects.get(pk=check)
print("CGS_TEMPORAL_READER=" + json.dumps({"world": str(fixture.world), "title": title, "door": fixture.door,
    "closed": fixture.closed, "opened": str(fixture.opened.pk), "opening": fixture.opening,
    "departure": fixture.departure, "actor": actor, "source": fixture.source, "revision": revision, "check": check,
    "head": WikiWorld.objects.get(pk=fixture.world).edit_counter, "result": saved.result,
    "capture": saved.snapshots[0], "declared": list(WikiAssertion.objects.filter(entry_id=fixture.door)
        .values("field", "value", "from_tick", "until_tick"))}, default=str))
