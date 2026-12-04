"""Disposable-only setup and readback for the property policy browser case."""
import json
import os
from types import MethodType
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.models import (
    MutationReceipt, WikiArtifactObservation, WikiPropertyModifier, WikiPropertyValue, WikiResponseEvaluation,
    WikiRuleRevision, WikiRuleWork, WikiWorld, World,
)
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_actor_responses import ActorResponseTests


assert os.environ.get("CGS_E2E_ALLOW_FIXTURES") == "1"
owner = get_user_model().objects.get(username=os.environ["CGS_E2E_USERNAME"])
mode = os.environ["CGS_E2E_FIXTURE_MODE"]
data = json.loads(os.environ["CGS_E2E_FIXTURE_DATA"])
if mode in ("seed", "seed_linked"):
    title = "Property policy " + uuid4().hex[:8]
    _, created = create_world(owner.pk, uuid4(), title)
    data = {"world": created["world"]["id"], "title": title}
world = World.objects.get(owner=owner, pk=data["world"])
assert world.title.startswith("Property policy ")
fixture = ActorResponseTests()
fixture.owner, fixture.world = owner, str(world.pk)
fixture.path = f"/api/v1/worlds/{world.pk}/wiki"
fixture.edit = 0 if mode in ("seed", "seed_linked") else WikiWorld.objects.get(pk=world.pk).edit_counter
fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
fixture.browser.force_login(owner)
fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]


def native_apply(self, command):
    key, expected = uuid4(), self.edit
    for _ in range(64):
        response = self.post(command, expected=expected, key=key)
        self.assertIn(response.status_code, (200, 202), response.json())
        if response.status_code == 200:
            self.edit = response.json()["edit_counter"]
            return response.json()["record_id"]
    raise AssertionError("The native save did not settle.")


fixture.apply = MethodType(native_apply, fixture)
if mode in ("seed", "seed_linked"):
    fixture.setup_response()
    fixture.holder = fixture.entry("Mira", "person")
    fixture.discover(fixture.moss, fixture.holder, 5)
    fixture.teach(WikiRuleRevision.objects.get(family__entry_id=fixture.warmth).pk)
    fixture.teach_reading(WikiPropertyValue.objects.get(subject_id=fixture.moss, property_id=fixture.warmth).pk)
    fixture.lesson = fixture.teach(fixture.response_revision)
    data.update(holder=fixture.holder, receiver=fixture.moss, property=fixture.sensitivity, stimulus=fixture.stimulus,
        warmth=fixture.warmth, source=fixture.source, lesson=fixture.lesson)
    if mode == "seed_linked":
        species = fixture.entry("Garden species", "species")
        subject = fixture.entry("Garden moss", "organism")
        fixture.fact(subject, "species", species)
        fixture.fact(subject, "located_in", fixture.zone)
        fixture.value(subject, fixture.warmth, "0")
        data.update(species=species, linked_subject=subject)
elif mode == "teach":
    fixture.holder = data["holder"]
    definition = WikiRuleRevision.objects.filter(family__entry_id=data["property"]).latest("revision")
    assert definition.definition["format_version"] == 5
    data["property_lesson"] = fixture.teach(definition.pk)
else:
    assert mode == "audit"
data["head"] = WikiWorld.objects.get(pk=world.pk).edit_counter
data["receipts"] = MutationReceipt.objects.filter(world=world).count()
data["modifiers"] = list(WikiPropertyModifier.objects.filter(subject__wiki_id=world.pk).order_by("source_edit")
    .values("id", "subject_id", "property_id", "operation", "operand", "position", "author_only", "supersedes_id"))
data["assessments"] = list(WikiArtifactObservation.objects.filter(observer_id=data["holder"], format_version=6).order_by("learned_at")
    .values("id", "snapshot", "learned_at"))
data["responses"] = [{"id": str(row.pk), "resource": row.result, "proof": str(row.temporal_proofs.get().pk)}
    for row in WikiResponseEvaluation.objects.filter(emission__family__entry__wiki_id=world.pk)
        .order_by("source_edit", "pk")]
data["queries"] = [{"id": str(row.pk), "public": row.chunks.get(position=0).outputs["public"],
    "attempts": list(row.process_attempts.values("pid", "return_code", "receipt_id"))}
    for row in WikiRuleWork.objects.filter(wiki_id=world.pk, kind="preview_actor_response", state="complete").order_by("created_at")]
print("CGS_PROPERTY_POLICY=" + json.dumps(data, default=str), flush=True)
