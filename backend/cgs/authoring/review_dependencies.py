"""Prospective structural dependency closure for selective authoring saves.

Only the actual save transaction determines permission, current revision,
review, graph and storage validity. This preview never selects or saves rows.
"""
from collections import defaultdict, deque

from .contracts import ContractError


def preview_save_dependencies(proposals, active_records, selected_proposal_ids):
    """Describe the smallest structural closure of the requested selection.

    Inputs are the current run's proposals and the active workspace records
    visible to the caller. Proposal identities are distinct from record IDs.
    Link targets can be satisfied by existing active records. Proposal
    dependencies must also be selected or represented by a saved proposal in
    the same run. Joint groups include every member except saved proposals.
    """
    by_id = {}
    by_record = {}
    groups = defaultdict(list)
    for proposal in proposals:
        identity, record = str(proposal.id), str(proposal.record_id)
        if identity in by_id or record in by_record:
            raise ContractError("duplicate_dependency_preview_identity")
        by_id[identity] = proposal
        by_record[record] = proposal
        if proposal.group and proposal.decision != "saved":
            groups[proposal.group].append(identity)

    active = set()
    for record in active_records:
        if getattr(record, "active", True):
            active.add(str(getattr(record, "id", record)))

    requested = [str(identity) for identity in selected_proposal_ids]
    if len(set(requested)) != len(requested):
        raise ContractError("duplicate_dependency_preview_selection")
    selected = set(requested)
    missing = selected - by_id.keys()
    closure = selected - missing
    queue = deque(sorted(closure))
    expanded_groups = set()
    reasons = defaultdict(list)
    unresolved = []

    def row(identity):
        proposal = by_id[identity]
        return {"id": identity, "record_id": str(proposal.record_id), "title": proposal.payload["title"],
                "decision": proposal.decision, "review_revision": getattr(proposal, "review_revision", None)}

    def reason(parent, kind, target):
        return {"type": kind, "parent_id": str(parent.id), "parent_title": parent.payload["title"],
                "parent_record_id": str(parent.record_id), "target_record_id": target}

    def require_proposal(identity, why):
        if identity not in selected:
            reasons[identity].append(why)
        if identity not in closure:
            closure.add(identity)
            queue.append(identity)

    while queue:
        proposal = by_id[queue.popleft()]
        if proposal.group and proposal.group not in expanded_groups:
            expanded_groups.add(proposal.group)
            # One representative parent explains why each member is required.
            # Expanding every member against the whole group would be quadratic.
            for identity in sorted(groups[proposal.group]):
                if str(proposal.id) != identity:
                    require_proposal(identity, {**reason(proposal, "joint_group", str(by_id[identity].record_id)),
                                                "group": proposal.group})

        dependencies = {str(identity) for identity in proposal.dependencies}
        links = {str(link["target"]) for link in proposal.payload["links"]}
        for kind, targets in (("dependency", dependencies), ("link", links)):
            for target in sorted(targets):
                member = by_record.get(target)
                identity = str(member.id) if member is not None else None
                if target in active and (kind == "link" or member is not None and member.decision == "saved"):
                    continue
                if identity in closure:
                    # Keep direct reasons even for already-discovered added rows.
                    if identity not in selected and identity != str(proposal.id):
                        reasons[identity].append(reason(proposal, kind, target))
                    continue
                if member is not None and member.decision != "saved":
                    require_proposal(identity, reason(proposal, kind, target))
                    continue
                if target not in active:
                    unresolved.append({**reason(proposal, kind, target), "code": "missing_active_record",
                                       "target_proposal_id": identity})
                if kind == "dependency" and member is None:
                    # An active record alone cannot satisfy the second save
                    # check for explicit or inferred proposal dependencies.
                    unresolved.append({**reason(proposal, kind, target), "code": "missing_required_proposal",
                                       "target_proposal_id": None})

    additional = [{**row(identity), "reasons": reasons[identity]}
                  for identity in sorted(closure - selected)]
    non_approved = [row(identity) for identity in sorted(closure)
                    if by_id[identity].decision not in ("accept", "open")]
    return {"scope": "structural_dependency_preview",
            "selected_count": len(selected), "selected_ids": sorted(selected),
            "closure_count": len(closure), "closure_ids": sorted(closure),
            "additional_count": len(additional), "additional": additional,
            "selection_missing": sorted(missing), "unresolved": unresolved, "non_approved": non_approved,
            "structural_complete": not bool(missing or unresolved),
            "requires_fresh_save_check": True}
