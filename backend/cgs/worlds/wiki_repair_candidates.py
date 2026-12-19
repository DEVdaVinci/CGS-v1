"""The documented acquired, active holder criterion for assignment repairs."""
from django.db.models import OuterRef, Q, Subquery

from .models import WikiGrantEvaluation, WikiLearnedAbility


def replacement_grants(grant, tick):
    latest = WikiGrantEvaluation.objects.filter(grant_id=OuterRef("pk")).order_by("-source_edit")
    return WikiLearnedAbility.objects.filter(ability_id=grant.ability_id,
        character__wiki_id=grant.character.wiki_id, learned_at__lte=tick).filter(
            Q(ended_at__isnull=True) | Q(ended_at__gt=tick)).exclude(pk=grant.pk).annotate(
                checked_status=Subquery(latest.values("status")[:1])).filter(checked_status="passed").select_related("character")
