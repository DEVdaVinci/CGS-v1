"""Captured property sources evaluated within the caller's shared history."""

from copy import deepcopy
import json

from cgs.api import resource_unavailable

from .models import WikiEntry
from .wiki_property_policies import MAX_SOURCE_NODES, apply_property_modifiers, property_policy, resolve_property_sources
from .wiki_responses import property_read
from .wiki_schema import FIELDS
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_collections import collection_plan_input, prepare_collection_plan_input
from .wiki_temporal_frames import _evidence_refs
from .wiki_temporal_inventory import prepare_captured_temporal_slot, read_author_inherited_temporal_slot
from .wiki_temporal_reads import capture_author_temporal_collection
from .wiki_work_budget import charge_nodes, retain_output


PROFILE = "cgs.captured-property-sources.v1"
SUPPORT_PROFILE = "cgs.captured-property-sources.v2"


def support_conditions(subject, support):
    if support.get("item"):
        yield support["item"], support["relationship"], subject
    if support.get("status"):
        yield support.get("item", subject), "assigned_status", support["status"]


def capture_property_sources(wiki, account_id, subject, declaration, tick, visible):
    policy = property_policy(declaration.definition)
    entries, pending, conditions = {}, [subject], {}
    property_id = declaration.family.entry_id
    while pending:
        charge_nodes()
        entry = pending.pop()
        identity = str(entry.pk)
        if identity in entries:
            continue
        if len(entries) >= MAX_SOURCE_NODES:
            raise TemporalProfileExceeded("captured property source entries")
        direct = property_read(wiki.pk, entry, property_id, tick)
        links = {}
        entries[identity] = {"direct": direct, "links": links}
        if policy.modifiers == "ordered_v1":
            from .wiki_property_modifiers import active_property_modifiers
            entries[identity]["modifiers"] = active_property_modifiers(entry, property_id, tick)
            for row in entries[identity]["modifiers"]:
                for owner, field, unused in support_conditions(identity, row.get("support", {})):
                    key = owner + ":" + field
                    if key not in conditions:
                        charge_nodes()
                        raw = capture_author_temporal_collection(wiki.pk, account_id, owner, field,
                            tick=tick, source_edit=wiki.edit_counter)
                        conditions[key] = collection_plan_input(raw, entry.kind if owner == identity else "item")
        if direct["state"] != "missing":
            continue
        parents = set()
        for field in policy.parent_fields:
            descriptor = FIELDS[field]
            if entry.kind not in descriptor.kinds:
                continue
            query = {"tick": tick, "source_edit": wiki.edit_counter}
            if descriptor.many:
                raw = capture_author_temporal_collection(wiki.pk, account_id, identity, field, **query)
                capture = collection_plan_input(raw, entry.kind)
            else:
                _, capture = read_author_inherited_temporal_slot(wiki.pk, account_id, identity, field, **query)
            links[field] = capture
            parents.update(row["value"] for raw in capture["captures"] for row in raw["declarations"]
                if row["entry_id"] == identity and row["field"] == field)
        if len(parents | set(entries)) > MAX_SOURCE_NODES:
            raise TemporalProfileExceeded("captured property source entries")
        uncaptured = parents - set(entries)
        found = list(WikiEntry.objects.filter(wiki=wiki, pk__in=uncaptured).order_by("-pk"))
        if {str(row.pk) for row in found} != uncaptured:
            raise resource_unavailable()
        pending.extend(found)
    packet = {"profile": PROFILE, "subject": str(subject.pk), "property": str(property_id), "tick": tick,
        "world": str(wiki.pk), "source_edit": visible, "definition": deepcopy(declaration.definition),
        "entries": entries}
    if conditions:
        packet.update(profile=SUPPORT_PROFILE, conditions=conditions)
    retain_output(packet)
    return packet


