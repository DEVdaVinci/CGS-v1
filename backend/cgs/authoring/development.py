"""Author-directed development of saved notes and reused material."""
from copy import deepcopy
from uuid import uuid4

from django.db import transaction

from cgs.api import CgsError, resource_unavailable

from .access import workspace_for
from .contracts import KINDS, ContractError, validate_content, validate_graph
from .models import AuthoringReceipt, AuthoringRecord, AuthoringRevision
from .services import check_receipt, conflict, invalid, record_public, revision_public, uuid_value


def promote_note(owner, workspace_id, record_id, key, data):
    """Create a typed draft explicitly derived from one current saved note."""
    if not isinstance(data, dict) or set(data) != {
            "expected_revision", "expected_workspace_revision", "kind", "payload"}:
        raise invalid("Choose the note revision and the complete typed draft.")
    if type(data["expected_revision"]) is not int or type(data["expected_workspace_revision"]) is not int:
        raise invalid("Choose the note and workspace revisions.")
    kind, payload = data["kind"], data["payload"]
    if kind not in KINDS or kind == "note":
        raise invalid("Choose the kind of record to develop from this note.")

    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability={"read_source"}, lock=True)
        old, digest = check_receipt(workspace, key, "promote_note", {**data, "record_id": str(record_id)})
        if old:
            return old.result
        note = workspace.records.select_for_update().filter(pk=record_id, kind="note").first()
        if not note:
            raise resource_unavailable()
        if not note.active or note.revision != data["expected_revision"] or workspace.revision != data["expected_workspace_revision"]:
            raise conflict("The note or its workspace changed. Review the current draft.")
        origin = note.history.filter(revision=note.revision).first()
        if not origin or not origin.active:
            raise conflict("The selected saved note revision is unavailable.")

        record_id = uuid4()
        try:
            validate_content(payload)
            prospective = {str(record.pk): (record.kind, record.payload)
                           for record in workspace.records.filter(active=True)}
            prospective[str(record_id)] = (kind, payload)
            validate_graph(prospective)
        except ContractError as error:
            raise CgsError(422, "INVALID_DRAFT_GRAPH", "Check the developed record and its links.",
                           [{"code": str(error), "message": str(error).replace("_", " ")}]) from None

        # The copied anchors document the note's source. The author's explicit
        # promotion is a separate origin for the newly selected typed content.
        evidence = deepcopy(origin.evidence)
        evidence.append({"relation": "author_promotion", "author_id": str(owner.pk),
                         "origin_workspace_id": str(workspace.pk), "origin_record_id": str(note.pk),
                         "origin_revision": origin.revision, "origin_receipt_id": str(origin.receipt_id),
                         "origin_proposal_id": str(origin.proposal_id) if origin.proposal_id else None})
        workspace.revision += 1
        workspace.save(update_fields=["revision"])
        receipt = AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="promote_note",
                                                  digest=digest, result={})
        record = AuthoringRecord.objects.create(id=record_id, workspace=workspace, kind=kind, revision=1,
                                                payload=payload, evidence=evidence)
        AuthoringRevision.objects.create(record=record, revision=1, workspace_revision=workspace.revision,
                                         payload=record.payload, evidence=evidence, receipt=receipt)
        result = {"receipt_id": str(receipt.pk), "record": record_public(record),
                  "workspace_revision": workspace.revision,
                  "origin": {"id": str(note.pk), "revision": origin.revision}}
        receipt.result = result
        receipt.save(update_fields=["result"])
        return result


def changed_fields(prior, current):
    """Compare snapshots of the same identity, independent of copied link IDs."""
    fields = set(prior.payload) | set(current.payload)
    changed = {field for field in fields if prior.payload.get(field) != current.payload.get(field)}
    if prior.active != current.active:
        changed.add("active")
    return sorted(changed)


def compare_reuse(owner, workspace_id, record_id):
    """Read the original and local saved states without propagating either one."""
    workspace = workspace_for(owner, workspace_id, capability={"read_source"})
    local = workspace.records.filter(pk=record_id).first()
    if not local:
        raise resource_unavailable()
    initial = local.history.filter(revision=1, receipt__workspace=workspace,
                                   receipt__operation="reuse_personal").select_related("receipt").first()
    if not initial:
        raise resource_unavailable()
    markers = [anchor for anchor in initial.evidence if anchor.get("relation") == "author_reuse"]
    # A reuse must be tied to the actual saved receipt and the origin recorded
    # at the time of copying, rather than to mutable current evidence.
    if len(markers) != 1 or markers[0].get("author_id") != str(owner.pk):
        raise resource_unavailable()
    marker = markers[0]
    try:
        origin_workspace_id = uuid_value(marker.get("origin_workspace_id"))
        origin_id = uuid_value(marker.get("origin_record_id"))
        origin_revision = marker.get("origin_revision")
        if type(origin_revision) is not int or origin_revision < 1:
            raise ValueError
    except (CgsError, ValueError):
        raise resource_unavailable() from None
    if not any(effect.get("id") == str(local.pk) and effect.get("origin_id") == str(origin_id) and
               effect.get("revision") == 1 for effect in initial.receipt.result.get("effects", [])):
        raise resource_unavailable()

    origin_workspace = workspace_for(owner, origin_workspace_id, capability={"read_source"})
    if origin_workspace.world_id is not None:
        raise resource_unavailable()
    source = origin_workspace.records.filter(pk=origin_id, kind=local.kind).first()
    if not source:
        raise resource_unavailable()
    pinned = source.history.filter(revision=origin_revision).first()
    if not pinned:
        raise resource_unavailable()

    return {"origin": {"workspace_id": str(origin_workspace.pk), "id": str(source.pk), "kind": source.kind,
                       "pinned": revision_public(pinned), "current": record_public(source)},
            "local": {"initial": revision_public(initial), "current": record_public(local)},
            "upstream_changed_fields": changed_fields(pinned, source),
            "local_changed_fields": changed_fields(initial, local)}
