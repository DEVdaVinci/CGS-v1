"""Disposable native source setup for the captured grant-history browser case."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_temporal_grants import TemporalGrantTests

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
owner = get_user_model().objects.get(username=os.environ.get("CGS_E2E_USERNAME", "e2e-owner"))
title = "Grant history " + uuid4().hex[:8]
_, created = create_world(owner.pk, uuid4(), title)
fixture = TemporalGrantTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
fixture.corpus()
grant = fixture.grant(fixture.definition("acquisition"), 7)
fixture.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
    "definition": fixture.definition("retention"), "policy": "flag"})
original = grant.evaluations.order_by("source_edit").first()
assert original.status == "unresolved" and original.temporal_proof_id is not None
print("CGS_GRANT_TEMPORAL=" + json.dumps({"title": title, "world": fixture.world, "holder": fixture.holder,
    "ability": fixture.ability, "source": fixture.source, "opening": fixture.opening, "grant": str(grant.pk),
    "original": str(original.pk), "proof": str(original.temporal_proof_id), "head": fixture.edit}, default=str))
