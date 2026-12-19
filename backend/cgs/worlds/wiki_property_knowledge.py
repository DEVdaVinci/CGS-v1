"""Explicit point readings of native properties, separate from canonical truth."""
from copy import deepcopy
from django.db import transaction
from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiPropertyValue, WikiWorld
from .services import digest_json
from .wiki import entry_for, reject, wiki_access
from .wiki_expressions import InvalidExpression, signature


def capture_property_reading(wiki, identity, tick):
    row = WikiPropertyValue.objects.filter(pk=identity, subject__wiki=wiki, property__wiki=wiki).select_related("subject", "property").first()
    if row is None:
        raise resource_unavailable()
    if tick < row.from_tick or row.until_tick is not None and tick >= row.until_tick:
        reject("PROPERTY_READING_OUTSIDE", "Choose a reading time within this record's effective interval.")
    try:
        if signature(row.value)[0] != "quantity":
            raise InvalidExpression("This property reading needs its compatible typed reader.")
    except InvalidExpression as error:
        reject("UNSUPPORTED_PROPERTY_READING", str(error))
    snapshot = {"kind": "property_reading", "subject": {"id": str(row.subject_id), "kind": row.subject.kind},
        "property": str(row.property_id), "value": deepcopy(row.value), "about_tick": tick,
        "_audit": {"property_value": str(row.pk), "definition_revision": str(row.definition_revision_id), "source": str(row.source_id)}}
    return row, snapshot


def reading_disclosure(snapshot):
    return {key: value for key, value in snapshot.items() if key != "_audit"}


def preview_property_reading(world_id, account_id, identity, tick):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        row, snapshot = capture_property_reading(wiki, identity, tick)
        public = reading_disclosure(snapshot)
        result = {"kind": "property_reading_disclosure", "version": 1, "source_edit": wiki.edit_counter,
            "disclosure": public, "digest": digest_json(public),
            "requires_author_only": row.author_only or row.subject.author_only or row.property.author_only}
        from .wiki_rule_wire import actor_validator
        actor_validator("PropertyReadingDisclosure").validate(result)
        return result


def prepare_property_lesson(wiki, command):
    row, snapshot = capture_property_reading(wiki, command["source_id"], command["about_tick"])
    if not command["author_only"] and (row.author_only or row.subject.author_only or row.property.author_only):
        reject("PRIVATE_EVIDENCE", "Mark this reading author only to use a protected record.")
    if digest_json(reading_disclosure(snapshot)) != command["disclosure_digest"]:
        raise CgsError(409, "DISCLOSURE_CHANGED", "The property reading changed. Review it again before saving.")
    return row, snapshot, sorted((str(row.subject_id), str(row.property_id)))


def list_property_readings(world_id, account_id, subject_id, offset=0):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        subject = entry_for(wiki, subject_id)
        rows = list(WikiPropertyValue.objects.filter(subject=subject).order_by("property__name", "from_tick", "pk").values(
            "id", "property_id", "property__name", "from_tick", "until_tick", "author_only", "successor__id")[offset:offset + 101])
        return {"readings": [{"id": str(row["id"]), "property": str(row["property_id"]), "name": row["property__name"],
            "from_tick": row["from_tick"], "until_tick": row["until_tick"], "author_only": row["author_only"],
            "superseded": row["successor__id"] is not None} for row in rows[:100]],
            "more": len(rows) > 100, "next_offset": offset + min(100, len(rows))}
