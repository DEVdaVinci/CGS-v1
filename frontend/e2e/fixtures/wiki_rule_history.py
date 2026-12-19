"""Guarded disposable history corpus built through normal production writes."""
import json
import os
from types import MethodType
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from django.db.models import Q
from cgs.worlds.models import MutationReceipt, WikiAssertion, WikiRuleRevision, WikiRuleEvaluation, WikiGrantEvaluation, WikiRetentionEvaluation, WikiPropertyValue, WikiResponseEvaluation, WikiWorld, World
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_rule_history import RuleHistoryTests

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
owner = get_user_model().objects.get(username="e2e-owner")
mode = os.environ.get("CGS_E2E_FIXTURE_MODE", "seed")
data = json.loads(os.environ.get("CGS_E2E_FIXTURE_DATA", "{}"))
fixture = RuleHistoryTests()
fixture.owner = owner
if mode in ("seed", "grant_seed", "operational_seed"):
    title = "Rule history " + ("grants " if mode == "grant_seed" else "") + uuid4().hex[:8]
    _, result = create_world(owner.pk, uuid4(), title)
    data = {"world": result["world"]["id"], "title": title}
world = World.objects.get(pk=data["world"], owner=owner)
if not world.title.startswith("Rule history "):
    raise RuntimeError("Expected the disposable history world.")
fixture.world, fixture.path = str(world.pk), f"/api/v1/worlds/{world.pk}/wiki"
fixture.edit = 0 if mode in ("seed", "grant_seed", "operational_seed") else WikiWorld.objects.get(pk=world.pk).edit_counter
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
    raise AssertionError("The native history save did not settle.")
fixture.apply = MethodType(native_apply, fixture)
if mode == "operational_seed":
    from cgs.worlds.test_wiki_expressions import call, literal, quantity
    rule = fixture.entry("Bridge rule", "group")
    subject = fixture.entry("Van", "item")
    mass = fixture.fact(subject, "mass_kg", "500", until_tick=1)
    fixture.fact(subject, "mass_kg", "1500", start=1)
    expression = call("O03.LE", call("O02", subject={"kind": "role", "name": "subject"}, field=literal("text", value="mass_kg")), quantity("1000", "kg"))
    revision, _ = fixture.declare(rule, "feasibility", expression, roles={"subject": "item"})
    independent = fixture.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 1, "policy": "flag"})
    original = fixture.apply({"op": "record_rule_evaluation", "revision_id": revision, "subject_id": subject, "tick": 0, "policy": "flag"})
    for number in range(21):
        fixture.apply({"op": "correct_fact", "assertion_id": mass, "value": str(600 + number)})
    data.update(subject=subject, independent=independent, original=original)
elif mode == "grant_seed":
    from copy import deepcopy
    ability, holder, _, trait, source, grant, original, _ = fixture._repair_fixture()
    revision = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose="acquisition")
    retention = deepcopy(revision.definition)
    retention.update(family=str(uuid4()), purpose="retention")
    fixture.apply({"op": "save_definition_revision", "version": 1, "definition": retention, "supersedes": None, "policy": "flag"})
    rating = WikiAssertion.objects.get(entry_id=holder, field="actual_rating", qualifier_id=trait)
    for number in range(21):
        fixture.apply({"op": "correct_fact", "assertion_id": str(rating.pk), "value": "10" if number % 2 == 0 else "5"})
    data.update(ability=ability, holder=holder, grant=grant, original=original["id"])
elif mode == "seed":
    fixture.setup_response()
    original = fixture.save_analysis(fixture.beam)
    value = WikiPropertyValue.objects.get(subject_id=fixture.moss, property_id=fixture.sensitivity)
    for number in range(1, 22):
        changed = fixture.value(fixture.moss, fixture.sensitivity, str(number), supersedes=str(value.pk))
        value = WikiPropertyValue.objects.get(pk=changed)
    data.update(ability=fixture.beam, receiver=fixture.moss, response=fixture.response, original=original,
        sensitivity=fixture.sensitivity, warmth=fixture.warmth, source=fixture.source)
elif mode == "later":
    fixture.sensitivity, fixture.warmth, fixture.source = data["sensitivity"], data["warmth"], data["source"]
    value = WikiPropertyValue.objects.get(subject_id=data["receiver"], property_id=data["sensitivity"], successor__isnull=True)
    fixture.value(data["receiver"], data["sensitivity"], "30", supersedes=str(value.pk))
elif mode != "audit":
    raise RuntimeError("Unsupported history fixture mode.")
data["head"] = WikiWorld.objects.get(pk=world.pk).edit_counter
data["receipts"] = MutationReceipt.objects.filter(world=world).count()
if data.get("subject"):
    data["operational"] = list(WikiRuleEvaluation.objects.filter(subject_id=data["subject"]).order_by("-source_edit", "id").values("id", "check_id", "source_edit", "result__outcome", "tick", "snapshots"))
elif data.get("grant"):
    data["acquisition"] = list(WikiGrantEvaluation.objects.filter(grant_id=data["grant"]).order_by("-source_edit", "id").values("id", "source_edit", "status", "rules"))
    data["retention"] = list(WikiRetentionEvaluation.objects.filter(grant_id=data["grant"], from_tick__lte=2).filter(
        Q(until_tick__isnull=True) | Q(until_tick__gt=2)).order_by("-source_edit", "id").values("id", "source_edit", "status", "rules"))
else:
    data["history"] = [{"id": str(row.pk), "source_edit": row.source_edit, "check_id": str(row.check_id),
        "moss_delta": next(item.get("delta") for item in row.result["receivers"] if item["subject"]["id"] == data["receiver"])}
        for row in WikiResponseEvaluation.objects.filter(emission__family__entry__wiki_id=world.pk).order_by("-source_edit", "id")]
print("CGS_RULE_HISTORY=" + json.dumps(data, default=str))
