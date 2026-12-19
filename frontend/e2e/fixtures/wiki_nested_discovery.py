"""Bounded synthetic rule scope for disposable native discovery recovery."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from cgs.worlds.services import create_world
from cgs.worlds.wiki_schema import WikiWriteInput
from cgs.worlds.wiki_writes import save_wiki_change


if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("This fixture requires explicit disposable-environment authorization.")
owner = get_user_model().objects.get(username="e2e-owner")
title = "Nested discovery " + str(uuid4())[:8]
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


people, places = [], []
for index in range(18):
    people.append(write({"op": "create_entry", "name": f"Traveler {index}", "kind": "person"}))
    places.append(write({"op": "create_entry", "name": f"Place {index}", "kind": "place"}))
entry = write({"op": "create_entry", "name": "Wide declared rule", "kind": "requirement"})
family = str(uuid4())
const = lambda kind, **values: {"kind": "const", "value": {"kind": kind, **values}}
wide = lambda: {"kind": "call", "operator": "O04", "clause": str(uuid4()), "bindings": {},
    "args": [const("boolean", value=True) for _ in range(499)]}
base = {"entry": entry, "registry": "00000000-0000-4000-8000-000000000019", "source": [],
    "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}
write({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": {
    **base, "family": family, "purpose": "compliance", "result_domain": "compliance",
    "roles": {"subject": "character"}, "expression": wide()}})
write({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": {
    **base, "family": str(uuid4()), "purpose": "discovery", "result_domain": "applicability",
    "roles": {"subject": "character", "site": "place"}, "expression": {"kind": "call", "operator": "O24",
        "clause": str(uuid4()), "args": [wide()], "bindings": {
            "rule_family": const("ref", ref={"id": family, "kind": "rule_family"}),
            "node_kinds": const("collection", members=[{"kind": "text", "value": "occurrence"}]),
            "role_subject": const("text", value="performer"), "role_site": const("text", value="place")}}}})
print("CGS_DISCOVERY_FIXTURE=" + json.dumps({"world": world, "title": title, "people": people, "places": places, "edit": edit}))
