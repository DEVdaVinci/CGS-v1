"""Recover optional context routing without repairing or inventing model evidence."""
from dataclasses import dataclass


HANDLE_LIMIT = 40


@dataclass(frozen=True)
class ContextRequestRecovery:
    requests: list
    diagnostics: list
    limitations: list
    metrics: dict


def _validate_request_shape(request):
    # Call after schema decoding and reference translation. A different kind
    # of malformed response must still be rejected by the existing contract.
    if (not isinstance(request, dict) or set(request) - {"reading_ids", "workspace_ids", "origin_reading_ids", "reason"} or
            "reading_ids" not in request or not isinstance(request.get("reason"), str) or not 1 <= len(request["reason"]) <= 1200):
        raise ValueError("invalid_context_request_shape")
    for key in ("reading_ids", "workspace_ids", "origin_reading_ids"):
        values = request.get(key, [])
        if (not isinstance(values, list) or len(values) > HANDLE_LIMIT or
                any(not isinstance(value, str) or not 1 <= len(value) <= 80 for value in values)):
            raise ValueError("invalid_context_request_shape")


def recover_context_requests(requests, *, known_reading_ids, allowed_workspace_ids, detailed_origin_ids, global_scope=False):
    """Retain only routable, exact context requests and disclose every lost handle.

    ``detailed_origin_ids`` is the actual ordered partition reading scope. A
    global caller supplies the complete reading inventory in that argument and
    sets ``global_scope``. The result's diagnostics and limitations preserve the
    model's question and verified origin if an optional request cannot be routed.
    An unresolved question does not automatically trigger a new source read or
    another synthesis. The caller continues normal record and evidence checks.
    """
    known = set(known_reading_ids)
    allowed_workspace = set(allowed_workspace_ids)
    detailed = list(detailed_origin_ids)
    allowed_origins = set(detailed)
    if (len(allowed_origins) != len(detailed) or not allowed_origins <= known or
            (global_scope and allowed_origins != known) or (not global_scope and len(detailed) > HANDLE_LIMIT)):
        raise ValueError("invalid_context_recovery_scope")

    active, diagnostics, limitations = [], [], []
    metrics = {"context_requests_recovered": 0, "context_requests_unroutable": 0,
               "context_request_invalid_reading_handles": 0, "context_request_invalid_workspace_handles": 0,
               "context_request_invalid_origin_handles": 0, "context_request_origin_fallbacks": 0}
    for position, request in enumerate(requests, 1):
        _validate_request_shape(request)
        requested = [key for key in request["reading_ids"] if key in known]
        workspace = [key for key in request.get("workspace_ids", []) if key in allowed_workspace]
        supplied_origins = request.get("origin_reading_ids", [])
        origins = [key for key in supplied_origins if key in allowed_origins]
        counts = {"reading_ids": len(request["reading_ids"]) - len(requested),
                  "workspace_ids": len(request.get("workspace_ids", [])) - len(workspace),
                  "origin_reading_ids": len(supplied_origins) - len(origins)}
        metrics["context_request_invalid_reading_handles"] += counts["reading_ids"]
        metrics["context_request_invalid_workspace_handles"] += counts["workspace_ids"]
        metrics["context_request_invalid_origin_handles"] += counts["origin_reading_ids"]

        codes = []
        for field, code in (("reading_ids", "unknown_requested_reading"), ("workspace_ids", "unavailable_requested_workspace"),
                            ("origin_reading_ids", "invalid_context_origin")):
            if counts[field]:
                codes.append(code)

        origin_basis = "provided"
        if not supplied_origins or counts["origin_reading_ids"]:
            if not global_scope:
                origins = detailed.copy()
                origin_basis = "partition_fallback" if origins else "unavailable"
            elif origins:
                # A global reconciliation has no originating partition. Retain
                # the exact surviving origins instead of guessing replacements.
                origin_basis = "known_global_origins"
            elif requested:
                origins = list(dict.fromkeys(requested))
                origin_basis = "requested_readings_fallback"
            elif detailed and len(detailed) <= HANDLE_LIMIT:
                origins = detailed.copy()
                origin_basis = "global_scope_fallback"
            else:
                origin_basis = "unavailable"
            codes.append("context_origin_fallback" if origins else "no_valid_context_origin")
            if origins:
                metrics["context_request_origin_fallbacks"] += 1

        has_target = bool(requested or workspace)
        if not has_target:
            codes.append("no_valid_context_target")
        if not origins and "no_valid_context_origin" not in codes:
            codes.append("no_valid_context_origin")

        routable = has_target and bool(origins)
        if routable:
            repaired = {**request, "reading_ids": requested, "origin_reading_ids": origins}
            if "workspace_ids" in request:
                repaired["workspace_ids"] = workspace
            active.append(repaired)
            if codes:
                metrics["context_requests_recovered"] += 1
        else:
            metrics["context_requests_unroutable"] += 1

        if not codes:
            continue
        diagnostics.append({"request_index": position, "codes": codes, "removed_handles": counts,
                            "origin_basis": origin_basis, "origin_reading_ids": origins,
                            "reading_ids": requested, "workspace_ids": workspace,
                            "reason": request["reason"], "routable": routable})
        if not routable:
            explanation = "A grounded-context question could not be routed to verified context and remains unresolved."
        elif counts["reading_ids"] or counts["workspace_ids"]:
            explanation = "A grounded-context question includes unavailable references; only verified requested context can be reconsidered."
        else:
            explanation = "A grounded-context question lacked a complete verified origin; its origin was recovered from the known request scope."
        limitations.append(f"{explanation} {request['reason']}")

    return ContextRequestRecovery(active, diagnostics, limitations, metrics)
