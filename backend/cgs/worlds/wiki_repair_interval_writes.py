"""Explicit evidenced interval corrections; acquisition point edits stay separate."""
from django.db.models import Q

from .models import WikiAssertion
from .wiki import entry_for, reject, typed_assertion
from .wiki_analysis_indexes import Dependencies
from .wiki_repair_writes import ASSERTION_STATE, _state, canonical_repair_time


def interval_time(start, end):
    terms = [{"kind": "lower", "tick": start, "inclusive": True}]
    if end is not None:
        terms.append({"kind": "upper", "tick": end, "inclusive": False})
    return {"kind": "constraints", "terms": terms}


def interval_rating_inventory(wiki, character, qualifier_id, start, end):
    dependencies = Dependencies(wiki)
    dependencies.temporal = True
    sources = dependencies.sources(character, start, end)
    if dependencies.fallback_reason:
        reject("RETENTION_REPAIR_INVENTORY_LIMIT", "The inherited rating inventory needs further bounded analysis before this interval can be corrected.")
    potential = WikiAssertion.objects.filter(entry_id__in=sources).filter(
        Q(field="actual_rating", qualifier_id=qualifier_id) | Q(field__in=("character_class", "species", "extra_class", "inherits_from")))
    potential = potential.filter(Q(until_tick__isnull=True) | Q(until_tick__gt=start))
    if end is not None:
        potential = potential.filter(Q(from_tick__isnull=True) | Q(from_tick__lt=end))
    if potential.filter(from_tick__isnull=True).exists():
        reject("RETENTION_REPAIR_HISTORY_REQUIRED", "Resolve the relevant undated rating or inheritance history before applying a numeric interval correction.")
    private = potential.filter(Q(author_only=True) | Q(entry__author_only=True)).exists()
    current = list(potential.filter(entry=character, field="actual_rating", qualifier_id=qualifier_id).order_by("pk")[:129])
    if len(current) > 128:
        reject("RETENTION_REPAIR_INVENTORY_LIMIT", "This interval overlaps more than 128 rating records; retain the original history and narrow the review.")
    if any(fact.opened_by_id or fact.closed_by_id for fact in current):
        reject("RETENTION_REPAIR_EVENT_HISTORY_REQUIRED", "Review the linked occurrence boundaries before correcting this event-backed rating interval.")
    return current, private


def write_rating_interval(wiki, edit, source, before, start, end):
    subject, qualifier, value = edit["subject"], edit["qualifier"], edit["value"]
    character = entry_for(wiki, subject["id"])
    if (subject["kind"] != "character" or character.kind not in ("person", "organism")
        or edit["field"] != "actual_rating" or edit["action"] != "set"
        or not qualifier or qualifier["kind"] != "trait" or value["kind"] != "quantity"
        or value["unit"] != "rating_level" or canonical_repair_time(edit["effective"]) != canonical_repair_time(interval_time(start, end))
        or end is not None and end <= start):
        reject("INVALID_RETENTION_RATING_REPAIR", "Correct the rating over the exact reviewed continuing-eligibility interval.")
    if source is None:
        reject("REPAIR_SOURCE_REQUIRED", "Choose a source supporting the whole proposed rating interval.")
    arguments = typed_assertion(character, "actual_rating", value["decimal"], qualifier["id"], tick=start)
    current, protected = interval_rating_inventory(wiki, character, qualifier["id"], start, end)
    private = source.author_only or protected
    for fact in current:
        before.append({"kind": "assertion", **_state(fact, ASSERTION_STATE)})
        original = {key: getattr(fact, key) for key in ASSERTION_STATE if key != "id"}
        if fact.from_tick < start:
            WikiAssertion.objects.create(**{**original, "until_tick": start})
        if end is not None and (fact.until_tick is None or fact.until_tick > end):
            WikiAssertion.objects.create(**{**original, "from_tick": end})
        fact.from_tick, fact.until_tick, fact.value = start, end, arguments["value"]
        fact.citation, fact.source, fact.author_only = source, "Reviewed interval repair", private
        fact.save(update_fields=["from_tick", "until_tick", "value", "citation", "source", "author_only"])
    if not current:
        WikiAssertion.objects.create(**arguments, from_tick=start, until_tick=end, citation=source,
            source="Reviewed interval repair", author_only=private)
    return character.pk, "actual_rating"
