"""Opt-in disposable repair review corpus, using the real Wiki writer."""
import json
import os
from copy import deepcopy
from types import MethodType
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.models import World, WikiWorld, WikiAssertion, WikiGrantEvaluation, WikiRuleEvaluation, WikiRuleWork, WikiWorkProcessAttempt, MutationReceipt
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_repair_ranges import RepairRangeTests
from cgs.worlds.test_wiki_expressions import call, quantity

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in required.")
owner = get_user_model().objects.get(username="e2e-owner")
mode = os.environ.get("CGS_E2E_FIXTURE_MODE", "seed")
data = json.loads(os.environ.get("CGS_E2E_FIXTURE_DATA", "{}"))
fixture = RepairRangeTests()
fixture.owner = owner
if mode in ("seed", "seed_builder", "seed_joint"):
    title = "Repair ranges " + uuid4().hex[:8]
    _, result = create_world(owner.pk, uuid4(), title)
    data = {"world": result["world"]["id"], "title": title}
world = World.objects.get(pk=data["world"], owner=owner)
if not world.title.startswith("Repair ranges "):
    raise RuntimeError("Expected a disposable repair-ranges world.")
fixture.world, fixture.path = str(world.pk), f"/api/v1/worlds/{world.pk}/wiki"
fixture.edit = 0 if mode in ("seed", "seed_builder", "seed_joint") else WikiWorld.objects.get(pk=world.pk).edit_counter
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
    raise AssertionError("Native repair corpus save did not settle.")
fixture.apply = MethodType(native_apply, fixture)
if mode in ("seed", "seed_builder", "seed_joint"):
    ability, holder, a, trait, source, grant, original, _ = fixture._repair_fixture()
    if mode == "seed":
        revision, checked = fixture.constraint(holder, trait, call("O03.LE", fixture.rating(trait), quantity("9", "rating_level")), source)
        data.update(constraint=checked, revision=revision)
    elif mode == "seed_builder":
        data["constraint_owner"] = fixture.entry("Rating bounds", "group")
    else:
        from cgs.worlds.models import WikiRuleRevision
        revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
        definition = deepcopy(revision.definition)
        definition["family"] = str(uuid4())
        definition["expression"] = deepcopy(definition["expression"]["args"][0])
        definition["expression"]["args"][1]["value"]["decimal"] = "10"
        fixture.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
        original = fixture.article(holder, 2)["learned_abilities"][0]["evaluations"][0]
    data.update(ability=ability, holder=holder, trait=trait, focus=a, source=source, grant=grant, original=original["id"])
elif mode == "legacy":
    from time import monotonic, sleep
    from cgs.worlds.wiki_preview_work import start_preview, resume_preview
    data["legacy_tree"] = start_preview(str(world.pk), owner.pk, "preview_repairs",
        {"evaluation_id": data["original"], "expected_edit": fixture.edit, "start": 2, "keep_access": True}, fixture.edit, str(uuid4()))
    deadline = monotonic() + 60
    while data["legacy_tree"]["kind"] == "work_status" and monotonic() < deadline:
        sleep(0.5)
        data["legacy_tree"] = resume_preview(str(world.pk), owner.pk, data["legacy_tree"]["id"])
    if data["legacy_tree"]["kind"] != "repair_tree":
        raise AssertionError("The actual legacy preview did not finish within its fixture deadline.")
elif mode != "audit":
    raise RuntimeError("Unknown repair-ranges fixture mode.")
data.update(head=WikiWorld.objects.get(pk=world.pk).edit_counter, receipts=MutationReceipt.objects.filter(world=world).count(),
    facts=list(WikiAssertion.objects.filter(entry__wiki_id=world.pk).order_by("id").values("id", "entry_id", "field", "qualifier_id", "value", "from_tick", "until_tick", "citation_id", "author_only")),
    grants=list(WikiGrantEvaluation.objects.filter(grant__character__wiki_id=world.pk).order_by("id").values("id", "source_edit", "status", "rules")),
    checks=list(WikiRuleEvaluation.objects.filter(subject__wiki_id=world.pk).order_by("id").values("id", "source_edit", "result")),
    previews=list(WikiRuleWork.objects.filter(wiki_id=world.pk, kind__startswith="preview_").values("id", "kind", "state", "original_receipt_id")),
    attempts=list(WikiWorkProcessAttempt.objects.filter(work__wiki_id=world.pk, work__kind__startswith="preview_").values("pid", "outcome", "return_code", "receipt_id", "elapsed_seconds", "peak_memory_bytes")))
from django.core.serializers.json import DjangoJSONEncoder
from cgs.worlds.models import WikiRuleRevision
data["definitions"] = list(WikiRuleRevision.objects.filter(family__entry__wiki_id=world.pk).order_by("id").values("id", "definition"))
print("CGS_REPAIR_RANGES=" + json.dumps(data, cls=DjangoJSONEncoder))
