"""Explicitly distinguish local detail requests from a global remapping request."""
from copy import deepcopy

from .contracts import ContractError, array, obj, string, validate

RESYNTHESIS_SCOPE = obj({
    "mode": {"enum": ["none", "targeted", "global"]},
    "origin_reading_ids": array(string(80), 40),
    "reading_ids": array(string(80), 40),
    "candidate_ids": array(string(80), 40),
}, required=["mode", "origin_reading_ids", "reading_ids", "candidate_ids"])

SCOPED_RESYNTHESIS_INSTRUCTIONS = """
For resynthesis_scope, use mode none when resynthesis_required is false, and return empty directories.
When resynthesis_required is true, provide the exact material reason and classify its scope.
Use targeted when a concrete local issue has known originating reading IDs and additional reading
or candidate IDs. Candidate IDs are earlier proposed records, not saved record IDs. Include the
precise origin and affected detail; a targeted reason must fit 1200 characters. The server will request that bounded detail and preserve the
unresolved question if already delivered or unavailable. Use global only when the scope genuinely
cannot be localized, or a consequential cross-inventory issue requires comprehensive mapping.
Include known references when there are any. A global request remains subject to scope review.
Never request global remapping just to repeat a local comparison or resolve missing author choices.
"""

ENDPOINT_SCOPE_INSTRUCTIONS = """
Check structured relationship coverage as well as wording. A relationship may have a grounded but
unnamed second party. A missing subject or object link is a mapping omission when the readings
establish that party, even if its identity is open. Request targeted repair with the exact candidate
and reading handles rather than declaring that naming the person is required or that the existing
one-ended record is complete. Do not invent a party when the source does not establish one.
"""


def scoped_reconciliation_schema(schema):
    result = deepcopy(schema)
    result["properties"]["resynthesis_scope"] = deepcopy(RESYNTHESIS_SCOPE)
    result["required"].append("resynthesis_scope")
    return result


def route_resynthesis_scope(result, reading_ids, candidates):
    """Return an exact local context request or an explicitly global reason.

    This is a routing decision only. Even a previously delivered local question
    remains unresolved until separately interpreted or reviewed.
    """
    declared = deepcopy(result["resynthesis_scope"])
    validate(RESYNTHESIS_SCOPE, declared)
    required, reason = result["resynthesis_required"], result["resynthesis_reason"]
    mode = declared["mode"]
    if mode == "none":
        if required or reason or any(declared[field] for field in ("origin_reading_ids", "reading_ids", "candidate_ids")):
            raise ContractError("resynthesis_scope_inconsistent")
        return {"global_reason": "", "request": None, "declared": declared, "reason": reason}
    if not required or not isinstance(reason, str) or not reason.strip():
        raise ContractError("resynthesis_scope_inconsistent")
    known_readings = set(reading_ids)
    candidate_map = {row["key"]: row for row in candidates}
    if len(candidate_map) != len(candidates):
        raise ContractError("resynthesis_scope_duplicate_candidate")
    for field, valid in (("origin_reading_ids", known_readings), ("reading_ids", known_readings),
                         ("candidate_ids", candidate_map.keys())):
        values = declared[field]
        if len(set(values)) != len(values) or not set(values) <= valid:
            raise ContractError("resynthesis_scope_unknown_reference")
    if mode == "global":
        return {"global_reason": reason, "request": None, "declared": declared, "reason": reason}
    # Candidate scope expands only to its explicit grounded reading support.
    origins = declared["origin_reading_ids"]
    details = list(dict.fromkeys([*declared["reading_ids"],
        *(key for candidate in declared["candidate_ids"] for key in candidate_map[candidate]["reading_ids"])]))
    if not origins or not details or not set(details) <= known_readings:
        raise ContractError("resynthesis_scope_missing_grounded_detail")
    if len(details) > 40 or len(reason) > 1200:
        # Retain the complete question for review rather than trimming its
        # meaning or turning a local request into an unrequested global pass.
        return {"global_reason": "", "request": None, "declared": declared,
                "reason": reason, "held": "targeted_scope_limit_exceeded", "requested_reading_ids": details}
    request = {"origin_reading_ids": origins, "reading_ids": details, "workspace_ids": [], "reason": reason}
    return {"global_reason": "", "request": request, "declared": declared, "reason": reason}
