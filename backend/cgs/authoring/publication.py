"""Separate explicit publication into the existing Wiki command writer."""
from uuid import uuid5

from django.db import transaction

from cgs.api import CgsError
from cgs.worlds.models import MutationReceipt, WikiEntry, WikiEvent
from cgs.worlds.services import digest_json
from cgs.worlds.wiki_candidate_ids import candidate_ids
from cgs.worlds.wiki_pending_saves import NeedsValidation
from cgs.worlds.wiki_schema import EVENT_LINKS, WikiWriteInput
from cgs.worlds.wiki_work_budget import WorkBudget, WorkBudgetExceeded, profile, work_budget
from cgs.worlds.wiki_writes import _save_immediate
from .access import authority, workspace_for, wiki_revision
from .models import AuthoringReceipt
from .services import check_receipt, conflict, invalid, uuid_value


ENTRY_KINDS = set(WikiEntry.Kind.values) - {"health_case", "relation", "map", "source"}
EVENT_ROLES = {"participant": "participant_ids", "performer": "performer_ids", "place": "place_ids",
               "object": "target_ids"}
ROLE_FIELDS = {field: role for field, role, _ in EVENT_LINKS}
DATE_FIELDS = ("tick", "date_precision", "start_tick", "end_tick")


def event_roles(event, fields=ROLE_FIELDS):
    result = {field: [] for field in fields}
    field_by_role = {ROLE_FIELDS[field]: field for field in fields}
    for role, entry_id in event.links.filter(role__in=field_by_role).order_by("entry_id").values_list("role", "entry_id"):
        result[field_by_role[role]].append(str(entry_id))
    return result


def canonical_values(record, expected):
    actual = {field: getattr(record, field) for field in expected if field != "roles"}
    if "roles" in expected:
        actual["roles"] = event_roles(record, expected["roles"])
    return actual


def preview_publication(workspace, selection):
    if not workspace.world_id:
        raise invalid("Assign material to a world before publishing.")
    if not isinstance(selection, list) or not selection or len(selection) > 100:
        raise invalid("Select up to 100 saved world records for this publication.")
    selected = {}
    for item in selection:
        if not isinstance(item, dict) or set(item) != {"id", "revision"} or type(item["revision"]) is not int:
            raise invalid()
        rid = uuid_value(item["id"])
        if rid in selected:
            raise invalid()
        selected[rid] = item["revision"]
    records = {str(r.id): r for r in workspace.records.filter(active=True)}
    items = []
    for rid, revision in selected.items():
        record = records.get(str(rid))
        if not record or record.revision != revision:
            raise conflict("A selected draft revision changed.")
        payload = record.payload
        if record.kind not in ENTRY_KINDS | {"event"}:
            raise invalid("The selected kind has no compatible canonical Wiki representation. Its draft is retained.")
        if payload["commitment"] != "asserted":
            raise invalid("Only explicitly asserted world material is eligible for canonical publication.")
        name = payload["title"].strip()
        if not name:
            raise invalid("Give the selected draft a nonblank canonical title.")
        if len(name) > (120 if record.kind == "event" else 100) or len(payload["description"]) > 1500:
            raise invalid("The selected title or description exceeds the canonical field limit. Review a shorter value.")
        if record.canonical_id:
            if record.canonical_kind != ("event" if record.kind == "event" else "entry"):
                raise conflict("The linked Wiki identity does not match the draft kind.")
            if record.canonical_kind == "entry":
                existing = WikiEntry.objects.filter(pk=record.canonical_id, wiki_id=workspace.world_id,
                                                    kind=record.kind).first()
                if not existing:
                    raise conflict("The linked Wiki entry is unavailable.")
                prior = {"name": existing.name, "overview": existing.overview}
            else:
                existing = WikiEvent.objects.filter(pk=record.canonical_id, wiki_id=workspace.world_id).first()
                if not existing:
                    raise conflict("The linked Wiki event is unavailable.")
                prior = {"name": existing.name, "description": existing.description,
                         **{field: getattr(existing, field) for field in DATE_FIELDS},
                         "roles": event_roles(existing)}
        else:
            prior = None
        if record.kind == "event":
            time = payload["time"]
            if time["domain"] == "world" and time["exact"] is not None:
                timing = {"tick": time["exact"], "date_precision": "exact", "start_tick": None, "end_tick": None}
                if prior and prior["date_precision"] == "exact" and prior["tick"] == time["exact"]:
                    # An unchanged effective time does not imply removal of the
                    # separately authored canonical duration.
                    timing = {field: prior[field] for field in DATE_FIELDS}
            elif time["domain"] == "world" and time["lower"] is not None and time["upper"] is not None:
                timing = {"tick": None, "date_precision": "bounded", "start_tick": time["lower"], "end_tick": time["upper"]}
            else:
                timing = {"tick": None, "date_precision": "unknown", "start_tick": None, "end_tick": None}
                if prior and prior["date_precision"] != "unknown":
                    timing = {field: prior[field] for field in DATE_FIELDS}
            linked = {}
            for link in payload["links"]:
                field = EVENT_ROLES.get(link["relation"])
                if not field:
                    continue
                target = records.get(link["target"])
                if not target or (not target.canonical_id and target.id not in selected):
                    raise invalid("The event needs a published or jointly selected linked identity.")
                linked.setdefault(field, []).append(str(target.id))
            mapped = {"name": name, "description": payload["description"], **timing, "linked_records": linked}
        else:
            mapped = {"name": name, "overview": payload["description"]}
        retained = {k: v for k, v in payload.items() if k not in ("title", "description") and v}
        if payload["title"] != name:
            retained["title"] = payload["title"]
        items.append({"id": str(record.id), "revision": record.revision, "kind": record.kind,
                      "canonical_id": str(record.canonical_id) if record.canonical_id else None,
                      "prior": prior, "mapped": mapped, "retained_in_draft": retained})
    # Entries first. New occurrence links can then resolve to canonical identities.
    ready = {str(r.id) for r in records.values() if r.canonical_id}
    ordered = []
    pending = sorted(items, key=lambda i: (i["kind"] == "event", i["id"]))
    while pending:
        next_item = next((item for item in pending if all(
            rid in ready for refs in item["mapped"].get("linked_records", {}).values() for rid in refs)), None)
        if next_item is None:
            raise invalid("The selected canonical links depend on a cycle or unavailable identity.")
        pending.remove(next_item)
        ordered.append(next_item)
        ready.add(next_item["id"])
    plan = {"workspace_id": str(workspace.id), "workspace_revision": workspace.revision,
            "wiki_revision": wiki_revision(workspace.world_id), "items": ordered,
            "authority": authority(workspace.owner_id, workspace.world_id, capability={"publish_world", "read_source"})}
    return {**plan, "digest": digest_json(plan)}


