"""Reconcile a bounded checkpoint without modifying its unrelated candidates."""
from copy import deepcopy
from dataclasses import dataclass

from .contracts import (RECONCILIATION, SYNTHESIS, SYNTH_RECORD, ContractError, canonical,
                        content_from, fold_partition_records, reconcile_partitions, validate)


@dataclass(frozen=True)
class CheckpointReconciliation:
    result: dict
    diagnostics: list
    update_merge_log: list


def _refs(row):
    return {link["target"] for link in row["links"]} | set(row["requires"])


def _held(diagnostics, code, operation, request, *, protected=()):
    diagnostics.append({"status": "held", "code": code, "operation": operation,
                        "request": deepcopy(request), "frozen_keys": sorted(protected)})


def _frozen_changes(records, frozen):
    by_key = {row["key"]: row for row in records}
    return {key for key, row in frozen.items()
            if key not in by_key or canonical(by_key[key]) != canonical(row)}


def _flatten(parts, rows):
    return [{"records": list(rows), **{field: [item for part in parts for item in part[field]]
                                       for field in ("feedback", "unresolved", "limitations")}}]


def _check_references(records, existing):
    keys = {row["key"] for row in records}
    saved = {row["id"] for row in existing}
    if len(keys) != len(records):
        raise ContractError("duplicate_partition_identity")
    for row in records:
        if set(row["requires"]) - keys:
            raise ContractError("checkpoint_reconciliation_unavailable_dependency")
        if {link["target"] for link in row["links"]} - (keys | saved):
            raise ContractError("checkpoint_reconciliation_unavailable_reference")


def _open_collision(row, saved_target, canonical_candidate):
    """Keep the competing material reviewable without seizing its identity."""
    alternative = {**row, "operation": "create", "target": "", "canonical_ref": "", "commitment": "open",
                   "reason": "A competing modification concerns a preserved earlier candidate; review this alternative separately."}
    links = list(row["links"])
    for target, qualifier in ((saved_target, "Competing modification to the same existing record"),
                              (canonical_candidate, "Additional description of the same proposed Wiki identity")):
        if target and not any(link["relation"] == "alternative_to" and link["target"] == target for link in links):
            links.append({"relation": "alternative_to", "target": target, "role": "", "qualifier": qualifier})
    alternative["links"] = links
    validate(SYNTH_RECORD, alternative)
    content_from(alternative)
    return alternative


def _canonical_identity(row, saved):
    prior = saved.get(row["target"], {}) if row["operation"] == "update" else {}
    return row.get("canonical_ref") or prior.get("canonical_id")


def _hold_candidate_closure(rows, blocked, base, frozen, diagnostics):
    """Remove unrepresentable new candidates or restore their earlier version.

    A new candidate may be a prerequisite or a member of an inseparable
    group. Hold dependent new changes too rather than leave a dangling link.
    Earlier candidate identities are retained at their exact earlier basis.
    """
    held = set(blocked)
    while True:
        before = set(held)
        removed = held - base.keys()
        groups = {rows[key]["group"] for key in held if rows[key]["group"]}
        for key, row in rows.items():
            if key in frozen or key in held:
                continue
            if _refs(row) & removed or row["group"] and row["group"] in groups:
                held.add(key)
        if held == before:
            break
    for key in sorted(rows.keys() & held):
        _held(diagnostics, "checkpoint_candidate_or_dependency_held", "candidate", rows[key])
    return {key: deepcopy(base[key]) if key in held else row for key, row in rows.items()
            if key not in held or key in base}, held


def _filter_resolution(resolution, rows, frozen, changed_or_held, diagnostics):
    retained = {**resolution, "identity_merges": [], "additional_links": [], "joint_groups": []}
    frozen_incoming = {key for row in frozen.values() for key in _refs(row)}
    held_merges = set()
    held_aliases = set()
    for merge in resolution["identity_merges"]:
        endpoints = {merge["from"], merge["to"]}
        protected = endpoints & frozen.keys()
        incoming = {key for key, row in frozen.items() if merge["from"] in _refs(row)}
        if (protected or merge["from"] in frozen_incoming or endpoints & (changed_or_held | held_merges)
                or not endpoints <= rows.keys()):
            _held(diagnostics, "checkpoint_merge_outside_scope", "identity_merge", merge, protected=protected | incoming)
            held_merges.update(endpoints)
            held_aliases.add(merge["from"])
        else:
            retained["identity_merges"].append(merge)
    for additional in resolution["additional_links"]:
        origin, target = additional["from"], additional["link"]["target"]
        endpoints = {origin, target}
        if (origin in frozen or endpoints & (changed_or_held | held_aliases) or not endpoints <= rows.keys()):
            _held(diagnostics, "checkpoint_link_outside_scope", "additional_link", additional,
                  protected={origin} & frozen.keys())
        else:
            retained["additional_links"].append(additional)
    # Joint groups can pull in earlier group members, including through a
    # preceding grouping in the same resolution. Track that closure before
    # admitting any proposed group alteration.
    memberships = {key: row["group"] for key, row in rows.items()}
    for index, group in enumerate(resolution.get("joint_groups", [])):
        members = set(group["members"])
        labels = {memberships[key] for key in members & memberships.keys()} - {""}
        closure = members | {key for key, label in memberships.items() if label in labels}
        if (closure & (frozen.keys() | changed_or_held | held_aliases) or not closure <= rows.keys()):
            _held(diagnostics, "checkpoint_group_outside_scope", "joint_group", group, protected=closure & frozen.keys())
        else:
            retained["joint_groups"].append(group)
            for key in closure:
                memberships[key] = ("checkpoint-scope", index)
    return retained


