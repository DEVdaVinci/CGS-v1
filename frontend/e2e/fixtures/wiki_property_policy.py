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
seeding = mode in ("seed", "seed_linked", "seed_support", "seed_models", "seed_ward")
if seeding:
    title = "Property policy " + uuid4().hex[:8]
    _, created = create_world(owner.pk, uuid4(), title)
    data = {"world": created["world"]["id"], "title": title}
world = World.objects.get(owner=owner, pk=data["world"])
assert world.title.startswith("Property policy ")
fixture = ActorResponseTests()
fixture.owner, fixture.world = owner, str(world.pk)
fixture.path = f"/api/v1/worlds/{world.pk}/wiki"
fixture.edit = 0 if seeding else WikiWorld.objects.get(pk=world.pk).edit_counter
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
if seeding and mode != "seed_ward":
    fixture.setup_response()
    fixture.holder = fixture.entry("Mira", "person")
    fixture.discover(fixture.moss, fixture.holder, 5)
    fixture.teach(WikiRuleRevision.objects.get(family__entry_id=fixture.warmth).pk)
    fixture.teach_reading(WikiPropertyValue.objects.get(subject_id=fixture.moss, property_id=fixture.warmth).pk)
    fixture.lesson = fixture.teach(fixture.response_revision)
    data.update(holder=fixture.holder, receiver=fixture.moss, property=fixture.sensitivity, stimulus=fixture.stimulus,
        warmth=fixture.warmth, source=fixture.source, lesson=fixture.lesson)
    if mode == "seed_support":
        item = fixture.entry("Hidden mantle", "item")
        status = fixture.entry("Private charge", "status_def")
        fixture.fact(item, "equipped_by", fixture.moss, until_tick=10, author_only=True)
        fixture.fact(item, "assigned_status", status, until_tick=8, author_only=True)
        data.update(item=item, status=status)
    if mode == "seed_models":
        data.update(response=fixture.response, detailed=fixture.entry("Detailed warming", "response"),
                    tile=fixture.tile, baseline=fixture.response_revision)
    if mode == "seed_linked":
        species = fixture.entry("Garden species", "species")
        subject = fixture.entry("Garden moss", "organism")
        fixture.fact(subject, "species", species)
        fixture.fact(subject, "located_in", fixture.zone)
        fixture.value(subject, fixture.warmth, "0")
        data.update(species=species, linked_subject=subject)
elif mode == "seed_ward":
    from cgs.worlds.test_wiki_rule_eligibility import ward_step_expression
    holder, ability = fixture.entry("Mira", "person"), fixture.entry("Shared ward", "ability")
    focus, control = fixture.entry("Focus", "trait"), fixture.entry("Control", "trait")
    for trait, rating in ((focus, "5"), (control, "10")):
        fixture.fact(holder, "actual_rating", rating, qualifier_id=trait)
    fixture.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict",
        "definition": {"family": str(uuid4()), "entry": ability, "purpose": "acquisition", "result_domain": "eligibility",
            "roles": {"holder": "character"}, "source": [], "registry": "00000000-0000-4000-8000-000000000019",
            "expression": ward_step_expression(focus, control),
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}})
    fixture.apply({"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0})
    data.update(holder=holder, ability=ability, ward=fixture.entry("Sheltered", "status_def"),
                suppliers=[fixture.entry("Ward clasp", "item"), fixture.entry("Ward ring", "item")])
elif mode == "teach":
    fixture.holder = data["holder"]
    definition = WikiRuleRevision.objects.filter(family__entry_id=data["property"]).latest("revision")
    assert definition.definition["format_version"] == 5
    data["property_lesson"] = fixture.teach(definition.pk)
else:
    assert mode == "audit"
data["head"] = WikiWorld.objects.get(pk=world.pk).edit_counter
if "ward" in data:
    data["activations"] = list(WikiRuleRevision.objects.filter(family__entry_id=data["ability"], definition__purpose="use")
        .order_by("revision").values("id", "definition"))
data["receipts"] = MutationReceipt.objects.filter(world=world).count()
data["modifiers"] = list(WikiPropertyModifier.objects.filter(subject__wiki_id=world.pk).order_by("source_edit")
    .values("id", "subject_id", "property_id", "operation", "operand", "position", "author_only", "supersedes_id"))
data["assessments"] = list(WikiArtifactObservation.objects.filter(observer_id=data["holder"], format_version=6).order_by("learned_at")
    .values("id", "snapshot", "learned_at"))
if "item" in data:
    from cgs.worlds.models import WikiModifierSupport
    data["support"] = list(WikiModifierSupport.objects.filter(modifier__subject__wiki_id=world.pk)
        .values("modifier_id", "item_id", "relationship", "status_id", "combination"))
data["responses"] = [{"id": str(row.pk), "resource": row.result, "check": str(row.check_id),
    "emission": str(row.emission_id), "edit": row.source_edit,
    "proof": row.temporal_proofs.values_list("pk", flat=True).first()}
    for row in WikiResponseEvaluation.objects.filter(emission__family__entry__wiki_id=world.pk)
        .order_by("source_edit", "pk")]
data["queries"] = [{"id": str(row.pk), "public": row.chunks.get(position=0).outputs["public"],
    "attempts": list(row.process_attempts.values("pid", "return_code", "receipt_id"))}
    for row in WikiRuleWork.objects.filter(wiki_id=world.pk, kind="preview_actor_response", state="complete").order_by("created_at")]
print("CGS_PROPERTY_POLICY=" + json.dumps(data, default=str), flush=True)