def _publish(owner, workspace_id, key, data):
    """Validate each supported writer operation inside one encompassing transaction."""
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability={"publish_world", "read_source"}, lock=True)
        old, digest = check_receipt(workspace, key, "publish", data)
        if old:
            return old.result
        current = preview_publication(workspace, data.get("selection"))
        if data.get("reviewed_digest") != current["digest"]:
            raise conflict("The draft or Wiki changed since publication review.")
        records = {str(r.id): r for r in workspace.records.select_for_update().filter(active=True)}
        mapping = {rid: str(r.canonical_id) for rid, r in records.items() if r.canonical_id}
        wiki_edit = current["wiki_revision"]
        effects = []
        try:
            for item in current["items"]:
                draft = records[item["id"]]
                mapped = dict(item["mapped"])
                prior = item["prior"]
                if item["kind"] == "event":
                    linked = mapped.pop("linked_records")
                    expected_roles = {field: sorted(set((prior or {}).get("roles", {}).get(field, [])) |
                                                    {mapping[rid] for rid in linked.get(field, [])})
                                      for field in ROLE_FIELDS}
                    if prior:
                        # Only edit changed fields. Preserve the separately
                        # authored roles, event detail, and unchanged dates.
                        changes = {field: value for field, value in mapped.items() if value != prior[field]}
                        changes.update({field: values for field, values in expected_roles.items()
                                        if values != prior["roles"][field]})
                        commands = [{"op": "edit_event", "event_id": str(draft.canonical_id), "name": mapped["name"],
                                     **changes}] if changes else []
                    else:
                        commands = [{"op": "record_event", **mapped, **{field: expected_roles[field] for field in linked}}]
                    expected = {**mapped, "roles": expected_roles}
                elif prior:
                    commands = []
                    if prior["name"] != mapped["name"]:
                        commands.append({"op": "rename_entry", "entry_id": str(draft.canonical_id), "name": mapped["name"]})
                    if prior["overview"] != mapped["overview"]:
                        commands.append({"op": "update_overview", "entry_id": str(draft.canonical_id), "overview": mapped["overview"]})
                    expected = mapped
                else:
                    commands = [{"op": "create_entry", "kind": draft.kind, **mapped}]
                    expected = mapped
                member_receipts = []
                for index, command in enumerate(commands):
                    serializer = WikiWriteInput(data={"expected_edit": wiki_edit, "command": command})
                    serializer.is_valid(raise_exception=True)
                    request_key = uuid5(key, item["id"] + ":" + str(index))
                    try:
                        # The whole attempted command, including its budget
                        # context, must roll back before reserving queued work.
                        with transaction.atomic(), candidate_ids(request_key), work_budget(WorkBudget(profile())):
                            result = _save_immediate(workspace.world_id, owner.pk, request_key, serializer.validated_data,
                                                     group_member=True)
                    except (NeedsValidation, WorkBudgetExceeded):
                        if len(current["items"]) != 1 or len(commands) != 1:
                            raise
                        from .publication_queue import reserve_publication
                        return reserve_publication(workspace, owner, key, digest, current, expected,
                                                   serializer.validated_data, request_key)
                    if (result.get("pending") or result["edit_counter"] != wiki_edit + 1 or
                            (item["id"] in mapping and mapping[item["id"]] != result["record_id"])):
                        raise conflict("The canonical writer returned a different publication member.")
                    wiki_edit = result["edit_counter"]
                    member_receipts.append(result["receipt_id"])
                    mapping[item["id"]] = result["record_id"]
                if item["id"] not in mapping:
                    raise conflict("The canonical writer did not return an identity.")
                draft.canonical_id = mapping[item["id"]]
                draft.canonical_kind = "event" if draft.kind == "event" else "entry"
                draft.save(update_fields=["canonical_id", "canonical_kind", "updated_at"])
                model = WikiEvent if draft.kind == "event" else WikiEntry
                persisted = model.objects.filter(pk=draft.canonical_id, wiki_id=workspace.world_id).first()
                if persisted is None or canonical_values(persisted, expected) != expected:
                    raise conflict("Canonical readback did not match the reviewed fields and preserved roles.")
                effects.append({"id": item["id"], "canonical_id": str(persisted.pk), "receipt_ids": member_receipts,
                                "wiki_revision": wiki_edit, "kind": draft.kind, "expected": expected})
        except (NeedsValidation, WorkBudgetExceeded):
            raise CgsError(422, "PUBLICATION_REQUIRES_VALIDATION",
                           "The combined changes need more validation than the immediate writer supports. The draft is intact.") from None
        workspace.revision += 1
        workspace.save(update_fields=["revision"])
        receipt = AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="publish", digest=digest, result={})
        result = {"receipt_id": str(receipt.id), "effects": effects, "wiki_revision": wiki_edit,
                  "workspace_revision": workspace.revision}
        receipt.result = result
        receipt.save(update_fields=["result"])
        return result


