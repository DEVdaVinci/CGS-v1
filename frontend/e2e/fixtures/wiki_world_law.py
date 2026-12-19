"""Native world-law fixture. The browser authors laws, findings and lessons."""
import json
import os
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client

from cgs.worlds.models import MutationReceipt, WikiRuleEvaluation, WikiRuleRevision, WikiRuleWork, WikiWorld
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki import WikiTests
from cgs.worlds.wiki_authority_runtime import require_authority_runtime


if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1" or not settings.WIKI_WORLD_LAW_WRITES:
    raise RuntimeError("Use the explicitly prepared disposable world-law app.")
username = os.environ["CGS_E2E_USERNAME"]
if not username.startswith("e2e-world-law-"):
    raise RuntimeError("Use a dedicated world-law fixture account.")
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
    title = "Native class world law " + uuid4().hex[:8]
    _, created = create_world(owner.pk, uuid4(), title)
    fixture = WikiTests()
    fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
    fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
    fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
    fixture.browser.force_login(owner)
    fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
    holder = fixture.entry("Mira world-law", "person")
    target = fixture.entry("Guardian Class", "class")
    data = {"title": title, "world": fixture.world, "holder": holder, "target": target,
        "site": fixture.entry("Class Law Gate", "place"), "lawmaker": fixture.entry("Local Assembly", "group"),
        "power_article": fixture.entry("Class Law Adoption Charter", "source"),
        "source": fixture.entry("Original Law Register", "source"), "runtime": role[0]}
    data["private_class"] = fixture.fact(holder, "character_class", target, author_only=True)
elif mode == "audit":
    args = json.loads(os.environ["CGS_E2E_FIXTURE_DATA"])
    world = WikiWorld.objects.get(pk=args["world"], world__owner__username=username)
    checks = WikiRuleEvaluation.objects.filter(subject__wiki=world).order_by("source_edit", "id")
    works = WikiRuleWork.objects.filter(wiki=world, kind="preview_actor", state="complete").order_by("created_at", "id")
    data = {"head": world.edit_counter, "receipts": MutationReceipt.objects.filter(world_id=world.pk).count(),
        "definitions": list(WikiRuleRevision.objects.filter(family__entry__wiki=world).order_by("source_edit", "id")
            .values("id", "revision", "definition", "source_edit")),
        "findings": [{"id": row.pk, "root": row.check_id, "result": row.result,
            "profile": row.snapshots[0]["profile"], "revision": row.revision_id} for row in checks],
        "actor": [{"id": work.pk, "receipt": work.original_receipt_id,
            "public": work.chunks.get(position=0).outputs["public"],
            "children": list(work.process_attempts.values("pid", "return_code"))} for work in works]}
else:
    raise RuntimeError("Choose seed or audit.")

print("CGS_WORLD_LAW_NATIVE=" + json.dumps(data, default=str))
