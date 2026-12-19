"""Seed real canon and dated observations; the browser teaches authority."""
import json
import os
import sys
from copy import deepcopy
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from cgs.worlds.models import (MutationReceipt, WikiArtifactObservation, WikiAssertion, WikiEntry,
    WikiRuleRevision, WikiRuleWork, WikiWorld, World)
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_actor_authority import ActorAuthorityTests
from cgs.worlds.wiki_authority_knowledge import require_authority_knowledge, ACTOR_AUTHORITY_PROFILE

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1" or not settings.WIKI_AUTHORITY_KNOWLEDGE_WRITES:
    raise RuntimeError("Use only the explicitly prepared disposable authority-knowledge app.")
require_authority_knowledge()
username, password = os.environ["CGS_E2E_USERNAME"], os.environ["CGS_E2E_PASSWORD"]
if not username.startswith("e2e-authority-"):
    raise RuntimeError("Preserve the existing owner test accounts.")
with connection.cursor() as cursor:
    cursor.execute("SELECT current_user,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user")
    role = cursor.fetchone()
    assert role[0].startswith("cgs_w2_") and not any(role[1:])

owner = get_user_model().objects.filter(username=username).first()
if owner is None and os.environ.get("CGS_E2E_AUTHORITY_MODE") in ("unnamed_waiver", "mixed_replacement"):
    owner = get_user_model().objects.create_user(username=username, password=password)
assert owner is not None and owner.check_password(password)

if os.environ.get("CGS_E2E_AUTHORITY_MODE") == "audit":
    data = json.loads(os.environ["CGS_E2E_AUTHORITY_DATA"])
    world = World.objects.get(pk=data["world"], owner=owner)
    if not world.title.startswith(("Taught authority ", "Reported authority ", "Corrected authority ", "Ordered authority ")):
        raise RuntimeError("Audit only the disposable authority fixture.")
    audit = {"head": WikiWorld.objects.get(pk=world.pk).edit_counter,
        "receipts": MutationReceipt.objects.filter(world=world).count(),
        "lessons": list(WikiArtifactObservation.objects.filter(observer_id=data["holder"]).order_by("id").values(
            "id", "format_version", "snapshot", "learned_at", "source_edit")),
        "queries": [{"id": str(row.pk), "source_edit": row.source_edit, "payload": row.payload,
            "attempts": list(row.process_attempts.values("return_code", "receipt_id", "elapsed_seconds")),
            "public": row.chunks.get().outputs["public"], "capture": row.chunks.get().outputs["capture"]}
            for row in WikiRuleWork.objects.filter(wiki_id=world.pk, kind="preview_actor", state="complete").order_by("created_at")]}
    print("CGS_ACTOR_AUTHORITY_NATIVE=" + json.dumps(audit, default=str), flush=True)
    sys.exit(0)
mode = os.environ.get("CGS_E2E_AUTHORITY_MODE")
opaque = mode in ("opaque_future", "opaque_retroactive")
mixed = mode in ("mixed_waiver_true", "mixed_waiver_false")
noninitial = mode in ("unnamed_waiver", "mixed_replacement") or mixed or opaque or mode in ("noninitial_amendment", "noninitial_correction", "noninitial_pruned", "multiple_journal", "linked_journal", "linked_correction")
correction = mode == "correction"
relative_gap = os.environ.get("CGS_E2E_AUTHORITY_MODE") == "relative_gap"
temporal = os.environ.get("CGS_E2E_AUTHORITY_TEMPORAL") == "1" or relative_gap
title = ("Ordered authority " if noninitial else "Corrected authority " if correction else "Reported authority " if temporal else "Taught authority ") + uuid4().hex[:8]
unused, created = create_world(owner.pk, uuid4(), title)
fixture = ActorAuthorityTests()
fixture.owner, fixture.world, fixture.edit = owner, created["world"]["id"], 0
fixture.path = f"/api/v1/worlds/{fixture.world}/wiki"
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
data = {"title": title, "world": fixture.world, "runtime": role[0], "profile": ACTOR_AUTHORITY_PROFILE, "variant": mode}
if mode in ("unnamed_waiver", "mixed_replacement"):
    case = fixture.unnamed_waiver_case()
    if mode == "mixed_replacement":
        for revision in fixture.acquisition_replacement(case):
            fixture.teach(revision, learned=10)
    power = case["power_definition"]
    data.update(case, power_entry=power["entry"], power_name=WikiEntry.objects.get(pk=power["entry"]).name,
        waiver_entry=WikiRuleRevision.objects.get(pk=case["waiver"]).definition["entry"],
        missing_revision=case["waiver_two"])
elif mixed:
    case = fixture.mixed_waiver_case(waiver_value=mode == "mixed_waiver_true")
    question, power, power_definition, waiver = (case[key] for key in ('question', 'power', 'power_definition', 'waiver'))
    data.update(ability=WikiRuleRevision.objects.get(pk=question).definition['entry'], question=question, power=power,
        power_family=power_definition['family'], power_entry=power_definition['entry'],
        power_name=WikiEntry.objects.get(pk=power_definition['entry']).name,
        waiver=waiver, waiver_entry=WikiRuleRevision.objects.get(pk=waiver).definition['entry'],
        earlier_revision=case['two'], missing_revision=case['waiver_two'], lesson=case['lesson'], expected_order_cases=15)
