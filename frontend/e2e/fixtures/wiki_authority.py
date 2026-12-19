"""Ordinary records only; the browser authors every law and instrument."""
import json
import os
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_authority import AuthorityTests
from cgs.worlds.wiki_authority_runtime import require_authority_runtime

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1" or not settings.WIKI_SCOPED_AUTHORITY_WRITES:
    raise RuntimeError("Use the explicitly prepared disposable authority app.")
username, password = os.environ["CGS_E2E_USERNAME"], os.environ["CGS_E2E_PASSWORD"]
if not username.startswith("e2e-authority-"):
    raise RuntimeError("Use the dedicated authority test account without changing existing accounts.")
require_authority_runtime(force=True)
with connection.cursor() as cursor:
    cursor.execute("SELECT current_user,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user")
    role = cursor.fetchone()
    assert role[0].startswith("cgs_w2_") and not any(role[1:])
owner = get_user_model().objects.filter(username=username).first()
if owner is None:
    owner = get_user_model().objects.create_user(username=username, password=password)
else:
    assert owner.check_password(password), "Preserve the existing account; do not reset its password."
title = "Native authority " + uuid4().hex[:8]
_, created = create_world(owner.pk, uuid4(), title)
fixture = AuthorityTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
source = fixture.entry("Authority charter", "source")
government = fixture.entry("Regional authority", "group")
bank = fixture.entry("Local bank", "group")
site = fixture.entry("Authority gate", "place")
holder = fixture.entry("Mira authority", "person")
a, b = fixture.entry("A", "trait"), fixture.entry("B", "trait")
power_article = fixture.entry("Bank issuing power", "source")
waiver_article = fixture.entry("Mira B waiver", "source")
fixture.fact(holder, "actual_rating", "5", qualifier_id=a)
fixture.fact(holder, "actual_rating", "5", qualifier_id=b)
print("CGS_AUTHORITY_NATIVE=" + json.dumps({"title": title, "world": fixture.world, "holder": holder,
    "source": source, "government": government, "bank": bank, "site": site, "a": a, "b": b,
    "power_article": power_article, "waiver_article": waiver_article, "head": fixture.edit, "runtime": role[0]}))
