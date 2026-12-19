"""Explicit disclosure of a grant's dated assessment, separate from private proof."""
from django.db import transaction
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiArtifactObservation, WikiLearnedAbility, WikiWorld
from .services import digest_json
from .wiki import entry_for, reject, wiki_access
from .wiki_grant_evidence import current_grant_phase
from .wiki_work_budget import charge_nodes


USE_PROFILE = "actor-use-v2.3"


def list_grants_for_disclosure(world_id, account_id, holder_id, offset=0):
    wiki_access(world_id, account_id)
    wiki = WikiWorld.objects.get(pk=world_id)
    holder = entry_for(wiki, holder_id)
    from .wiki_schema import ACTORS
    if holder.kind not in ACTORS:
        raise resource_unavailable()
    rows = list(WikiLearnedAbility.objects.filter(character=holder, ability__wiki=wiki).order_by("id").values(
        "id", "ability_id", "ability__name", "learned_at", "ended_at")[offset:offset + 101])
    return {"grants": [{"id": str(row["id"]), "ability": str(row["ability_id"]), "ability_name": row["ability__name"],
        "acquired_at": row["learned_at"], "ended_at": row["ended_at"]} for row in rows[:100]],
        "more": len(rows) > 100, "next_offset": offset + min(100, len(rows))}


def public_disclosure(snapshot):
    return {key: value for key, value in snapshot.items() if not key.startswith("_")}


def capture_grant_assessment(wiki, grant_id, tick):
    grant = WikiLearnedAbility.objects.filter(pk=grant_id, character__wiki=wiki, ability__wiki=wiki).only(
        "id", "character_id", "ability_id", "learned_at", "ended_at").first()
    if grant is None:
        raise resource_unavailable()
    acquisition_phase = current_grant_phase(wiki, grant, "acquisition", grant.learned_at)
    retention_phase = current_grant_phase(wiki, grant, "retention", tick)
    acquisition, retention = acquisition_phase.evaluation, retention_phase.evaluation
    acquisition_status, retention_status = acquisition_phase.status, retention_phase.status
    statuses = {acquisition_status, retention_status}
    status = "failed" if "failed" in statuses else "unresolved" if statuses - {"passed", "outside"} else "passed"
    reason = "GRANT_ASSESSMENT_" + status.upper()
    if tick < grant.learned_at:
        status, reason = "failed", "GRANT_NOT_YET_EFFECTIVE"
    elif grant.ended_at is not None and tick >= grant.ended_at:
        status, reason = "failed", "ACCESS_ENDED"
    snapshot = {"kind": "grant_assessment", "grant": str(grant.pk), "holder": str(grant.character_id),
        "ability": str(grant.ability_id), "acquired_at": grant.learned_at, "ended_at": grant.ended_at,
        "assessment_tick": tick, "acquisition": acquisition_status, "retention": retention_status,
        "status": status, "reason": reason, "_audit": {
            "acquisition_evidence": acquisition_phase.availability, "retention_evidence": retention_phase.availability,
            "acquisition_evaluation": str(acquisition.pk) if acquisition else None,
            "retention_evaluation": str(retention.pk) if retention else None,
            "acquisition_proof": str(acquisition.temporal_proof_id) if acquisition and acquisition.temporal_proof_id else None,
            "retention_proof": str(retention.temporal_proof_id) if retention and retention.temporal_proof_id else None}}
    return grant, snapshot


def preview_grant_disclosure(world_id, account_id, grant_id, tick):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        _, snapshot = capture_grant_assessment(wiki, grant_id, tick)
        public = public_disclosure(snapshot)
        result = {"kind": "grant_assessment_disclosure", "version": 1, "source_edit": wiki.edit_counter,
            "disclosure": public, "digest": digest_json(public)}
        from .wiki_rule_wire import actor_validator
        actor_validator("GrantAssessmentDisclosure").validate(result)
        return result


def prepare_grant_lesson(wiki, observer, command):
    grant, snapshot = capture_grant_assessment(wiki, command["source_id"], command["assessment_tick"])
    if digest_json(public_disclosure(snapshot)) != command["disclosure_digest"]:
        raise CgsError(409, "DISCLOSURE_CHANGED", "The dated assessment changed. Review the disclosure again before saving.")
    if command.get("supersedes"):
        previous = WikiArtifactObservation.objects.filter(pk=command["supersedes"], observer=observer,
            ability_grant=grant, format_version=2, snapshot__kind="grant_assessment",
            snapshot__assessment_tick=command["assessment_tick"]).first()
        if previous is None:
            raise resource_unavailable()
        if previous.author_only and not command["author_only"]:
            reject("PRIVATE_KNOWLEDGE_REFERENCE", "A public lesson cannot expose a protected earlier lesson.")
        if previous.learned_at > command["learned_at"]:
            reject("INVALID_KNOWLEDGE_ORDER", "A replacement assessment cannot be learned before its predecessor.")
        snapshot["supersedes"] = str(previous.pk)
    return grant, snapshot, sorted((str(grant.character_id), str(grant.ability_id)))


def actor_grant_gate(lessons, request, definition, reader, captured, artifacts, holder):
    from .wiki_artifact_knowledge import public_artifact
    if holder is None or holder["kind"] != "character":
        return "GRANT_KNOWLEDGE_REQUIRED", None, []
    rows = lessons.filter(format_version=2, snapshot__kind="grant_assessment", snapshot__holder=holder["id"],
        snapshot__ability=definition["entry"], snapshot__assessment_tick=request["tick"])
    disclosed, replaced, evidence = {}, set(), []
    for row in rows.iterator(chunk_size=16):
        charge_nodes()
        public = public_artifact(row, reader.known)
        identity = str(row.pk)
        disclosed[identity] = public
        if public.get("supersedes"):
            replaced.add(public["supersedes"])
        captured.append(public); artifacts.add(identity)
        reader.known.update(row.public_refs); reader.entries.update(row.public_refs)
        evidence.append({"id": identity, "kind": "artifact_observation"})
    current = [row for identity, row in disclosed.items() if identity not in replaced]
    if not current:
        return "GRANT_KNOWLEDGE_REQUIRED", None, evidence
    statuses = {row["status"] for row in current}
    if len(statuses) != 1 or "unresolved" in statuses or statuses - {"passed", "failed"}:
        return "GRANT_ASSESSMENT_UNRESOLVED", None, evidence
    allowed = statuses == {"passed"}
    return "GRANT_ASSESSMENT_PASSED" if allowed else "GRANT_ASSESSMENT_FAILED", allowed, evidence
