"""Reviewed, same-world import of a supported legacy scenario subset into draft records."""
from collections import defaultdict
from uuid import UUID, uuid5

from django.db import transaction

from cgs.api import CgsError, resource_unavailable
from cgs.worlds.models import DraftRevision, WorldDraft
from cgs.worlds.services import digest_json
from .access import authority, workspace_for
from .contracts import ContractError, validate_content, validate_graph
from .models import AuthoringRecord, AuthoringReceipt, AuthoringRevision
from .services import check_receipt, conflict, invalid


ENTITY_FIELDS = {
    "place": {"parent_place_id", "bounds"},
    "item": {"description", "action_rule_ids"},
    "role": {"description", "authority"},
}
COMMON_FIELDS = {"id", "kind", "name", "visibility"}
LINK_FIELDS = {"id", "kind", "from_id", "to_id", "visibility"}
LINK_KINDS = {"affiliation", "located_in", "owns", "carries", "requires"}
LINK_LABELS = {"affiliation": "affiliation with", "located_in": "located in", "owns": "owns", "carries": "carries", "requires": "requires"}
SOURCE_COLLECTIONS = {"entities", "links", "facts", "rules", "layout", "start", "schema_version"}


def valid_identifier(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def issue(pointer, code, message, *, blocking=False):
    return {"pointer": pointer, "code": code, "message": message, "blocking": blocking}


def unknown_time():
    return {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None}


def content(title, description, *, links=(), attributes=()):
    return {"title": title, "description": description, "commitment": "asserted", "holder": "",
        "basis": "expressed", "confidence": "strong", "qualifiers": [], "classifications": [],
        "attributes": list(attributes), "time": unknown_time(), "links": list(links), "alternatives": [], "reason": ""}


def target_id(workspace, draft, collection, identifier):
    return str(uuid5(workspace.pk, f"legacy:{draft.pk}:{collection}:{identifier}"))


def origin(source, collection, identifier, visibility):
    return {"relation": "legacy_draft_import", "world_id": source["world_id"], "draft_id": source["draft_id"],
        "revision": source["revision"], "digest": source["digest"], "collection": collection,
        "record_id": identifier, "pointer": f"/{collection}/{identifier}", "visibility": visibility}


def _source(workspace):
    if workspace.world_id is None:
        raise invalid("Assign the authoring project to its original world before importing a legacy scenario.")
    draft = WorldDraft.objects.filter(world_id=workspace.world_id).first()
    if not draft:
        raise resource_unavailable()
    snapshot = DraftRevision.objects.filter(world_id=workspace.world_id, draft=draft, revision=draft.head_revision).first()
    if not snapshot or digest_json(snapshot.document) != snapshot.digest:
        raise conflict("The original scenario revision is unavailable or its contents changed.")
    return draft, snapshot, {"world_id": str(workspace.world_id), "draft_id": str(draft.pk),
                             "revision": snapshot.revision, "digest": snapshot.digest}


def _plan(workspace):
    draft, snapshot, source = _source(workspace)
    document = snapshot.document
    issues = []
    groups = []
    if (not isinstance(document, dict) or type(document.get("schema_version")) is not int or document["schema_version"] != 1 or
            not SOURCE_COLLECTIONS <= document.keys() or
            not isinstance(document.get("entities"), dict) or not isinstance(document.get("links"), dict) or
            len(document["entities"]) > 200 or len(document["links"]) > 500):
        issues.append(issue("/", "LEGACY_SCHEMA_UNSUPPORTED", "Review the original scenario structure before importing it.", blocking=True))
    else:
        groups, issues = _groups(workspace, draft, source, document)
    plan = {"workspace_id": str(workspace.pk), "workspace_revision": workspace.revision, "source": source,
            "authority": authority(workspace.owner_id, workspace.world_id, capability={"read_source"}),
            "groups": groups, "issues": issues}
    return {**plan, "digest": digest_json(plan)}


def _groups(workspace, draft, source, document):
    entities, links = document["entities"], document["links"]
    issues = []
    related_issues = defaultdict(list)
    adjacency = {identifier: set() for identifier in entities}
    mapped = {}
    relationship_items = defaultdict(list)

    def record_issue(pointer, code, message, *, blocking=False, related=()):
        entry = issue(pointer, code, message, blocking=blocking)
        issues.append(entry)
        for identifier in related:
            if identifier in adjacency:
                related_issues[identifier].append(entry)

    def connect(first, second):
        if first in adjacency and second in adjacency:
            adjacency[first].add(second)
            adjacency[second].add(first)

    for identifier, entity in sorted(entities.items()):
        pointer = f"/entities/{identifier}"
        if not isinstance(entity, dict) or not valid_identifier(identifier) or entity.get("id") != identifier:
            record_issue(pointer, "LEGACY_INVALID_IDENTITY", "The original entity identity is invalid.", blocking=True, related=[identifier])
            continue
        kind = entity.get("kind")
        if not isinstance(kind, str) or kind not in ENTITY_FIELDS:
            record_issue(pointer + "/kind", "LEGACY_KIND_UNMAPPED", "This scenario entity kind has no verified authoring mapping.",
                         blocking=True, related=[identifier])
            continue
        if entity.get("visibility") != "public":
            record_issue(pointer + "/visibility", "LEGACY_VISIBILITY_UNMAPPED", "Restricted or unspecified source visibility needs separate review.",
                         blocking=True, related=[identifier])
            continue
        unknown = set(entity) - COMMON_FIELDS - ENTITY_FIELDS[kind]
        if unknown:
            for field in sorted(unknown):
                record_issue(f"{pointer}/{field}", "LEGACY_FIELD_UNKNOWN", "This field's meaning is unverified and stays in the original scenario.",
                             blocking=True, related=[identifier])
            continue
        title = entity.get("name")
        description = entity.get("description", title)
        if not (isinstance(title, str) and title.strip() and len(title) <= 100 and
                isinstance(description, str) and description.strip() and len(description) <= 500):
            record_issue(pointer, "LEGACY_INCOMPLETE_ENTITY", "The source name or description is missing or invalid.",
                         blocking=True, related=[identifier])
            continue
        for field in sorted(ENTITY_FIELDS[kind] - {"description", "parent_place_id"}):
            if entity.get(field) not in (None, [], {}):
                record_issue(f"{pointer}/{field}", "LEGACY_FIELD_RETAINED", "This scenario field remains in the original; no authoring value is inferred.",
                             related=[identifier])
        mapped[identifier] = {"id": target_id(workspace, draft, "entities", identifier), "kind": kind,
            "payload": content(title, description), "legacy_origin": origin(source, "entities", identifier, "public")}

    for identifier, entity in sorted(entities.items()):
        if not isinstance(entity, dict) or entity.get("parent_place_id") is None:
            continue
        parent = entity["parent_place_id"]
        pointer = f"/entities/{identifier}/parent_place_id"
        if not valid_identifier(parent):
            record_issue(pointer, "LEGACY_DANGLING_REFERENCE", "The parent place reference is invalid.", blocking=True, related=[identifier])
            continue
        connect(identifier, parent)
        if identifier not in mapped or parent not in mapped or mapped[identifier]["kind"] != "place" or mapped[parent]["kind"] != "place":
            record_issue(pointer, "LEGACY_DANGLING_REFERENCE", "The parent place has no supported destination in this group.",
                         blocking=True, related=[identifier, parent])
            continue
        mapped[identifier]["payload"]["links"].append({"relation": "part_of", "target": mapped[parent]["id"],
            "role": "parent place", "qualifier": "Legacy scenario parent_place_id."})

    for identifier, link in sorted(links.items()):
        pointer = f"/links/{identifier}"
        ends = tuple(link.get(field) for field in ("from_id", "to_id")) if isinstance(link, dict) else ()
        present = [value for value in ends if isinstance(value, str) and value in entities]
        if len(present) == 2:
            connect(*present)
        if (not isinstance(link, dict) or set(link) != LINK_FIELDS or not valid_identifier(identifier) or
                link.get("id") != identifier or not isinstance(link.get("kind"), str) or link["kind"] not in LINK_KINDS):
            record_issue(pointer, "LEGACY_LINK_UNMAPPED", "The original link has an unverified type or identity.", blocking=True, related=present)
            continue
        if link["visibility"] != "public":
            record_issue(pointer + "/visibility", "LEGACY_VISIBILITY_UNMAPPED", "Restricted source relationship visibility needs separate review.",
                         blocking=True, related=present)
            continue
        if (not all(valid_identifier(endpoint) and endpoint in mapped for endpoint in ends) or ends[0] == ends[1] or
                (link["kind"] == "located_in" and mapped[ends[1]]["kind"] != "place")):
            record_issue(pointer, "LEGACY_DANGLING_REFERENCE", "The original link needs two compatible, supported entities.",
                         blocking=True, related=present)
            continue
        first, second = (mapped[endpoint] for endpoint in ends)
        relation = link["kind"]
        name = f"{first['payload']['title']} {LINK_LABELS[relation]} {second['payload']['title']}"
        attribute = {"field": "legacy_link_kind", "value_kind": "text", "value": relation, "unit": "",
                     "polarity": "affirmed", "commitment": "asserted", "holder": "", "qualifier": "Original scenario link predicate.",
                     "time": unknown_time()}
        relationship_items[ends[0]].append({"id": target_id(workspace, draft, "links", identifier), "kind": "relationship",
            "payload": content(name[:150], name, attributes=[attribute], links=[
                {"relation": "subject", "target": first["id"], "role": "legacy from_id", "qualifier": relation},
                {"relation": "place" if relation == "located_in" else "object", "target": second["id"],
                 "role": "legacy to_id", "qualifier": relation}]), "legacy_origin": origin(source, "links", identifier, "public")})

    for collection in ("facts", "rules"):
        values = document.get(collection)
        if isinstance(values, dict):
            for identifier in sorted(values):
                record_issue(f"/{collection}/{identifier}", "LEGACY_COLLECTION_RETAINED", "This source record stays in the original scenario.")
        elif values is not None:
            record_issue(f"/{collection}", "LEGACY_COLLECTION_RETAINED", "This collection is not mapped by this import.")
    for field in sorted(set(document) - {"entities", "links", "facts", "rules", "schema_version"}):
        if document[field] is not None or field not in SOURCE_COLLECTIONS:
            record_issue(f"/{field}", "LEGACY_FIELD_RETAINED", "This original scenario value stays in the legacy draft.")

    existing = {str(record.pk): record for record in workspace.records.all()}
    known = {key: (record.kind, record.payload) for key, record in existing.items() if record.active}
    groups = []
    remaining = set(adjacency)
    while remaining:
        first = min(remaining)
        component, pending = set(), [first]
        while pending:
            identifier = pending.pop()
            if identifier in component:
                continue
            component.add(identifier)
            pending.extend(adjacency[identifier] - component)
        remaining.difference_update(component)
        component_ids = sorted(component)
        items = [mapped[identifier] for identifier in component_ids if identifier in mapped]
        items.extend(item for identifier in component_ids for item in relationship_items[identifier])
        local_issues = list({digest_json(entry): entry for identifier in component_ids for entry in related_issues[identifier]}.values())
        eligible = bool(items) and not any(entry["blocking"] for entry in local_issues)
        for item in items:
            current = existing.get(item["id"])
            item["status"] = "new"
            if current:
                expected = item["legacy_origin"]
                if (current.active and current.kind == item["kind"] and any(isinstance(anchor, dict) and all(anchor.get(key) == value for key, value in expected.items())
                        for anchor in current.evidence)):
                    item.update(status="already_imported", current_revision=current.revision, current_payload=current.payload)
                else:
                    entry = issue(expected["pointer"], "LEGACY_EXISTING_IDENTITY_REVIEW", "An earlier or changed import uses this identity. Review it without replacing the saved record.", blocking=True)
                    issues.append(entry); local_issues.append(entry)
                    eligible = False
        if eligible:
            try:
                for item in items:
                    validate_content(item["payload"])
                validate_graph({**known, **{item["id"]: (item["kind"], item["payload"]) for item in items if item["status"] == "new"}})
            except ContractError:
                entry = issue(f"/entities/{first}", "LEGACY_INVALID_DRAFT_GRAPH", "The mapped group would create incompatible authoring links.", blocking=True)
                issues.append(entry); local_issues.append(entry)
                eligible = False
        groups.append({"id": str(uuid5(workspace.pk, f"legacy-group:{draft.pk}:" + "|".join(component_ids))),
                       "eligible": eligible, "items": items, "issues": local_issues})
    return groups, issues


def preview_legacy_import(owner, workspace_id):
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability={"read_source"}, lock=True)
        return _plan(workspace)