def prepare_property_sources(packet, *, world, source_edit, tick):
    if (packet["profile"] not in (PROFILE, SUPPORT_PROFILE)
            or (packet["world"], packet["source_edit"], packet["tick"]) != (world, source_edit, tick)):
        raise ValueError("Property sources must share the response source and position.")
    policy = property_policy(packet["definition"])
    entries = packet["entries"]
    if len(entries) > MAX_SOURCE_NODES:
        raise TemporalProfileExceeded("captured property source entries")
    graphs, readers, condition_readers = [], {}, {}
    required = {owner + ":" + field for identity, node in entries.items() for row in node.get("modifiers", [])
        for owner, field, unused in support_conditions(identity, row.get("support", {}))}
    if bool(required) != (packet["profile"] == SUPPORT_PROFILE) or set(packet.get("conditions", {})) != required:
        raise ValueError("Retain every declared condition and its captured history.")
    for key, capture in packet.get("conditions", {}).items():
        slot = capture["slot"]
        if (key != slot["entry_id"] + ":" + slot["field"] or
                (capture["world"], capture["source_edit"], capture["query"]) != (world, source_edit, {"kind": "tick", "tick": tick})):
            raise ValueError("Support must share the property observation frame.")
        graph, read = prepare_collection_plan_input(capture)
        graphs.append(graph)
        condition_readers[key] = read, capture
    for identity, node in entries.items():
        for field, capture in node["links"].items():
            charge_nodes()
            if (field not in policy.parent_fields or capture["slot"]["field"] != field
                    or capture["slot"]["entry_id"] != identity
                    or (capture["world"], capture["source_edit"], capture["query"]) != (
                        world, source_edit, {"kind": "tick", "tick": tick})):
                raise ValueError("Retain the exact selected property relationship capture.")
            many = capture["field_catalog"][field]["many"]
            graph, read = (prepare_collection_plan_input(capture) if many else prepare_captured_temporal_slot(capture))
            graphs.append(graph)
            readers[identity, field] = many, read, capture

    def resolve(region):
        refs = {}

        def parents(identity, fields):
            selected = set()
            state = "value"
            evidence = []
            for field in fields:
                if (identity, field) not in readers:
                    continue
                many, read, capture = readers[identity, field]
                value = read(region)
                evidence.extend(value.evidence)
                refs.update((item["id"], item) for item in _evidence_refs(capture, value.evidence))
                if value.state == "absent":
                    continue
                if value.state != "value":
                    state = "undetermined"
                    continue
                payload = json.loads(value.value_json)
                if many:
                    if payload["coverage"] != "complete" or payload["unresolved_members"]:
                        state = "undetermined"
                    selected.update(row["value"] for row in payload["members"])
                else:
                    selected.add(payload["value"])
            return {"state": state, "parents": sorted(selected), "evidence": sorted(set(evidence))}

        def direct(identity):
            return entries[identity]["direct"]

        def finalize(identity, baseline):
            modifiers = deepcopy(entries[identity]["modifiers"])
            for row in modifiers:
                if "support" not in row:
                    continue
                checks = []
                for owner, field, target in support_conditions(identity, row["support"]):
                    read, capture = condition_readers[owner + ":" + field]
                    value = read(region)
                    refs.update((item["id"], item) for item in _evidence_refs(capture, value.evidence))
                    payload = json.loads(value.value_json)
                    state = "unknown"
                    if any(item["value"] == target for item in payload["members"]):
                        state = "active"
                    elif payload["coverage"] == "complete" and not any(
                            item["value"] == target for item in payload["unresolved_members"]):
                        state = "inactive"
                    checks.append({"subject": owner, "field": field, "target": target, "state": state,
                        "evidence": sorted(value.evidence)})
                states = {check["state"] for check in checks}
                row.update(conditions=checks, support_state="inactive" if "inactive" in states else
                    "unknown" if "unknown" in states else "active")
            return apply_property_modifiers(baseline, modifiers)

        result, sources = resolve_property_sources(packet["subject"], policy, direct, parents,
            finalize=finalize if policy.modifiers == "ordered_v1" else None)
        reading = deepcopy(direct(packet["subject"]))
        reading.update(state=result["state"], value=result["value"],
            evidence=[item for item in result["evidence"] if isinstance(item, dict)],
            property_sources=list(sources.values()), relationship_evidence=list(refs.values()),
            property_source_fields={identity: sorted(entries[identity]["links"]) for identity in sources})
        if policy.modifiers == "ordered_v1":
            reading["modifier_evidence"] = [row for source in sources.values() for row in source["effective"]["modifiers"]]
        if "code" in result:
            reading["property_issue"] = result["code"]
        return reading

    return graphs, resolve
