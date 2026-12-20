"""Read-only graph repair review of the current authorized authoring basis."""
from django.db import transaction

from cgs.api import resource_unavailable
from .access import session_for
from .claim_shadow import claim_basis_digest
from .graph_repair_queue import build_graph_repair_queue
from .models import AuthoringProposal, AuthoringRun
from .semantic_review import affected_proposals, proposal_order_questions
from .services import current_run_basis


def _identity(value):
    return str(value) if value is not None else None


def graph_review_token(run, workspace, proposals, records):
    """Bind a support lookup to the exact current, locked review inventory.

    Pass all proposals for the run (including saved and rejected) and all
    active records in its workspace. Callers hold the ordinary session/run
    locks and check current_run_basis before using this token. The digest
    contains no source text beyond the exact already-attached evidence.
    """
    proposal_basis = [{
        "id": str(p.pk), "record_id": str(p.record_id), "decision": p.decision,
        "review_revision": p.review_revision, "kind": p.kind, "operation": p.operation,
        "payload": p.payload, "original": p.original, "evidence": p.evidence, "before": p.before,
        "expected_revision": p.expected_revision, "dependencies": p.dependencies,
        "explicit_dependencies": p.explicit_dependencies, "group": p.group,
        "canonical_id": _identity(p.canonical_id), "canonical_kind": p.canonical_kind,
    } for p in sorted(proposals, key=lambda p: (p.created_at, str(p.pk)))]
    record_basis = [{
        "id": str(r.pk), "kind": r.kind, "revision": r.revision, "payload": r.payload,
        "evidence": r.evidence, "active": r.active, "canonical_id": _identity(r.canonical_id),
        "canonical_kind": r.canonical_kind,
    } for r in sorted(records, key=lambda r: str(r.pk))]
    return claim_basis_digest({
        "version": 1, "run": str(run.pk), "state": run.state, "generation": str(run.generation),
        "session": str(run.session_id), "session_revision": run.session.revision,
        "source_revision": run.source_revision, "source_ids": run.source_ids,
        "run_workspace_revision": run.workspace_revision, "review_workspace_revision": run.review_workspace_revision,
        "wiki_revision": run.wiki_revision, "authority": run.authority,
        "workspace": str(workspace.pk), "owner": str(workspace.owner_id), "world": _identity(workspace.world_id),
        "workspace_revision": workspace.revision, "proposals": proposal_basis, "records": record_basis,
    })


def _candidate(proposal):
    payload = proposal.payload
    row = dict(payload) if isinstance(payload, dict) else {"invalid_payload": payload}
    record_id = str(proposal.record_id)
    row.update(key=record_id, kind=proposal.kind, operation=proposal.operation,
               target=record_id if proposal.operation == "update" else "", expected_revision=proposal.expected_revision,
               requires=proposal.dependencies, group=proposal.group, explicit_dependencies=proposal.explicit_dependencies)
    if proposal.operation == "update":
        row["before"] = proposal.before
    row["evidence"] = proposal.evidence
    return row


def _target_summary(identity, proposals, records):
    if not isinstance(identity, str):
        return None
    proposal = proposals.get(identity)
    record = records.get(identity)
    item = proposal or record
    if item is None:
        return {"id": identity, "title": "", "kind": "", "domain": "unknown"}
    title, domain = _label(item)
    result = {"id": identity, "title": title, "kind": item.kind, "domain": domain}
    if proposal:
        result["proposal_id"] = str(proposal.pk)
    return result


def _label(item):
    payload = item.payload if isinstance(item.payload, dict) else {}
    title, time = payload.get("title"), payload.get("time")
    domain = time.get("domain") if isinstance(time, dict) else None
    return title if isinstance(title, str) else "", domain if domain in ("world", "presentation", "unknown") else "unknown"


def _root(proposal, reason_codes, *, link_index=None, link=None, target=None):
    title, domain = _label(proposal)
    return {"proposal_id": str(proposal.pk), "record_id": str(proposal.record_id), "review_revision": proposal.review_revision,
            "title": title, "kind": proposal.kind, "domain": domain,
            "link_index": link_index, "link": link, "target": target, "reason_codes": list(dict.fromkeys(reason_codes)),
            "evidence": proposal.evidence}


