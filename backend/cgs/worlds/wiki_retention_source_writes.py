"""Correct a reviewed original rating record without changing its lifetime."""
from .models import WikiAssertion, WikiAssertionEventBoundary
from .services import digest_json
from .wiki import reject
from .wiki_repair_writes import ASSERTION_STATE, _state
from .wiki_schema import ACTORS


def _event(event):
    if event is None:
        return None
    return {"id": str(event.pk), "kind": "event", "name": event.name,
        "date_precision": event.date_precision, "tick": event.tick,
        "start_tick": event.start_tick, "end_tick": event.end_tick}


def source_record_scope(fact):
    boundaries = list(WikiAssertionEventBoundary.objects.filter(assertion=fact).select_related("event")
        .order_by("pk")[:129])
    if len(boundaries) > 128:
        reject("RETENTION_SOURCE_SCOPE_LIMIT", "Review this record's longer boundary history before selecting a source correction.")
    applied = getattr(fact, "applied_end", None)
    anchor = getattr(fact, "event_anchor", None)
    return {"kind": "source_record", "record": {"id": str(fact.pk), "kind": "assertion"},
        "value": fact.value, "from_tick": fact.from_tick, "until_tick": fact.until_tick,
        "opened_by": _event(fact.opened_by), "closed_by": _event(fact.closed_by),
        "canonical_anchor": None if anchor is None else {"source_id": str(anchor.source_id),
            "basis": anchor.basis, "persistence": anchor.persistence, "source_edit": anchor.source_edit},
        "boundaries": [{"id": str(row.pk), "event": _event(row.event), "source_id": str(row.source_id),
            "basis": row.basis, "source_edit": row.source_edit, "active": row.active,
            "supersedes_id": str(row.supersedes_id) if row.supersedes_id else None} for row in boundaries],
        "applied_end": None if applied is None else {"id": str(applied.pk),
            "applied_event": _event(applied.applied_event), "next_producer_id": str(applied.next_producer_id),
            "boundary_event": _event(applied.boundary_event), "source_edit": applied.source_edit,
            "profile": applied.profile, "capture_digest": digest_json(applied.capture)}}


def write_source_rating(wiki, edit, source, before):
    if source is None:
        reject("REPAIR_SOURCE_REQUIRED", "Choose evidence supporting the original record throughout its existing scope.")
    scope, value = edit["effective"], edit["value"]
    fact = WikiAssertion.objects.select_related("entry", "opened_by", "closed_by").filter(
        pk=scope["record"]["id"], entry__wiki=wiki).first()
    if (fact is None or scope["record"]["kind"] != "assertion" or fact.field != "actual_rating"
        or edit["action"] != "correct_source" or edit["field"] != "actual_rating"
        or edit["subject"] != {"kind": "character" if fact.entry.kind in ACTORS else fact.entry.kind, "id": str(fact.entry_id)}
        or edit["qualifier"] != {"kind": "trait", "id": str(fact.qualifier_id)}
        or value["kind"] != "quantity" or value["unit"] != "rating_level"):
        reject("INVALID_RETENTION_SOURCE_REPAIR", "Correct the exact original rating record, owner and trait.")
    if digest_json(scope) != digest_json(source_record_scope(fact)):
        reject("RETENTION_SOURCE_SCOPE_CHANGED", "The reviewed source value or its boundary history changed. Reopen the finding.")
    before.append({"kind": "assertion", **_state(fact, ASSERTION_STATE), "source_scope": scope})
    # Reuse the established editorial correction meaning; no interval field or
    # occurrence is included in this write. Keep any existing private evidence private.
    from .wiki_writes import _correct_fact
    unused, affected = _correct_fact(wiki, {"assertion_id": str(fact.pk), "value": value["decimal"],
        "citation_id": str(source.pk), "source": "Reviewed original-record repair",
        "author_only": fact.author_only or source.author_only or fact.entry.author_only})
    return affected
