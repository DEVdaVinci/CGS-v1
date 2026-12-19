"""Disposable dated-consumer corpus; temporal authoring remains a separate check."""
import json
import os
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client
from django.db import transaction

from cgs.worlds.models import WikiWorld
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_temporal_consumers import TemporalConsumerTests
from cgs.worlds.test_wiki_temporal_reads import TemporalSourceReadTests
from cgs.worlds.test_wiki_temporal_place_context import TemporalPlaceContextTests
from cgs.worlds.wiki_temporal_source import proposed_temporal_source
from cgs.worlds.wiki_temporal_writes import record_canonical_history, write_history_coverage

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
owner = get_user_model().objects.get(username="e2e-owner")
title = "Dated shared state " + uuid4().hex[:8]
_, created = create_world(owner.pk, uuid4(), title)
fixture = TemporalConsumerTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
TemporalSourceReadTests.corpus(fixture)
door, opening, departure = fixture.door, fixture.opening, fixture.departure
TemporalPlaceContextTests.corpus(fixture)
plan, step = fixture.entry("Plan", "goal"), fixture.entry("Step", "goal")
fixture.fact(step, "parent_goal", plan)
old_order = fixture.fact(step, "goal_order", 1)
wiki = WikiWorld.objects.get(pk=fixture.world)
with transaction.atomic(), proposed_temporal_source(fixture.world, fixture.edit):
    record_canonical_history(wiki, {**fixture.basis, "intent": "canonical_history", "declaration": "value",
        "entry_id": step, "field": "goal_order", "value": 2, "event_id": fixture.o,
        "end_assertion_id": old_order, "persistence": "standing"})
    write_history_coverage(wiki, {**fixture.basis, "entry_id": step, "field": "goal_order", "selection": "slot",
        "scope": "all_producers", "initial_state_complete": True,
        "from": {"kind": "tick", "tick": 0}, "through": {"kind": "event", "event_id": fixture.d}})
    fixture.publish(wiki)
print("CGS_TEMPORAL_CONSUMERS=" + json.dumps({"world": str(fixture.world), "title": title, "door": door,
    "opening": opening, "departure": departure, "court": fixture.court, "hall": fixture.hall,
    "county": fixture.county, "reorganization": fixture.o, "plan": plan, "step": step, "head": fixture.edit}, default=str))