def confirm_legacy_import(owner, workspace_id, key, data):
    groups = data.get("groups")
    if (data.get("operation") != "confirm" or not isinstance(groups, list) or not groups or len(groups) > 200 or
            any(not valid_identifier(group) for group in groups) or len(set(groups)) != len(groups)):
        raise invalid("Select complete legacy import groups.")
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability={"read_source"}, lock=True)
        old, digest = check_receipt(workspace, key, "legacy_import", data)
        if old:
            return old.result
        current = _plan(workspace)
        if current["digest"] != data.get("reviewed_digest"):
            raise conflict("The scenario or authoring draft changed. Review the current import again.")
        selected = [group for group in current["groups"] if group["id"] in groups]
        if len(selected) != len(groups) or any(not group["eligible"] for group in selected):
            raise CgsError(422, "LEGACY_IMPORT_HELD", "A selected legacy group has unresolved fields, visibility or references.")
        items = [item for group in selected for item in group["items"]]
        new = [item for item in items if item["status"] == "new"]
        prospective = {str(record.pk): (record.kind, record.payload) for record in workspace.records.filter(active=True)}
        prospective.update({item["id"]: (item["kind"], item["payload"]) for item in new})
        try:
            validate_graph(prospective)
        except ContractError as error:
            raise CgsError(422, "INVALID_DRAFT_GRAPH", "The selected legacy groups have incompatible links.") from error
        if new:
            workspace.revision += 1
            workspace.save(update_fields=["revision"])
        receipt = AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="legacy_import", digest=digest, result={})
        effects = []
        for item in items:
            if item["status"] == "already_imported":
                effects.append({"id": item["id"], "revision": item["current_revision"], "status": "already_imported"})
                continue
            evidence = [{**item["legacy_origin"], "author_id": str(owner.pk)}]
            record = AuthoringRecord.objects.create(id=item["id"], workspace=workspace, kind=item["kind"], revision=1,
                                                    payload=item["payload"], evidence=evidence)
            AuthoringRevision.objects.create(record=record, revision=1, workspace_revision=workspace.revision,
                payload=record.payload, evidence=evidence, receipt=receipt)
            effects.append({"id": str(record.pk), "revision": 1, "status": "created"})
        result = {"receipt_id": str(receipt.pk), "workspace_revision": workspace.revision, "effects": effects}
        receipt.result = result
        receipt.save(update_fields=["result"])
        return result
