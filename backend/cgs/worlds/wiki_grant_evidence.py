"""Read the evidence for a published grant phase without assuming a missing result means outside."""

from dataclasses import dataclass

from django.db.models import Q

from .models import WikiAnalysisContext, WikiGrantEvaluation, WikiGrantTemporalProof, WikiRetentionEvaluation, WikiRuleRevision


@dataclass(frozen=True)
class GrantPhaseEvidence:
    evaluation: WikiGrantEvaluation | WikiRetentionEvaluation | None
    status: str
    availability: str


def _unavailable(reason):
    return GrantPhaseEvidence(None, "unresolved", reason)


def _proof_availability(wiki, grant, evaluation, phase):
    from .wiki_authority_grants import AUTHORITY_GRANT_PROFILE
    from .wiki_temporal import TemporalProfileExceeded
    from .wiki_temporal_grants import GRANT_PROOF_PROFILE, grant_needs_history

    proofs = WikiGrantTemporalProof.objects.filter(grant=grant, phase=phase, source_edit=evaluation.source_edit)
    if evaluation.temporal_proof_id is None:
        if proofs.exists():
            return "proof_unavailable"
        try:
            required = grant_needs_history(grant, phase, grant.learned_at if phase == "acquisition" else None)
        except (TemporalProfileExceeded, ValueError, KeyError, TypeError):
            return "unsupported"
        return "proof_unavailable" if required else "verified"

    proof = proofs.filter(pk=evaluation.temporal_proof_id).values(
        "profile", "snapshot__kind", "snapshot__profile", "snapshot__version", "snapshot__world",
        "snapshot__purpose", "snapshot__grant__id",
    ).first()
    if proof is None:
        return "proof_unavailable"
    if ((proof["snapshot__version"], proof["profile"]) not in
            ((1, GRANT_PROOF_PROFILE), (2, AUTHORITY_GRANT_PROFILE)) or proof["profile"] != proof["snapshot__profile"]):
        return "unsupported"
    if (proof["snapshot__kind"], proof["snapshot__world"], proof["snapshot__purpose"], proof["snapshot__grant__id"]) != (
            "canonical_grant_phase_proof", str(wiki.pk), phase, str(grant.pk)):
        return "proof_unavailable"
    return "verified"


def current_grant_phase(wiki, grant, phase, tick):
    """Keep absence, a verified outside result, and an unavailable projection distinct."""
    acquisition = phase == "acquisition"
    evaluations = grant.evaluations if acquisition else grant.retention_evaluations
    rows = evaluations.filter(source_edit__lte=wiki.edit_counter)
    order = ("-source_edit", "id") if acquisition else ("-source_edit", "from_tick", "id")
    metadata = ("id", "status", "source_edit", "temporal_proof_id")
    fields = (*metadata, "learned_at") if acquisition else (*metadata, "from_tick", "until_tick")
    head = rows.only(*fields).order_by(*order).first()
    expected = WikiAnalysisContext.objects.filter(wiki=wiki, consumer=phase, identity=grant.pk,
        source_edit__lte=wiki.edit_counter).values("evaluation_id").first()
    if expected is not None and expected["evaluation_id"] != (head.pk if head else None):
        return _unavailable("generation_unavailable")
    if head is None:
        has_rules = WikiRuleRevision.objects.filter(family__entry_id=grant.ability_id,
            definition__purpose=phase, source_edit__lte=wiki.edit_counter).exists()
        return _unavailable("evaluation_unavailable") if has_rules else GrantPhaseEvidence(None, "outside", "rule_free")
    if acquisition:
        if head.learned_at != grant.learned_at:
            return _unavailable("generation_unavailable")
        selected = head
    else:
        matching = list(rows.filter(Q(until_tick__isnull=True) | Q(until_tick__gt=tick),
            source_edit=head.source_edit, from_tick__lte=tick).only(*fields).order_by("from_tick", "id")[:2])
        if len(matching) != 1:
            return _unavailable("interval_unavailable" if not matching else "ambiguous_interval")
        selected = matching[0]
    if selected.status not in ("outside", "passed", "failed", "unresolved"):
        return _unavailable("unsupported")
    availability = _proof_availability(wiki, grant, selected, phase)
    return GrantPhaseEvidence(selected, selected.status, availability) if availability == "verified" else _unavailable(availability)