elif opaque:
    case = fixture.prior_root_body_case(root_start=0 if mode == "opaque_retroactive" else 6)
    question, power, power_definition, waiver = (case[key] for key in ('question', 'power', 'power_definition', 'waiver'))
    data.update(ability=WikiRuleRevision.objects.get(pk=question).definition['entry'], question=question, power=power,
        power_family=power_definition['family'], power_entry=power_definition['entry'],
        power_name=WikiEntry.objects.get(pk=power_definition['entry']).name,
        waiver=waiver, waiver_entry=WikiRuleRevision.objects.get(pk=waiver).definition['entry'],
        missing_revision=case['two'], lesson=case['lesson'], expected_order_cases=3)
elif noninitial:
    case = fixture.linked_journal_case(root_correction=mode == 'linked_correction') if mode in ('linked_journal', 'linked_correction') else fixture.multiple_journal_case() if mode == 'multiple_journal' else fixture.noninitial_correction_case(hole_correction=mode == "noninitial_correction", later_correction=mode == "noninitial_pruned")
    question, power, power_definition, waiver = (case[key] for key in ('question', 'power', 'power_definition', 'waiver'))
    data.update(ability=WikiRuleRevision.objects.get(pk=question).definition['entry'], question=question, power=power,
        power_family=power_definition['family'], power_entry=power_definition['entry'],
        power_name=WikiEntry.objects.get(pk=power_definition['entry']).name,
        waiver=waiver, waiver_entry=case['original']['entry'], missing_revision=case['three'],
        lesson=case['lesson'], earlier_revision=case.get('two'), root_entry=case.get('root_entry'), root_initial=case.get('roots', {}).get('initial'), expected_order_cases=9 if mode in ('linked_journal', 'linked_correction') else 21 if mode == 'multiple_journal' else 2 if mode == 'noninitial_pruned' else 3)
elif correction:
    case = fixture.initial_correction_case()
    question, power, power_definition, waiver = (case[key] for key in ('question', 'power', 'power_definition', 'waiver'))
    waiver_definition = WikiRuleRevision.objects.get(pk=waiver).definition
    data.update(ability=WikiRuleRevision.objects.get(pk=question).definition['entry'], question=question, power=power,
        power_family=power_definition['family'], power_entry=power_definition['entry'],
        power_name=WikiEntry.objects.get(pk=power_definition['entry']).name,
        waiver=waiver, waiver_entry=waiver_definition['entry'], intervening=case['intervening'],
        corrected=case['corrected'], lesson=case['lesson'])
elif temporal:
    lesson, opening = fixture.relative_authority_case(missing_intermediate=True) if relative_gap else fixture.relative_authority_case()
    if relative_gap:
        missing = WikiRuleRevision.objects.get(pk=fixture.relative_prior)
        data.update(missing_revision=str(missing.pk), waiver_entry=missing.definition["entry"])
    fixture.apply({"op": "edit_event", "event_id": opening, "name": "Opening", "date_precision": "exact", "tick": 9})
    # An explicitly taught older question has its own irrelevant timing. Even
    # contradictory reports about that occurrence cannot govern the selection.
    unused_reports = []
    if not relative_gap:
        selected = WikiArtifactObservation.objects.get(pk=lesson).definition_revision_id
        numeric = deepcopy(WikiRuleRevision.objects.get(pk=selected).definition)
        unused_event = fixture.apply({"op": "record_event", "name": "Unused historical occurrence",
            "date_precision": "exact", "tick": 2, "changes": []})
        old = deepcopy(numeric)
        old["effective"]["terms"].append({"kind": "relative", "event": unused_event, "order": "before"})
        historical = fixture.amend(str(selected), old)
        current = fixture.amend(historical, numeric)
        fixture.teach(historical)
        lesson = fixture.teach(current)
        unused_reports = [fixture.apply({"op": "record_event_report", "event_id": unused_event,
            "observer_id": fixture.holder, "title": "Unused date " + str(tick), "learned_at": 8,
            "reported_tick": tick}) for tick in (2, 6)]
    data.update(lesson=lesson, opening=opening, unused_reports=unused_reports)
else:
    ability, question, power, power_definition, waiver = fixture.qualification_corpus(retention=False)
    fixture.correct_a()
    for identity in (fixture.a, fixture.b):
        fact = WikiAssertion.objects.get(entry_id=fixture.holder, field="actual_rating", qualifier_id=identity)
        fixture.apply({"op": "record_observation", "observer_id": fixture.holder, "source_kind": "assertion",
            "source_id": str(fact.pk), "about_tick": 7, "learned_at": 9})
    waiver_definition = WikiRuleRevision.objects.get(pk=waiver).definition
    data.update(ability=ability, question=question, power=power, power_family=power_definition["family"],
        power_entry=power_definition["entry"], power_name=WikiEntry.objects.get(pk=power_definition["entry"]).name,
        waiver=waiver, waiver_entry=waiver_definition["entry"])
data.update(holder=fixture.holder, private_source=fixture.source, head=fixture.edit)
print("CGS_ACTOR_AUTHORITY_NATIVE=" + json.dumps(data, default=str), flush=True)
