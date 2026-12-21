"""Read-only preparation of a source-grounded, unresolved feedback question."""

from hashlib import sha256

from django.db import transaction

from cgs.api import CgsError, resource_unavailable
from .access import session_for
from .analysis import READ_STAGES, run_readings
from .contracts import ContractError, FEEDBACK_V4, canonical, quote_anchors, validate
from .models import AuthoringProposal, AuthoringRun
from .repair_proposal import _selected_evidence
from .repair_review import graph_review_token
from .services import current_run_basis
from .question_materialization import feedback_question_payload as _question_payload


QUESTION_ACTIONS = {"author_clarification", "context_review", "outside_source"}
ANCHOR_FIELDS = ("id", "support_id", "source_id", "start", "end", "quote", "relation")


def _unavailable(reason):
    return {"available": False, "reason": reason}


def _exact(anchor, source, region):
    if (not isinstance(anchor, dict) or anchor.get("source_id") != str(source.pk)
            or type(anchor.get("start")) is not int or type(anchor.get("end")) is not int
            or not region.start <= anchor["start"] < anchor["end"] <= region.end <= len(source.text)
            or anchor.get("relation") not in ("supports", "qualifies", "opposes", "supersedes")
            or not isinstance(anchor.get("quote"), str)
            or source.text[anchor["start"]:anchor["end"]] != anchor["quote"]):
        return False
    try:
        exact = quote_anchors(source, anchor["start"], anchor["end"], anchor["quote"], anchor["relation"])
    except ContractError:
        return False
    return (len(exact) == 1 and all(anchor.get(key) == exact[0].get(key) for key in ANCHOR_FIELDS)
            and all(key in exact[0] and exact[0][key] == value for key, value in anchor.items()))


def _reading_anchors(run, reading_ids, sources):
    regions = {region.ordinal: region for region in run.regions.filter(
        stage__in=READ_STAGES, completed_at__isnull=False, source_id__in=sources)}
    readings = {}
    for reading in run_readings(run):
        key = reading.get("key")
        if key not in reading_ids:
            continue
        if key in readings:
            raise ContractError("ambiguous_feedback_reading")
        region = regions.get(reading.get("source_region"))
        source = sources.get(str(region.source_id)) if region else None
        anchors = reading.get("evidence")
        if (not source or not isinstance(anchors, list) or not anchors
                or any(not _exact(anchor, source, region) for anchor in anchors)):
            raise ContractError("unverified_feedback_reading")
        readings[key] = anchors
    if set(readings) != reading_ids:
        raise ContractError("missing_feedback_reading")
    return readings


def _donor_support(readings, proposals):
    """Select each shared exact anchor once while covering every reading."""
    donors = {}
    for proposal in proposals:
        if proposal.decision in (AuthoringProposal.Decision.SAVED, AuthoringProposal.Decision.REJECT):
            continue
        available, conflicting = {}, set()
        for anchor in proposal.evidence:
            if not isinstance(anchor, dict) or not isinstance(anchor.get("id"), str):
                continue
            identity = anchor["id"]
            if identity in available and available[identity] != anchor:
                conflicting.add(identity)
            available[identity] = anchor
        for identity in available.keys() - conflicting:
            donors.setdefault(identity, []).append((proposal, available[identity]))

    selected, used = {}, set()
    for anchors in readings.values():
        covered = False
        for anchor in anchors:
            identity = anchor["id"]
            for proposal, donor in donors.get(identity, []):
                if anchor != donor:
                    continue
                covered = True
                if identity not in used:
                    entry = selected.setdefault(str(proposal.pk), {
                        "proposal_id": str(proposal.pk), "review_revision": proposal.review_revision,
                        "evidence_ids": [],
                    })
                    entry["evidence_ids"].append(identity)
                    used.add(identity)
                break
        if not covered:
            raise ContractError("missing_feedback_donor")
    return list(selected.values())


def feedback_question_preview(owner, session_id, run_id, index):
    """Describe a possible pending question without creating or resolving it."""
    with transaction.atomic():
        try:
            session = session_for(owner, session_id, capability={"read_source", "delegate_draft"}, lock=True)
            run = session.runs.select_for_update().filter(pk=run_id, state=AuthoringRun.State.COMPLETE).first()
            if not run:
                raise resource_unavailable()
            current_run_basis(run)
        except CgsError as error:
            if error.status_code == 403:
                raise resource_unavailable() from None
            raise

        feedback = run.report.get("feedback")
        if not isinstance(feedback, list) or type(index) is not int or not 0 <= index < len(feedback):
            return _unavailable("The current analysis does not contain this feedback item.")
        item = feedback[index]
        try:
            validate(FEEDBACK_V4, item)
        except ContractError:
            return _unavailable("This feedback item has no supported unresolved question.")
        if (item["action"] not in QUESTION_ACTIONS or item["requires_recheck"] or item["reread_reading_ids"]
                or item["reread_question"] or item["reread_reason"] != "none"):
            return _unavailable("This feedback item has no supported unresolved question.")
        reading_ids = set(item["reading_ids"])
        if not reading_ids:
            return _unavailable("The feedback item has no referenced source readings.")

        sources = {str(source.pk): source for source in session.sources.filter(pk__in=run.source_ids)}
        if set(sources) != set(run.source_ids) or any(sha256(source.text.encode()).hexdigest() != source.digest
                                                    for source in sources.values()):
            return _unavailable("The analysis source basis cannot be verified.")
        workspace = session.workspace
        proposals = list(run.proposals.select_for_update().order_by("created_at", "id"))
        origin = {"index": index, "digest": sha256(canonical(item).encode()).hexdigest()}
        materialized = next((entry for entry in run.report.get("materialized_feedback_questions", [])
                             if entry.get("digest") == origin["digest"]), None)
        if materialized and any(str(proposal.record_id) == materialized.get("record_id") for proposal in proposals):
            return _unavailable("An exact review question is already included for this feedback item.")
        if any(isinstance(anchor, dict) and anchor.get("purpose") == "repair_supporting_proposal"
               and anchor.get("feedback_origin") == origin for proposal in proposals for anchor in proposal.evidence):
            return _unavailable("A review question has already been created for this feedback item.")
        records = list(workspace.records.select_for_update().filter(active=True).order_by("id"))
        if materialized and any(str(record.pk) == materialized.get("saved_record_id") and record.kind == "question"
                                and record.payload.get("commitment") == "open"
                                and record.payload.get("description") == _question_payload(item)["description"] for record in records):
            return _unavailable("An exact open review question already exists in saved material.")
        try:
            readings = _reading_anchors(run, reading_ids, sources)
            support = _donor_support(readings, proposals)
            evidence, support = _selected_evidence(support, proposals, sources)
            payload = _question_payload(item)
        except (ContractError, KeyError, TypeError, ValueError, CgsError):
            return _unavailable("Each referenced reading needs exact evidence on a current unsaved proposal.")
        return {"available": True, "reason": "", "snapshot_token": graph_review_token(run, workspace, proposals, records),
                "support": support, "evidence": evidence, "kind": "question", "payload": payload,
                "feedback_origin": origin}
