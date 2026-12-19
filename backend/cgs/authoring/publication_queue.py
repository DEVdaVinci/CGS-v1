"""One-command authoring publications through the fenced Wiki validation queue."""
from uuid import uuid5

from django.db import transaction

from cgs.api import CgsError, resource_unavailable
from cgs.worlds.models import MutationReceipt, WikiEntry, WikiEvent, WikiRuleWork
from cgs.worlds.services import digest_json
from cgs.worlds.wiki_pending_saves import pending_result, reserve_pending_save, stop_pending_save
from .access import authority, wiki_revision, workspace_for
from .models import AuthoringReceipt, AuthoringWorkspace


CAPABILITIES = {"publish_world", "read_source"}
MARKER = "authoring_publication"


def publication_changed():
    return CgsError(409, "AUTHORING_PUBLICATION_CHANGED", "The draft or publication authorization changed. Review the current publication again.")


def reserve_publication(workspace, owner, key, digest, plan, expected, request, member_key):
    """Reserve both receipts under the caller's existing world/workspace lock."""
    if MutationReceipt.objects.filter(world_id=workspace.world_id, principal_id=owner.pk, operation="wiki_change",
            scope_key=f"wiki:{workspace.world_id}", request_key=member_key).exists():
        raise publication_changed()
    result = reserve_pending_save(workspace.world_id, owner.pk, member_key, request, member_key)
    if not result.get("pending"):
        raise publication_changed()
    work = WikiRuleWork.objects.select_for_update().get(pk=result["pending"]["id"])
    if work.original_receipt_id is None or str(work.original_receipt_id) != result["receipt_id"] or MARKER in work.payload:
        raise publication_changed()
    receipt = AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="publish", digest=digest, result={})
    receipt.result = {"state": "queued", "receipt_id": str(receipt.pk), "effects": [],
        "workspace_revision": plan["workspace_revision"], "wiki_revision": plan["wiki_revision"],
        "work_id": str(work.pk), "wiki_receipt_id": result["receipt_id"], "plan": plan,
        "expected": expected, "request_digest": digest_json(request)}
    receipt.save(update_fields=["result"])
    work.payload[MARKER] = {"version": 1, "receipt_id": str(receipt.pk), "workspace_id": str(workspace.pk)}
    work.save(update_fields=["payload"])
    return receipt.result


def matching_receipt(work, *, lock=False):
    """Read the reciprocal authorization without exposing draft details in Wiki work."""
    marker = work.payload.get(MARKER)
    if not isinstance(marker, dict) or marker.get("version") != 1:
        return None
    query = AuthoringReceipt.objects.filter(pk=marker.get("receipt_id"), workspace_id=marker.get("workspace_id"),
        workspace__owner_id=work.principal_id, workspace__world_id=work.wiki_id, operation="publish")
    if lock:
        query = query.select_for_update(of=("self",))
    receipt = query.first()
    if (not receipt or receipt.result.get("work_id") != str(work.pk) or
            receipt.result.get("wiki_receipt_id") != str(work.original_receipt_id)):
        return None
    return receipt


def lock_authoring_publication(work):
    """Called before the W2 activation mutates canonical state, under its world lock."""
    receipt = matching_receipt(work)
    if receipt is None or receipt.result.get("state") != "queued":
        raise publication_changed()
    plan = receipt.result["plan"]
    if len(plan.get("items", [])) != 1:
        raise publication_changed()
    item = plan["items"][0]
    try:
        current_authority = authority(work.principal_id, work.wiki_id, capability=CAPABILITIES, lock=True)
    except CgsError:
        raise publication_changed() from None
    if current_authority != plan["authority"]:
        raise publication_changed()
    workspace = AuthoringWorkspace.objects.select_for_update().filter(
        pk=receipt.workspace_id, owner_id=work.principal_id, world_id=work.wiki_id).first()
    receipt = matching_receipt(work, lock=True)
    if not workspace or receipt is None or receipt.result.get("state") != "queued":
        raise publication_changed()
    draft = workspace.records.select_for_update().filter(pk=item["id"], revision=item["revision"], active=True).first()
    member_key = uuid5(receipt.key, item["id"] + ":0")
    wiki_receipt = MutationReceipt.objects.filter(pk=work.original_receipt_id, world_id=work.wiki_id,
        principal_id=work.principal_id, operation="wiki_change", scope_key=f"wiki:{work.wiki_id}",
        request_key=member_key, response_status=202, input_digest=receipt.result["request_digest"]).first()
    if (not draft or workspace.revision != plan["workspace_revision"] or work.source_edit != plan["wiki_revision"] or
            not wiki_receipt or wiki_receipt.result != {"edit_counter": work.source_edit, "record_id": str(work.pk)} or
            work.payload.get("request_key") != str(member_key) or work.payload.get("seed") != str(member_key) or
            digest_json(work.payload.get("request")) != receipt.result["request_digest"]):
        raise publication_changed()
    from .publication import preview_publication
    try:
        current = preview_publication(workspace, [{"id": item["id"], "revision": item["revision"]}])
    except CgsError:
        raise publication_changed() from None
    if current != plan:
        raise publication_changed()
    return receipt, workspace, draft


