"""Permitted captured evidence; testimony and an actor's stance remain distinct."""
from django.db.models import Exists, F, Func, OuterRef, Q
from .models import WikiDiscovery, WikiEntry, WikiEventReport, WikiObservation
from .wiki_artifact_knowledge import VisibleArtifactReferences
from .wiki_schema import FIELDS


def eligible_observations(observer, learned_by, *, captured_at=None):
    query = WikiObservation.objects.filter(observer=observer, learned_at__lte=learned_by, author_only=False)
    if captured_at is not None:
        query = query.filter(created_at__lte=captured_at)
    public = Q()
    for relation in ("assertion", "claim"):
        branch = Q(**{relation + "__author_only": False, relation + "__entry__author_only": False,
                      relation + "__entry__wiki_id": observer.wiki_id})
        branch &= Q(**{relation + "__qualifier__isnull": True}) | Q(**{
            relation + "__qualifier__author_only": False, relation + "__qualifier__wiki_id": observer.wiki_id})
        if relation == "claim":
            branch &= Q(claim__speaker__isnull=True) | Q(claim__speaker__author_only=False, claim__speaker__wiki_id=observer.wiki_id)
        references = [key for key, field in FIELDS.items() if field.target_kinds]
        branch &= ~Q(**{relation + "__field__in": references}) | Q(_public_value=True)
        public |= branch
    return query.alias(_public_value=VisibleArtifactReferences(
        Func(F("value"), function="jsonb_build_array"), F("observer__wiki_id"))).filter(public).order_by("learned_at", "id")


def known_entry_query(observer, learned_by, *, captured_at=None):
    """SQL knowledge membership, reusable before limits and without materializing history."""
    from .wiki_artifact_knowledge import eligible_artifacts
    observations = eligible_observations(observer, learned_by, captured_at=captured_at)
    discoveries = WikiDiscovery.objects.filter(observer=observer, learned_at__lte=learned_by)
    reports = WikiEventReport.objects.filter(observer=observer, event__wiki_id=observer.wiki_id,
        learned_at__lte=learned_by, author_only=False)
    if captured_at is not None:
        discoveries = discoveries.filter(created_at__lte=captured_at)
        reports = reports.filter(created_at__lte=captured_at)
    refs = eligible_artifacts(observer, learned_by, captured_at=captured_at).filter(
        public_refs__contains=Func(OuterRef("id"), function="jsonb_build_array"))
    visible = Q(pk=observer.pk) | Q(pk__in=discoveries.values("subject_id")) | Q(pk__in=reports.values("known_entries")) | Q(Exists(refs))
    from django.conf import settings
    if settings.WIKI_SIGNAL_WRITES:
        from .wiki_signals import eligible_samples
        samples = eligible_samples(observer, learned_by, captured_at=captured_at)
        visible |= Q(Exists(samples.filter(capture__snapshot__refs__contains=Func(OuterRef("id"), function="jsonb_build_array"))))
    for relation in ("assertion", "claim"):
        for field in ("entry_id", "qualifier_id", *(["speaker_id"] if relation == "claim" else [])):
            visible |= Q(pk__in=observations.values(relation + "__" + field))
        targets = observations.filter(**{relation + "__field__in": [key for key, field in FIELDS.items() if field.target_kinds]})
        # Compare JSON strings in PostgreSQL; malformed values cannot become UUID casts.
        visible |= Q(Exists(targets.filter(value=Func(OuterRef("id"), function="to_jsonb"))))
    return WikiEntry.objects.filter(wiki_id=observer.wiki_id, author_only=False).filter(visible)


def known_entries_for(observer, learned_by, identities, *, captured_at=None):
    return {str(identity) for identity in known_entry_query(observer, learned_by, captured_at=captured_at).filter(
        pk__in=identities).values_list("id", flat=True)}
