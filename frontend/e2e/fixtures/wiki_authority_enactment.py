"""Seed the delivered universal waiver; the browser authors its scoped successor."""
import json
import os
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_authority_enactment import AuthorityEnactmentTests
from cgs.worlds.wiki_authority_runtime import require_authority_runtime

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1" or not settings.WIKI_AUTHORITY_ENACTMENT_WRITES:
    raise RuntimeError("Use the explicitly prepared disposable enactment app.")
require_authority_runtime(force=True)
username, password = os.environ["CGS_E2E_USERNAME"], os.environ["CGS_E2E_PASSWORD"]
if not username.startswith("e2e-authority-"):
    raise RuntimeError("Preserve the existing test accounts.")
owner = get_user_model().objects.get(username=username)
assert owner.check_password(password)
with connection.cursor() as cursor:
    cursor.execute("SELECT current_user,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user")
    role = cursor.fetchone()
    assert role[0].startswith("cgs_w2_") and not any(role[1:])
title = "Scoped reissue " + uuid4().hex[:8]
_, created = create_world(owner.pk, uuid4(), title)
fixture = AuthorityEnactmentTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
prior, successor, other, original = fixture.scoped_case()
expiry = os.environ.get("CGS_E2E_ENACTMENT_EXPIRY") == "1"
if expiry:
    original = [fixture.check(tick=21), fixture.check(tick=21, holder=other)]
print("CGS_ENACTMENT_NATIVE=" + json.dumps({"title": title, "world": fixture.world, "holder": fixture.holder,
    "other": other, "site": fixture.site, "prior": prior, "power_family": (fixture.power_definition if expiry else fixture.enactment_power)["family"],
    "waiver_entry": successor["entry"], "original_mira": str(original[0].pk), "mira_check": str(original[0].check_id),
    "head": fixture.edit, "runtime": role[0]}))
