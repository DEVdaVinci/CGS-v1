"""Extend the guarded disposable audience fixture with an independently taught use."""
from cgs.worlds.models import MutationReceipt, WikiAssertion

activation_mode = os.environ["CGS_ACTIVATION_MODE"]
if activation_mode == "seed":
    data["resource"] = entry("Focus", "resource")
    data["balance"] = write({"op": "record_fact", "entry_id": data["holder"], "field": "resource_amount",
        "qualifier_id": data["resource"], "value": "12", "from_tick": 0})
    write({"op": "record_observation", "observer_id": data["holder"], "source_kind": "assertion",
        "source_id": data["balance"], "about_tick": 0, "learned_at": 5})
    definition = {"family": str(uuid4()), "entry": data["ability"], "purpose": "use", "result_domain": "proposed_effects",
        "roles": {"holder": "character"}, "source": [], "registry": "00000000-0000-4000-8000-000000000019",
        "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
        "expression": call("O16", resource=const("ref", ref={"id": data["resource"], "kind": "resource"}),
            amount=const("quantity", decimal="4", unit=data["resource"]))}
    data["use"] = write({"op": "save_definition_revision", "version": 1, "definition": definition, "supersedes": None, "policy": "flag"})
    data["use_lesson"] = write({"op": "record_artifact_observation", "observer_id": data["holder"],
        "source_kind": "definition_revision", "source_id": data["use"], "learned_at": 5})
elif activation_mode == "private_balance":
    write({"op": "correct_fact", "assertion_id": data["balance"], "value": "2"})
elif activation_mode == "composed":
    data["child_entry"] = entry("Fee", "process")
    remaining = call("O02", subject={"kind": "role", "name": "holder"}, field=const("text", value="resource_amount"),
        qualifier=const("ref", ref={"id": data["resource"], "kind": "resource"}))
    child = {"format_version": 2, "family": str(uuid4()), "entry": data["child_entry"], "purpose": "mechanism",
        "result_domain": "proposed_effects", "roles": {"holder": "character", "amount": "quantity:" + data["resource"]},
        "source": [], "registry": "00000000-0000-4000-8000-000000000019",
        "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
        "expression": call("O16", payer={"kind": "role", "name": "holder"}, resource=const("ref", ref={"id": data["resource"], "kind": "resource"}),
            amount={"kind": "role", "name": "amount"}), "outputs": {"remaining": remaining}}
    data["child"] = write({"op": "save_definition_revision", "version": 1, "definition": child, "supersedes": None, "policy": "flag"})
    root = {**child, "family": str(uuid4()), "entry": data["ability"], "purpose": "use",
        "roles": {"holder": "character", "fee": "quantity:" + data["resource"]},
        "expression": call("O24", definition=const("ref", ref={"id": data["child"], "kind": "definition_revision"}),
            holder={"kind": "role", "name": "holder"}, amount={"kind": "role", "name": "fee"})}
    data["composed_use"] = write({"op": "save_definition_revision", "version": 1, "definition": root, "supersedes": None, "policy": "flag"})
    data["composed_lesson"] = write({"op": "record_artifact_observation", "observer_id": data["holder"],
        "source_kind": "definition_revision", "source_id": data["composed_use"], "learned_at": 6})
elif activation_mode not in ("award", "audit"):
    raise ValueError("Unknown activation fixture operation")

data["canon"] = {"head": WikiWorld.objects.get(pk=data["world"]).edit_counter,
    "receipts": MutationReceipt.objects.filter(world_id=data["world"]).count(),
    "values": list(WikiAssertion.objects.filter(entry__wiki_id=data["world"]).order_by("pk").values("id", "value"))}
print("CGS_ACTOR_ACTIVATION=" + json.dumps(data, default=str))
