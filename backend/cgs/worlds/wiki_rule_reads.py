"""Dated author-side evidence for the W2 rating prerequisite evaluator."""

from decimal import Decimal

from django.db import connection, transaction

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiQuestAward, WikiWorld
from .wiki import at_tick, wiki_access
from .wiki_records import effective_values
from .wiki_rule_eligibility import QuestEvidence, RatingEvidence, check_ratings, compile_rating_requirements
from .wiki_schema import ACTORS


def read_effective_ratings(holder, at, trait_ids):
    facts = at_tick(
        WikiAssertion.objects.filter(entry=holder, field__in=(
            "actual_rating", "character_class", "species", "extra_class",
        )),
        at,
    )
    values = [
        value for value in effective_values(holder, facts, at, evidence_field="actual_rating")
        if value["field"] == "actual_rating" and value.get("qualifier_id") in trait_ids
    ]
    ids = {fact_id for value in values for fact_id in value["assertion_ids"]}
    records = WikiAssertion.objects.filter(entry__wiki_id=holder.wiki_id, pk__in=ids)
    snapshots = {
        str(fact.pk): RatingEvidence(
            str(fact.pk), str(fact.entry_id), fact.value, fact.from_tick, fact.until_tick, fact.source,
            str(fact.citation_id) if fact.citation_id else None,
        )
        for fact in records
    }
    evidence = {
        value["qualifier_id"]: tuple(snapshots[fact_id] for fact_id in value["assertion_ids"])
        for value in values
    }
    ratings = {
        value["qualifier_id"]: Decimal(value["value"])
        for value in values if value["state"] == "value"
    }
    return ratings, evidence


def read_quest_evidence(requirements, ability_id, holder, at):
    if requirements.quest_issuer is None:
        return None
    issuer_id, issuer_kind = requirements.quest_issuer
    award = at_tick(WikiQuestAward.objects.filter(
        ability_id=ability_id, ability__wiki_id=holder.wiki_id, holder=holder,
        issuer_id=issuer_id, issuer__kind=issuer_kind, issuer__wiki_id=holder.wiki_id,
        source__wiki_id=holder.wiki_id, source__kind="source",
    ), at).order_by("-from_tick", "pk").first()
    if award is None:
        return None
    return QuestEvidence(str(award.pk), str(award.issuer_id), str(award.source_id), award.from_tick, award.until_tick)


def evaluate_author_rating_requirements(
    world_id, account_id, holder_id, at, expression, *, expected_edit=None, ability_id=None,
    definition=None, revision_id=None, provider_profile=None,
):
    """Resolve rating clauses against the same dated values shown in the author Wiki."""
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        if expected_edit is not None:
            edit = WikiWorld.objects.filter(pk=world_id).values_list("edit_counter", flat=True).first() or 0
            if edit != expected_edit:
                raise CgsError(409, "STALE_WIKI", "This Wiki changed before you previewed.", conflict_revision=edit)
        entries = WikiEntry.objects.filter(wiki_id=world_id)
        if ability_id is not None and not entries.filter(pk=ability_id, kind=WikiEntry.Kind.ABILITY).exists():
            raise resource_unavailable()
        holder = entries.filter(pk=holder_id, kind__in=ACTORS).first()
        if holder is None:
            raise resource_unavailable()

        requirements = compile_rating_requirements(expression)
        trait_ids = {requirement.trait_id for requirement in requirements.conditions}
        traits = entries.filter(kind="trait", pk__in=trait_ids).values_list("pk", flat=True)
        if set(map(str, traits)) != trait_ids:
            raise resource_unavailable()

        if requirements.quest_issuer is not None:
            issuer_id, issuer_kind = requirements.quest_issuer
            if not entries.filter(pk=issuer_id, kind=issuer_kind).exists():
                raise resource_unavailable()
        award = read_quest_evidence(requirements, ability_id, holder, at)
        from .wiki_temporal_eligibility import AUTHOR_RATING_PROFILE, LEGACY_AUTHOR_RATING_PROFILE
        if provider_profile not in (None, AUTHOR_RATING_PROFILE, LEGACY_AUTHOR_RATING_PROFILE):
            raise ValueError("Retain the pinned author-rating provider.")
        if provider_profile != LEGACY_AUTHOR_RATING_PROFILE:
            from .wiki_fixed_temporal import slot_has_history, world_has_history
            wiki = holder.wiki
            if world_has_history(wiki) and any(slot_has_history(wiki, holder, "actual_rating", trait, tick=at) for trait in sorted(trait_ids)):
                from .wiki_temporal_eligibility import evaluate_temporal_rating_requirements
                return evaluate_temporal_rating_requirements(holder, account_id, wiki.edit_counter, at, expression, award,
                    definition=definition, revision_id=revision_id)
        ratings, evidence = read_effective_ratings(holder, at, trait_ids)
        return check_ratings(requirements, ratings.get, award, evidence=evidence)
