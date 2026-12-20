"""Route a bounded additional mapping pass for genuinely omitted exact context."""
from copy import deepcopy
from dataclasses import dataclass


MAX_TARGETED_PASSES = 2


@dataclass(frozen=True)
class ContextFollowupDecision:
    eligible_requests: list
    held_diagnostics: list
    metrics: dict


def capture_mapping_delivery(context, *, reading_keys):
    """Record only full detail actually present in a prepared model input.

    ``reading_keys`` maps original grounded reading IDs to request-local handles.
    Call before an optional transport encoding. The global reading and workspace
    indexes never count as delivered full detail. A reconciliation input can
    contain full workspace detail but no detailed reading origins.
    """
    reverse = {alias: key for key, alias in reading_keys.items()}
    if len(reverse) != len(reading_keys):
        raise ValueError("ambiguous_mapping_delivery_reading_handles")
    origins = [reverse[row["key"]] for row in context.get("readings", [])]
    related = [reverse[row["key"]] for row in context.get("related_readings", [])]
    permitted = context.get("permitted_context", {})
    workspace = [row["id"] for section in ("records", "wiki_catalog", "rejected")
                 for row in permitted.get(section, [])]
    return {"origin_reading_ids": list(dict.fromkeys(origins)),
            "reading_ids": list(dict.fromkeys([*origins, *related])),
            "workspace_ids": list(dict.fromkeys(workspace))}


def _route(request):
    origins = frozenset(request.get("origin_reading_ids", []))
    readings = frozenset(request["reading_ids"])
    workspace = frozenset(request.get("workspace_ids", []))
    if not origins or not (readings or workspace) or not isinstance(request.get("reason"), str):
        raise ValueError("invalid_recovered_context_request")
    return origins, readings, workspace


def _delivery(item):
    origins = frozenset(item["origin_reading_ids"])
    readings = frozenset(item["reading_ids"])
    workspace = frozenset(item["workspace_ids"])
    if not origins <= readings:
        raise ValueError("invalid_mapping_delivery_scope")
    return origins, readings, workspace


def _already_supplied(route, deliveries):
    origins, readings, workspace = route
    needed_readings = origins | readings
    # All referenced origins and targets need to have been co-delivered for
    # every originating reading. Presence only in unrelated inputs is not proof
    # that the model had the context necessary to compare this exact question.
    return all(any(origin in detailed and needed_readings <= available and workspace <= permitted
                   for detailed, available, permitted in deliveries) for origin in origins)


def _previously_routed(route, previous):
    origins, readings, workspace = route
    # An exact subset of a previously routed question is repeated even when its
    # wording is different. Independent previous routes may not have provided
    # the context needed to compare a newly combined set of origins and targets.
    return any(origins <= old_origins and readings <= old_readings and workspace <= old_workspace
               for old_origins, old_readings, old_workspace in previous)


def route_context_followup(requests, *, previous_routed_requests=(), successful_deliveries=(),
                           inherited_questions=(), inherited_deliveries=(),
                           materialization_requests=(), previous_materialization_requests=(),
                           targeted_pass_count=0, global_exhausted=False):
    """Select at most two targeted passes without guessing question resolution.

    Call after ordinary request recovery and grounding. Persist the returned
    held diagnostics as unresolved review information, including across later
    rounds. Neither prior delivery nor prior routing resolves a question.
    A server-identified materialization defect is distinct from a missing
    detail. It can receive one bounded repair despite prior co-delivery;
    previous repair routes and the ordinary pass limits still apply.
    The caller retains independent explicit global resynthesis and ordinary
    genuine broad/uncertain scope planning rules.
    """
    if type(targeted_pass_count) is not int or targeted_pass_count < 0:
        raise ValueError("invalid_targeted_context_pass_count")
    previous = [_route(request) for request in previous_routed_requests]
    prior_repairs = [_route(request) for request in previous_materialization_requests]
    deliveries = [_delivery(item) for item in successful_deliveries]
    earlier = [_delivery(item) for item in inherited_deliveries]
    eligible, held, seen = [], [], set()
    metrics = {"context_followup_eligible": 0, "context_followup_held": 0,
               "context_followup_already_supplied": 0, "context_followup_repeated_request": 0,
               "context_followup_budget_exhausted": 0, "context_followup_full_mapping_exhausted": 0,
               "context_followup_duplicate_requests": 0}
    for request in requests:
        route = _route(request)
        key = (*route, request["reason"])
        if key in seen:
            metrics["context_followup_duplicate_requests"] += 1
            continue
        seen.add(key)
        repair = request in materialization_requests
        # Never pool partial deliveries across runs. Even with an identical
        # checkpoint, the old proof applies only to the same question, including
        # its reason. The same handles may support a new comparison.
        if repair and _previously_routed(route, prior_repairs):
            status = "repeated_request"
        elif not repair and (_already_supplied(route, deliveries) or (
                request in inherited_questions and _already_supplied(route, earlier))):
            status = "already_supplied"
        elif not repair and _previously_routed(route, previous):
            status = "repeated_request"
        elif global_exhausted:
            status = "full_mapping_exhausted"
        elif targeted_pass_count >= MAX_TARGETED_PASSES:
            status = "budget_exhausted"
        else:
            # Keep the complete exact request, including previously delivered
            # details when it also asks for genuinely omitted detail. Joint
            # comparisons cannot be reconstructed by subtracting old handles.
            eligible.append(deepcopy(request))
            metrics["context_followup_eligible"] += 1
            continue
        held.append({"status": status, "request": deepcopy(request)})
        metrics["context_followup_held"] += 1
        metrics["context_followup_" + status] += 1
    return ContextFollowupDecision(eligible, held, metrics)
