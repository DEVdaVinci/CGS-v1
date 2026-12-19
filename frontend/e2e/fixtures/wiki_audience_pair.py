"""Two retained authored states differing only in a private award and its effects."""
import json
import os
from uuid import uuid4

from django.contrib.auth import get_user_model
from cgs.worlds.models import WikiArtifactObservation, WikiRuleWork, WikiWorld, World
from cgs.worlds.services import create_world
from cgs.worlds.wiki_reads import read_wiki
from cgs.worlds.wiki_schema import WikiWriteInput
from cgs.worlds.wiki_writes import save_wiki_change

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Use only the explicitly authorized disposable W2 environment.")

owner = get_user_model().objects.get(username=os.environ.get("CGS_E2E_USERNAME", "e2e-owner"))
mode = os.environ.get("CGS_E2E_FIXTURE_MODE", "seed")
if mode == "seed":
    title = "Audience pair " + str(uuid4())[:8]
    _, result = create_world(owner.pk, uuid4(), title)
    data = {"world": result["world"]["id"], "title": title}
    edit = 0
else:
    data = json.loads(os.environ["CGS_E2E_FIXTURE_DATA"])
    world = World.objects.get(pk=data["world"], owner=owner)
    if not world.title.startswith("Audience pair "):
        raise RuntimeError("This fixture may only modify its own disposable world.")
    edit = WikiWorld.objects.get(pk=world.pk).edit_counter


def write(command):
    global edit
    form = WikiWriteInput(data={"expected_edit": edit, "command": command})
    form.is_valid(raise_exception=True)
    result = save_wiki_change(data["world"], owner.pk, uuid4(), form.validated_data)
    if "pending" in result:
        raise RuntimeError("Small audience fixture unexpectedly needs continuation")
    edit = result["edit_counter"]
    return result["record_id"]


def entry(name, kind, **fields):
    return write({"op": "create_entry", "name": name, "kind": kind, **fields})


def const(kind, **value):
    return {"kind": "const", "value": {"kind": kind, **value}}


def call(operator, *args, **bindings):
    return {"kind": "call", "operator": operator, "clause": str(uuid4()), "args": list(args), "bindings": bindings}


if mode == "seed":
    data.update(holder=entry("Mira", "person"), peer=entry("Tarin", "person"), ability=entry("Ward Step", "ability"),
                issuer=entry("Quest council", "group"), private=entry("Private award ledger", "source", author_only=True),
                notice=entry("Public quest notice", "source"))
    conditions = []
    for label, threshold in (("Focus control", "5"), ("Ward control", "10")):
        trait = entry(label, "trait")
        fact = write({"op": "record_fact", "entry_id": data["holder"], "field": "actual_rating", "qualifier_id": trait, "value": "5", "from_tick": 0})
        write({"op": "record_observation", "observer_id": data["holder"], "source_kind": "assertion", "source_id": fact, "learned_at": 0})
        conditions.append(call("O03.GE", call("O02", subject={"kind": "role", "name": "holder"}, field=const("text", value="actual_rating"),
            qualifier=const("ref", ref={"id": trait, "kind": "trait"})), const("quantity", decimal=threshold, unit="rating_level")))
    for actor in (data["holder"], data["peer"]):
        write({"op": "set_discovery", "entry_id": data["ability"], "observer_id": actor, "learned_at": 0})
    write({"op": "set_discovery", "entry_id": data["holder"], "observer_id": data["peer"], "learned_at": 0})
    data["definition"] = {"family": str(uuid4()), "entry": data["ability"], "purpose": "acquisition", "roles": {"holder": "character"},
        "registry": "00000000-0000-4000-8000-000000000019", "source": [],
        "effective": {"kind": "constraints", "terms": [{"kind": "lower", "tick": 0, "inclusive": True}]},
        "expression": call("O14", call("O04", *conditions), issuer=const("ref", ref={"id": data["issuer"], "kind": "group"}))}
    data["revision"] = write({"op": "save_definition_revision", "version": 1, "supersedes": None, "policy": "flag", "definition": data["definition"]})
    data["grant"] = write({"op": "record_learned_ability", "character_id": data["holder"], "ability_id": data["ability"], "learned_at": 0, "policy": "flag"})
    data["event"] = write({"op": "record_event", "name": "Practice", "tick": 0, "performer_ids": [data["holder"]]})
    write({"op": "record_event_report", "event_id": data["event"], "observer_id": data["holder"], "title": "Practice report", "learned_at": 0,
           "known_entry_ids": [data["holder"], data["ability"]]})
elif mode == "award":
    data["award"] = write({"op": "record_quest_award", "ability_id": data["ability"], "holder_id": data["holder"],
        "issuer_id": data["issuer"], "source_id": data["private"], "from_tick": 0})
elif mode == "disclose":
    write({"op": "set_discovery", "entry_id": data["notice"], "observer_id": data["holder"], "learned_at": 5})
elif mode == "actor_pending":
    from unittest.mock import patch
    from cgs.worlds.wiki_preview_work import preview_result, start_actor_preview
    lesson = WikiArtifactObservation.objects.get(observer_id=data["holder"], definition_revision_id=data["revision"], author_only=False)
    key = uuid4()
    bindings = {"holder": {"id": data["holder"], "kind": "character"}}
    with patch("cgs.worlds.wiki_preview_work.resume_preview", side_effect=lambda world, principal, work: preview_result(world, principal, work)):
        pending = start_actor_preview(data["world"], owner.pk, {"kind": "actor_preview", "version": 2,
            "actor": data["holder"], "definition_observation": str(lesson.pk), "learned_by": 5, "tick": 0, "bindings": bindings}, key)
    data["actor_pending"] = {"selected": str(lesson.pk), "tick": "0", "learnedBy": "5",
        "bindings": {"holder": data["holder"]}, "key": str(key), "work": pending}
elif mode == "artifact_pages":
    lesson = WikiArtifactObservation.objects.get(observer_id=data["holder"], quest_award_id=data["award"], author_only=False)
    WikiArtifactObservation.objects.bulk_create([WikiArtifactObservation(observer_id=lesson.observer_id,
        quest_award_id=lesson.quest_award_id, format_version=lesson.format_version, snapshot=lesson.snapshot,
        public_refs=lesson.public_refs, source_edit=lesson.source_edit, learned_at=6,
        learning_note="Private paging lesson" if private else "Disclosed paging lesson", author_only=private)
        for private, count in ((True, 105), (False, 102)) for _ in range(count)])
elif mode != "audit":
    raise ValueError("Unknown audience fixture operation")

article = read_wiki(data["world"], owner.pk, 0, entry_id=data["holder"])["article"]
data.update(edit=edit, evaluations=article["learned_abilities"][0]["evaluations"],
            work_ids=[str(identity) for identity in WikiRuleWork.objects.filter(wiki_id=data["world"]).values_list("pk", flat=True)])
print("CGS_AUDIENCE_PAIR=" + json.dumps(data, default=str))
