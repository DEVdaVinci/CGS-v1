"""Opted-in disposable response fixture using production writes and task readers."""
import json
import os
from types import MethodType
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.models import MutationReceipt, WikiArtifactObservation, WikiPropertyValue, WikiRuleRevision, WikiRuleWork, WikiWorld, World
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_actor_responses import ActorResponseTests

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
owner = get_user_model().objects.get(username="e2e-owner")
mode = os.environ.get("CGS_E2E_FIXTURE_MODE", "seed")
data = json.loads(os.environ.get("CGS_E2E_FIXTURE_DATA", "{}"))
fixture = ActorResponseTests()
fixture.owner = owner
if mode == "seed":
    title = "Actor response " + uuid4().hex[:8]
    _, result = create_world(owner.pk, uuid4(), title)
    data = {"world": result["world"]["id"], "title": title}
world = World.objects.get(pk=data["world"], owner=owner)
if not world.title.startswith("Actor response "):
    raise RuntimeError("Expected the disposable actor response world.")
fixture.world, fixture.path = str(world.pk), f"/api/v1/worlds/{world.pk}/wiki"
fixture.edit = 0 if mode == "seed" else WikiWorld.objects.get(pk=world.pk).edit_counter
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
    raise AssertionError("The native response save did not settle.")
fixture.apply = MethodType(native_apply, fixture)
if mode == "seed":
    fixture.setup_response()
    fixture.holder = fixture.entry("Mira", "person")
    fixture.discover(fixture.moss, fixture.holder, 5)
    original = WikiPropertyValue.objects.get(subject_id=fixture.moss, property_id=fixture.sensitivity)
    fixture.apply({"op": "record_property_value", "subject_id": fixture.moss, "property_id": fixture.sensitivity,
        "value": {"kind": "quantity", "decimal": "1", "unit": "scalar"}, "from_tick": 0, "source_id": fixture.source,
        "supersedes": str(original.pk), "author_only": True})
    definitions = {name: str(WikiRuleRevision.objects.get(family__entry_id=identity, definition__purpose="property").pk)
        for name, identity in (("sensitivity", fixture.sensitivity), ("warmth", fixture.warmth))}
    for revision in definitions.values():
        fixture.teach(revision)
    fixture.lesson = fixture.teach(fixture.response_revision)
    fixture.teach_reading(WikiPropertyValue.objects.get(subject_id=fixture.moss, property_id=fixture.warmth).pk)
    data.update(holder=fixture.holder, receiver=fixture.moss, sensitivity=fixture.sensitivity, warmth=fixture.warmth,
        stimulus=fixture.stimulus, source=fixture.source, response=fixture.response, response_revision=fixture.response_revision,
        lesson=fixture.lesson, definitions=definitions)
elif mode in ("private", "public", "private_again"):
    current = WikiPropertyValue.objects.get(subject_id=data["receiver"], property_id=data["sensitivity"], successor__isnull=True)
    identity = fixture.apply({"op": "record_property_value", "subject_id": data["receiver"], "property_id": data["sensitivity"],
        "value": {"kind": "quantity", "decimal": "0.5" if mode == "public" else "100" if mode == "private_again" else "9", "unit": "scalar"},
        "from_tick": 0, "source_id": data["source"], "supersedes": str(current.pk), "author_only": mode != "public"})
    data["public_value" if mode == "public" else "private_value"] = identity
elif mode != "audit":
    raise RuntimeError("Choose a supported actor response fixture mode.")
data["head"] = WikiWorld.objects.get(pk=world.pk).edit_counter
data["receipts"] = MutationReceipt.objects.filter(world=world).count()
data["readings"] = list(WikiArtifactObservation.objects.filter(observer_id=data["holder"], format_version=3).values("id", "snapshot", "learned_at"))
data["queries"] = [{"id": str(row.pk), "kind": row.kind, "attempts": list(row.process_attempts.values("pid", "return_code", "peak_memory_bytes", "elapsed_seconds", "receipt_id")),
    "public": row.chunks.get().outputs["public"]} for row in WikiRuleWork.objects.filter(wiki_id=world.pk, kind="preview_actor_response", state="complete").order_by("created_at")]
print("CGS_ACTOR_RESPONSE=" + json.dumps(data, default=str))
