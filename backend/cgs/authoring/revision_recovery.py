"""Recover independent partition work when model revision routing is ambiguous."""
from collections import defaultdict
from dataclasses import dataclass

from .contracts import (AUGMENTATION, PARTITION_SYNTHESIS_V5, REVISION, SYNTH_RECORD,
                        ContractError, canonical, content_from, fold_partition_records,
                        record_evidence_ids, validate)


@dataclass(frozen=True)
class RevisionRecovery:
    partition: dict
    diagnostics: list
    limitations: list
    metrics: dict


def _unique(values):
    return list(dict.fromkeys(values))


def _ground_action(action, reading_map, keys, dependency_keys, *, revision):
    validate(REVISION if revision else AUGMENTATION, action)
    evidence = record_evidence_ids(action, reading_map, "invalid_partition_evidence")
    changes = action["changes"] if revision else action
    links = {link["target"] for link in changes.get("links", [])}
    dependencies = set(changes.get("requires", []))
    if action["target"] in links or links - keys:
        raise ContractError("invalid_partition_reference")
    if action["target"] in dependencies or dependencies - dependency_keys:
        raise ContractError("invalid_partition_dependency")
    return {**action, "evidence_ids": evidence}


def _validate_candidate(prior, revision):
    candidate = {**prior, **revision["changes"]}
    for field in ("reading_ids", "evidence_ids"):
        candidate[field] = _unique([*prior[field], *revision[field]])
    validate(SYNTH_RECORD, candidate)
    content_from(candidate)


def _support_only(augmentation):
    return not any(augmentation.get(field) for field in ("description", "attributes", "qualifiers",
        "classifications", "alternatives", "links", "requires"))


def recover_partition_revisions(partition, *, readings, previous, existing=()):
    """Isolate malformed revision groups before the ordinary partition validator.

    Resolve every row's grounding using its own exact detailed reading handles.
    No target is inferred. Duplicate revisions are combined only when every
    field change is identical or disjoint. An overlapping augmentation can be
    absorbed only when adding support to exactly unchanged candidate values.
    Ambiguous groups keep their earlier candidate untouched. Their original
    requested changes, reasons, and verified origins remain review diagnostics,
    and ordinary validation still governs all independently retained work.
    """
    validate(PARTITION_SYNTHESIS_V5, partition)
    revised, augmented = defaultdict(list), defaultdict(list)
    for row in partition.get("revisions", []):
        revised[row["target"]].append(row)
    for row in partition.get("augmentations", []):
        augmented[row["target"]].append(row)
    metrics = {"revision_groups_merged": 0, "revision_rows_merged": 0,
               "revision_support_augmentations_merged": 0, "revision_groups_held": 0,
               "revision_rows_held": 0, "revision_augmentations_held": 0}
    if not revised:
        return RevisionRecovery(partition, [], [], metrics)

    prior = {row["key"]: row for row in fold_partition_records(previous)}
    detailed = {row["key"]: {anchor["id"] for anchor in row["evidence"]} for row in readings}
    dependency_keys = set(prior) | {row["key"] for row in partition["records"]}
    link_keys = dependency_keys | {row["id"] for row in existing}
    replacements, diagnostics, limitations = {}, [], []

    for target, revisions in revised.items():
        augmentations = augmented.get(target, [])
        earlier = prior.get(target)
        invalid_target = earlier is None or any(row["kind"] != earlier["kind"] for row in revisions)
        empty_change = any(not row["changes"] for row in revisions)
        if len(revisions) == 1 and not augmentations and not invalid_target and not empty_change:
            continue

        grounded_revisions = [_ground_action(row, detailed, link_keys, dependency_keys, revision=True) for row in revisions]
        grounded_augmentations = [_ground_action(row, detailed, link_keys, dependency_keys, revision=False) for row in augmentations]
        actions = [*grounded_revisions, *grounded_augmentations]
        reading_ids = _unique(key for row in actions for key in row["reading_ids"])
        evidence_ids = _unique(key for row in actions for key in row["evidence_ids"])
        reasons = _unique(row["reason"] for row in actions)

        code = ""
        if invalid_target:
            code = "unknown_or_mismatched_revision_target"
        elif empty_change:
            code = "empty_revision_changes"
        elif any(row["kind"] != earlier["kind"] for row in grounded_augmentations):
            code = "mismatched_augmentation_kind"
        elif not all(_support_only(row) for row in grounded_augmentations):
            code = "revision_and_substantive_augmentation_overlap"

        changes = {}
        if not invalid_target:
            for revision in grounded_revisions:
                if revision["changes"]:
                    # Keep ordinary intrinsic content checks even if changes
                    # conflict and will remain unapplied for author review.
                    _validate_candidate(earlier, revision)
                for field, value in revision["changes"].items():
                    if field in changes and canonical(changes[field]) != canonical(value):
                        code = code or "conflicting_revision_changes"
                    else:
                        changes[field] = value
        if not code and grounded_augmentations and any(
                field not in earlier or canonical(earlier[field]) != canonical(value)
                for field, value in changes.items()):
            # An augmentation that supplies only support can still confirm a
            # claim a substantive revision would replace. Preserve both for
            # review instead of attributing that evidence to the changed value.
            code = "revision_changes_overlap_with_augmentation_support"

        merged = {"target": target, "kind": revisions[0]["kind"], "reading_ids": reading_ids,
                  "evidence_ids": evidence_ids, "reason": "\n".join(reasons), "changes": changes}
        if not code:
            try:
                validate(REVISION, merged)
                _validate_candidate(earlier, merged)
            except ContractError:
                # The complete individual reasons, changes, and support stay
                # in diagnostics when their combination exceeds a bound.
                code = "combined_revision_exceeds_contract"

        status = "held" if code else "merged"
        diagnostics.append({"status": status, "code": code or "compatible_revision_rows_merged",
            "supplied_target": target, "verified_prior_target": target if earlier else None,
            "origin_reading_ids": reading_ids, "evidence_ids": evidence_ids, "reasons": reasons,
            "revisions": grounded_revisions, "augmentations": grounded_augmentations})
        if code:
            replacements[target] = None
            metrics["revision_groups_held"] += 1
            metrics["revision_rows_held"] += len(revisions)
            metrics["revision_augmentations_held"] += len(augmentations)
            limitations.append(f"An earlier-candidate revision group requires review ({code}). Its proposed changes "
                "remain unapplied; exact grounded origins and the proposed reasons and changes are retained in revision recovery diagnostics.")
        else:
            replacements[target] = merged
            metrics["revision_groups_merged"] += 1
            metrics["revision_rows_merged"] += len(revisions) - 1
            metrics["revision_support_augmentations_merged"] += len(augmentations)

    if not replacements:
        return RevisionRecovery(partition, diagnostics, limitations, metrics)
    # Emit a merged action at the first occurrence of its group. Unrelated
    # valid revisions and augmentations retain their original order and values.
    emitted = set()
    retained = []
    for row in partition["revisions"]:
        target = row["target"]
        if target not in replacements:
            retained.append(row)
        elif replacements[target] is not None and target not in emitted:
            retained.append(replacements[target])
            emitted.add(target)
    result = {**partition, "revisions": retained,
              "augmentations": [row for row in partition.get("augmentations", []) if row["target"] not in replacements]}
    return RevisionRecovery(result, diagnostics, limitations, metrics)
