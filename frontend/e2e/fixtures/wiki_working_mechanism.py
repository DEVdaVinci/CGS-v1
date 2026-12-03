"""Disposable eight-case mechanism fixture, seeded through the normal writer."""
import hashlib
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import Client
from cgs.worlds.models import WikiAssertion, WikiWorld, WikiRuleWork, MutationReceipt
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_temporal_grants import TemporalGrantTests
from cgs.worlds.test_wiki_expressions import call, literal, quantity

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Enable only the disposable fixture.")
world = os.environ.get("CGS_WORKING_WORLD")
if not world:
    owner = get_user_model().objects.get(username="e2e-owner")
    _, created = create_world(owner.pk, uuid4(), "Working mechanism cases " + uuid4().hex[:8])
    f = TemporalGrantTests()
    f.owner, f.world, f.edit = owner, created["world"]["id"], 0
    f.path = "/api/v1/worlds/" + f.world + "/wiki"
    f.browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", headers={"X-CGS-Wiki-Read-Version": "10"})
    f.browser.force_login(owner)
    f.token = f.browser.get("/api/v1/session").json()["csrf_token"]
    holder, process, source = f.entry("Mira", "person"), f.entry("Reserve survey", "process"), f.entry("Reserve histories", "source")
    basis = {"basis": "world_authored_canon", "source_id": source}
    steps, outputs = [], {"fixed": quantity("7", "mark")["value"]}
    for index in range(3):
        resource = f.entry("Reserve " + str(index + 1), "resource")
        prior = f.apply({"op": "record_fact", "entry_id": holder, "field": "resource_amount", "qualifier_id": resource, "value": "5", "from_tick": 0})
        occurrence = f.apply({"op": "record_event", "name": "Refill " + str(index + 1), "date_precision": "bounded", "tick": None, "start_tick": 4, "end_tick": 8})
        f.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": occurrence,
            "entry_id": holder, "field": "resource_amount", "qualifier_id": resource, "value": "10", "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
        f.apply({**basis, "op": "record_history_coverage", "entry_id": holder, "field": "resource_amount", "qualifier_id": resource,
            "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
            "from": {"kind": "event", "event_id": occurrence}, "through": {"kind": "tick", "tick": 10}})
        ref = literal("ref", ref={"id": resource, "kind": "resource"})
        steps.append(call("O16", resource=ref, amount=quantity("1", resource)))
        outputs["balance_" + str(index + 1)] = call("O02", subject={"kind": "role", "name": "holder"},
            field=literal("text", value="resource_amount"), qualifier=ref)
    outputs = {name: literal("quantity", **{key: item for key, item in value.items() if key != "kind"}) if value.get("kind") == "quantity" else value
        for name, value in outputs.items()}
    definition = {"format_version": 2, "family": str(uuid4()), "entry": process, "purpose": "mechanism", "roles": {"holder": "character"},
        "outputs": outputs, "result_domain": "proposed_effects", "registry": "00000000-0000-4000-8000-000000000019",
        "source": [], "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}, "expression": call("O23", *steps)}
    f.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
    world = f.world
wiki = WikiWorld.objects.get(pk=world)
assertions = list(WikiAssertion.objects.filter(entry__wiki_id=world).order_by("id").values())
print("CGS_WORKING_MECHANISM=" + json.dumps({"world": str(world), "title": wiki.world.title,
    "canonical": {"head": wiki.edit_counter, "receipts": MutationReceipt.objects.filter(world_id=world).count(),
        "digest": hashlib.sha256(json.dumps(assertions, sort_keys=True, default=str).encode()).hexdigest()},
    "work": [{"id": str(work.pk), "state": work.state, "cases": len(work.cursor.get("temporal", {}).get("capture", {}).get("regions", [])),
        "attempts": list(work.process_attempts.values("pid", "return_code", "elapsed_seconds", "peak_memory_bytes", "receipt_id"))}
        for work in WikiRuleWork.objects.filter(wiki_id=world, kind="preview_rule")]}, default=str))
