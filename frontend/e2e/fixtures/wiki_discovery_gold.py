"""Explicitly opted-in disposable fixture, using the production save adapter."""
import json
import os
from types import MethodType
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.models import WikiAssertion, WikiEvent, WikiEventRuleAssociation, WikiLearnedAbility, WikiWorld, WikiWorkProcessAttempt
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_discovery_lifecycle import LifecycleDiscoveryTests

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Explicit disposable fixture opt-in is required.")
mode = os.environ.get("CGS_E2E_FIXTURE_MODE", "seed")
data = json.loads(os.environ.get("CGS_E2E_FIXTURE_DATA", "{}"))
owner = get_user_model().objects.get(username=os.environ.get("CGS_E2E_USERNAME") or "e2e-owner")
if mode == "seed":
    title = "Native discovery gold " + uuid4().hex[:8]
    _, created = create_world(owner.pk, uuid4(), title)
    fixture = LifecycleDiscoveryTests()
    fixture.owner, fixture.world = owner, created["world"]["id"]
    fixture.path, fixture.edit = f"/api/v1/worlds/{fixture.world}/wiki", 0
    fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
    fixture.browser.force_login(owner)
    fixture.token = fixture.browser.get("/api/v1/session").json()["csrf_token"]
    fixture.audit_unlinked = False
    def native_apply(self, command):
        key, expected = uuid4(), self.edit
        for _ in range(64):
            response = self.post(command, expected=expected, key=key)
            self.assertIn(response.status_code, (200, 202), response.json())
            if response.status_code == 200:
                self.edit = response.json()["edit_counter"]
                return response.json()["record_id"]
        raise AssertionError("Native fixture save did not settle.")
    fixture.apply = MethodType(native_apply, fixture)
    fixture.test_native_gold_corpus_counts_retrieval_scope_and_complete_bindings_separately()
    data = fixture.gold_fixture | {"title": title}
elif mode != "audit":
    raise RuntimeError("Choose seed or audit.")
world = WikiWorld.objects.get(pk=data["world"])
if not world.world.title.startswith("Native discovery gold ") or world.world.owner_id != owner.pk:
    raise RuntimeError("Expected the disposable discovery fixture world.")
data["head"] = world.edit_counter
data["assertions"] = list(WikiAssertion.objects.filter(entry__wiki=world).order_by("pk").values("id", "entry_id", "field", "value"))
data["grants"] = list(WikiLearnedAbility.objects.filter(character__wiki=world).order_by("pk").values("id", "character_id", "ability_id", "learned_at"))
data["associations"] = list(WikiEventRuleAssociation.objects.filter(event__wiki=world).order_by("event_id", "family_id").values("id", "event_id", "family_id", "bindings", "inputs", "active"))
data["events_audit"] = []
data["attempts"] = list(WikiWorkProcessAttempt.objects.filter(work__wiki=world).order_by("created_at").values(
    "id", "pid", "return_code", "outcome", "peak_memory_bytes", "elapsed_seconds", "profile", "receipt_id"))
for event in WikiEvent.objects.filter(wiki=world).order_by("name"):
    run = event.discovery_runs.latest("source_edit")
    data["events_audit"].append({"id": str(event.pk), "name": event.name, "tick": event.tick, "node_kind": event.node_kind,
        "ability_id": event.ability_id, "performed_by_id": event.performed_by_id,
        "links": list(event.links.values("role", "entry_id", "entry__name", "entry__kind")), "run": str(run.pk), "checked": run.checked,
        "complete": run.complete, "candidates": list(run.candidates.values("id", "rule_revision_id", "action", "bindings", "inputs", "evidence")),
        "reviews": list(event.rule_reviews.order_by("source_edit").values("id", "decision", "rationale", "before", "after", "receipt_id"))})
print("CGS_DISCOVERY_GOLD=" + json.dumps(data, default=str))