def publish(owner, workspace_id, key, data):
    result = _publish(owner, workspace_id, key, data)
    if result.get("state") == "queued":
        from .publication_queue import publication_status
        return publication_status(owner, workspace_id, result["receipt_id"])
    return publication_readback(owner, workspace_id, key, result)


def publication_readback(owner, workspace_id, key, result):
    if result.get("state") in ("queued", "failed", "cancelled"):
        return {**result, "readback": []}
    # Independent read after commit. If intervening work changes the Wiki, do
    # not reapply the publication or represent current values as ours. Read all
    # members while holding the canonical writer's world fence so the result
    # describes one state even if another author starts a write immediately.
    readback = []
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability={"publish_world", "read_source"}, lock=True)
        for effect in result["effects"]:
            model = WikiEvent if effect["kind"] == "event" else WikiEntry
            record = model.objects.filter(pk=effect["canonical_id"], wiki_id=workspace.world_id).first()
            receipt_ids = effect["receipt_ids"]
            receipts = {str(receipt.pk): receipt for receipt in MutationReceipt.objects.filter(
                pk__in=receipt_ids, world_id=workspace.world_id, principal_id=owner.pk, operation="wiki_change",
                scope_key=f"wiki:{workspace.world_id}", response_status=200)}
            attributable = all(receipt_id in receipts and
                               receipts[receipt_id].request_key == uuid5(key, effect["id"] + ":" + str(index)) and
                               receipts[receipt_id].result == {"record_id": effect["canonical_id"],
                                                               "edit_counter": effect["wiki_revision"] - len(receipt_ids) + index + 1}
                               for index, receipt_id in enumerate(receipt_ids))
            expected = effect["expected"]
            if record is None or not attributable:
                readback.append({"id": effect["id"], "status": "unverified"})
                continue
            actual = canonical_values(record, expected)
            readback.append({"id": effect["id"], "status": "current_confirmed" if actual == expected else "changed_since_publication"})
    return {**result, "readback": readback}
