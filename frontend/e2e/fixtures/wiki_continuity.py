"""Disposable subjects and prior grant. Chrome authors and reopens the assessment."""
import json
import os
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client

from cgs.worlds.models import MutationReceipt, WikiRuleEvaluation, WikiRuleRevision, WikiRuleWork, WikiWorld
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_continuity import ContinuityTests
from cgs.worlds.models import WikiLearnedAbility, WikiGrantEvaluation
from cgs.worlds.wiki_continuity import replay_continuity
from cgs.worlds.wiki_authority_runtime import require_authority_runtime


if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1" or not settings.WIKI_CONTINUITY_WRITES:
    raise RuntimeError("Use the explicitly prepared disposable continuity app.")
username = os.environ["CGS_E2E_USERNAME"]
if not username.startswith("e2e-continuity-"):
    raise RuntimeError("Use a dedicated continuity fixture account.")
require_authority_runtime(force=True)
with connection.cursor() as cursor:
    cursor.execute("SELECT current_user,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user")
    role = cursor.fetchone()
    assert role[0].startswith("cgs_w2_") and not any(role[1:])

mode = os.environ["CGS_E2E_FIXTURE_MODE"]
if mode == "seed":
    password = os.environ["CGS_E2E_PASSWORD"]
    owner = get_user_model().objects.filter(username=username).first()
    if owner is None:
        owner = get_user_model().objects.create_user(username=username, password=password)
    else:
        assert owner.check_password(password), "Preserve the existing account."
    title = "Native subject continuity " + uuid4().hex[:8]
    _, created = create_world(owner.pk, uuid4(), title)
    fixture = ContinuityTests()
    fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
    fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
    fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
    fixture.browser.force_login(owner)
    fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]

    inputs = fixture.corpus()
    grant = WikiGrantEvaluation.objects.get(grant_id=fixture.grant)
    assert grant.status == "passed"
    data = {**inputs, "title": title, "world": fixture.world, "grant": fixture.grant, "earlier": str(grant.pk),
        "law": fixture.law("Keep the same subject", True), "gate": fixture.law("Bar use at arrival", False, kind="place"),
        "distinct": fixture.law("Separate subject", False), "head": fixture.edit}
elif mode == "audit":
    args = json.loads(os.environ["CGS_E2E_FIXTURE_DATA"])
    world = WikiWorld.objects.get(pk=args["world"], world__owner__username=username)
    prior = WikiGrantEvaluation.objects.get(pk=args["earlier"], grant_id=args["grant"], grant__character__wiki=world)
    assert prior.status == "passed" and prior.learned_at == 5 and str(prior.grant.character_id) == args["subject"]
    assert WikiLearnedAbility.objects.filter(character__wiki=world).count() == 1
    data = {"head": world.edit_counter, "receipts": MutationReceipt.objects.filter(world=world.world).count(), "rows": []}
    for row in WikiRuleEvaluation.objects.filter(subject__wiki=world).order_by("source_edit"):
        snapshot = row.snapshots[0]
        assert snapshot["occurrence"] == args["occurrence"] and snapshot["original_grant"]["id"] == args["grant"]
        assert replay_continuity(snapshot) == snapshot["decision"]
        data["rows"].append({"id": str(row.pk), "revision": str(row.revision_id), "snapshot": snapshot["summary"]})
else:
    raise RuntimeError("Choose seed or audit.")
print("CGS_CONTINUITY_NATIVE=" + json.dumps(data, default=str))
