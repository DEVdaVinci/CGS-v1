"""An author-created pending proposal to support a targeted graph repair."""

from django.db import transaction

from cgs.api import resource_unavailable
from .access import session_for
from .contracts import KINDS, ContractError, quote_anchors, validate_content
from .models import AuthoringProposal, AuthoringReceipt, AuthoringRun
from .services import check_receipt, conflict, current_run_basis, invalid, record_decision, uuid_value


def _selected_evidence(support, proposals, sources):
    if not isinstance(support, list) or not support or len(support) > 1000:
        raise invalid("Select exact source evidence for the supporting proposal.")
    by_id = {str(proposal.pk): proposal for proposal in proposals}
    anchors, selections = {}, []
    for item in support:
        if (not isinstance(item, dict) or set(item) != {"proposal_id", "review_revision", "evidence_ids"} or
                type(item["review_revision"]) is not int or not isinstance(item["evidence_ids"], list) or
                not item["evidence_ids"] or len(item["evidence_ids"]) > 5000 or
                not all(isinstance(identity, str) and len(identity) == 64 for identity in item["evidence_ids"]) or
                len(set(item["evidence_ids"])) != len(item["evidence_ids"])):
            raise invalid("Select exact source evidence and its current proposal revision.")
        identity = str(uuid_value(item["proposal_id"]))
        if any(row["proposal_id"] == identity for row in selections):
            raise invalid("Select each supporting proposal only once.")
        proposal = by_id.get(identity)
        if not proposal:
            raise resource_unavailable()
        if proposal.decision in ("saved", "reject") or proposal.review_revision != item["review_revision"]:
            raise conflict("The supporting proposal is no longer available at that review revision.")
        available, conflicting = {}, set()
        for anchor in proposal.evidence:
            if isinstance(anchor, dict) and isinstance(anchor.get("id"), str):
                evidence_id = anchor["id"]
                if evidence_id in available and anchor != available[evidence_id]:
                    conflicting.add(evidence_id)
                available[evidence_id] = anchor
        for evidence_id in item["evidence_ids"]:
            if evidence_id in conflicting:
                raise invalid("The selected evidence identity has inconsistent stored values.")
            anchor = available.get(evidence_id)
            source = sources.get(anchor.get("source_id")) if anchor else None
            if (not source or type(anchor.get("start")) is not int or type(anchor.get("end")) is not int or
                    not 0 <= anchor["start"] < anchor["end"] <= len(source.text) or
                    not isinstance(anchor.get("quote"), str) or not isinstance(anchor.get("relation"), str) or
                    source.text[anchor["start"]:anchor["end"]] != anchor["quote"]):
                raise invalid("A selected source locator cannot be verified in the authorized analysis source.")
            try:
                exact = quote_anchors(source, anchor["start"], anchor["end"], anchor["quote"], anchor["relation"])
            except ContractError:
                raise invalid("A selected source locator cannot be verified.") from None
            required = ("id", "support_id", "source_id", "start", "end", "quote", "relation")
            if (len(exact) != 1 or any(anchor.get(key) != exact[0].get(key) for key in required) or
                    any(key not in exact[0] or value != exact[0][key] for key, value in anchor.items())):
                raise invalid("A selected source locator differs from the verified source.")
            if evidence_id in anchors and anchors[evidence_id] != anchor:
                raise invalid("The selected evidence identity has inconsistent stored values.")
            anchors[evidence_id] = anchor
        selections.append({"proposal_id": identity, "review_revision": item["review_revision"],
                           "evidence_ids": list(item["evidence_ids"])})
    return list(anchors.values()), selections


def create_repair_proposal(owner, session_id, run_id, key, data):
    """Create pending local author content, keeping the model inventory untouched."""
    from .repair_review import graph_review_token

    with transaction.atomic():
        session = session_for(owner, session_id, capability={"read_source", "delegate_draft"}, lock=True)
        workspace = session.workspace
        run = session.runs.select_for_update().filter(pk=run_id).first()
        if not run:
            raise resource_unavailable()
        old, digest = check_receipt(workspace, key, "create_repair_proposal", {**data, "run_id": str(run_id),
                                                                            "session_id": str(session.pk)})
        if old:
            return old.result
        if run.state != AuthoringRun.State.COMPLETE:
            raise resource_unavailable()
        current_run_basis(run)
        proposals = list(run.proposals.select_for_update().order_by("created_at", "id"))
        records = list(workspace.records.select_for_update().filter(active=True).order_by("id"))
        if data.get("snapshot_token") != graph_review_token(run, workspace, proposals, records):
            raise conflict("The relationship review changed. Recheck the graph and select current evidence.")
        kind, payload = data.get("kind"), data.get("payload")
        if kind not in KINDS:
            raise invalid("Choose a supporting proposal kind.")
        try:
            validate_content(payload)
        except ContractError:
            raise invalid("Check the supporting proposal's fields.") from None
        origin = data.get("feedback_origin")
        if "feedback_origin" in data:
            if (not isinstance(origin, dict) or set(origin) != {"index", "digest"}
                    or type(origin["index"]) is not int or not isinstance(origin["digest"], str)
                    or len(origin["digest"]) != 64 or kind != "question" or payload["commitment"] != "open"):
                raise invalid("Create an open question from the current unresolved feedback.")
            from .feedback_review import feedback_question_preview
            preview = feedback_question_preview(owner, session.pk, run.pk, origin["index"])
            if (not preview["available"] or preview.get("feedback_origin") != origin
                    or preview["snapshot_token"] != data["snapshot_token"]
                    or preview["support"] != data.get("support")):
                raise conflict("The feedback question or supporting evidence has changed. Reopen its current review.")
        sources = {str(source.pk): source for source in session.sources.filter(pk__in=run.source_ids)}
        anchors, selections = _selected_evidence(data.get("support"), proposals, sources)
        existing = {str(record.pk) for record in records}
        possible = {str(proposal.record_id) for proposal in proposals if proposal.decision != "reject"}
        references = {link["target"] for link in payload["links"]}
        if references - (existing | possible):
            raise invalid("Choose linked existing records or proposals within this analysis.")
        marker = {"relation": "author_revision", "author_id": str(owner.pk), "review_revision": 0,
                  "purpose": "repair_supporting_proposal", "source_proposals": selections}
        if origin is not None:
            marker["feedback_origin"] = origin
        evidence = [*anchors, marker]
        proposal = AuthoringProposal.objects.create(run=run, kind=kind, operation="create", payload=payload,
            original=payload, evidence=evidence, dependencies=sorted(references & possible))
        record_decision(proposal, "author_supporting_proposal")
        result = {"proposal_id": str(proposal.pk), "record_id": str(proposal.record_id), "run_id": str(run.pk),
                  "session_id": str(session.pk), "review_revision": proposal.review_revision}
        AuthoringReceipt.objects.create(workspace=workspace, key=key, operation="create_repair_proposal", digest=digest, result=result)
        return result
