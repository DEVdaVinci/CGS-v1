"""Small public-service fixture for disposable read-only author analysis."""
import json
import os
from uuid import uuid4

from django.contrib.auth import get_user_model
from cgs.worlds import models
from cgs.worlds.services import create_world, digest_json
from cgs.worlds.wiki_schema import WikiWriteInput
from cgs.worlds.wiki_writes import save_wiki_change

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Use only the explicitly authorized disposable W2 environment.")

mode = os.environ.get("CGS_E2E_FIXTURE_MODE", "seed")
if mode != "seed":
    data = json.loads(os.environ["CGS_E2E_FIXTURE_DATA"])
    if mode == "revoke":
        models.WorldAccess.objects.filter(world_id=data["world"], account__username=data["reader"]).update(enabled=False)
        print("CGS_READ_PREVIEW=" + json.dumps({"revoked": True}))
    elif mode == "audit":
        world = data["world"]
        selected = [
            (models.WikiEntry, {"wiki_id": world}),
            (models.WikiAssertion, {"entry__wiki_id": world}),
            (models.WikiRuleRevision, {"family__entry__wiki_id": world}),
            (models.WikiLearnedAbility, {"character__wiki_id": world}),
            (models.WikiGrantEvaluation, {"grant__character__wiki_id": world}),
            (models.WikiPropertyValue, {"subject__wiki_id": world}),
            (models.WikiRuleEvaluation, {"subject__wiki_id": world}),
            (models.WikiResponseEvaluation, {"emission__family__entry__wiki_id": world}),
            (models.MutationReceipt, {"world_id": world}),
        ]
        canonical = {model.__name__: list(model.objects.filter(**filters).order_by("pk").values()) for model, filters in selected}
        canonical["head"] = models.WikiWorld.objects.get(pk=world).edit_counter
        tasks = list(models.WikiRuleWork.objects.filter(wiki_id=world, principal__username=data["reader"])
                     .order_by("pk").values("id", "kind", "state", "original_receipt_id"))
        print("CGS_READ_PREVIEW=" + json.dumps({"digest": digest_json(json.loads(json.dumps(canonical, default=str))), "head": canonical["head"], "tasks": tasks}, default=str))
    else:
        raise ValueError("Unknown fixture operation")
else:
    owner = get_user_model().objects.get(username="e2e-owner")
    title = "Read-only analysis " + str(uuid4())[:8]
    _, created = create_world(owner.pk, uuid4(), title)
    world, edit = created["world"]["id"], 0
    reader = get_user_model().objects.create_user(username="preview-reader-" + str(uuid4())[:8], password=os.environ["CGS_E2E_PASSWORD"])
    models.WorldAccess.objects.create(world_id=world, account=reader, role="editor", capabilities=[], enabled=True)

    def write(command):
        global edit
        form = WikiWriteInput(data={"expected_edit": edit, "command": command})
        form.is_valid(raise_exception=True)
        result = save_wiki_change(world, owner.pk, uuid4(), form.validated_data)
        if "pending" in result:
            raise RuntimeError("Small fixture unexpectedly needs continuation")
        edit = result["edit_counter"]
        return result["record_id"]

    def entry(name, kind):
        return write({"op": "create_entry", "name": name, "kind": kind})

    def const(kind, **value):
        return {"kind": "const", "value": {"kind": kind, **value}}

    def call(operator, *args, **bindings):
        return {"kind": "call", "operator": operator, "clause": str(uuid4()), "args": list(args), "bindings": bindings}

    def ref(identity, kind):
        return const("ref", ref={"id": identity, "kind": kind})

    def declare(identity, purpose, expression, roles=None, **extra):
        return write({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": {
            "family": str(uuid4()), "entry": identity, "purpose": purpose, "result_domain": purpose,
            "roles": roles or {}, "source": [], "registry": "00000000-0000-4000-8000-000000000019",
            "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]}, "expression": expression, **extra}})

    source = entry("Calibration ledger", "source")
    holder = entry("Mira", "person")
    trait = entry("Focus control", "trait")
    write({"op": "record_fact", "entry_id": holder, "field": "actual_rating", "qualifier_id": trait, "value": "5", "from_tick": 0})
    ability = entry("Survey pulse", "ability")
    ward = entry("Ward Step", "ability")
    for identity, level in ((ability, "0"), (ward, "10")):
        declare(identity, "acquisition", call("O03.GE", call("O02", subject={"kind": "role", "name": "holder"},
            field=const("text", value="actual_rating"), qualifier=ref(trait, "trait")), const("quantity", decimal=level, unit="rating_level")), {"holder": "character"}, result_domain="eligibility")
        write({"op": "record_learned_ability", "character_id": holder, "ability_id": identity, "learned_at": 0, "policy": "flag"})
    mechanism = entry("Survey reading", "process")
    declare(mechanism, "mechanism", const("boolean", value=True), format_version=2,
            outputs={"reading": const("quantity", decimal="2", unit="mark")}, result_domain="proposed_effects")
    declare(ability, "use", const("boolean", value=True), {"holder": "character"}, format_version=2,
            outputs={"reading": const("quantity", decimal="3", unit="mark")}, result_domain="proposed_effects")
    load = entry("Bridge limit", "place")
    target = entry("Light cart", "item")
    write({"op": "record_fact", "entry_id": target, "field": "mass_kg", "value": "2", "from_tick": 0})
    declare(load, "feasibility", call("O03.LE", call("O02", subject={"kind": "role", "name": "subject"},
        field=const("text", value="mass_kg")), const("quantity", decimal="10", unit="kg")), {"subject": "item"})
    warmth = entry("Warmth", "property")
    declare(warmth, "property", call("O01", unit=const("text", value=warmth), unit_label=const("text", value="warmth marks"),
        inheritance=const("text", value="none"), kinds=const("collection", members=[{"kind": "text", "value": "item"}])))
    write({"op": "record_property_value", "subject_id": target, "property_id": warmth, "value": {"kind": "quantity", "decimal": "0", "unit": warmth}, "from_tick": 0, "source_id": source})
    stimulus = entry("Thermal", "stimulus")
    declare(stimulus, "stimulus", call("O01", unit=const("text", value=stimulus), unit_label=const("text", value="thermal marks"), allocation=const("text", value="per_contact")))
    response = entry("Warming", "response")
    declare(response, "response", call("O18", const("quantity", decimal="2", unit=warmth), stimulus=ref(stimulus, "stimulus"), output=ref(warmth, "property")), {"receiver": "entity", "delivered": "quantity"})
    declare(ability, "emission", call("O24", stimulus=ref(stimulus, "stimulus"), response=ref(response, "response"), amount=const("quantity", decimal="4", unit=stimulus),
        distribution=const("text", value="contacts"), contacts=const("collection", members=[{"kind": "ref", "ref": {"id": target, "kind": "item"}}]),
        coverage=const("boolean", value=True), stage=ref(str(uuid4()), "stage")))
    print("CGS_READ_PREVIEW=" + json.dumps({"world": world, "title": title, "reader": reader.username, "holder": holder, "ability": ability, "mechanism": mechanism, "load": load, "target": target, "edit": edit}))
