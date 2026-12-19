"""Hold a costly, newly planned full remapping at its durable boundary."""

MIN_MATERIAL_PARTITIONS = 8
MIN_MATERIAL_RECORDED_TOKENS = 500_000

_SCOPE_REASONS = {
    "initial_or_broader_mapping": "The reconciliation requested a complete reconsideration.",
    "baseline_source_or_candidates_unavailable": "The prior grounded candidate inventory is no longer a compatible mapping basis.",
    "affected_evidence_scope_unavailable": "The affected evidence cannot safely be isolated.",
    "affected_identity_scope_unavailable": "A meaning-changing identity or correction cannot safely be isolated.",
    "requested_context_scope_is_broad": "The exact requested context spans too much of the grounded inventory.",
    "affected_dependency_scope_is_broad": "The affected meaning and dependencies span too much of the grounded inventory.",
}


def broader_mapping_hold(scope, *, base, total_readings, planned_mapping_regions, planned_reconciliations,
                         observed_mapping_tokens, observed_reconciliation_tokens, retained_observations=(), explicit_reason=""):
    """Return a material full follow-up review record, or no hold.

    A new analysis with no completed candidate basis is already authorized
    by its ordinary source submission. A full repeat or broad follow-up with
    an earlier candidate basis is different: its exact stage plan is held
    if the planned request count or observed-cost estimate is substantial.
    The estimate describes recorded prior work, never a provider quota.
    """
    if not base or scope["mode"] != "full":
        return None
    estimate = None
    estimate_basis = "No comparable prior token counts were available."
    observations = [("this run", observed_mapping_tokens, observed_reconciliation_tokens), *retained_observations]
    for label, mapping_tokens, reconciliation_tokens in observations:
        observed = [value for value in mapping_tokens if type(value) is int and value > 0]
        if not observed:
            continue
        prior_reconciles = [value for value in reconciliation_tokens if type(value) is int and value > 0]
        projected = round(sum(observed) / len(observed) * planned_mapping_regions)
        if prior_reconciles and planned_reconciliations:
            projected += round(sum(prior_reconciles) / len(prior_reconciles) * planned_reconciliations)
        if estimate is None or projected > estimate:
            estimate = projected
            estimate_basis = (f"Recorded mean of {len(observed)} completed mapping regions and {len(prior_reconciles)} "
                              f"reconciliations from {label}, including recorded retries; actual usage may differ.")
    if planned_mapping_regions < MIN_MATERIAL_PARTITIONS and (estimate is None or estimate < MIN_MATERIAL_RECORDED_TOKENS):
        return None
    reason = explicit_reason or _SCOPE_REASONS.get(scope["reason"], "The affected mapping scope requires complete reconsideration.")
    return {"status": "pending", "reason": reason, "scope_reason": scope["reason"],
            "planned_mapping_regions": planned_mapping_regions, "planned_reconciliations": planned_reconciliations,
            "selected_readings": len(scope["reading_ids"]), "total_readings": total_readings,
            "affected_candidates": len(base.get("records", [])), "estimated_tokens": estimate, "estimate_basis": estimate_basis}
