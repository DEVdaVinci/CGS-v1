"""A bounded synthetic response library for disposable native save recovery."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from cgs.worlds.models import WikiEntry, WikiPropertyValue
from cgs.worlds.services import create_world
from cgs.worlds.wiki_schema import WikiWriteInput
from cgs.worlds.wiki_writes import save_wiki_change


if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("This fixture requires explicit disposable-environment authorization.")
owner = get_user_model().objects.get(username="e2e-owner")
title = "Nested response " + str(uuid4())[:8]
_, created = create_world(owner.pk, uuid4(), title)
world, edit = created["world"]["id"], 0


def write(command):
    global edit
    form = WikiWriteInput(data={"expected_edit": edit, "command": command})
    form.is_valid(raise_exception=True)
    result = save_wiki_change(world, owner.pk, uuid4(), form.validated_data)
    if "pending" in result:
        raise RuntimeError("Fixture setup unexpectedly required continuation: " + str(result))
    edit = result["edit_counter"]
    return result["record_id"]


const = lambda kind, **values: {"kind": "const", "value": {"kind": kind, **values}}
ref = lambda identity, kind: const("ref", ref={"id": identity, "kind": kind})


def declare(entry, purpose, expression, roles=None):
    return write({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": {
        "entry": entry, "family": str(uuid4()), "purpose": purpose, "result_domain": purpose, "roles": roles or {},
        "source": [], "registry": "00000000-0000-4000-8000-000000000019", "expression": expression,
        "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}})


source = write({"op": "create_entry", "name": "Imported property ledger", "kind": "source"})
subjects = WikiEntry.objects.bulk_create([WikiEntry(wiki_id=world, name=f"Receiver {index}", kind="item") for index in range(128)])
properties = []
for label in ("First counter", "Second counter"):
    identity = write({"op": "create_entry", "name": label, "kind": "property"})
    revision = declare(identity, "property", {"kind": "call", "operator": "O01", "clause": str(uuid4()), "args": [], "bindings": {
        "unit": const("text", value=identity), "unit_label": const("text", value="counter marks"),
        "inheritance": const("text", value="none"), "kinds": const("collection", members=[{"kind": "text", "value": "item"}])}})
    properties.append((identity, revision))
stimulus = write({"op": "create_entry", "name": "Declared signal", "kind": "stimulus"})
declare(stimulus, "stimulus", {"kind": "call", "operator": "O01", "clause": str(uuid4()), "args": [], "bindings": {
    "unit": const("text", value=stimulus), "unit_label": const("text", value="signal marks"), "allocation": const("text", value="per_contact")}})
responses = []
for index, (output, _) in enumerate(properties):
    identity = write({"op": "create_entry", "name": f"Wide response {index + 1}", "kind": "response"})
    nodes = [const("quantity", decimal="0", unit=output) for _ in range(256)]
    while len(nodes) > 1:
        nodes = [{"kind": "call", "operator": "O09", "clause": str(uuid4()), "args": nodes[offset:offset + 2], "bindings": {}}
            for offset in range(0, len(nodes), 2)]
    declare(identity, "response", {"kind": "call", "operator": "O18", "clause": str(uuid4()), "args": nodes,
        "bindings": {"stimulus": ref(stimulus, "stimulus"), "output": ref(output, "property")}}, {"receiver": "entity", "delivered": "quantity"})
    responses.append(identity)
ability = write({"op": "create_entry", "name": "Checkpointed signal", "kind": "ability"})
emission = declare(ability, "emission", {"kind": "call", "operator": "O24", "clause": str(uuid4()), "args": [], "bindings": {
    "stimulus": ref(stimulus, "stimulus"), "response": ref(responses[0], "response"),
    "amount": const("quantity", decimal="4", unit=stimulus), "distribution": const("text", value="contacts"),
    "contacts": const("collection", members=[{"kind": "ref", "ref": {"id": str(subject.pk), "kind": "item"}} for subject in subjects]),
    "coverage": const("boolean", value=True), "stage": ref(str(uuid4()), "stage")}})
WikiPropertyValue.objects.bulk_create([WikiPropertyValue(subject=subject, property_id=identity, definition_revision_id=revision,
    source_edit=edit, value={"kind": "quantity", "decimal": "0", "unit": identity}, from_tick=0, source_id=source)
    for subject in subjects for identity, revision in properties])
print("CGS_RESPONSE_FIXTURE=" + json.dumps({"world": world, "title": title, "ability": ability, "emission": emission,
    "receiver": str(subjects[0].pk), "properties": [identity for identity, _ in properties], "edit": edit}))
