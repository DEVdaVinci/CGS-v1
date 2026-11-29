"""Dated author-side evidence for the W2 rating prerequisite evaluator."""

from decimal import Decimal

from django.db import transaction

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import WikiAssertion, WikiEntry, WikiWorld
from .wiki import at_tick, wiki_access
from .wiki_records import effective_values
from .wiki_rule_eligibility import check_ratings, compile_rating_requirements
from .wiki_schema import ACTORS


def evaluate_author_rating_requirements(
    world_id, account_id, holder_id, at, expression, *, expected_edit=None, ability_id=None,
):
    """Resolve rating clauses against the same dated values shown in the author Wiki."""
    with transaction.atomic():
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
        trait_ids = {requirement.trait_id for requirement in requirements}
        traits = entries.filter(kind="trait", pk__in=trait_ids).values_list("pk", flat=True)
        if set(map(str, traits)) != trait_ids:
            raise resource_unavailable()

        # Include the links used to inherit default ratings through W1 definitions.
        facts = at_tick(
            WikiAssertion.objects.filter(entry=holder, field__in=(
                "actual_rating", "character_class", "species", "extra_class",
            )),
            at,
        )
        ratings = {
            value["qualifier_id"]: Decimal(value["value"])
            for value in effective_values(holder, facts, at)
            if value["field"] == "actual_rating" and value["state"] == "value"
        }
        return check_ratings(requirements, ratings.get)