def reconcile_checkpoint(parts, resolution, *, base, affected_targets, evidence_support=None, existing=()):
    """Apply a bounded reconciliation on typed, ordinarily validated candidates.

    Independently verified partition work survives. A held operation remains
    available for review, with its exact IDs and contents. Candidate records
    outside the reviewed scope keep their exact payload, grounding and graph.
    The normal grounding validator still runs on the returned final mapping.
    """
    validate(RECONCILIATION, resolution)
    basis = {row["key"]: row for row in base["records"]}
    if len(basis) != len(base["records"]) or not set(affected_targets) <= basis.keys():
        raise ContractError("checkpoint_reconciliation_invalid_basis")
    frozen = {key: row for key, row in basis.items() if key not in affected_targets}
    original_parts = deepcopy(parts)
    folded = fold_partition_records(original_parts)
    for row in folded:
        validate(SYNTH_RECORD, row)
        content_from(row)
    _check_references(folded, existing)
    # Validate the original request, including normal merge/alias/reference
    # ordering, before treating any otherwise valid operation as out of scope.
    try:
        reconcile_partitions(deepcopy(original_parts), deepcopy(resolution), evidence_support=evidence_support, existing=existing)
    except ContractError as error:
        # The parts and resolution schema were validated independently. Normal
        # reconciliation can still exceed an output bound by adding a link or
        # opening an identity collision. Do not reject safe independent work on
        # that account, but never swallow an unknown graph/alias reference.
        if str(error) != "invalid_structured_output":
            raise
    rows = {row["key"]: row for row in folded}
    if frozen.keys() - rows.keys():
        raise ContractError("checkpoint_reconciliation_missing_frozen_candidate")
    diagnostics = []
    changed_or_held = set()
    for key in sorted(_frozen_changes(rows.values(), frozen)):
        _held(diagnostics, "checkpoint_frozen_partition_change", "candidate", rows[key], protected={key})
        rows[key] = deepcopy(frozen[key])
        changed_or_held.add(key)

    saved = {row["id"]: row for row in existing}
    saved_claims = {row["target"]: key for key, row in frozen.items() if row["operation"] == "update"}
    canonical_claims = {_canonical_identity(row, saved): key for key, row in frozen.items() if _canonical_identity(row, saved)}
    unrepresentable = set()
    for key, row in rows.items():
        if key in frozen:
            continue
        saved_target = row["target"] if row["operation"] == "update" and row["target"] in saved_claims else None
        canonical_candidate = canonical_claims.get(_canonical_identity(row, saved))
        if not saved_target and not canonical_candidate:
            continue
        if saved_target and saved_target not in saved:
            raise ContractError("checkpoint_reconciliation_unavailable_saved_target")
        protected = {saved_claims[saved_target]} if saved_target else set()
        if canonical_candidate:
            protected.add(canonical_candidate)
        _held(diagnostics, "checkpoint_identity_collision", "candidate", row, protected=protected)
        changed_or_held.add(key)
        try:
            rows[key] = _open_collision(row, saved_target, canonical_candidate)
        except ContractError:
            unrepresentable.add(key)
    if unrepresentable:
        rows, held_candidates = _hold_candidate_closure(rows, unrepresentable, basis, frozen, diagnostics)
        changed_or_held.update(held_candidates)
    _check_references(rows.values(), existing)

    retained = _filter_resolution(resolution, rows, frozen, changed_or_held, diagnostics)
    flattened = _flatten(original_parts, rows.values())
    merge_log = []
    try:
        result = reconcile_partitions(deepcopy(flattened), retained, evidence_support=evidence_support,
                                      existing=existing, update_merge_log=merge_log)
        mismatches = _frozen_changes(result["records"], frozen)
    except ContractError:
        # The original ordering was valid. Removing a preceding unsafe merge
        # can change whether a later merge resolves; do not reinterpret that
        # dependent global operation against a different identity inventory.
        result, mismatches = None, set()
    if result is None or mismatches:
        # A protected dependency changed unexpectedly (for example an indirect
        # alias or grouping consequence). Retain independent partition work but
        # hold all remaining global operations rather than guess which caused it.
        for field, operation in (("identity_merges", "identity_merge"), ("additional_links", "additional_link"),
                                 ("joint_groups", "joint_group")):
            for item in retained[field]:
                _held(diagnostics, "checkpoint_reconciliation_fallback", operation, item, protected=mismatches)
        independent = {**retained, "identity_merges": [], "additional_links": [], "joint_groups": []}
        merge_log = []
        result = reconcile_partitions(deepcopy(flattened), independent, evidence_support=evidence_support,
                                      existing=existing, update_merge_log=merge_log)
        mismatches = _frozen_changes(result["records"], frozen)
        if mismatches:
            # A valid frozen checkpoint may still contain duplicated link rows
            # that the normal reconciler normalizes. Preserve the exact old
            # representation when normalization is the sole remaining effect.
            by_key = {row["key"]: row for row in result["records"]}
            for key in sorted(mismatches):
                if key not in by_key or canonical({k: v for k, v in by_key[key].items() if k not in ("links", "requires")}) != canonical(
                        {k: v for k, v in frozen[key].items() if k not in ("links", "requires")}):
                    raise ContractError("checkpoint_reconciliation_changed_frozen_candidate")
                _held(diagnostics, "checkpoint_frozen_normalization_held", "candidate", by_key[key], protected={key})
            result["records"] = [deepcopy(frozen[row["key"]]) if row["key"] in mismatches else row for row in result["records"]]
    _check_references(result["records"], existing)
    validate(SYNTHESIS, result)
    if _frozen_changes(result["records"], frozen):
        raise ContractError("checkpoint_reconciliation_changed_frozen_candidate")
    return CheckpointReconciliation(result, diagnostics, merge_log)