def _order_review(active, sources, proposals):
    by_id = {str(proposal.record_id): proposal for proposal in active}

    result = []
    impacts = {}
    for finding in proposal_order_questions(active, sources):
        owner, target, question = (by_id[finding[field]] for field in ("owner", "target", "question"))
        index = finding["link_index"]
        root = _root(owner, ["open_order_question"], link_index=index, link=owner.payload["links"][index],
                     target=_target_summary(str(target.record_id), by_id, {}))
        root["question"] = _target_summary(str(question.record_id), by_id, {})
        root["question_evidence"] = question.evidence
        root["target_evidence"] = target.evidence
        if owner.pk not in impacts:
            pending = [proposal for proposal in proposals
                       if proposal.pk != owner.pk and proposal.decision != AuthoringProposal.Decision.SAVED]
            affected = affected_proposals(pending, {str(owner.record_id)}, {owner.group} - {""})
            impacts[owner.pk] = [{"proposal_id": str(proposal.pk), "title": _label(proposal)[0]}
                                 for proposal in affected if proposal.decision in ("accept", "open")]
        root["review_again"] = impacts[owner.pk]
        result.append(root)
    return result


def _compact_review(run, workspace, proposals, records):
    active = [p for p in proposals if p.decision not in (AuthoringProposal.Decision.SAVED,
                                                          AuthoringProposal.Decision.REJECT)]
    by_record = {str(p.record_id): p for p in active}
    saved = {str(r.pk): r for r in records}
    satisfied = [str(p.record_id) for p in proposals
                 if p.decision == AuthoringProposal.Decision.SAVED and str(p.record_id) in saved]
    context = [{"id": str(r.pk), "kind": r.kind, "payload": r.payload, "revision": r.revision} for r in records]
    receipt = build_graph_repair_queue([_candidate(p) for p in active], context, satisfied_dependencies=satisfied)
    roots = []
    for finding in receipt["link_findings"]:
        link = finding["link"]
        target = _target_summary(link.get("target"), by_record, saved) if isinstance(link, dict) else None
        roots.append(_root(by_record[finding["owner_id"]], finding["contract_errors"].values(),
                           link_index=finding["link_index"], link=link, target=target))
    held = []
    for row in receipt["held_owners"]:
        proposal = by_record[row["candidate_id"]]
        held.append({"proposal_id": str(proposal.pk), "record_id": str(proposal.record_id),
                     "title": _label(proposal)[0], "reasons": row["reasons"]})
        # Whole-row failures have no safe individual link replacement. Retain
        # their exact proposal and evidence as distinct review roots.
        non_link = [reason.get("contract_error", reason["code"]) for reason in row["reasons"]
                    if reason["code"] in ("non_link_content_or_structure", "unresolved_proposal_dependency",
                                          "update_non_link_graph_conflict")]
        if non_link:
            roots.append(_root(proposal, non_link))
    return {"snapshot_token": graph_review_token(run, workspace, proposals, records),
            "workspace_revision": workspace.revision, "candidate_count": len(active), "existing_count": len(records),
            "root_count": len(roots), "held_count": len(held),
            "admissible_count": len(receipt["projection"]["candidate_ids"]), "status": receipt["status"],
            "issue": receipt["issue"], "graph_checks": receipt["graph_checks"], "roots": roots, "held": held,
            "order_questions": _order_review(active, set(run.source_ids), proposals),
            "admissible_proposal_ids": [str(by_record[key].pk) for key in receipt["projection"]["candidate_ids"]]}


def graph_review(owner, session_id, run_id):
    """Inspect the exact current complete review without changing any state."""
    with transaction.atomic():
        session = session_for(owner, session_id, capability={"read_source", "delegate_draft"}, lock=True)
        run = session.runs.select_for_update().filter(pk=run_id, state=AuthoringRun.State.COMPLETE).first()
        if not run:
            raise resource_unavailable()
        current_run_basis(run)
        workspace = session.workspace
        proposals = list(run.proposals.select_for_update().order_by("created_at", "id"))
        records = list(workspace.records.select_for_update().filter(active=True).order_by("id"))
        return _compact_review(run, workspace, proposals, records)
