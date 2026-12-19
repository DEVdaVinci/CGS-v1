"""Only native ordinary setup; the browser authors all temporal evidence."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki import WikiTests

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
owner = get_user_model().objects.get(username="e2e-owner")
title = "History authoring " + uuid4().hex[:8]
_, created = create_world(owner.pk, uuid4(), title)
fixture = WikiTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
door = fixture.entry("Door")
source = fixture.entry("Canonical maintenance account", "source")
closed = fixture.fact(door, "status", "Closed")
opening, departure = [fixture.apply({"op": "record_event", "name": name, "date_precision": "unknown", "tick": None})
    for name in ("Opening", "Departure")]
extra = {}
if os.environ.get("CGS_E2E_HISTORY_DERIVED") == "1":
    from cgs.worlds.models import WikiAppliedTransitionEnd
    from cgs.worlds.test_wiki_temporal_expressions import TemporalExpressionTests, call, scoped, status, text
    basis = {"basis": "world_authored_canon", "source_id": source}
    for occurrence, tick, name in ((opening, 2, "Opening"), (departure, 7, "Departure")):
        fixture.apply({"op": "edit_event", "event_id": occurrence, "name": name, "date_precision": "exact", "tick": tick})
    declaration = {**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": opening,
        "entry_id": door, "field": "status", "value": "Open", "declaration": "value", "persistence": "standing", "end_assertion_id": closed}
    fixture.apply(declaration)
    future = fixture.apply({"op": "record_event", "name": "Future closing", "date_precision": "bounded", "tick": None,
        "start_tick": 8, "end_tick": 10})
    fixture.apply({**declaration, "event_id": future, "value": "Closed", "end_assertion_id": None})
    fixture.apply({**basis, "op": "record_history_coverage", "entry_id": door, "field": "status", "selection": "slot",
        "scope": "all_producers", "initial_state_complete": False, "from": {"kind": "event", "event_id": opening}, "through": {"kind": "tick", "tick": 12}})
    applied = fixture.apply({"op": "record_event", "name": "Locking", "tick": 5,
        "changes": [{"entry_id": door, "field": "status", "value": "Locked"}]})
    fixture.door, fixture.source, fixture.departure = door, source, departure
    request = TemporalExpressionTests.request(fixture, scoped(call("O03.EQ", status(), text("Locked"))))
    revision = fixture.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
        "definition": request["definition"]["definition"], "policy": "flag"})
    check = fixture.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": door,
        "occurrence_id": departure, "bindings": request["bindings"], "policy": "flag"})
    extra = {"future": future, "applied": applied, "check": check,
        "derived": str(WikiAppliedTransitionEnd.objects.get(applied_event_id=applied).pk)}
print("CGS_HISTORY_AUTHORING=" + json.dumps({"title": title, "world": fixture.world, "door": door,
    "source": source, "closed": closed, "opening": opening, "departure": departure, "head": fixture.edit, **extra}, default=str))
