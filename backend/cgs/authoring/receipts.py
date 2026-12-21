"""Read back an authoring action after its browser response was interrupted."""

from cgs.api import CgsError, resource_unavailable
from .access import authority
from .models import AuthoringReceipt


def recovered_receipt(owner, request_key):
    receipts = list(AuthoringReceipt.objects.filter(
        workspace__owner_id=owner.pk, key=request_key,
    ).select_related("workspace"))
    allowed = []
    for receipt in receipts:
        capabilities = {"read_source"}
        if receipt.operation == "publish":
            capabilities.add("publish_world")
        try:
            authority(owner.pk, receipt.workspace.world_id, capability=capabilities)
        except CgsError:
            continue
        allowed.append(receipt)
    if len(allowed) != 1:
        raise resource_unavailable()
    receipt = allowed[0]
    result = receipt.result
    # Only return identifiers and revision numbers needed to reopen the action.
    # Its original payload, source and reviewed publication plan remain private.
    references = {}
    if receipt.operation == "create_session":
        references["session_id"] = result.get("id")
    elif receipt.operation == "add_source":
        references["source_id"] = result.get("id")
    elif receipt.operation in ("start_run", "checkpoint_recovery", "checkpoint_review", "create_repair_proposal"):
        references["run_id"] = result.get("run_id")
        if receipt.operation in ("checkpoint_recovery", "checkpoint_review", "create_repair_proposal"):
            references["session_id"] = result.get("session_id")
        if receipt.operation == "create_repair_proposal":
            references["proposal_id"] = result.get("proposal_id")
    if receipt.operation in ("assign_session", "reuse_personal"):
        references["session_id"] = result.get("session_id")
    if "effects" in result:
        references["effect_count"] = len(result["effects"])
    if receipt.operation in ("create_manual", "edit_record", "promote_note") and isinstance(result.get("record"), dict):
        references["record_id"] = result["record"].get("id")
    if "workspace_revision" in result:
        references["workspace_revision"] = result["workspace_revision"]
    return {"receipt_id": str(receipt.pk), "workspace_id": str(receipt.workspace_id),
            "operation": receipt.operation, "state": result.get("state", "committed"),
            "references": references}
