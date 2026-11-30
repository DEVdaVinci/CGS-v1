"""Create one disposable imported-history world for the native W2 browser case."""
import json
import os
from uuid import uuid4
from django.contrib.auth import get_user_model
from cgs.worlds.models import WikiAssertion, WikiRetentionEvaluation
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_rule_eligibility import ward_step_expression
from cgs.worlds.wiki_schema import WikiWriteInput
from cgs.worlds.wiki_writes import save_wiki_change


if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("This fixture requires explicit disposable-environment authorization.")
owner = get_user_model().objects.get(username="e2e-owner")
title = "Nested retention " + str(uuid4())[:8]
_, created = create_world(owner.pk, uuid4(), title)
world = created["world"]["id"]
edit = 0


def write(command):
    global edit
    form = WikiWriteInput(data={"expected_edit": edit, "command": command})
    form.is_valid(raise_exception=True)
    result = save_wiki_change(world, owner.pk, uuid4(), form.validated_data)
    if "pending" in result:
        raise RuntimeError("Fixture setup unexpectedly required validation: " + str(result))
    edit = result["edit_counter"]
    return result["record_id"]


holder = write({"op": "create_entry", "name": "Mira", "kind": "person"})
ability = write({"op": "create_entry", "name": "Ward Step", "kind": "ability"})
a = write({"op": "create_entry", "name": "Focus control", "kind": "trait"})
b = write({"op": "create_entry", "name": "Ward control", "kind": "trait"})
extra = write({"op": "create_entry", "name": "Dated class membership", "kind": "class"})
write({"op": "record_fact", "entry_id": holder, "field": "actual_rating", "qualifier_id": a, "value": "5", "from_tick": 0})
rating = write({"op": "record_fact", "entry_id": holder, "field": "actual_rating", "qualifier_id": b, "value": "10", "from_tick": 0})
for purpose in ("acquisition", "retention"):
    write({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "strict", "definition": {
        "family": str(uuid4()), "entry": ability, "purpose": purpose, "result_domain": "eligibility", "roles": {"holder": "character"},
        "source": [], "registry": "00000000-0000-4000-8000-000000000019", "expression": ward_step_expression(a, b),
        "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}}})
grant = write({"op": "record_learned_ability", "character_id": holder, "ability_id": ability, "learned_at": 0})
original = str(WikiRetentionEvaluation.objects.get(grant_id=grant).pk)
WikiAssertion.objects.bulk_create([WikiAssertion(entry_id=holder, field="extra_class", value=extra,
    from_tick=tick, until_tick=tick + 1, source="Imported dated class membership") for tick in range(1, 301)])
write({"op": "rebuild_analysis_indexes"})
write({"op": "set_rule_policy", "policy": "strict"})
print("CGS_NESTED_FIXTURE=" + json.dumps({"world": world, "title": title, "holder": holder, "ability": ability,
    "grant": grant, "rating": rating, "original_retention": original, "edit": edit}))
