"""Read the evidence for a published grant phase without assuming a missing result means outside."""

from collections import defaultdict
from dataclasses import dataclass

from django.db.models import Q

from .models import WikiAnalysisContext, WikiGrantEvaluation, WikiGrantTemporalProof, WikiRetentionEvaluation, WikiRuleRevision


PROOF_FIELDS = ("profile", "snapshot__kind", "snapshot__profile", "snapshot__version", "snapshot__world",
    "snapshot__purpose", "snapshot__grant__id")
NO_CONTEXT = object()


@dataclass(frozen=True)
class GrantPhaseEvidence:
    evaluation: WikiGrantEvaluation | WikiRetentionEvaluation | None
    status: str
    availability: str


def _unavailable(reason):
    return GrantPhaseEvidence(None, "unresolved", reason)


def _proof_availability(wiki, grant, evaluation, phase, stored_proofs=None):
    from .wiki_authority_grants import AUTHORITY_GRANT_PROFILE
    from .wiki_temporal import TemporalProfileExceeded
    from .wiki_temporal_grants import GRANT_PROOF_PROFILE, grant_needs_history

    if stored_proofs is None:
        proofs = WikiGrantTemporalProof.objects.filter(grant=grant, phase=phase, source_edit=evaluation.source_edit)
    else:
        proofs = stored_proofs.get((grant.pk, phase, evaluation.source_edit), {})
    if evaluation.temporal_proof_id is None:
        if (proofs.exists() if stored_proofs is None else bool(proofs)):
            return "proof_unavailable"
        try:
            required = grant_needs_history(grant, phase, grant.learned_at if phase == "acquisition" else None)
        except (TemporalProfileExceeded, ValueError, KeyError, TypeError):
            return "unsupported"
        return "proof_unavailable" if required else "verified"

    proof = (proofs.filter(pk=evaluation.temporal_proof_id).values(*PROOF_FIELDS).first()
        if stored_proofs is None else proofs.get(evaluation.temporal_proof_id))
    if proof is None:
        return "proof_unavailable"
    if ((proof["snapshot__version"], proof["profile"]) not in
            ((1, GRANT_PROOF_PROFILE), (2, AUTHORITY_GRANT_PROFILE)) or proof["profile"] != proof["snapshot__profile"]):
        return "unsupported"
    if (proof["snapshot__kind"], proof["snapshot__world"], proof["snapshot__purpose"], proof["snapshot__grant__id"]) != (
            "canonical_grant_phase_proof", str(wiki.pk), phase, str(grant.pk)):
        return "proof_unavailable"
    return "verified"


def _checked_phase(wiki, grant, phase, head_id, expected, matching, has_rules, stored_proofs=None):
    if expected is not NO_CONTEXT and expected != head_id:
        return _unavailable("generation_unavailable")
    if head_id is None:
        return _unavailable("evaluation_unavailable") if has_rules() else GrantPhaseEvidence(None, "outside", "rule_free")
    if len(matching) != 1:
        return _unavailable("interval_unavailable" if not matching else "ambiguous_interval")
    selected = matching[0]
    if phase == "acquisition" and selected.learned_at != grant.learned_at:
        return _unavailable("generation_unavailable")
    if selected.status not in ("outside", "passed", "failed", "unresolved"):
        return _unavailable("unsupported")
    availability = _proof_availability(wiki, grant, selected, phase, stored_proofs)
    return GrantPhaseEvidence(selected, selected.status, availability) if availability == "verified" else _unavailable(availability)


def current_grant_phase(wiki, grant, phase, tick):
    """Keep absence, a verified outside result, and an unavailable projection distinct."""
    acquisition = phase == "acquisition"
    evaluations = grant.evaluations if acquisition else grant.retention_evaluations
    rows = evaluations.filter(source_edit__lte=wiki.edit_counter)
    order = ("-source_edit", "id") if acquisition else ("-source_edit", "from_tick", "id")
    metadata = ("id", "status", "source_edit", "temporal_proof_id")
    fields = (*metadata, "learned_at") if acquisition else (*metadata, "from_tick", "until_tick")
    head = rows.only(*fields).order_by(*order).first()
    context = WikiAnalysisContext.objects.filter(wiki=wiki, consumer=phase, identity=grant.pk,
        source_edit__lte=wiki.edit_counter).values("evaluation_id").first()
    matching = [head] if head else []
    if head and not acquisition:
        matching = list(rows.filter(Q(until_tick__isnull=True) | Q(until_tick__gt=tick),
            source_edit=head.source_edit, from_tick__lte=tick).only(*fields).order_by("from_tick", "id")[:2])
    return _checked_phase(wiki, grant, phase, head.pk if head else None, context["evaluation_id"] if context else NO_CONTEXT,
        matching, lambda: WikiRuleRevision.objects.filter(family__entry_id=grant.ability_id,
            definition__purpose=phase, source_edit__lte=wiki.edit_counter).exists())


def article_grant_phases(wiki, grants):
    """Resolve the current labels separately from archived evidence on the article."""
    phases = []
    source_edits = set()
    for grant in grants:
        acquisition = grant.history_acquisition[:1]
        retention = [row for row in grant.history_retention if row.source_edit == grant.current_retention_source][:2]
        phases.extend(((grant, "acquisition", acquisition[0].pk if acquisition else None, acquisition, grant.acquisition_required),
            (grant, "retention", grant.current_retention_id, retention, grant.retention_required)))
        source_edits.update(row.source_edit for row in (*acquisition, *retention))
    identities = [grant.pk for grant in grants]
    expected = {(entity, phase): identity for entity, phase, identity in WikiAnalysisContext.objects.filter(
        wiki=wiki, consumer__in=("acquisition", "retention"), identity__in=identities,
        source_edit__lte=wiki.edit_counter).values_list("identity", "consumer", "evaluation_id")}
    proofs = defaultdict(dict)
    for proof in WikiGrantTemporalProof.objects.filter(grant_id__in=identities, source_edit__in=source_edits).values(
            "pk", "grant_id", "phase", "source_edit", *PROOF_FIELDS):
        proofs[(proof["grant_id"], proof["phase"], proof["source_edit"])][proof["pk"]] = proof
    resolved = {}
    for grant, phase, head_id, rows, required in phases:
        key = grant.pk, phase
        result = _checked_phase(wiki, grant, phase, head_id, expected.get(key, NO_CONTEXT), rows, lambda: required, proofs)
        resolved[key] = {"source_edit": rows[0].source_edit if rows else (
            grant.current_retention_source if phase == "retention" else None),
            "evaluation_id": str(result.evaluation.pk) if result.evaluation else None,
            "status": result.status, "evidence_state": result.availability}
    return resolved
