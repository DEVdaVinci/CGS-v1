"""Small disposable actor composition fixture; all authored changes use the writer."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from cgs.worlds.models import MutationReceipt, WikiAssertion, WikiWorld, World
from cgs.worlds.services import create_world
from cgs.worlds.wiki_schema import WikiWriteInput
from cgs.worlds.wiki_writes import save_wiki_change

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Use only the authorized disposable W2 environment.")
owner = get_user_model().objects.get(username=os.environ.get("CGS_E2E_USERNAME", "e2e-owner"))
mode = os.environ.get("CGS_E2E_FIXTURE_MODE", "seed")
if mode == "seed":
    title = "Actor composition " + str(uuid4())[:8]
    _, result = create_world(owner.pk, uuid4(), title)
    data, edit = {"world": result["world"]["id"], "title": title}, 0
else:
    data = json.loads(os.environ["CGS_E2E_FIXTURE_DATA"])
    world = World.objects.get(pk=data["world"], owner=owner)
    if not world.title.startswith("Actor composition "):
        raise RuntimeError("Modify only this fixture's disposable world.")
    edit = WikiWorld.objects.get(pk=world.pk).edit_counter

def write(command):
    global edit
    form = WikiWriteInput(data={"expected_edit": edit, "command": command})
    form.is_valid(raise_exception=True)
    result = save_wiki_change(data["world"], owner.pk, uuid4(), form.validated_data)
    if "pending" in result:
        raise RuntimeError("Small fixture unexpectedly needs continuation")
    edit = result["edit_counter"]
    return result["record_id"]

def entry(name, kind):
    return write({"op": "create_entry", "name": name, "kind": kind})

def literal(kind, **values):
    return {"kind": "const", "value": {"kind": kind, **values}}

def ref(kind, identity):
    return literal("ref", ref={"id": identity, "kind": kind})

def role(name="holder"):
    return {"kind": "role", "name": name}

def call(operator, *args, **bindings):
    return {"kind": "call", "operator": operator, "clause": str(uuid4()), "args": list(args), "bindings": bindings}

def definition(entry_id, roles, expression):
    return {"format_version": 2, "family": str(uuid4()), "entry": entry_id, "purpose": "mechanism", "result_domain": "proposed_effects",
        "roles": roles, "registry": "00000000-0000-4000-8000-000000000019", "source": [],
        "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}, "expression": expression,
        "outputs": {"remaining": call("O02", subject=role(), field=literal("text", value="resource_amount"), qualifier=ref("resource", data["resource"]))}}

if mode == "seed":
    data.update(holder=entry("Mira", "person"), resource=entry("Focus", "resource"), child_entry=entry("Fee", "process"), root_entry=entry("Two fees", "process"))
    data["balance"] = write({"op": "record_fact", "entry_id": data["holder"], "field": "resource_amount", "qualifier_id": data["resource"], "value": "12", "from_tick": 0})
    child = definition(data["child_entry"], {"holder": "character", "amount": "quantity:" + data["resource"]},
        call("O16", payer=role(), resource=ref("resource", data["resource"]), amount=role("amount")))
    data["child"] = write({"op": "save_definition_revision", "version": 1, "definition": child, "supersedes": None, "policy": "flag"})
    root = definition(data["root_entry"], {"holder": "character", "fee": "quantity:" + data["resource"]}, call("O23",
        call("O24", definition=ref("definition_revision", data["child"]), holder=role(), amount=role("fee")),
        call("O24", definition=ref("definition_revision", data["child"]), holder=role(), amount=role("fee"))))
    data["root"] = write({"op": "save_definition_revision", "version": 1, "definition": root, "supersedes": None, "policy": "flag"})
    data["lesson"] = write({"op": "record_artifact_observation", "observer_id": data["holder"], "source_kind": "definition_revision", "source_id": data["root"], "learned_at": 5})
    data["observation"] = write({"op": "record_observation", "observer_id": data["holder"], "source_kind": "assertion", "source_id": data["balance"], "about_tick": 0, "learned_at": 5})
elif mode == "private_edit":
    write({"op": "correct_fact", "assertion_id": data["balance"], "value": "2"})
    write({"op": "record_fact", "entry_id": data["resource"], "field": "unit", "value": "Private unit label", "from_tick": 0, "author_only": True})
elif mode == "typed_inputs":
    data["peer"] = entry("Tarin", "person")
    write({"op": "set_discovery", "observer_id": data["holder"], "entry_id": data["peer"], "learned_at": 6})
    data["typed_entry"] = entry("Typed echo", "process")
    typed = definition(data["typed_entry"], {"subject": "character", "values": "many:quantity:mark", "label": "text", "ready": "boolean"}, literal("boolean", value=True))
    typed["outputs"] = {name: role(name) for name in typed["roles"]}
    data["typed_root"] = write({"op": "save_definition_revision", "version": 1, "definition": typed, "supersedes": None, "policy": "flag"})
    write({"op": "record_artifact_observation", "observer_id": data["holder"], "source_kind": "definition_revision", "source_id": data["typed_root"], "learned_at": 5})
elif mode == "stages":
    data["reader_entry"] = entry("Reader", "process")
    reader = definition(data["reader_entry"], {"value": "quantity:mark"}, literal("boolean", value=True))
    reader["outputs"] = {"reading": role("value")}
    data["reader"] = write({"op": "save_definition_revision", "version": 1, "definition": reader, "supersedes": None, "policy": "flag"})
    def stage(amount):
        return {"id": str(uuid4()), "name": "Reading " + amount, "mechanism_revision": data["reader"],
            "entry": literal("boolean", value=True), "inputs": {"value": literal("quantity", decimal=amount, unit="mark")},
            "outputs": [{"name": "reading", "domain": "quantity:mark", "multiplicity": "one"}], "support": [],
            "completion": literal("boolean", value=True), "interrupt_effects": []}
    first, second = stage("3"), stage("4")
    data["staged_entry"] = entry("Joined readings", "process")
    staged = definition(data["staged_entry"], {}, call("O04", {"kind": "stage_milestone", "stage": first["id"], "milestone": "completed"},
        {"kind": "stage_milestone", "stage": second["id"], "milestone": "completed"}))
    staged["stages"] = [first, second]
    staged["outputs"] = {"total": call("O09", {"kind": "stage_output", "stage": first["id"], "port": "reading"}, {"kind": "stage_output", "stage": second["id"], "port": "reading"})}
    data["staged_root"] = write({"op": "save_definition_revision", "version": 1, "definition": staged, "supersedes": None, "policy": "flag"})
    write({"op": "record_artifact_observation", "observer_id": data["holder"], "source_kind": "definition_revision", "source_id": data["staged_root"], "learned_at": 5})
elif mode == "inexact":
    reader = definition(entry("Inexact reader", "process"), {}, literal("boolean", value=True))
    reader["outputs"] = {"reading": call("O12", literal("quantity", decimal="1", unit="mark"), literal("quantity", decimal="3", unit="scalar"))}
    revision = write({"op": "save_definition_revision", "version": 1, "definition": reader, "supersedes": None, "policy": "flag"})
    write({"op": "record_artifact_observation", "observer_id": data["holder"], "source_kind": "definition_revision", "source_id": revision, "learned_at": 5})
    root = definition(entry("Fee with inexact stage", "process"), {"holder": "character"},
        call("O16", payer=role(), resource=ref("resource", data["resource"]), amount=literal("quantity", decimal="4", unit=data["resource"])))
    root["outputs"] = {}
    root["stages"] = [{"id": str(uuid4()), "name": "Inexact reading", "mechanism_revision": revision,
        "entry": literal("boolean", value=True), "inputs": {},
        "outputs": [{"name": "reading", "domain": "quantity:mark", "multiplicity": "one"}],
        "support": [], "completion": literal("boolean", value=True), "interrupt_effects": []}]
    data["inexact"] = write({"op": "save_definition_revision", "version": 1, "definition": root, "supersedes": None, "policy": "flag"})
    write({"op": "record_artifact_observation", "observer_id": data["holder"], "source_kind": "definition_revision", "source_id": data["inexact"], "learned_at": 5})
elif mode != "audit":
    raise ValueError("Unknown fixture operation")
data["canon"] = {"head": WikiWorld.objects.get(pk=data["world"]).edit_counter,
    "receipts": MutationReceipt.objects.filter(world_id=data["world"]).count(),
    "values": list(WikiAssertion.objects.filter(entry__wiki_id=data["world"]).order_by("id").values("id", "value", "author_only"))}
print("CGS_ACTOR_MECHANISMS=" + json.dumps(data, default=str))