def complete_authoring_publication(work, checked, canonical_id, wiki_edit, wiki_receipt):
    """Publish the draft mapping and both receipts in the W2 activation transaction."""
    from .publication import canonical_values
    receipt, workspace, draft = checked
    expected = receipt.result["expected"]
    plan = receipt.result["plan"]
    member_key = uuid5(receipt.key, str(draft.pk) + ":0")
    if (wiki_edit != plan["wiki_revision"] + 1 or wiki_receipt.pk != work.original_receipt_id or
            wiki_receipt.request_key != member_key or wiki_receipt.response_status != 200 or
            wiki_receipt.input_digest != receipt.result["request_digest"] or
            wiki_receipt.result != {"edit_counter": wiki_edit, "record_id": str(canonical_id)} or
            (draft.canonical_id is not None and str(draft.canonical_id) != str(canonical_id))):
        raise publication_changed()
    model = WikiEvent if draft.kind == "event" else WikiEntry
    persisted = model.objects.filter(pk=canonical_id, wiki_id=workspace.world_id).first()
    if (persisted is None or (draft.kind != "event" and persisted.kind != draft.kind) or
            canonical_values(persisted, expected) != expected):
        raise publication_changed()
    draft.canonical_id = persisted.pk
    draft.canonical_kind = "event" if draft.kind == "event" else "entry"
    draft.save(update_fields=["canonical_id", "canonical_kind", "updated_at"])
    workspace.revision += 1
    workspace.save(update_fields=["revision"])
    receipt.result = {"state": "complete", "receipt_id": str(receipt.pk), "work_id": str(work.pk),
        "wiki_receipt_id": str(wiki_receipt.pk), "wiki_revision": wiki_edit, "workspace_revision": workspace.revision,
        "effects": [{"id": str(draft.pk), "canonical_id": str(persisted.pk), "receipt_ids": [str(wiki_receipt.pk)],
                     "wiki_revision": wiki_edit, "kind": draft.kind, "expected": expected}]}
    receipt.save(update_fields=["result"])


def fail_authoring_publication(work, error):
    """Settle the linked authoring receipt in the W2 terminal failure transaction."""
    receipt = matching_receipt(work, lock=True)
    if receipt is None or receipt.result.get("state") != "queued":
        return
    receipt.result = {key: receipt.result[key] for key in ("receipt_id", "work_id", "wiki_receipt_id", "wiki_revision", "workspace_revision")}
    receipt.result.update(state="cancelled" if error.envelope["code"] == "AUTHORING_PUBLICATION_CANCELLED" else "failed",
                          effects=[], error=error.envelope)
    receipt.save(update_fields=["result"])


def _owned_receipt(workspace, receipt_id):
    receipt = workspace.receipts.select_for_update().filter(pk=receipt_id, operation="publish").first()
    if receipt is None:
        raise resource_unavailable()
    return receipt


def _queued_work(receipt, workspace):
    work = WikiRuleWork.objects.select_for_update().filter(pk=receipt.result.get("work_id"), wiki_id=workspace.world_id,
        principal_id=workspace.owner_id, kind="save_validation", original_receipt_id=receipt.result.get("wiki_receipt_id")).first()
    if not work or matching_receipt(work) != receipt:
        raise publication_changed()
    return work


def _visible_status(receipt, workspace):
    result = receipt.result
    if result.get("state") != "queued":
        return result
    work = _queued_work(receipt, workspace)
    wiki_receipt = MutationReceipt.objects.get(pk=work.original_receipt_id, world_id=workspace.world_id, principal_id=workspace.owner_id)
    if work.state not in ("pending", "running") or wiki_receipt.response_status != 202:
        raise publication_changed()
    if (workspace.revision != result["workspace_revision"] or wiki_revision(workspace.world_id) != result["wiki_revision"] or
            authority(workspace.owner_id, workspace.world_id, capability=CAPABILITIES) != result["plan"]["authority"]):
        stop_pending_save(work, work.original_receipt_id, publication_changed())
        receipt.refresh_from_db()
        return receipt.result
    visible = {key: result[key] for key in ("state", "receipt_id", "effects", "wiki_revision", "workspace_revision", "work_id")}
    visible["pending"] = {**pending_result(work, wiki_receipt)["pending"], "work_id": str(work.pk)}
    return visible


def publication_status(owner, workspace_id, receipt_id):
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability=CAPABILITIES, lock=True)
        receipt = _owned_receipt(workspace, receipt_id)
        result = _visible_status(receipt, workspace)
        key = receipt.key
    from .publication import publication_readback
    return publication_readback(owner, workspace_id, key, result)


def pending_publications(owner, workspace_id):
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability=CAPABILITIES, lock=True)
        return [{**_visible_status(receipt, workspace), "readback": []} for receipt in
                workspace.receipts.select_for_update().filter(operation="publish", result__state="queued").order_by("created_at")]


def cancel_publication(owner, workspace_id, receipt_id):
    with transaction.atomic():
        workspace = workspace_for(owner, workspace_id, capability=CAPABILITIES, lock=True)
        receipt = _owned_receipt(workspace, receipt_id)
        if receipt.result.get("state") == "queued":
            work = _queued_work(receipt, workspace)
            if work.state not in ("pending", "running"):
                raise publication_changed()
            work.lease_generation += 1
            work.save(update_fields=["lease_generation"])
            stop_pending_save(work, work.original_receipt_id, CgsError(409, "AUTHORING_PUBLICATION_CANCELLED",
                "The pending publication was cancelled. Its authoring draft is intact."))
    return publication_status(owner, workspace_id, receipt_id)
