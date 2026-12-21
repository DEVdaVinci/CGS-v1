"""Independent ordinary mapping with explicit coverage of every scoped reading."""
from copy import deepcopy
from hashlib import sha256

from .contracts import (ContractError, array, canonical, decode, obj, partition_synthesis,
                        string, validate_feedback_actions)
from .compact_output import expand_record
from .compact_transport import transport_output_schema, unpack_output


INSTRUCTIONS = (
    "This independent batch has no earlier candidate inventory. Create coherent typed world and story "
    "records directly from its detailed readings. Several compatible readings may support one record; "
    "preserve all supporting reading handles. Distinguish separate occurrences, holders, polarity, "
    "commitments, alternatives, narrative order and world chronology. Do not create a separate record "
    "merely because extract and audit expressed the same meaning. Preserve a distinct candidate when "
    "the meaning or identity is genuinely different. Links may target other records in this batch; "
    "request specific distant reading context or describe the open endpoint when needed. A separate "
    "independent global reconciliation will examine links across batches. Do not invent region-external "
    "candidate keys. Return ordinary records, feedback and exact scoped context requests. Every detailed "
    "reading must either be explicitly supported by at least one record's reading_ids or appear once "
    "in open_readings with a specific reason. Do not classify a mapped reading as open. Use open only "
    "when its source meaning cannot yet be represented and preserve its unresolved meaning for review. "
    "There are no earlier records to revise or augment, and no selected saved identities to update. "
)


def schema(base):
    unavailable = {"augmentations", "revisions", "confirmations"}
    fields = {key: value for key, value in base["properties"].items() if key not in unavailable}
    fields["open_readings"] = array(obj({"reading_id": string(80), "reason": string(1200)}), 100)
    return {**base, "properties": fields,
            "required": [key for key in base["required"] if key not in unavailable] + ["open_readings"]}


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def verify_coverage(part, open_readings, reading_ids):
    wanted = set(reading_ids)
    covered = {key for row in part["records"] for key in row["reading_ids"]}
    opened = [row["reading_id"] for row in open_readings]
    if (len(opened) != len(set(opened)) or set(opened) & covered or covered | set(opened) != wanted or
            not all(row["reason"].strip() for row in open_readings)):
        raise ContractError("grouped_mapping_incomplete_coverage")
    return len(covered)


def ground(run, region, output, detail, *, context_delivery):
    from .analysis import COMPACT_PARTITION_V5, reading_references, run_readings, translate_reading_result
    from .context_recovery import recover_context_requests

    readings = run_readings(run)
    _, handles, evidence, _ = reading_references(readings)
    reverse_readings = {value: key for key, value in handles.items()}
    reverse_evidence = {value: key for key, value in evidence.items()}
    contract = schema(COMPACT_PARTITION_V5)
    packed = decode(transport_output_schema(contract), output)
    try:
        expanded = unpack_output(packed)
    except ValueError as error:
        raise ContractError("invalid_transport_output") from error
    result = decode(contract, canonical(expanded))
    opened = result.pop("open_readings")
    for row in opened:
        if row["reading_id"] not in reverse_readings:
            raise ContractError("grouped_mapping_invalid_open_reading")
        row["reading_id"] = reverse_readings[row["reading_id"]]
    result["records"] = [expand_record(row) for row in result["records"]]
    result = translate_reading_result(result, reverse_readings, reverse_evidence)
    result.update(augmentations=[], revisions=[], confirmations=[])
    keys = {row["key"] for row in readings}
    detailed_keys = [row["key"] for row in detail]
    if (not isinstance(context_delivery, dict) or set(context_delivery.get("origin_reading_ids", [])) != set(detailed_keys) or
            not set(detailed_keys) <= set(context_delivery.get("reading_ids", [])) <= keys or context_delivery.get("workspace_ids")):
        raise ContractError("grouped_mapping_missing_delivery_proof")
    validate_feedback_actions(result["feedback"], keys)
    recovery = recover_context_requests(result["context_requests"], known_reading_ids=keys,
        allowed_workspace_ids=[], detailed_origin_ids=detailed_keys)
    result["context_requests"] = recovery.requests
    result["limitations"].extend(recovery.limitations)
    result = partition_synthesis(result, f"{run.id.hex[:12]}-{region.ordinal}", readings=detail,
        all_reading_ids=keys, previous=[], existing=[], catalog=[], allow_augmentations=True, allow_revisions=True)
    covered = verify_coverage(result, opened, detailed_keys)
    receipt = {"part": result, "open_readings": opened, "reading_ids": detailed_keys, "covered": covered,
               "context_delivery": context_delivery,
               "context_request_recovery": {"diagnostics": recovery.diagnostics, "metrics": recovery.metrics,
                                            "limitations": recovery.limitations}}
    return {**receipt, "receipt_digest": digest(receipt)}


def combine(receipts, batches):
    if len(receipts) != len(batches):
        raise ContractError("grouped_mapping_incomplete_receipts")
    part = {"records": [], "feedback": [], "unresolved": [], "limitations": [], "confirmations": [],
            "augmentations": [], "revisions": [], "context_requests": []}
    holds = []
    covered = 0
    for receipt, batch in zip(receipts, batches):
        payload = {key: value for key, value in receipt.items() if key != "receipt_digest"}
        if receipt.get("receipt_digest") != digest(payload) or receipt.get("reading_ids") != batch:
            raise ContractError("grouped_mapping_stale_receipt")
        if verify_coverage(receipt["part"], receipt["open_readings"], batch) != receipt["covered"]:
            raise ContractError("grouped_mapping_modified_coverage")
        covered += receipt["covered"]
        for field in part:
            part[field].extend(deepcopy(receipt["part"][field]))
        for opened in receipt["open_readings"]:
            holds.append({"hold_id": f"H{len(holds)+1}",
                "issue": {"code": "unresolved_mapping", "reason": opened["reason"]},
                "candidate_ids": [], "reading_ids": [opened["reading_id"]]})
    keys = [row["key"] for row in part["records"]]
    if len(keys) != len(set(keys)):
        raise ContractError("grouped_mapping_candidate_collision")
    return part, holds, covered
